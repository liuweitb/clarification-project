"use strict";
const $ = (id) => document.getElementById(id);

const CONDITIONS = {
  none: {label: "No clarification", description: "The robot selects without clarifying.", unit: ""},
  pointing: {label: "Pointing", description: "The robot points at the object before selecting.", unit: "Points"},
  verbal: {label: "Verbal", description: "The robot verbally names the object before selecting.", unit: "Clarifications"},
  combined: {label: "Pointing + verbal", description: "The robot points and verbally names the object before selecting.", unit: "Clarifications"}
};

let config = null, session = null, active = null, timer = null, saving = false, pending = false, failed = false;
const deleted = new Set();  // instructions deleted here, so a server merge does not bring them back

function message(text, error = false) {
  $("message").textContent = text;
  $("message").classList.toggle("error", error);
}
async function api(path, method = "GET", body) {
  const response = await fetch(path, {method, headers: {"Content-Type": "application/json"},
    body: body === undefined ? undefined : JSON.stringify(body)});
  if (response.headers.get("X-Study-API-Version") !== "5") {
    throw new Error("The server is outdated. Restart it (Ctrl+C, then python main.py) and refresh this page.");
  }
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || `Request failed (${response.status})`);
  return data;
}
function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}
const unsaved = () => timer !== null || saving || pending || failed;

// ---- Autosave: every edit updates `session`, then saves after a short pause. ----
function scheduleSave(delay = 500) {
  clearTimeout(timer);
  message("Saving…");
  timer = setTimeout(() => { timer = null; flush(); }, delay);
}
async function flush() {
  if (saving) { pending = true; return; }
  saving = true;
  try {
    const saved = await api(`/api/sessions/${session.id}`, "PUT", session);
    merge(saved);
    failed = false;
    message(`Saved ${new Date(saved.updated_at).toLocaleTimeString()}`);
    renderTabs(); refresh();
  } catch (e) {
    failed = true;
    message(`Not saved: ${e.message}`, true);
  } finally {
    saving = false;
    if (pending) { pending = false; flush(); }
  }
}

// ---- Live updates: pull in instructions the participant sends from their page. ----
function merge(server) {
  let added = false;
  for (const [condition, items] of Object.entries(server.trials)) {
    const local = session.trials[condition], known = new Map(local.map((i) => [i.id, i]));
    for (const item of items) {
      const mine = known.get(item.id);
      if (!mine && !deleted.has(item.id)) { local.push(item); added = true; }
      else if (mine && (item.edited_revision || 0) > (mine.edited_revision || 0)) {
        // The participant reworded this instruction.
        Object.assign(mine, {instruction: item.instruction, original_instruction: item.original_instruction,
          edited_at: item.edited_at, edited_revision: item.edited_revision});
        added = true;
      }
    }
  }
  // Consent the participant signed on their own screen.
  if ((server.consent?.revision || 0) > (session.consent?.revision || 0)) {
    for (const [id, key] of [["consent", "written_consent_confirmed"], ["audio", "audio_permission"], ["video", "video_permission"]]) {
      session[key] = server[key]; $(id).checked = server[key];
    }
    session.consent = server.consent; updateConsent(); message("Participant signed the consent form");
  }
  // Ratings the participant submitted on their own screen.
  let rated = false;
  for (const [condition, info] of Object.entries(server.participant_ratings || {})) {
    if (info.revision > (session.participant_ratings[condition]?.revision || 0)) {
      for (const key of Object.keys(session.survey.ratings)) session.survey.ratings[key][condition] = server.survey.ratings[key][condition];
      session.participant_ratings[condition] = info; rated = true;
    }
  }
  session.revision = Math.max(session.revision, server.revision);
  if (added) { renderAttempts(); renderTabs(); message("Participant sent or edited an instruction"); }
  if (rated) { renderRatings(); message("Participant submitted ratings"); }
}
setInterval(async () => {
  if (!session || unsaved()) return;
  const id = session.id;
  try {
    const server = await api(`/api/sessions/${id}`);
    if (session?.id === id && !unsaved() && server.revision > session.revision) merge(server);
  } catch { /* the next poll retries */ }
}, 2000);

// ---- Sessions ----
async function refresh() {
  const items = await api("/api/sessions");
  $("sessions").replaceChildren(...items.map((item) => {
    const b = el("button", {type: "button", className: "session" + (item.id === session?.id ? " current" : ""),
      textContent: `${item.participant_id} · ${item.status.replace("_", " ")}`});
    b.addEventListener("click", async () => {
      if (unsaved() && !confirm("Changes are still saving or failed to save. Leave anyway?")) return;
      try { openSession(await api(`/api/sessions/${item.id}`)); } catch (e) { message(e.message, true); }
    });
    return b;
  }));
}
function openSession(value) {
  clearTimeout(timer); timer = null; failed = false; pending = false; deleted.clear();
  session = value;
  active = session.condition_order[0];
  $("empty").hidden = true; $("workspace").hidden = false;
  $("participant").value = session.participant_id;
  $("status").value = session.status;
  $("consent").checked = session.written_consent_confirmed;
  $("audio").checked = session.audio_permission;
  $("video").checked = session.video_permission;
  $("notes").value = session.notes;
  $("survey-overall").value = session.survey.overall;
  $("survey-comments").value = session.survey.comments;
  $("json-export").href = `/api/sessions/${session.id}/export.json`;
  $("json-export").download = `${session.participant_id}.json`;
  $("attempts-export").href = `/api/sessions/${session.id}/instructions.csv`;
  $("attempts-export").download = `${session.participant_id}_instructions.csv`;
  $("survey-export").href = `/api/sessions/${session.id}/survey.csv`;
  $("survey-export").download = `${session.participant_id}_survey.csv`;
  $("pin-code").textContent = session.participant_pin;
  renderInvite();
  updateConsent(); renderScreen(); renderTabs(); renderAttempts(); renderRatings(); refresh();
  message(`Opened ${session.participant_id}`);
}
function updateConsent() {
  $("study").disabled = !session.written_consent_confirmed;
  $("consent-note").textContent = session.consent?.method === "electronic"
    ? `Signed by the participant on their screen (${session.consent.date}). Audio and video boxes reflect their choices.` : "";
  $("consent-warning").hidden = session.written_consent_confirmed;
}

// ---- Participant screen ----
function renderInvite() {
  if (!config || !session) return;
  // Prefer the network address so the link also works on the participant's own device.
  const url = config.participant_urls[config.participant_urls.length - 1];
  $("invite-text").textContent =
    `Welcome to the robot study! Open ${url} in your web browser and enter PIN ${session.participant_pin}. ` +
    "Wait on that page until the researcher starts the first trial. During each trial, type your instruction " +
    "to the robot in your own words and press Send. If the robot picks the wrong block, send another instruction.";
  $("invite-url").textContent = url;
  $("invite-warning").hidden = config.lan;
}
async function copy(id, what) {
  try {
    await navigator.clipboard.writeText($(id).textContent);
    message(`${what} copied`);
  } catch {
    getSelection().selectAllChildren($(id));
    message(`Press ⌘C to copy the selected ${what.toLowerCase()}`);
  }
}
$("copy-link").addEventListener("click", () => copy("invite-url", "Link"));
$("copy-invite").addEventListener("click", () => copy("invite-text", "Message"));

function renderScreen() {
  $("participant-screen").replaceChildren(el("option", {value: "", textContent: "Waiting — shows sample tasks"}),
    ...session.condition_order.flatMap((c, i) => [
      el("option", {value: c, textContent: `Trial ${i + 1} · ${CONDITIONS[c].label} — give instructions`}),
      el("option", {value: `rate:${c}`, textContent: `Trial ${i + 1} · ${CONDITIONS[c].label} — rating questions`})]),
    el("option", {value: "done", textContent: "Finished — thank-you screen"}));
  $("participant-screen").value = session.participant_screen;
}
$("participant-screen").addEventListener("change", (e) => {
  session.participant_screen = e.target.value;
  if (e.target.value in CONDITIONS) { active = e.target.value; renderAttempts(); }
  renderTabs(); scheduleSave(0);
});

// ---- Trials ----
function renderTabs() {
  $("tabs").replaceChildren(...session.condition_order.map((condition, i) => {
    const items = session.trials[condition];
    const done = items.some((a) => a.outcome === "correct");
    const status = done ? "✓ done" : items.length ? `${items.length} instruction${items.length > 1 ? "s" : ""}` : "";
    const tab = el("button", {type: "button", className: "tab" + (condition === active ? " active" : "")},
      el("strong", {textContent: `Trial ${i + 1}`}), ` ${CONDITIONS[condition].label}`,
      condition === session.participant_screen ? el("span", {className: "live", textContent: " ● participant"})
        : `rate:${condition}` === session.participant_screen ? el("span", {className: "live", textContent: " ● rating"}) : "",
      el("span", {className: "tab-status" + (done ? " done" : ""), textContent: status}));
    tab.setAttribute("role", "tab");
    tab.setAttribute("aria-selected", condition === active);
    tab.addEventListener("click", () => { active = condition; renderTabs(); renderAttempts(); });
    return tab;
  }));
  const index = session.condition_order.indexOf(active);
  $("move-earlier").disabled = index === 0;
  $("move-later").disabled = index === session.condition_order.length - 1;
}
function renderAttempts() {
  const info = CONDITIONS[active];
  $("condition-description").textContent = `${info.description} For each instruction, count the robot’s attempts until it picks the right object.`;
  $("clar-heading").textContent = info.unit;
  $("clar-heading").hidden = !info.unit;
  const items = session.trials[active];
  // Re-rendering (e.g. when a participant instruction arrives) must not steal the cursor.
  const focused = document.activeElement?.getAttribute("aria-label");
  const caret = document.activeElement?.selectionStart;
  const toCount = (min) => (v) => v === "" ? "" : Math.max(min, Math.floor(Number(v)));
  $("attempts").replaceChildren(...items.map((item, i) => {
    const edit = (key, parse = (v) => v) => (e) => {
      item[key] = parse(e.target.value);
      scheduleSave(key === "outcome" ? 0 : 600);
    };
    const labelled = (node, label) => { node.setAttribute("aria-label", `Instruction ${i + 1} ${label}`); return node; };
    const number = (key, min, label) => {
      const input = labelled(el("input", {type: "number", min, step: 1, value: item[key] ?? ""}), label);
      input.addEventListener("input", edit(key, toCount(min)));
      return el("td", {className: "count"}, input);
    };
    const instruction = labelled(el("textarea", {rows: 2, maxLength: 20000, value: item.instruction,
      placeholder: "Type the participant’s instruction in their own words"}), "text");
    instruction.addEventListener("input", edit("instruction"));
    const outcome = labelled(el("select", {}, ...[["", "—"], ["correct", "✓ Correct object"], ["incorrect", "✗ Never correct"]]
      .map(([value, text]) => el("option", {value, textContent: text}))), "result");
    outcome.value = item.outcome;
    outcome.addEventListener("change", (e) => { edit("outcome")(e); renderTabs(); });
    const notes = labelled(el("input", {maxLength: 20000, value: item.notes}), "notes");
    notes.addEventListener("input", edit("notes"));
    const remove = labelled(el("button", {type: "button", className: "secondary small", textContent: "✕", title: "Delete instruction"}), "delete");
    remove.addEventListener("click", () => {
      if (!confirm(`Delete instruction ${i + 1}?`)) return;
      deleted.add(item.id); items.splice(i, 1); renderAttempts(); renderTabs(); scheduleSave(0);
    });
    const num = el("td", {className: "num", textContent: i + 1});
    if (item.source === "participant") { num.append(el("span", {className: "by-participant", textContent: "P", title: "Typed by the participant"})); }
    const textCell = el("td", {}, instruction);
    if (item.original_instruction != null) {
      textCell.append(el("div", {className: "original", textContent: `Edited by participant · originally: “${item.original_instruction}”`}));
    }
    const row = el("tr", {}, num, textCell,
      number("attempts", 1, "attempts"));
    if (info.unit) row.append(number("clarifications", 0, info.unit.toLowerCase()));
    row.append(el("td", {}, outcome), el("td", {}, notes), el("td", {}, remove));
    return row;
  }));
  const restore = focused && $("attempts").querySelector(`[aria-label="${CSS.escape(focused)}"]`);
  if (restore) { restore.focus(); if (caret != null && "setSelectionRange" in restore) try { restore.setSelectionRange(caret, caret); } catch {} }
}
$("add-attempt").addEventListener("click", () => {
  session.trials[active].push({id: crypto.randomUUID(), instruction: "", attempts: "", clarifications: "", outcome: "", notes: ""});
  renderAttempts(); renderTabs(); scheduleSave(0);
  const boxes = $("attempts").querySelectorAll("textarea");
  boxes[boxes.length - 1].focus();
});
for (const [id, offset] of [["move-earlier", -1], ["move-later", 1]]) {
  $(id).addEventListener("click", () => {
    if (!confirm("Change this participant’s condition order? Note the reason under Notes / deviations.")) return;
    const order = session.condition_order, i = order.indexOf(active);
    [order[i], order[i + offset]] = [order[i + offset], order[i]];
    renderTabs(); renderRatings(); renderScreen(); scheduleSave(0);
  });
}

// ---- Survey ----
function renderRatings() {
  if (!config || !session) return;
  $("ratings-head").replaceChildren(el("th", {textContent: "Question"}),
    ...session.condition_order.map((c, i) => el("th", {}, `Trial ${i + 1}`, el("div", {className: "hint", textContent: CONDITIONS[c].label}),
      session.participant_ratings[c] ? el("div", {className: "rated-by", textContent: "✓ answered by participant"}) : "")),
    el("th", {className: "note-col", textContent: "Notes"}));
  // Re-rendering (e.g. when the participant submits ratings) must not steal the cursor from a note.
  const focused = document.activeElement?.closest?.("#ratings") ? document.activeElement.getAttribute("aria-label") : null;
  const caret = document.activeElement?.selectionStart;
  $("ratings").replaceChildren(...config.questions.map(([key, question, low, high]) => el("tr", {},
    el("td", {}, question, el("div", {className: "hint", textContent: `1 ${low.toLowerCase()} · 7 ${high.toLowerCase()}`})),
    ...session.condition_order.map((condition, i) => {
      const s = el("select", {}, el("option", {value: "", textContent: "—"}),
        ...[1, 2, 3, 4, 5, 6, 7].map((n) => el("option", {value: n, textContent: n})));
      s.value = String(session.survey.ratings[key][condition]);
      s.setAttribute("aria-label", `${question} Trial ${i + 1}`);
      s.addEventListener("change", () => {
        session.survey.ratings[key][condition] = s.value === "" ? "" : Number(s.value);
        scheduleSave(0);
      });
      return el("td", {}, s);
    }),
    el("td", {className: "note-col"}, (() => {
      const note = el("textarea", {rows: 1, placeholder: "Note"});
      note.value = session.survey.notes?.[key] ?? "";
      note.setAttribute("aria-label", `Note: ${question}`);
      note.addEventListener("input", () => { (session.survey.notes ??= {})[key] = note.value; scheduleSave(600); });
      return note;
    })()))));
  const restore = focused && [...$("ratings").querySelectorAll("[aria-label]")].find((e) => e.getAttribute("aria-label") === focused);
  if (restore) { restore.focus(); if (caret != null && "setSelectionRange" in restore) try { restore.setSelectionRange(caret, caret); } catch {} }
}

// ---- Simple field bindings ----
const bindings = {
  participant: (v) => { session.participant_id = v; },
  status: (v) => { session.status = v; },
  notes: (v) => { session.notes = v; },
  "survey-overall": (v) => { session.survey.overall = v; },
  "survey-comments": (v) => { session.survey.comments = v; }
};
for (const [id, apply] of Object.entries(bindings)) {
  $(id).addEventListener("input", (e) => {
    if (id === "participant" && !e.target.value.trim()) { message("Participant code cannot be empty.", true); return; }
    apply(e.target.value); scheduleSave(id === "status" ? 0 : 600);
  });
}
for (const [id, key] of [["consent", "written_consent_confirmed"], ["audio", "audio_permission"], ["video", "video_permission"]]) {
  $(id).addEventListener("change", (e) => {
    session[key] = e.target.checked;
    if (id === "consent") updateConsent();
    scheduleSave(0);
  });
}
api("/api/config").then((value) => {
  config = value;
  $("samples").replaceChildren(...config.samples.map((task) => el("li", {textContent: `“${task}”`})));
  renderInvite(); renderRatings();
}).catch((e) => message(e.message, true));

$("create-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (unsaved() && !confirm("Changes are still saving or failed to save. Leave anyway?")) return;
  try { openSession(await api("/api/sessions", "POST", {participant_id: $("new-participant").value})); $("create-form").reset(); }
  catch (error) { message(error.message, true); }
});
$("delete-session").addEventListener("click", async () => {
  if (!confirm(`Permanently delete session ${session.participant_id} and all its trials and survey answers? Downloaded exports are not affected.`)) return;
  clearTimeout(timer); timer = null;
  try {
    await api(`/api/sessions/${session.id}`, "DELETE", {revision: session.revision});
    session = null; failed = false;
    $("workspace").hidden = true; $("empty").hidden = false;
    message("Session deleted."); refresh();
  } catch (e) { message(e.message, true); }
});
window.addEventListener("beforeunload", (e) => { if (session && unsaved()) { e.preventDefault(); e.returnValue = ""; } });
refresh().catch((e) => message(e.message, true));

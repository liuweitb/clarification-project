"use strict";
const $ = (id) => document.getElementById(id);

const CONDITIONS = {
  none: {label: "No clarification", description: "The robot selects without clarifying.", unit: ""},
  pointing: {label: "Pointing", description: "The robot points at the object before selecting.", unit: "Points"},
  verbal: {label: "Verbal", description: "The robot verbally names the object before selecting.", unit: "Clarifications"},
  combined: {label: "Pointing + verbal", description: "The robot points and verbally names the object before selecting.", unit: "Clarifications"}
};
const SAMPLE_TASKS = [
  "Pick up the green block.",
  "Put the orange block on top of the red block.",
  "Put the yellow block on top of the purple block and the green block on top of the yellow block.",
  "Stack the red, orange, and yellow blocks, with red on the bottom and yellow on top."
];
const RATINGS = [
  ["trust", "How much do you trust the robot to complete the task?", "1 not at all · 7 completely"],
  ["satisfaction", "How satisfied were you with the process?", "1 not at all · 7 very"],
  ["effort", "How hard is it to work to accomplish a level of performance?", "1 easiest · 7 hardest"],
  ["frustration", "How insecure, stressed, frustrated, etc.?", "1 not at all · 7 very"],
  ["likeability", "Likeability", "1 not at all · 7 very"]
];

let session = null, active = null, timer = null, saving = false, pending = false, failed = false;

function message(text, error = false) {
  $("message").textContent = text;
  $("message").classList.toggle("error", error);
}
async function api(path, method = "GET", body) {
  const response = await fetch(path, {method, headers: {"Content-Type": "application/json"},
    body: body === undefined ? undefined : JSON.stringify(body)});
  if (response.headers.get("X-Study-API-Version") !== "4") {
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
    session.revision = saved.revision;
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
  clearTimeout(timer); timer = null; failed = false; pending = false;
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
  updateConsent(); renderTabs(); renderAttempts(); renderRatings(); refresh();
  message(`Opened ${session.participant_id}`);
}
function updateConsent() {
  $("study").disabled = !session.written_consent_confirmed;
  $("consent-warning").hidden = session.written_consent_confirmed;
}

// ---- Trials ----
function renderTabs() {
  $("tabs").replaceChildren(...session.condition_order.map((condition, i) => {
    const items = session.trials[condition];
    const done = items.some((a) => a.outcome === "correct");
    const status = done ? "✓ done" : items.length ? `${items.length} instruction${items.length > 1 ? "s" : ""}` : "";
    const tab = el("button", {type: "button", className: "tab" + (condition === active ? " active" : "")},
      el("strong", {textContent: `Trial ${i + 1}`}), ` ${CONDITIONS[condition].label}`,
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
      items.splice(i, 1); renderAttempts(); renderTabs(); scheduleSave(0);
    });
    const row = el("tr", {}, el("td", {className: "num", textContent: i + 1}), el("td", {}, instruction),
      number("attempts", 1, "attempts"));
    if (info.unit) row.append(number("clarifications", 0, info.unit.toLowerCase()));
    row.append(el("td", {}, outcome), el("td", {}, notes), el("td", {}, remove));
    return row;
  }));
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
    renderTabs(); renderRatings(); scheduleSave(0);
  });
}

// ---- Survey ----
function renderRatings() {
  $("ratings-head").replaceChildren(el("th", {textContent: "Question"}),
    ...session.condition_order.map((c, i) => el("th", {}, `Trial ${i + 1}`, el("div", {className: "hint", textContent: CONDITIONS[c].label}))));
  $("ratings").replaceChildren(...RATINGS.map(([key, question, anchors]) => el("tr", {},
    el("td", {}, question, el("div", {className: "hint", textContent: anchors})),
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
    }))));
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
$("samples").replaceChildren(...SAMPLE_TASKS.map((task) => el("li", {textContent: `“${task}”`})));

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

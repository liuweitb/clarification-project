"use strict";
const $ = (id) => document.getElementById(id);
const labels = {none: "No clarification", pointing: "Pointing only", verbal: "Verbal only", combined: "Pointing + verbal"};
const guidance = {
  none: "Researcher: the robot selects without clarification. Log the instruction, selection attempt, and participant-confirmed outcome.",
  pointing: "Researcher: the robot points before selecting. Log the pointing event and any participant reply or correction, then the selection and outcome.",
  verbal: "Researcher: the robot verbally identifies its intended object before selecting. Log its exact wording and any participant reply or correction.",
  combined: "Researcher: the robot both points and verbally identifies the intended object before selecting. Log both clarification events and the participant’s response."
};
let session = null, editing = null, editingQuestion = null, busy = false;
const dirty = new Set();

function message(value, error = false) {
  $("message").textContent = value;
  $("message").classList.toggle("error", error);
}
async function api(path, method = "GET", body) {
  const response = await fetch(path, {method, headers: {"Content-Type": "application/json"}, body: body === undefined ? undefined : JSON.stringify(body)});
  if (response.headers.get("X-Study-API-Version") !== "3") {
    throw new Error("The running server is outdated or this is the wrong server. In the GUI server terminal, press Ctrl+C, restart with: uv run --no-project python main.py --no-browser, then refresh this page. Reopen the session to check its saved state.");
  }
  if (!response.headers.get("Content-Type")?.includes("application/json")) {
    throw new Error(`The server returned a non-JSON response (HTTP ${response.status}). Restart the GUI server and refresh this page.`);
  }
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || `Request failed (${response.status})`);
  return data;
}
function localTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 19);
}
function isoTime(value) { return value ? new Date(value).toISOString() : ""; }
function markSaved(form) { dirty.delete(form); }
function canLeave() { return !dirty.size || confirm("There are unsaved form changes. Discard them?"); }
function button(label, action, className = "secondary") {
  const el = document.createElement("button");
  el.type = "button"; el.textContent = label; el.className = className;
  el.addEventListener("click", action); return el;
}
async function refresh() {
  const items = await api("/api/sessions");
  $("sessions").replaceChildren();
  for (const [index, item] of items.entries()) {
    const row = document.createElement("div"); row.className = "session-row";
    const open = button(`${item.participant_id} · ${item.status}\n${new Date(item.updated_at).toLocaleString()}`, async () => {
      if (busy || !canLeave()) return;
      try { openSession(await api(`/api/sessions/${item.id}`)); } catch (e) { message(e.message, true); }
    });
    open.classList.add("open-session");
    row.append(open);
    for (const [direction, label, disabled] of [["up", "↑", index === 0], ["down", "↓", index === items.length - 1]]) {
      const move = button(label, async () => {
        if (busy) return;
        busy = true;
        try {
          await api(`/api/sessions/${item.id}/move`, "POST", {direction});
          await refresh(); message("Session list order saved.");
        } catch (e) { message(e.message, true); } finally { busy = false; }
      });
      move.disabled = disabled;
      move.setAttribute("aria-label", `Move ${item.participant_id} ${direction}`);
      row.append(move);
    }
    $("sessions").append(row);
  }
}
function clearEvent() {
  editing = null;
  $("event-form").reset();
  $("event-time").value = session.entry_mode === "live" ? localTime(new Date().toISOString()) : "";
  $("source").value = session.entry_mode;
  $("event-heading").textContent = "Add interaction event";
  $("save-event").textContent = "Save event";
  markSaved("event-form");
  showGuidance();
}
function showGuidance() {
  const condition = $("condition").value;
  $("condition-guidance").textContent = guidance[condition] || "";
  for (const element of $("condition-order").querySelectorAll("[data-condition]")) {
    element.classList.toggle("active", element.dataset.condition === condition);
  }
}
function openSession(value) {
  session = value; dirty.clear();
  $("empty").hidden = true; $("workspace").hidden = false;
  $("participant").value = session.participant_id;
  $("entry-mode").value = session.entry_mode;
  $("study-start").value = localTime(session.study_started_at);
  $("status").value = session.status;
  $("consent").checked = session.written_consent_confirmed;
  $("audio").checked = session.audio_permission;
  $("video").checked = session.video_permission;
  $("notes").value = session.notes;
  $("feedback").value = session.feedback;
  renderOrder();
  $("json-export").href = `/api/sessions/${session.id}/export.json`;
  $("csv-export").href = `/api/sessions/${session.id}/export.csv`;
  $("questionnaire-export").href = `/api/sessions/${session.id}/questionnaire.csv`;
  clearEvent(); clearQuestion(); renderEvents(); renderQuestionnaire();
  message(`Opened ${session.participant_id}. Saved revision ${session.revision}.`);
}
function renderOrder() {
  const selected = $("condition").value;
  $("condition-order").replaceChildren();
  $("condition").replaceChildren();
  session.condition_order.forEach((condition, index) => {
    const option = document.createElement("option"); option.value = condition;
    option.textContent = `${index + 1}. ${labels[condition]}`; $("condition").append(option);
    const card = document.createElement("div");
    const el = button(`${index + 1}. ${labels[condition]}`, () => {
      $("condition").value = condition; dirty.add("event-form"); showGuidance();
    });
    el.dataset.condition = condition; card.append(el);
    for (const [offset, label] of [[-1, "←"], [1, "→"]]) {
      const move = button(label, async () => {
        if (busy || !confirm("Change the saved condition order? Existing events keep their condition labels. Document any protocol deviation in notes.")) return;
        const order = [...session.condition_order], target = index + offset;
        [order[index], order[target]] = [order[target], order[index]];
        try { await save({condition_order: order}); renderOrder(); }
        catch (e) { message(e.message, true); }
      });
      move.disabled = index + offset < 0 || index + offset >= session.condition_order.length;
      move.setAttribute("aria-label", `Move ${labels[condition]} ${offset < 0 ? "earlier" : "later"}`);
      card.append(move);
    }
    $("condition-order").append(card);
  });
  if (session.condition_order.includes(selected)) $("condition").value = selected;
  showGuidance();
}
async function save(changes, form) {
  if (busy) throw new Error("A save is already in progress. Please wait and try again.");
  busy = true;
  try {
    session = await api(`/api/sessions/${session.id}`, "PUT", {...session, ...changes});
    if (form) markSaved(form);
    renderEvents(); renderQuestionnaire();
    message(`Saved locally at ${new Date(session.updated_at).toLocaleTimeString()} · revision ${session.revision}`);
    // A list refresh must not turn a successful save into an apparent failure.
    refresh().catch(() => {});
  } finally { busy = false; }
}
function renderEvents() {
  $("events").replaceChildren();
  $("event-count").textContent = `${session.events.length} saved events`;
  const ordered = [...session.events].sort((a, b) => new Date(a.occurred_at) - new Date(b.occurred_at));
  for (const event of ordered) {
    const row = document.createElement("tr");
    const values = [
      `${new Date(event.occurred_at).toLocaleString()}\n${event.source}`,
      `${labels[event.condition]}\n${event.type.replaceAll("_", " ")}${event.attempt ? ` · attempt ${event.attempt}` : ""}`,
      [event.text, event.object && `Object: ${event.object}`, event.outcome && `Outcome: ${event.outcome}`].filter(Boolean).join("\n")
    ];
    for (const value of values) { const td = document.createElement("td"); td.textContent = value; row.append(td); }
    const actions = document.createElement("td");
    actions.append(button("Edit", () => {
      if (dirty.has("event-form") && !confirm("Discard the unsaved event form?")) return;
      editing = event.id;
      $("condition").value = event.condition; $("event-type").value = event.type;
      $("event-time").value = localTime(event.occurred_at); $("source").value = event.source;
      $("attempt").value = event.attempt; $("object").value = event.object;
      $("outcome").value = event.outcome; $("event-text").value = event.text;
      $("event-heading").textContent = "Edit interaction event"; $("save-event").textContent = "Save changes";
      markSaved("event-form"); showGuidance(); $("event-heading").scrollIntoView({behavior: "smooth"});
    }), button("Delete", async () => {
      if (!confirm("Delete this event from the saved record? This cannot be undone.")) return;
      try {
        await save({events: session.events.filter((item) => item.id !== event.id)});
        if (editing === event.id) clearEvent();
      } catch (e) { message(e.message, true); }
    }, "danger"));
    row.append(actions); $("events").append(row);
  }
}
function questionStatus() {
  const answered = $("question-status").value === "answered";
  $("question-response").disabled = !answered;
  $("question-response").required = answered;
}
function clearQuestion() {
  editingQuestion = null; $("questionnaire-form").reset();
  $("save-question").textContent = "Save questionnaire entry";
  markSaved("questionnaire-form"); questionStatus();
}
function renderQuestionnaire() {
  $("questionnaire-rows").replaceChildren();
  for (const item of session.questionnaire || []) {
    const row = document.createElement("tr");
    for (const value of [
      `${labels[item.condition] || "Overall study"}\n${item.question}`,
      `${item.kind === "likert" ? "Rating" : "Free text"}${item.scale ? ` · ${item.scale}` : ""}\n${item.response_status}: ${item.response}`
    ]) {
      const cell = document.createElement("td"); cell.textContent = value; row.append(cell);
    }
    const actions = document.createElement("td");
    actions.append(button("Edit", () => {
      if (dirty.has("questionnaire-form") && !confirm("Discard the unsaved questionnaire entry?")) return;
      editingQuestion = item.id;
      $("question-condition").value = item.condition; $("question-kind").value = item.kind;
      $("question-wording").value = item.question; $("question-scale").value = item.scale;
      $("question-status").value = item.response_status; $("question-response").value = item.response;
      $("save-question").textContent = "Save questionnaire changes";
      markSaved("questionnaire-form"); questionStatus();
      $("questionnaire-form").scrollIntoView({behavior: "smooth"});
    }), button("Delete", async () => {
      if (!confirm("Delete this questionnaire entry?")) return;
      try {
        await save({questionnaire: session.questionnaire.filter((value) => value.id !== item.id)});
        if (editingQuestion === item.id) clearQuestion();
      } catch (e) { message(e.message, true); }
    }, "danger"));
    row.append(actions); $("questionnaire-rows").append(row);
  }
}
for (const id of ["details-form", "event-form", "feedback-form", "questionnaire-form"]) {
  $(id).addEventListener("input", () => { dirty.add(id); message("Unsaved changes — use the form’s Save button."); });
  $(id).addEventListener("change", () => dirty.add(id));
}
$("condition").addEventListener("change", showGuidance);
$("create-form").addEventListener("submit", async (e) => {
  e.preventDefault(); if (busy || !canLeave()) return;
  try { openSession(await api("/api/sessions", "POST", {participant_id: $("new-participant").value})); await refresh(); }
  catch (error) { message(error.message, true); }
});
$("details-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await save({
      participant_id: $("participant").value, entry_mode: $("entry-mode").value,
      study_started_at: isoTime($("study-start").value), status: $("status").value,
      written_consent_confirmed: $("consent").checked,
      audio_permission: $("audio").checked, video_permission: $("video").checked,
      notes: $("notes").value
    }, "details-form");
    if (!editing && !dirty.has("event-form")) $("source").value = session.entry_mode;
    if (session.status === "withdrawn") message("Marked withdrawn. Data still exists: follow the approved deletion procedure.", true);
  } catch (error) { message(error.message, true); }
});
$("event-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    if (dirty.has("details-form")) throw new Error("Save session details first (including written consent).");
    const event = {
      id: editing || crypto.randomUUID(), condition: $("condition").value,
      type: $("event-type").value, occurred_at: isoTime($("event-time").value),
      source: $("source").value, attempt: $("attempt").value ? Number($("attempt").value) : "",
      object: $("object").value, outcome: $("outcome").value, text: $("event-text").value
    };
    const events = editing ? session.events.map((item) => item.id === editing ? event : item) : [...session.events, event];
    const condition = event.condition;
    await save({events}, "event-form");
    clearEvent(); $("condition").value = condition; showGuidance();
  } catch (error) { message(error.message, true); }
});
$("cancel-edit").addEventListener("click", () => {
  if (!dirty.has("event-form") || confirm("Discard the unsaved event form?")) clearEvent();
});
$("feedback-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try { await save({feedback: $("feedback").value}, "feedback-form"); }
  catch (error) { message(error.message, true); }
});
$("question-status").addEventListener("change", questionStatus);
$("cancel-question").addEventListener("click", () => {
  if (!dirty.has("questionnaire-form") || confirm("Discard the unsaved questionnaire entry?")) clearQuestion();
});
$("questionnaire-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    if (dirty.has("details-form")) throw new Error("Save session details first (including written consent).");
    const item = {
      id: editingQuestion || crypto.randomUUID(), condition: $("question-condition").value,
      kind: $("question-kind").value, question: $("question-wording").value,
      scale: $("question-scale").value, response_status: $("question-status").value,
      response: $("question-status").value === "answered" ? $("question-response").value : ""
    };
    const existing = session.questionnaire || [];
    const questionnaire = editingQuestion ? existing.map((value) => value.id === editingQuestion ? item : value) : [...existing, item];
    await save({questionnaire}, "questionnaire-form"); clearQuestion();
  } catch (error) { message(error.message, true); }
});
$("refresh").addEventListener("click", () => refresh().catch((e) => message(e.message, true)));
$("delete-session").addEventListener("click", async () => {
  if (!session || busy) return;
  if (!confirm(`Permanently delete session ${session.participant_id}, including all saved events, notes, and feedback? Unsaved changes will also be discarded. This cannot be undone. Downloaded exports and external recordings will remain.`)) return;
  busy = true;
  try {
    await api(`/api/sessions/${session.id}`, "DELETE", {revision: session.revision});
    session = null; editing = null; dirty.clear();
    $("workspace").hidden = true; $("empty").hidden = false;
    message("Session deleted permanently. External exports and recordings were not removed.");
    await refresh();
  } catch (e) { message(e.message, true); } finally { busy = false; }
});
window.addEventListener("beforeunload", (e) => { if (dirty.size) { e.preventDefault(); e.returnValue = ""; } });
refresh().catch((e) => message(e.message, true));

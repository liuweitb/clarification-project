"use strict";
// Participant page: log in with a PIN, see the current trial, and send instructions.
// It cannot read or change anything else in the session.
const $ = (id) => document.getElementById(id);
let pin = sessionStorage.getItem("study-pin") || "", sending = false;

function message(text, error = false) {
  $("message").textContent = text;
  $("message").classList.toggle("error", error);
}
async function call(path, body) {
  const response = await fetch(path, {method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({pin, ...body})});
  const data = await response.json();
  if (!response.ok) {
    if (response.status === 403) logout();
    throw new Error(data.error || "Something went wrong. Please tell the researcher.");
  }
  return data;
}
function logout() {
  pin = ""; sessionStorage.removeItem("study-pin");
  for (const id of ["consent", "waiting", "trial", "rate", "done"]) $(id).hidden = true;
  $("login").hidden = false;
}
let shownTrial = null, editing = null;  // id of the instruction being edited, if any
function renderSent(instructions) {
  if (editing && instructions.some((i) => i.id === editing)) return;  // don't wipe an edit in progress
  editing = null;
  $("sent").replaceChildren(...instructions.map((item, i) => {
    const li = document.createElement("li");
    const text = Object.assign(document.createElement("span"), {textContent: item.text});
    const edit = Object.assign(document.createElement("button"), {type: "button", className: "secondary small", textContent: "Edit"});
    edit.setAttribute("aria-label", `Edit instruction ${i + 1}`);
    edit.addEventListener("click", () => startEdit(li, item));
    li.append(text, " ", edit);
    return li;
  }));
}
function startEdit(li, item) {
  editing = item.id;
  const box = Object.assign(document.createElement("textarea"), {rows: 2, maxLength: 2000, value: item.text});
  box.setAttribute("aria-label", "Edit your instruction");
  const save = Object.assign(document.createElement("button"), {type: "button", textContent: "Save"});
  const cancel = Object.assign(document.createElement("button"), {type: "button", className: "secondary", textContent: "Cancel"});
  const finish = (state) => { editing = null; show(state); };
  save.addEventListener("click", async () => {
    try { finish(await call("/api/participant/edit", {id: item.id, instruction: box.value})); message("Saved ✓"); }
    catch (e) { message(e.message, true); }
  });
  cancel.addEventListener("click", () => { editing = null; poll(); });
  box.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); save.click(); }
    if (e.key === "Escape") cancel.click();
  });
  const actions = Object.assign(document.createElement("div"), {className: "edit-actions"});
  actions.append(save, cancel);
  li.replaceChildren(box, actions);
  box.focus(); box.setSelectionRange(box.value.length, box.value.length);
}
function show(state) {
  $("login").hidden = true;
  $("waiting").hidden = state.screen !== "waiting";
  $("trial").hidden = state.screen !== "trial";
  $("done").hidden = state.screen !== "done";
  $("rate").hidden = state.screen !== "rate";
  $("consent").hidden = state.screen !== "consent";
  if (state.screen === "consent") loadConsent();
  if (state.screen === "rate") renderRating(state); else shownRating = null;
  if (state.samples) $("samples").replaceChildren(...state.samples.map((t) => Object.assign(document.createElement("li"), {textContent: `“${t}”`})));
  if (state.screen === "trial") {
    $("trial-title").textContent = `Trial ${state.trial} of ${state.total}`;
    renderSent(state.instructions);
    if (shownTrial !== state.trial) { shownTrial = state.trial; $("instruction").focus(); }
  } else {
    shownTrial = null; editing = null;
  }
}
// ---- Consent: the approved form, shown as written, with its choices as form controls. ----
let consentLoaded = false;
function inline(text) {
  // Supports **bold** and [label](link); everything else is plain text (never parsed as HTML).
  const out = document.createDocumentFragment();
  const pattern = /\*\*(.+?)\*\*|\[([^\]]+)\]\(([^)]+)\)/g;
  let last = 0, match;
  text = text.replace(/\\([()\[\]*_.#-])/g, "$1");
  while ((match = pattern.exec(text))) {
    out.append(text.slice(last, match.index));
    if (match[1]) out.append(Object.assign(document.createElement("strong"), {textContent: match[1]}));
    else out.append(Object.assign(document.createElement("a"), {textContent: match[2], href: match[3].startsWith("mailto:") ? match[3] : "#"}));
    last = pattern.lastIndex;
  }
  out.append(text.slice(last));
  return out;
}
function checkbox(id, labelText) {
  const label = document.createElement("label");
  label.className = "consent-check";
  label.append(Object.assign(document.createElement("input"), {type: "checkbox", id}), " ", inline(labelText));
  return label;
}
function renderConsent(markdown) {
  const root = $("consent-text");
  root.replaceChildren();
  let list = null;
  const blocks = markdown.split(/\n\s*\n/);
  for (const block of blocks) {
    for (const raw of block.split("\n")) {
      const line = raw.trim();
      if (!line || /^(Signed|Date):/.test(line)) continue;
      let m;
      if ((m = line.match(/^- \[ \] (.*)$/))) {
        root.append(checkbox(/video/i.test(m[1]) ? "video-opt-out" : "audio-opt-out", m[1]));
        list = null; continue;
      }
      if ((m = line.match(/^(\d+\.|-)\s+(.*)$/))) {
        const tag = m[1] === "-" ? "ul" : "ol";
        if (!list || list.tagName.toLowerCase() !== tag) { list = document.createElement(tag); root.append(list); }
        const li = document.createElement("li");
        li.append(inline(m[2]));
        list.append(li);
        continue;
      }
      list = null;
      if ((m = line.match(/^#+\s+(.*)$/))) { root.append(Object.assign(document.createElement("h2"), {textContent: m[1]})); continue; }
      if ((m = line.match(/^\*\*([^*]+)\*\*$/))) { root.append(Object.assign(document.createElement("h3"), {textContent: m[1]})); continue; }
      if (/Yes\/No$/.test(line)) {
        const group = Object.assign(document.createElement("fieldset"), {className: "consent-choice"});
        group.append(Object.assign(document.createElement("legend"), {textContent: line.replace(/\s*Yes\/No$/, "")}));
        for (const value of ["yes", "no"]) {
          const label = document.createElement("label");
          label.append(Object.assign(document.createElement("input"), {type: "radio", name: "follow-up", value}), value === "yes" ? " Yes" : " No");
          group.append(label);
        }
        root.append(group); continue;
      }
      if (/^I have read the consent form/.test(line)) { root.append(checkbox("consent-agree", line)); continue; }
      const last = root.lastElementChild;
      if (last?.tagName === "P" && !raw.startsWith("**") && last.dataset.block === String(blocks.indexOf(block))) {
        last.append(" ", inline(line));
      } else {
        const p = document.createElement("p");
        p.dataset.block = String(blocks.indexOf(block));
        p.append(inline(line)); root.append(p);
      }
    }
    list = null;
  }
  $("consent-date").textContent = new Date().toLocaleDateString(undefined, {year: "numeric", month: "long", day: "numeric"});
}
async function loadConsent() {
  if (consentLoaded) return;
  consentLoaded = true;
  try { renderConsent((await call("/api/participant/consent-form")).markdown); }
  catch (e) { consentLoaded = false; message(e.message, true); }
}
$("consent-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const followUp = document.querySelector("input[name=follow-up]:checked");
  const data = {
    name: $("consent-name").value, agree: $("consent-agree")?.checked === true,
    audio_opt_out: $("audio-opt-out")?.checked === true, video_opt_out: $("video-opt-out")?.checked === true,
    follow_up: followUp ? followUp.value : ""
  };
  if (!data.agree) { message("Please tick the box confirming you have read and agree to the form.", true); $("consent-agree")?.focus(); return; }
  if (!data.name.trim()) { message("Please type your full name to sign.", true); $("consent-name").focus(); return; }
  try { show(await call("/api/participant/consent", data)); message("Thank you — consent recorded"); window.scrollTo(0, 0); }
  catch (error) { message(error.message, true); }
});

// ---- Ratings: one 1-7 scale per question; rebuilt only when the trial changes. ----
let shownRating = null, changing = false;
function renderRating(state) {
  $("rate-title").textContent = `Trial ${state.trial} of ${state.total} — your experience`;
  const showThanks = state.submitted && !changing;
  $("rate-form").hidden = showThanks;
  $("rate-thanks").hidden = !showThanks;
  if (shownRating === state.trial) return;  // keep answers the participant is choosing
  shownRating = state.trial; changing = false;
  $("rate-form").hidden = state.submitted; $("rate-thanks").hidden = !state.submitted;
  $("questions").replaceChildren(...state.questions.map((q, n) => {
    const group = document.createElement("fieldset");
    group.className = "likert";
    group.append(Object.assign(document.createElement("legend"), {textContent: `${n + 1}. ${q.question}`}));
    const scale = Object.assign(document.createElement("div"), {className: "scale"});
    for (let v = 1; v <= 7; v++) {
      const input = Object.assign(document.createElement("input"), {type: "radio", name: q.key, value: v, checked: q.value === v});
      const label = Object.assign(document.createElement("label"), {className: "point"});
      label.append(input, Object.assign(document.createElement("span"), {textContent: v}));
      scale.append(label);
    }
    const anchors = Object.assign(document.createElement("div"), {className: "anchors"});
    anchors.append(Object.assign(document.createElement("span"), {textContent: `1 = ${q.low}`}),
      Object.assign(document.createElement("span"), {textContent: `7 = ${q.high}`}));
    group.append(scale, anchors);
    return group;
  }));
}
$("rate-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const ratings = {};
  for (const group of $("questions").querySelectorAll("fieldset")) {
    const picked = group.querySelector("input:checked");
    ratings[group.querySelector("input").name] = picked ? Number(picked.value) : "";
  }
  const skipped = Object.values(ratings).filter((v) => v === "").length;
  if (skipped && !confirm(`You skipped ${skipped} question${skipped > 1 ? "s" : ""}. Submit anyway?`)) return;
  try { changing = false; show(await call("/api/participant/rate", {ratings})); message("Saved ✓"); window.scrollTo(0, 0); }
  catch (error) { message(error.message, true); }
});
$("rate-change").addEventListener("click", () => {
  changing = true; $("rate-form").hidden = false; $("rate-thanks").hidden = true;
});

async function poll() {
  if (!pin || sending) return;
  try { show(await call("/api/participant/state")); message(""); }
  catch (e) { message(e.message, true); }
}

$("login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  pin = $("pin").value.trim();
  try {
    show(await call("/api/participant/state"));
    sessionStorage.setItem("study-pin", pin);
    $("login-form").reset(); message("");
  } catch (error) { message(error.message, true); }
});
$("instruction-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = $("instruction").value.trim();
  if (!text || sending) return;
  sending = true;
  try {
    show(await call("/api/participant/instructions", {instruction: text}));
    $("instruction").value = "";
    message("Sent ✓");
  } catch (error) { message(error.message, true); }
  finally { sending = false; $("instruction").focus(); }
});
// Enter sends; Shift+Enter starts a new line.
$("instruction").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); $("instruction-form").requestSubmit(); }
});

if (pin) poll(); else logout();
setInterval(poll, 2000);

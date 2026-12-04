"""Standard-library local GUI server. No robot, microphone, or camera access."""

import argparse
import csv
import hashlib
import io
import json
import os
import random
import re
import socket
import tempfile
import threading
import time
import webbrowser
from datetime import date, datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

API_VERSION = "5"
CONDITIONS = ("none", "pointing", "verbal", "combined")
OUTCOMES = ("", "correct", "incorrect")
STATUSES = ("in_progress", "completed", "withdrawn")
# Post-study 1-7 ratings, asked once per condition.
# Post-condition 1-7 ratings: (key, question, label for 1, label for 7). Shown to both pages.
RATING_QUESTIONS = (
    ("trust", "How much do you trust the robot to complete the task?", "Not at all", "Completely"),
    ("satisfaction", "How satisfied were you with the process?", "Not at all", "Very"),
    ("effort", "How hard is it to work to accomplish a level of performance?", "Easiest", "Hardest"),
    ("frustration", "How insecure, stressed, frustrated, etc.?", "Not at all", "Very"),
    ("likeability", "Likeability", "Not at all", "Very"),
)
RATINGS = tuple(q[0] for q in RATING_QUESTIONS)
# "" = waiting (shows sample tasks); "<condition>" = trial; "rate:<condition>" = that trial's ratings
PARTICIPANT_SCREENS = ("", *CONDITIONS, *(f"rate:{c}" for c in CONDITIONS), "done")
SAMPLE_TASKS = (
    "Pick up the green block.",
    "Put the orange block on top of the red block.",
    "Put the yellow block on top of the purple block and the green block on top of the yellow block.",
    "Stack the red, orange, and yellow blocks, with red on the bottom and yellow on top.",
)
EDIT_FIELDS = ("original_instruction", "edited_at", "edited_revision")
STATIC = Path(__file__).parent / "static"
CONSENT_FORM = Path(__file__).resolve().parent.parent / "docs" / "ROB 340 Consent Form.md"


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def text(value: Any, label: str, limit: int = 20000) -> str:
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError(f"{label} must be text, at most {limit} characters.")
    return value


def empty_survey() -> dict[str, Any]:
    return {"ratings": {key: {c: "" for c in CONDITIONS} for key in RATINGS},
            "notes": {key: "" for key in RATINGS},  # researcher's note per question
            "overall": "", "comments": ""}


def with_defaults(session: dict[str, Any]) -> dict[str, Any]:
    """Fill fields added after a session was created. Legacy fields are kept as-is."""
    session.setdefault("trials", {c: [] for c in CONDITIONS})
    session.setdefault("participant_screen", "")
    session.setdefault("researcher_revision", session["revision"])
    session.setdefault("consent", {})  # electronic consent: {"revision", "date"}; no signature here
    session.setdefault("participant_ratings", {})  # condition -> {"revision", "at"} of their last submit
    for condition in CONDITIONS:
        session["trials"].setdefault(condition, [])
    survey = session.get("survey")
    if not isinstance(survey, dict) or not isinstance(survey.get("ratings", {}).get("trust"), dict):
        # Old surveys were indexed by fixed trial number; keep them under legacy_survey.
        if survey is not None:
            session.setdefault("legacy_survey", survey)
        session["survey"] = empty_survey()
    notes = session["survey"].setdefault("notes", {})
    for key in RATINGS:
        notes.setdefault(key, "")
    return session


def count(value: Any, label: str, minimum: int) -> int | str:
    if value != "" and (type(value) is not int or not minimum <= value <= 1000):
        raise ValueError(f"{label} must be blank or a whole number from {minimum}.")
    return value


def clean_trials(value: Any, previous: dict[str, Any], revision: int) -> dict[str, list[dict[str, Any]]]:
    if not isinstance(value, dict) or set(value) != set(CONDITIONS):
        raise ValueError("Trials must list instructions for each of the four conditions.")
    prior = {a["id"]: a for attempts in previous.values() for a in attempts}
    seen: set[str] = set()
    result = {}
    for condition in CONDITIONS:
        attempts = value[condition]
        if not isinstance(attempts, list) or len(attempts) > 200:
            raise ValueError("Each condition can have at most 200 instructions.")
        result[condition] = []
        for attempt in attempts:
            if not isinstance(attempt, dict):
                raise ValueError("Each instruction must be an object.")
            attempt_id = text(attempt.get("id"), "Instruction ID", 80)
            if not re.fullmatch(r"[a-f0-9-]{32,36}", attempt_id) or attempt_id in seen:
                raise ValueError("Instruction IDs must be unique UUIDs.")
            seen.add(attempt_id)
            outcome = attempt.get("outcome", "")
            if outcome not in OUTCOMES:
                raise ValueError("Outcome must be correct, incorrect, or blank.")
            clarifications = count(attempt.get("clarifications", ""), "Clarifications", 0)
            attempts_used = count(attempt.get("attempts", ""), "Attempts", 1)
            if condition == "none":
                clarifications = ""
            result[condition].append({
                "id": attempt_id,
                "instruction": text(attempt.get("instruction", ""), "Instruction"),
                "attempts": attempts_used,
                "clarifications": clarifications,
                "outcome": outcome,
                "notes": text(attempt.get("notes", ""), "Instruction notes"),
                "created_at": prior[attempt_id]["created_at"] if attempt_id in prior else now(),
                "source": prior[attempt_id].get("source", "researcher") if attempt_id in prior else "researcher",
                "added_revision": prior[attempt_id].get("added_revision", 0) if attempt_id in prior else revision,
                # Set only by participant edits (server-owned): the first-sent wording is kept.
                **{key: prior[attempt_id][key] for key in EDIT_FIELDS
                   if attempt_id in prior and key in prior[attempt_id]},
            })
    return result


def clean_survey(value: Any) -> dict[str, Any]:
    """Blank means skipped; it is never scored as zero."""
    if not isinstance(value, dict):
        raise ValueError("Survey must be an object.")
    ratings = value.get("ratings")
    if not isinstance(ratings, dict) or set(ratings) != set(RATINGS):
        raise ValueError("Survey ratings are missing or contain unknown questions.")
    for key in RATINGS:
        scores = ratings[key]
        if not isinstance(scores, dict) or set(scores) != set(CONDITIONS) or any(
                s != "" and (type(s) is not int or not 1 <= s <= 7) for s in scores.values()):
            raise ValueError(f"Ratings for {key} must be 1-7 or blank for each condition.")
    notes = value.get("notes", {})
    if not isinstance(notes, dict) or not set(notes) <= set(RATINGS):
        raise ValueError("Survey notes contain unknown questions.")
    return {"ratings": {key: dict(ratings[key]) for key in RATINGS},
            "notes": {key: text(notes.get(key, ""), "Question note") for key in RATINGS},
            "overall": text(value.get("overall", ""), "Overall response"),
            "comments": text(value.get("comments", ""), "Comments")}


class Conflict(ValueError):
    pass


class Forbidden(Exception):
    pass


class Store:
    """One atomically replaced JSON document per session, with optimistic locking."""

    def __init__(self, directory: Path):
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock = threading.RLock()
        self.pin_failures: list[float] = []
        # Signed consent is kept apart from study data, with nothing linking the two.
        self.consent_dir = directory / "consent"
        self.consent_dir.mkdir(exist_ok=True, mode=0o700)

    def path(self, session_id: str) -> Path:
        if not re.fullmatch(r"[a-f0-9]{32}", session_id):
            raise ValueError("Invalid session ID.")
        return self.directory / f"{session_id}.json"

    def raw_sessions(self) -> list[dict[str, Any]]:
        return [json.loads(path.read_text(encoding="utf-8")) for path in self.directory.glob("*.json")]

    def new_pin(self) -> str:
        taken = {item.get("participant_pin") for item in self.raw_sessions()}
        while True:
            pin = f"{random.SystemRandom().randrange(10**6):06d}"
            if pin not in taken:
                return pin

    def read(self, session_id: str) -> dict[str, Any]:
        with self.lock:
            session = with_defaults(json.loads(self.path(session_id).read_text(encoding="utf-8")))
            if "participant_pin" not in session:  # sessions from before the participant view
                session["participant_pin"] = self.new_pin()
                self.write(session)
            return session

    # ---- Participant view: PIN login, read current trial, append instructions only ----
    def by_pin(self, pin: Any) -> dict[str, Any]:
        """Return the open session for a PIN, with a global brute-force limit."""
        recent = [t for t in self.pin_failures if t > time.monotonic() - 60]
        self.pin_failures = recent
        if len(recent) >= 10:
            raise Forbidden("Too many wrong PINs. Wait a minute and try again.")
        if isinstance(pin, str) and re.fullmatch(r"\d{6}", pin):
            for item in self.raw_sessions():
                if item.get("participant_pin") == pin and item.get("status") == "in_progress":
                    return self.read(item["id"])
        self.pin_failures.append(time.monotonic())
        raise Forbidden("PIN not recognised. Ask the researcher for the PIN.")

    @staticmethod
    def participant_state(session: dict[str, Any]) -> dict[str, Any]:
        screen = session["participant_screen"]
        if not session["written_consent_confirmed"]:
            return {"screen": "consent"}
        rating = screen.removeprefix("rate:") if screen.startswith("rate:") else None
        state: dict[str, Any] = {
            "screen": "trial" if screen in CONDITIONS else "rate" if rating else (screen or "waiting"),
            "total": len(CONDITIONS), "samples": list(SAMPLE_TASKS)}
        if rating:
            state["trial"] = session["condition_order"].index(rating) + 1
            state["questions"] = [{"key": k, "question": q, "low": lo, "high": hi,
                                   "value": session["survey"]["ratings"][k][rating]}
                                  for k, q, lo, hi in RATING_QUESTIONS]
            state["submitted"] = rating in session["participant_ratings"]
        if screen in CONDITIONS:
            state["trial"] = session["condition_order"].index(screen) + 1
            state["instructions"] = [{"id": item["id"], "text": item["instruction"]}
                                     for item in session["trials"][screen]
                                     if item.get("source") == "participant"]
        return state

    def participant(self, pin: Any) -> dict[str, Any]:
        with self.lock:
            return self.participant_state(self.by_pin(pin))

    def edit_instruction(self, pin: Any, item_id: Any, instruction: Any) -> dict[str, Any]:
        """A participant may reword their own instructions in the current trial."""
        with self.lock:
            session = self.by_pin(pin)
            instruction = text(instruction, "Instruction", 2000).strip()
            if not instruction:
                raise ValueError("An instruction cannot be empty.")
            screen = session["participant_screen"]
            items = session["trials"][screen] if screen in CONDITIONS else []
            item = next((i for i in items if i["id"] == item_id and i.get("source") == "participant"), None)
            if item is None:
                raise ValueError("That instruction can no longer be edited.")
            if instruction != item["instruction"]:
                session["revision"] += 1
                item.setdefault("original_instruction", item["instruction"])
                item.update(instruction=instruction, edited_at=now(), edited_revision=session["revision"])
                session["updated_at"] = now()
                self.write(session)
            return self.participant_state(session)

    def consent_form(self, pin: Any) -> dict[str, Any]:
        with self.lock:
            self.by_pin(pin)
        return {"markdown": CONSENT_FORM.read_text(encoding="utf-8")}

    def sign_consent(self, pin: Any, data: dict[str, Any]) -> dict[str, Any]:
        """Store the signed form separately; the session only learns that consent was given."""
        with self.lock:
            session = self.by_pin(pin)
            if session["written_consent_confirmed"]:
                return self.participant_state(session)
            name = text(data.get("name", ""), "Name", 200).strip()
            if not name:
                raise ValueError("Please type your full name to sign.")
            if data.get("agree") is not True:
                raise ValueError("Please tick the box to confirm you have read and agree to the form.")
            if not all(isinstance(data.get(k), bool) for k in ("audio_opt_out", "video_opt_out")):
                raise ValueError("Invalid recording choice.")
            if data.get("follow_up") not in ("yes", "no", ""):
                raise ValueError("Invalid follow-up answer.")
            form = CONSENT_FORM.read_bytes()
            today = date.today().isoformat()
            record = {  # deliberately no participant code, session ID, or time of day
                "signed_name": name, "date": today,
                "audio_recording": "declined" if data["audio_opt_out"] else "allowed",
                "video_recording": "declined" if data["video_opt_out"] else "allowed",
                "follow_up_contact": data["follow_up"],
                "form_file": CONSENT_FORM.name, "form_sha256": hashlib.sha256(form).hexdigest(),
            }
            fd, name_tmp = tempfile.mkstemp(dir=self.consent_dir, suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(record, handle, indent=2, ensure_ascii=False)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(name_tmp, self.consent_dir / f"{uuid4().hex}.json")
            session["revision"] += 1
            session.update(written_consent_confirmed=True,
                           audio_permission=not data["audio_opt_out"],
                           video_permission=not data["video_opt_out"],
                           consent={"method": "electronic", "date": today,
                                    "revision": session["revision"]},
                           updated_at=now())
            self.write(session)
            return self.participant_state(session)

    def consent_records(self) -> list[dict[str, Any]]:
        with self.lock:
            records = [json.loads(p.read_text(encoding="utf-8")) for p in self.consent_dir.glob("*.json")]
        return sorted(records, key=lambda r: (r["date"], r["signed_name"].lower()))

    def rate(self, pin: Any, ratings: Any) -> dict[str, Any]:
        """Save the participant's own 1-7 answers for the trial on their rating screen."""
        with self.lock:
            session = self.by_pin(pin)
            screen = session["participant_screen"]
            if not screen.startswith("rate:") or not session["written_consent_confirmed"]:
                raise ValueError("Please wait for the researcher.")
            condition = screen.removeprefix("rate:")
            if not isinstance(ratings, dict) or not set(ratings) <= set(RATINGS) or any(
                    v != "" and (type(v) is not int or not 1 <= v <= 7) for v in ratings.values()):
                raise ValueError("Each answer must be a number from 1 to 7 (or skipped).")
            session["revision"] += 1
            for key in RATINGS:
                session["survey"]["ratings"][key][condition] = ratings.get(key, "")
            session["participant_ratings"][condition] = {"revision": session["revision"], "at": now()}
            session["updated_at"] = now()
            self.write(session)
            return self.participant_state(session)

    def add_instruction(self, pin: Any, instruction: Any) -> dict[str, Any]:
        with self.lock:
            session = self.by_pin(pin)
            instruction = text(instruction, "Instruction", 2000).strip()
            if not instruction:
                raise ValueError("Type an instruction first.")
            screen = session["participant_screen"]
            if screen not in CONDITIONS or not session["written_consent_confirmed"]:
                raise ValueError("Please wait for the researcher to start the trial.")
            if len(session["trials"][screen]) >= 200:
                raise ValueError("Too many instructions for this trial.")
            session["revision"] += 1
            session["trials"][screen].append({
                "id": uuid4().hex, "instruction": instruction, "attempts": "",
                "clarifications": "", "outcome": "", "notes": "", "created_at": now(),
                "source": "participant", "added_revision": session["revision"],
            })
            session["updated_at"] = now()
            self.write(session)
            return self.participant_state(session)

    def write(self, session: dict[str, Any]) -> None:
        fd, name = tempfile.mkstemp(dir=self.directory, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(session, handle, indent=2, ensure_ascii=False)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(name, self.path(session["id"]))
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def create(self, participant_id: Any) -> dict[str, Any]:
        participant_id = text(participant_id, "Participant code", 80).strip()
        if not participant_id:
            raise ValueError("An anonymous participant code is required.")
        order = list(CONDITIONS)
        random.SystemRandom().shuffle(order)  # each participant gets an independent random order
        created = now()
        session = with_defaults({
            "schema_version": 2, "id": uuid4().hex, "revision": 0, "participant_pin": "",
            "participant_id": participant_id, "created_at": created, "updated_at": created,
            "condition_order": order,
            "written_consent_confirmed": False, "audio_permission": False,
            "video_permission": False, "status": "in_progress", "notes": "",
        })
        with self.lock:
            session["participant_pin"] = self.new_pin()
            self.write(session)
        return session

    def update(self, session_id: str, data: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            old = self.read(session_id)
            base = data.get("revision")
            if base != old["revision"]:
                # Only participant-submitted instructions may have arrived since `base`;
                # another researcher save in between is a real conflict.
                if type(base) is not int or not old["researcher_revision"] <= base < old["revision"]:
                    raise Conflict("This session changed in another tab. Reload the page.")
                trials = data.get("trials", old["trials"])
                if isinstance(trials, dict):
                    trials = {c: list(v) if isinstance(v, list) else v for c, v in trials.items()}
                    sent = {i.get("id") for v in trials.values() if isinstance(v, list)
                            for i in v if isinstance(i, dict)}
                    old_items = {i["id"]: i for v in old["trials"].values() for i in v}
                    for items in trials.values():
                        for index, item in enumerate(items if isinstance(items, list) else []):
                            prior = old_items.get(item.get("id")) if isinstance(item, dict) else None
                            if prior and prior.get("edited_revision", 0) > base:
                                items[index] = {**item, "instruction": prior["instruction"]}
                    for condition, items in old["trials"].items():
                        for item in items:
                            if (item.get("added_revision", 0) > base and item["id"] not in sent
                                    and isinstance(trials.get(condition), list)):
                                trials[condition].append(item)
                    data = {**data, "trials": trials}
                if old["consent"].get("revision", 0) > base:
                    data = {**data, **{k: old[k] for k in (
                        "written_consent_confirmed", "audio_permission", "video_permission")}}
                survey = data.get("survey")
                rated = [c for c, info in old["participant_ratings"].items() if info["revision"] > base]
                if rated and isinstance(survey, dict) and isinstance(survey.get("ratings"), dict):
                    ratings = {k: dict(v) if isinstance(v, dict) else v for k, v in survey["ratings"].items()}
                    for key in RATINGS:
                        if isinstance(ratings.get(key), dict):
                            for condition in rated:
                                ratings[key][condition] = old["survey"]["ratings"][key][condition]
                    data = {**data, "survey": {**survey, "ratings": ratings}}
            revision = old["revision"] + 1
            result = dict(old)
            order = data.get("condition_order", old["condition_order"])
            if (not isinstance(order, list) or len(order) != len(CONDITIONS)
                    or any(not isinstance(item, str) for item in order)
                    or set(order) != set(CONDITIONS)):
                raise ValueError("Condition order must contain each of the four conditions exactly once.")
            if order != old["condition_order"]:
                result["condition_order"] = order
                result["condition_order_history"] = [
                    *old.get("condition_order_history", []),
                    {"changed_at": now(), "previous": old["condition_order"], "new": order},
                ]
            for field in ("participant_id", "notes"):
                result[field] = text(data.get(field, old[field]), field)
            if not result["participant_id"].strip():
                raise ValueError("An anonymous participant code is required.")
            for field in ("written_consent_confirmed", "audio_permission", "video_permission"):
                value = data.get(field, old[field])
                if not isinstance(value, bool):
                    raise ValueError(f"{field} must be true or false.")
                result[field] = value
            if data.get("status", old["status"]) not in STATUSES:
                raise ValueError("Invalid status.")
            result["status"] = data.get("status", old["status"])
            result["trials"] = clean_trials(data.get("trials", old["trials"]), old["trials"], revision)
            if data.get("participant_screen", old["participant_screen"]) not in PARTICIPANT_SCREENS:
                raise ValueError("Invalid participant screen.")
            result["participant_screen"] = data.get("participant_screen", old["participant_screen"])
            result["survey"] = clean_survey(data.get("survey", old["survey"]))
            has_data = any(result["trials"].values()) or result["survey"] != empty_survey()
            if has_data and not result["written_consent_confirmed"]:
                raise ValueError("Confirm written consent before recording study data.")
            result["revision"] = result["researcher_revision"] = revision
            result["updated_at"] = now()
            self.write(result)
            return result

    def sessions(self) -> list[dict[str, Any]]:
        with self.lock:
            sessions = self.raw_sessions()
            sessions.sort(key=lambda item: item["created_at"], reverse=True)
            return [{k: item[k] for k in ("id", "participant_id", "status")} for item in sessions]

    def delete(self, session_id: str, revision: Any) -> None:
        with self.lock:
            if revision != self.read(session_id)["revision"]:
                raise Conflict("This session changed in another tab. Reload before deleting.")
            self.path(session_id).unlink()


def spreadsheet_safe(row: dict[str, Any]) -> dict[str, Any]:
    """Prevent spreadsheet formula execution. Exact text stays available in JSON."""
    return {key: "'" + value if isinstance(value, str) and
            value.lstrip().startswith(("=", "+", "-", "@")) else value
            for key, value in row.items()}


def write_csv(columns: list[str], rows: list[dict[str, Any]]) -> str:
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=columns)
    writer.writeheader()
    for row in rows:
        writer.writerow(spreadsheet_safe(row))
    return stream.getvalue()


def instructions_csv_export(session: dict[str, Any]) -> str:
    """One row per participant instruction, with its attempts and clarifications."""
    columns = ["participant_id", "trial", "condition", "instruction_number", "instruction",
               "attempts", "clarifications", "outcome", "notes", "created_at", "source",
               "original_instruction", "edited_at"]
    rows = [
        {"participant_id": session["participant_id"], "trial": position, "condition": condition,
         "instruction_number": number, **{k: item.get(k, "") for k in columns[4:]}}
        for position, condition in enumerate(session["condition_order"], 1)
        for number, item in enumerate(session["trials"][condition], 1)
    ]
    return write_csv(columns, rows)


def total(items: list[dict[str, Any]], key: str) -> int | str:
    values = [item[key] for item in items if item.get(key, "") != ""]
    return sum(values) if values else ""


def survey_csv_export(session: dict[str, Any]) -> str:
    """One row per condition: trial summary plus post-study ratings."""
    columns = ["participant_id", "trial", "condition", "instructions", "total_attempts",
               "total_clarifications", "succeeded", *RATINGS,
               *(f"{key}_note" for key in RATINGS), "overall", "comments"]
    survey = session["survey"]
    rows = []
    for position, condition in enumerate(session["condition_order"], 1):
        items = session["trials"][condition]
        rows.append({
            "participant_id": session["participant_id"], "trial": position,
            "condition": condition, "instructions": len(items),
            "total_attempts": total(items, "attempts"),
            "total_clarifications": total(items, "clarifications"),
            "succeeded": "yes" if any(i["outcome"] == "correct" for i in items)
            else ("no" if items else ""),
            **{key: survey["ratings"][key][condition] for key in RATINGS},
            **{f"{key}_note": survey["notes"][key] for key in RATINGS},
            "overall": survey["overall"], "comments": survey["comments"],
        })
    return write_csv(columns, rows)


EXPORTS = {"instructions.csv": instructions_csv_export, "survey.csv": survey_csv_export}


def make_server(store: Store, port: int = 8765, lan: bool = False) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            # Do not put participant identifiers or instruction content in access logs.
            pass

        def reply(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Study-API-Version", API_VERSION)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; connect-src 'self'; "
                             "frame-ancestors 'none'; object-src 'none'")
            self.end_headers()
            self.wfile.write(body)

        def json_reply(self, status: int, value: Any) -> None:
            self.reply(status, json.dumps(value, ensure_ascii=False).encode(),
                       "application/json; charset=utf-8")

        def handle_request(self) -> None:
            port = self.server.server_port
            host = self.headers.get("Host", "")
            # Only IP-literal hosts: blocks DNS-rebinding attacks from other websites.
            if host != f"127.0.0.1:{port}" and not (
                    lan and re.fullmatch(rf"\d{{1,3}}(\.\d{{1,3}}){{3}}:{port}", host)):
                self.json_reply(403, {"error": "Use the printed URL."})
                return
            path = urlsplit(self.path).path
            participant_route = path in ("/participant", "/participant.js", "/style.css", "/theme.js") \
                or path.startswith("/api/participant/")
            # The researcher workspace is only reachable from this computer.
            if not participant_route and self.client_address[0] != "127.0.0.1":
                self.json_reply(403, {"error": "Researcher pages are only available on the study computer."})
                return
            if self.command in ("POST", "PUT", "DELETE"):
                if self.headers.get("Origin") not in (None, f"http://{host}"):
                    self.json_reply(403, {"error": "Cross-origin writes are not allowed."})
                    return
                if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                    self.json_reply(415, {"error": "Expected application/json."})
                    return
            try:
                data = {}
                if self.command in ("POST", "PUT", "DELETE"):
                    size = int(self.headers.get("Content-Length", "0"))
                    if not 0 < size <= 4_000_000:
                        raise ValueError("Request must be between 1 byte and 4 MB.")
                    data = json.loads(self.rfile.read(size))
                    if not isinstance(data, dict):
                        raise ValueError("Expected a JSON object.")
                if path == "/api/config" and self.command == "GET":
                    self.json_reply(200, {"samples": SAMPLE_TASKS, "questions": RATING_QUESTIONS,
                                          "participant_urls": participant_urls(port, lan),
                                          "lan": lan})
                    return
                if path == "/api/participant/state" and self.command == "POST":
                    self.json_reply(200, store.participant(data.get("pin")))
                    return
                if path == "/api/participant/consent-form" and self.command == "POST":
                    self.json_reply(200, store.consent_form(data.get("pin")))
                    return
                if path == "/api/participant/consent" and self.command == "POST":
                    self.json_reply(200, store.sign_consent(data.get("pin"), data))
                    return
                if path == "/api/consent.csv" and self.command == "GET":
                    columns = ["date", "signed_name", "audio_recording", "video_recording",
                               "follow_up_contact", "form_file", "form_sha256"]
                    body = write_csv(columns, store.consent_records()).encode("utf-8-sig")
                    self.reply(200, body, "text/csv; charset=utf-8")
                    return
                if path == "/api/participant/rate" and self.command == "POST":
                    self.json_reply(200, store.rate(data.get("pin"), data.get("ratings")))
                    return
                if path == "/api/participant/edit" and self.command == "POST":
                    self.json_reply(200, store.edit_instruction(
                        data.get("pin"), data.get("id"), data.get("instruction")))
                    return
                if path == "/api/participant/instructions" and self.command == "POST":
                    self.json_reply(200, store.add_instruction(data.get("pin"), data.get("instruction")))
                    return
                if path == "/api/sessions":
                    if self.command == "GET":
                        self.json_reply(200, store.sessions())
                        return
                    if self.command == "POST":
                        self.json_reply(201, store.create(data.get("participant_id")))
                        return
                match = re.fullmatch(
                    r"/api/sessions/([a-f0-9]{32})(?:/(export\.json|instructions\.csv|survey\.csv))?", path)
                if match:
                    session_id, export = match.groups()
                    if self.command == "DELETE" and not export:
                        store.delete(session_id, data.get("revision"))
                        self.json_reply(200, {"deleted": session_id})
                        return
                    if self.command == "PUT" and not export:
                        self.json_reply(200, store.update(session_id, data))
                        return
                    if self.command == "GET":
                        session = store.read(session_id)
                        if export in EXPORTS:
                            self.reply(200, EXPORTS[export](session).encode("utf-8-sig"),
                                       "text/csv; charset=utf-8")
                        else:
                            self.json_reply(200, session)
                        return
                assets = {"/": ("index.html", "text/html"),
                          "/app.js": ("app.js", "text/javascript"),
                          "/participant": ("participant.html", "text/html"),
                          "/participant.js": ("participant.js", "text/javascript"),
                          "/style.css": ("style.css", "text/css"),
                          "/theme.js": ("theme.js", "text/javascript")}
                if self.command == "GET" and path in assets:
                    filename, mime = assets[path]
                    self.reply(200, (STATIC / filename).read_bytes(), f"{mime}; charset=utf-8")
                    return
                self.json_reply(404, {"error": "Not found."})
            except FileNotFoundError:
                self.json_reply(404, {"error": "Session not found."})
            except Forbidden as exc:
                self.json_reply(403, {"error": str(exc)})
            except Conflict as exc:
                self.json_reply(409, {"error": str(exc)})
            except (ValueError, TypeError) as exc:
                self.json_reply(400, {"error": str(exc)})
            except OSError:
                self.json_reply(500, {"error": "Could not access local records. Check disk space and permissions."})

        do_GET = handle_request
        do_POST = handle_request
        do_PUT = handle_request
        do_DELETE = handle_request

    return ThreadingHTTPServer(("0.0.0.0" if lan else "127.0.0.1", port), Handler)


def lan_address() -> str | None:
    """This computer's address on the local network (no packets are sent)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("10.255.255.255", 1))
            return probe.getsockname()[0]
    except OSError:
        return None


def participant_urls(port: int, lan: bool) -> list[str]:
    urls = [f"http://127.0.0.1:{port}/participant"]
    if lan and (address := lan_address()):
        urls.append(f"http://{address}:{port}/participant")
    return urls


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("study_data"))
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--lan", action="store_true",
                        help="let a second device on this network open the participant page")
    args = parser.parse_args()
    server = make_server(Store(args.data_dir.resolve()), args.port, args.lan)
    url = f"http://127.0.0.1:{server.server_port}"
    print(f"Researcher: {url}\nParticipant: {' or '.join(participant_urls(server.server_port, args.lan))}"
          f"\nLocal data: {args.data_dir.resolve()}\nCtrl+C to stop.", flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

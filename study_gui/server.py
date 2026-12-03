"""Standard-library local GUI server. No robot, microphone, or camera access."""

import argparse
import csv
import io
import json
import os
import random
import re
import tempfile
import threading
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

CONDITIONS = ("none", "pointing", "verbal", "combined")
EVENT_TYPES = (
    "instruction", "pointing", "verbal_clarification", "participant_response",
    "selection_attempt", "observation", "protocol_deviation", "interruption",
)
OUTCOMES = ("", "correct", "incorrect", "not_completed", "unknown")
STATIC = Path(__file__).parent / "static"
# Fixed post-session survey: trial number -> (condition, task given to the robot).
SURVEY_TRIALS = (
    ("none", "Put the green block on top of the orange block"),
    ("verbal", "Put the orange block on top of the green block"),
    ("pointing", "Put the orange block on top of the red block"),
    ("combined", "Put the yellow block on top of the purple block and a green block "
                 "on top of the yellow block"),
)
# Per-trial 1-7 ratings, in the order asked.
SURVEY_RATINGS = (
    ("trust", "How much do you trust the robot to complete the task?"),
    ("satisfaction", "How satisfied were you with the process?"),
    ("effort", "How hard is it to work to accomplish a level of performance? (1 = easiest)"),
    ("frustration", "How insecure, stressed, frustrated, etc.?"),
    ("likeability", "Likeability"),
)


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def timestamp(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("Event time must be an ISO timestamp with a timezone.")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("Event time must be an ISO timestamp with a timezone.") from exc
    if parsed.tzinfo is None:
        raise ValueError("Event time must include a timezone.")
    return value


def text(value: Any, label: str, limit: int = 20000) -> str:
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError(f"{label} must be text, at most {limit} characters.")
    return value


def empty_survey() -> dict[str, Any]:
    return {
        "trials": [{"attempts": "", "success": "", "clarifications": "", "notes": ""}
                   for _ in SURVEY_TRIALS],
        "overall": "",
        "ratings": {key: [""] * len(SURVEY_TRIALS) for key, _ in SURVEY_RATINGS},
    }


def count(value: Any, label: str, minimum: int) -> int | str:
    if value != "" and (type(value) is not int or not minimum <= value <= 1000):
        raise ValueError(f"{label} must be blank or a whole number from {minimum}.")
    return value


def survey(value: Any) -> dict[str, Any]:
    """Validate the structured survey. Blank means not answered / skipped."""
    if not isinstance(value, dict):
        raise ValueError("Survey must be an object.")
    trials = value.get("trials")
    if not isinstance(trials, list) or len(trials) != len(SURVEY_TRIALS):
        raise ValueError(f"Survey must contain exactly {len(SURVEY_TRIALS)} trials.")
    clean_trials = []
    for number, trial in enumerate(trials, 1):
        if not isinstance(trial, dict):
            raise ValueError("Each survey trial must be an object.")
        if trial.get("success", "") not in ("", "yes", "no"):
            raise ValueError(f"Trial {number} success must be yes, no, or blank.")
        clean_trials.append({
            "attempts": count(trial.get("attempts", ""), f"Trial {number} number of trials", 1),
            "success": trial.get("success", ""),
            "clarifications": count(trial.get("clarifications", ""),
                                    f"Trial {number} clarification count", 0),
            "notes": text(trial.get("notes", ""), f"Trial {number} notes"),
        })
    ratings = value.get("ratings")
    if not isinstance(ratings, dict) or set(ratings) != {key for key, _ in SURVEY_RATINGS}:
        raise ValueError("Survey ratings are missing or contain unknown questions.")
    clean_ratings = {}
    for key, _ in SURVEY_RATINGS:
        scores = ratings[key]
        if not isinstance(scores, list) or len(scores) != len(SURVEY_TRIALS) or any(
                score != "" and (type(score) is not int or not 1 <= score <= 7) for score in scores):
            raise ValueError(f"Ratings for {key} must be 1-7 or blank for each trial.")
        clean_ratings[key] = list(scores)
    return {"trials": clean_trials, "overall": text(value.get("overall", ""), "Overall response"),
            "ratings": clean_ratings}


class Conflict(ValueError):
    pass


class Store:
    """One atomically replaced JSON document per session, with optimistic locking."""

    def __init__(self, directory: Path):
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock = threading.RLock()

    def path(self, session_id: str) -> Path:
        if not re.fullmatch(r"[a-f0-9]{32}", session_id):
            raise ValueError("Invalid session ID.")
        return self.directory / f"{session_id}.json"

    def read(self, session_id: str) -> dict[str, Any]:
        with self.lock:
            session = json.loads(self.path(session_id).read_text(encoding="utf-8"))
            # Sessions created before the survey existed get an empty one.
            session.setdefault("survey", empty_survey())
            return session

    def write(self, session: dict[str, Any]) -> None:
        self.write_json(self.path(session["id"]), session)

    def write_json(self, destination: Path, value: Any) -> None:
        fd, name = tempfile.mkstemp(dir=self.directory, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(value, handle, indent=2, ensure_ascii=False)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(name, destination)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def create(self, participant_id: Any) -> dict[str, Any]:
        participant_id = text(participant_id, "Participant code", 80).strip()
        if not participant_id:
            raise ValueError("An anonymous participant code is required.")
        middle = ["pointing", "verbal"]
        random.SystemRandom().shuffle(middle)
        created = now()
        session = {
            "schema_version": 1, "id": uuid4().hex, "revision": 0,
            "participant_id": participant_id, "created_at": created, "updated_at": created,
            "condition_order": ["none", *middle, "combined"],
            "written_consent_confirmed": False, "audio_permission": False,
            "video_permission": False, "entry_mode": "retrospective",
            "study_started_at": "", "status": "in_progress", "notes": "",
            "events": [], "feedback": "", "questionnaire": [], "survey": empty_survey(),
        }
        with self.lock:
            self.write(session)
        return session

    def update(self, session_id: str, data: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            old = self.read(session_id)
            if data.get("revision") != old["revision"]:
                raise Conflict("This session changed in another tab. Reload before editing.")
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
            for field in ("participant_id", "study_started_at", "notes", "feedback"):
                result[field] = text(data.get(field, old[field]), field)
            responses = data.get("questionnaire", old.get("questionnaire", []))
            if not isinstance(responses, list) or len(responses) > 500:
                raise ValueError("Questionnaire must be a list of at most 500 responses.")
            prior_responses = {item["id"]: item for item in old.get("questionnaire", [])}
            response_ids: set[str] = set()
            result["questionnaire"] = []
            for item in responses:
                if not isinstance(item, dict):
                    raise ValueError("Each questionnaire response must be an object.")
                item_id = text(item.get("id"), "Response ID", 80)
                if not re.fullmatch(r"[a-f0-9-]{32,36}", item_id) or item_id in response_ids:
                    raise ValueError("Questionnaire response IDs must be unique UUIDs.")
                response_ids.add(item_id)
                clean = {key: text(item.get(key, ""), key) for key in
                         ("question", "condition", "kind", "scale", "response_status", "response")}
                if not clean["question"].strip():
                    raise ValueError("Question wording is required.")
                if clean["condition"] not in (*CONDITIONS, "overall"):
                    raise ValueError("Invalid questionnaire condition.")
                if clean["kind"] not in ("likert", "free_text"):
                    raise ValueError("Invalid question type.")
                if clean["response_status"] not in ("answered", "skipped", "missing"):
                    raise ValueError("Invalid response status.")
                if clean["response_status"] == "answered" and not clean["response"].strip():
                    raise ValueError("An answered question needs a response.")
                if clean["response_status"] != "answered" and clean["response"]:
                    raise ValueError("Skipped or missing responses must be blank.")
                prior = prior_responses.get(item_id)
                changed = not prior or any(clean[key] != prior.get(key) for key in clean)
                clean.update(id=item_id, entered_at=prior["entered_at"] if prior else now(),
                             updated_at=now() if changed else prior["updated_at"])
                result["questionnaire"].append(clean)
            if not result["participant_id"].strip():
                raise ValueError("An anonymous participant code is required.")
            if result["study_started_at"]:
                timestamp(result["study_started_at"])
            result["survey"] = survey(data.get("survey", old["survey"]))
            for field in ("written_consent_confirmed", "audio_permission", "video_permission"):
                value = data.get(field, old[field])
                if not isinstance(value, bool):
                    raise ValueError(f"{field} must be true or false.")
                result[field] = value
            for field, choices in (
                ("entry_mode", ("live", "retrospective")),
                ("status", ("in_progress", "completed", "withdrawn")),
            ):
                value = data.get(field, old[field])
                if value not in choices:
                    raise ValueError(f"Invalid {field}.")
                result[field] = value
            events = data.get("events", old["events"])
            if not isinstance(events, list) or len(events) > 10000:
                raise ValueError("Events must be a list of at most 10000 entries.")
            previous = {event["id"]: event for event in old["events"]}
            seen: set[str] = set()
            result["events"] = []
            updated = now()
            for event in events:
                if not isinstance(event, dict):
                    raise ValueError("Each event must be an object.")
                event_id = text(event.get("id"), "Event ID", 80)
                if not re.fullmatch(r"[a-f0-9-]{32,36}", event_id) or event_id in seen:
                    raise ValueError("Event IDs must be unique UUIDs.")
                seen.add(event_id)
                if event.get("condition") not in CONDITIONS:
                    raise ValueError("Invalid event condition.")
                if event.get("type") not in EVENT_TYPES:
                    raise ValueError("Invalid event type.")
                if event.get("outcome", "") not in OUTCOMES:
                    raise ValueError("Invalid selection outcome.")
                attempt = event.get("attempt", "")
                if attempt != "" and (type(attempt) is not int or attempt < 1):
                    raise ValueError("Attempt must be blank or a positive integer.")
                clean = {
                    "id": event_id,
                    "occurred_at": timestamp(event.get("occurred_at")),
                    "condition": event["condition"], "type": event["type"],
                    "attempt": attempt, "outcome": event.get("outcome", ""),
                    "text": text(event.get("text", ""), "Event text"),
                    "object": text(event.get("object", ""), "Object"),
                    "source": event.get("source", "live"),
                }
                if clean["source"] not in ("live", "retrospective"):
                    raise ValueError("Invalid event source.")
                prior = previous.get(event_id)
                clean["entered_at"] = prior["entered_at"] if prior else updated
                changed = not prior or any(clean[k] != prior.get(k) for k in clean)
                clean["updated_at"] = updated if changed else prior["updated_at"]
                result["events"].append(clean)
            if (result["events"] or result["questionnaire"]) and not result["written_consent_confirmed"]:
                raise ValueError("Confirm written consent before saving study records.")
            # Creation metadata and order-change history remain server-owned.
            result["revision"] = old["revision"] + 1
            result["updated_at"] = updated
            self.write(result)
            return result

    def sessions(self) -> list[dict[str, Any]]:
        with self.lock:
            sessions = [json.loads(path.read_text(encoding="utf-8"))
                        for path in self.directory.glob("*.json")]
            order_file = self.directory / ".session-order"
            order = json.loads(order_file.read_text()) if order_file.exists() else []
            by_id = {item["id"]: item for item in sessions}
            # Newly created sessions go first; editing never changes manual order.
            new = sorted((item for item in sessions if item["id"] not in order),
                         key=lambda item: item["created_at"], reverse=True)
            ordered = new + [by_id[key] for key in order if key in by_id]
            return [{k: item[k] for k in ("id", "participant_id", "updated_at", "status")}
                    for item in ordered]

    def move(self, session_id: str, direction: Any) -> list[dict[str, Any]]:
        with self.lock:
            self.read(session_id)
            if direction not in ("up", "down"):
                raise ValueError("Direction must be up or down.")
            ids = [item["id"] for item in self.sessions()]
            index = ids.index(session_id)
            target = index + (-1 if direction == "up" else 1)
            if 0 <= target < len(ids):
                ids[index], ids[target] = ids[target], ids[index]
            self.write_json(self.directory / ".session-order", ids)
            return self.sessions()

    def delete(self, session_id: str, revision: Any) -> None:
        with self.lock:
            old = self.read(session_id)
            if revision != old["revision"]:
                raise Conflict("This session changed in another tab. Reload before deleting.")
            # Remove the ID first so the index cannot retain a participant association.
            ids = [item["id"] for item in self.sessions() if item["id"] != session_id]
            self.write_json(self.directory / ".session-order", ids)
            self.path(session_id).unlink()


def spreadsheet_safe(row: dict[str, Any]) -> dict[str, Any]:
    """Prevent spreadsheet formula execution. Exact text stays available in JSON."""
    return {key: "'" + value if isinstance(value, str) and
            value.lstrip().startswith(("=", "+", "-", "@")) else value
            for key, value in row.items()}


def csv_export(session: dict[str, Any]) -> str:
    """One row per event; preserve session details even when there are no events."""
    columns = [
        "session_id", "participant_id", "condition_order", "study_started_at",
        "status", "written_consent_confirmed", "audio_permission", "video_permission",
        "notes", "feedback", "id", "occurred_at", "entered_at", "updated_at",
        "condition", "type", "attempt", "object", "outcome", "source", "text",
    ]
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=columns)
    writer.writeheader()
    for event in session["events"] or [{}]:
        row = {key: session.get(key, "") for key in columns[:10]}
        row.update(session_id=session["id"], condition_order=" > ".join(session["condition_order"]))
        row.update(event)
        writer.writerow(spreadsheet_safe(row))
    return stream.getvalue()


def survey_csv_export(session: dict[str, Any]) -> str:
    """One row per survey trial (long format for analysis)."""
    columns = ["session_id", "participant_id", "trial", "condition", "task", "attempts",
               "success", "clarifications", "trial_notes",
               *(key for key, _ in SURVEY_RATINGS), "overall"]
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=columns)
    writer.writeheader()
    data = session.get("survey") or empty_survey()
    for index, (condition, task) in enumerate(SURVEY_TRIALS):
        trial = data["trials"][index]
        row = {
            "session_id": session["id"], "participant_id": session["participant_id"],
            "trial": index + 1, "condition": condition, "task": task,
            "attempts": trial["attempts"], "success": trial["success"],
            "clarifications": trial["clarifications"], "trial_notes": trial["notes"],
            "overall": data["overall"],
            **{key: data["ratings"][key][index] for key, _ in SURVEY_RATINGS},
        }
        writer.writerow(spreadsheet_safe(row))
    return stream.getvalue()


def questionnaire_csv_export(session: dict[str, Any]) -> str:
    """One row per approved question/condition response; no inferred scores."""
    stream = io.StringIO(newline="")
    columns = ["session_id", "participant_id", "id", "condition", "question", "kind",
               "scale", "response_status", "response", "entered_at", "updated_at"]
    writer = csv.DictWriter(stream, fieldnames=columns)
    writer.writeheader()
    for item in session.get("questionnaire", []):
        row = {"session_id": session["id"], "participant_id": session["participant_id"], **item}
        writer.writerow({
            key: "'" + value if isinstance(value, str) and
            value.lstrip().startswith(("=", "+", "-", "@")) else value
            for key, value in row.items()
        })
    return stream.getvalue()


def make_server(store: Store, port: int = 8765) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            # Do not put participant identifiers or instruction content in access logs.
            pass

        def reply(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Study-API-Version", "3")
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
            authority = f"127.0.0.1:{self.server.server_port}"
            if self.headers.get("Host") != authority:
                self.json_reply(403, {"error": "Use the printed 127.0.0.1 URL."})
                return
            if self.command in ("POST", "PUT", "DELETE"):
                if self.headers.get("Origin") not in (None, f"http://{authority}"):
                    self.json_reply(403, {"error": "Cross-origin writes are not allowed."})
                    return
                if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                    self.json_reply(415, {"error": "Expected application/json."})
                    return
            path = urlsplit(self.path).path
            try:
                data = {}
                if self.command in ("POST", "PUT", "DELETE"):
                    size = int(self.headers.get("Content-Length", "0"))
                    if not 0 < size <= 4_000_000:
                        raise ValueError("Request must be between 1 byte and 4 MB.")
                    data = json.loads(self.rfile.read(size))
                    if not isinstance(data, dict):
                        raise ValueError("Expected a JSON object.")
                if path == "/api/sessions":
                    if self.command == "GET":
                        self.json_reply(200, store.sessions())
                        return
                    if self.command == "POST":
                        self.json_reply(201, store.create(data.get("participant_id")))
                        return
                match = re.fullmatch(r"/api/sessions/([a-f0-9]{32})(?:/(export.csv|export.json|questionnaire.csv|survey.csv|move))?", path)
                if match:
                    session_id, export = match.groups()
                    if self.command == "POST" and export == "move":
                        self.json_reply(200, store.move(session_id, data.get("direction")))
                        return
                    if self.command == "DELETE" and not export:
                        store.delete(session_id, data.get("revision"))
                        self.json_reply(200, {"deleted": session_id})
                        return
                    if self.command == "PUT" and not export:
                        self.json_reply(200, store.update(session_id, data))
                        return
                    if self.command == "GET" and export != "move":
                        session = store.read(session_id)
                        if export in ("export.csv", "questionnaire.csv"):
                            exporter = questionnaire_csv_export if export == "questionnaire.csv" else csv_export
                            self.reply(200, exporter(session).encode("utf-8-sig"),
                                       "text/csv; charset=utf-8")
                        elif export == "survey.csv":
                            self.reply(200, survey_csv_export(session).encode("utf-8-sig"),
                                       "text/csv; charset=utf-8")
                        else:
                            self.json_reply(200, session)
                        return
                assets = {"/": ("index.html", "text/html"),
                          "/app.js": ("app.js", "text/javascript"),
                          "/style.css": ("style.css", "text/css")}
                if self.command == "GET" and path in assets:
                    filename, mime = assets[path]
                    self.reply(200, (STATIC / filename).read_bytes(), f"{mime}; charset=utf-8")
                    return
                self.json_reply(404, {"error": "Not found."})
            except FileNotFoundError:
                self.json_reply(404, {"error": "Session not found."})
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

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("study_data"))
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    server = make_server(Store(args.data_dir.resolve()), args.port)
    url = f"http://127.0.0.1:{server.server_port}"
    print(f"Study logger: {url}\nLocal data: {args.data_dir.resolve()}\nCtrl+C to stop.", flush=True)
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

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

API_VERSION = "4"
CONDITIONS = ("none", "pointing", "verbal", "combined")
OUTCOMES = ("", "correct", "incorrect")
STATUSES = ("in_progress", "completed", "withdrawn")
# Post-study 1-7 ratings, asked once per condition.
RATINGS = ("trust", "satisfaction", "effort", "frustration", "likeability")
STATIC = Path(__file__).parent / "static"


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def text(value: Any, label: str, limit: int = 20000) -> str:
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError(f"{label} must be text, at most {limit} characters.")
    return value


def empty_survey() -> dict[str, Any]:
    return {"ratings": {key: {c: "" for c in CONDITIONS} for key in RATINGS},
            "overall": "", "comments": ""}


def with_defaults(session: dict[str, Any]) -> dict[str, Any]:
    """Fill fields added after a session was created. Legacy fields are kept as-is."""
    session.setdefault("trials", {c: [] for c in CONDITIONS})
    for condition in CONDITIONS:
        session["trials"].setdefault(condition, [])
    survey = session.get("survey")
    if not isinstance(survey, dict) or not isinstance(survey.get("ratings", {}).get("trust"), dict):
        # Old surveys were indexed by fixed trial number; keep them under legacy_survey.
        if survey is not None:
            session.setdefault("legacy_survey", survey)
        session["survey"] = empty_survey()
    return session


def count(value: Any, label: str, minimum: int) -> int | str:
    if value != "" and (type(value) is not int or not minimum <= value <= 1000):
        raise ValueError(f"{label} must be blank or a whole number from {minimum}.")
    return value


def clean_trials(value: Any, previous: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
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
    return {"ratings": {key: dict(ratings[key]) for key in RATINGS},
            "overall": text(value.get("overall", ""), "Overall response"),
            "comments": text(value.get("comments", ""), "Comments")}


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
            return with_defaults(json.loads(self.path(session_id).read_text(encoding="utf-8")))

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
        middle = ["pointing", "verbal"]
        random.SystemRandom().shuffle(middle)
        created = now()
        session = with_defaults({
            "schema_version": 2, "id": uuid4().hex, "revision": 0,
            "participant_id": participant_id, "created_at": created, "updated_at": created,
            "condition_order": ["none", *middle, "combined"],
            "written_consent_confirmed": False, "audio_permission": False,
            "video_permission": False, "status": "in_progress", "notes": "",
        })
        with self.lock:
            self.write(session)
        return session

    def update(self, session_id: str, data: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            old = self.read(session_id)
            if data.get("revision") != old["revision"]:
                raise Conflict("This session changed in another tab. Reload the page.")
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
            result["trials"] = clean_trials(data.get("trials", old["trials"]), old["trials"])
            result["survey"] = clean_survey(data.get("survey", old["survey"]))
            has_data = any(result["trials"].values()) or result["survey"] != empty_survey()
            if has_data and not result["written_consent_confirmed"]:
                raise ValueError("Confirm written consent before recording study data.")
            result["revision"] = old["revision"] + 1
            result["updated_at"] = now()
            self.write(result)
            return result

    def sessions(self) -> list[dict[str, Any]]:
        with self.lock:
            sessions = [json.loads(path.read_text(encoding="utf-8"))
                        for path in self.directory.glob("*.json")]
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
               "attempts", "clarifications", "outcome", "notes", "created_at"]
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
               "total_clarifications", "succeeded", *RATINGS, "overall", "comments"]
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
            "overall": survey["overall"], "comments": survey["comments"],
        })
    return write_csv(columns, rows)


EXPORTS = {"instructions.csv": instructions_csv_export, "survey.csv": survey_csv_export}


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

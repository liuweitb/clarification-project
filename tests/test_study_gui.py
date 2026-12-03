import csv
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

from study_gui.server import (CONDITIONS, Conflict, Store, instructions_csv_export, make_server,
                              survey_csv_export)


def attempt(**changes):
    return {"id": str(uuid4()), "instruction": "Pick up the red block,\nplease.",
            "attempts": 2, "clarifications": 1, "outcome": "incorrect", "notes": "", **changes}


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name))
        self.session = self.store.create("P001")

    def save(self, **changes):
        self.session = self.store.update(self.session["id"], {**self.session, **changes})
        return self.session

    def test_create_has_randomized_middle_and_empty_trials(self):
        for _ in range(20):
            session = self.store.create("P-test")
            self.assertEqual(session["condition_order"][0], "none")
            self.assertEqual(session["condition_order"][-1], "combined")
            self.assertEqual(set(session["condition_order"][1:3]), {"verbal", "pointing"})
            self.assertEqual(session["trials"], {c: [] for c in CONDITIONS})
            self.assertEqual(self.store.read(session["id"]), session)

    def test_condition_order_change_is_recorded(self):
        order = list(reversed(self.session["condition_order"]))
        saved = self.save(condition_order=order)
        self.assertEqual(saved["condition_order_history"][0]["new"], order)
        for invalid in ([], ["none"] * 4, [None, "pointing", "verbal", "combined"]):
            with self.assertRaises(ValueError):
                self.store.update(saved["id"], {**saved, "condition_order": invalid})

    def test_attempts_require_consent_and_keep_creation_time(self):
        trials = {c: [] for c in CONDITIONS}
        trials["pointing"] = [attempt()]
        with self.assertRaises(ValueError):
            self.store.update(self.session["id"], {**self.session, "trials": trials})
        saved = self.save(written_consent_confirmed=True, trials=trials)
        first = saved["trials"]["pointing"][0]
        self.assertTrue(first["created_at"])
        trials["pointing"] = [{**first, "instruction": "Edited", "outcome": "correct"}, attempt()]
        edited = self.save(trials=trials)
        self.assertEqual(edited["trials"]["pointing"][0]["created_at"], first["created_at"])
        self.assertEqual(edited["trials"]["pointing"][0]["instruction"], "Edited")
        reopened = Store(Path(self.temp.name)).read(edited["id"])
        self.assertEqual(reopened["trials"], edited["trials"])

    def test_no_clarification_condition_drops_count(self):
        trials = {c: [] for c in CONDITIONS}
        trials["none"] = [attempt(clarifications=3)]
        saved = self.save(written_consent_confirmed=True, trials=trials)
        self.assertEqual(saved["trials"]["none"][0]["clarifications"], "")

    def test_validation_and_conflict(self):
        self.save(written_consent_confirmed=True)
        dup = attempt()
        for trials in (
            {c: [] for c in CONDITIONS if c != "none"},
            {**{c: [] for c in CONDITIONS}, "verbal": [attempt(outcome="maybe")]},
            {**{c: [] for c in CONDITIONS}, "verbal": [attempt(clarifications=-1)]},
            {**{c: [] for c in CONDITIONS}, "verbal": [attempt(id="bad")]},
            {**{c: [] for c in CONDITIONS}, "verbal": [attempt(attempts=0)]},
            {**{c: [] for c in CONDITIONS}, "verbal": [dup], "pointing": [dup]},
        ):
            with self.assertRaises(ValueError):
                self.store.update(self.session["id"], {**self.session, "trials": trials})
        bad = json.loads(json.dumps(self.session["survey"]))
        bad["ratings"]["trust"]["none"] = 8
        with self.assertRaises(ValueError):
            self.store.update(self.session["id"], {**self.session, "survey": bad})
        with self.assertRaises(Conflict):
            self.store.update(self.session["id"], {**self.session, "revision": 0})

    def test_legacy_v1_session_is_readable_and_keeps_old_fields(self):
        legacy = {key: value for key, value in self.session.items() if key not in ("trials", "survey")}
        legacy.update(events=[{"id": "x", "text": "old"}], feedback="old feedback",
                      survey={"trials": [], "overall": "", "ratings": {"trust": ["", "", "", ""]}})
        self.store.write(legacy)
        session = self.store.read(legacy["id"])
        self.assertEqual(session["trials"], {c: [] for c in CONDITIONS})
        self.assertEqual(session["survey"]["ratings"]["trust"], {c: "" for c in CONDITIONS})
        self.assertEqual(session["legacy_survey"]["ratings"]["trust"], ["", "", "", ""])
        saved = self.store.update(session["id"], {**session, "notes": "migrated"})
        self.assertEqual(saved["events"], legacy["events"])
        self.assertEqual(saved["feedback"], "old feedback")

    def test_csv_exports(self):
        trials = {c: [] for c in CONDITIONS}
        trials["verbal"] = [attempt(instruction="=SUM(A1)", attempts=3, clarifications=2),
                            attempt(instruction="请拿红色积木", attempts=1, clarifications=1,
                                    outcome="correct"),
                            attempt(instruction="blank counts", attempts="", clarifications="")]
        survey = json.loads(json.dumps(self.session["survey"]))
        survey["ratings"]["trust"]["verbal"] = 6
        survey["overall"] = "Fine, \"mostly\""
        saved = self.save(written_consent_confirmed=True, trials=trials, survey=survey)
        rows = list(csv.DictReader(io.StringIO(instructions_csv_export(saved))))
        self.assertEqual([r["instruction"] for r in rows], ["'=SUM(A1)", "请拿红色积木", "blank counts"])
        self.assertEqual([r["attempts"] for r in rows], ["3", "1", ""])
        self.assertEqual(rows[1]["instruction_number"], "2")
        self.assertEqual(rows[0]["trial"], str(saved["condition_order"].index("verbal") + 1))
        summary = {r["condition"]: r for r in csv.DictReader(io.StringIO(survey_csv_export(saved)))}
        self.assertEqual(summary["verbal"]["instructions"], "3")
        self.assertEqual(summary["verbal"]["total_attempts"], "4")
        self.assertEqual(summary["verbal"]["succeeded"], "yes")
        self.assertEqual(summary["verbal"]["total_clarifications"], "3")
        self.assertEqual(summary["verbal"]["trust"], "6")
        self.assertEqual(summary["none"]["instructions"], "0")
        self.assertEqual(summary["none"]["total_attempts"], "")
        self.assertEqual(summary["none"]["succeeded"], "")
        self.assertEqual(summary["none"]["overall"], "Fine, \"mostly\"")

    def test_delete(self):
        second = self.store.create("P002")
        with self.assertRaises(Conflict):
            self.store.delete(second["id"], 5)
        self.store.delete(second["id"], 0)
        self.assertEqual([s["id"] for s in self.store.sessions()], [self.session["id"]])


class HttpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name))
        self.server = make_server(self.store, 0)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def request(self, path, data=None, method="POST", headers=None):
        body = json.dumps(data).encode() if data is not None else None
        req = Request(self.url + path, data=body, method=method if body else "GET",
                      headers={"Content-Type": "application/json", **(headers or {})})
        return urlopen(req, timeout=5)

    def test_http_workflow_and_static_assets(self):
        for path in ("/", "/app.js", "/style.css"):
            with self.request(path) as response:
                self.assertEqual(response.headers["X-Study-API-Version"], "4")
                self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
        with self.request("/api/sessions", {"participant_id": "P-test"}) as response:
            session = json.load(response)
        trials = {c: [] for c in CONDITIONS}
        trials["none"] = [attempt()]
        session.update(written_consent_confirmed=True, trials=trials)
        path = f"/api/sessions/{session['id']}"
        with self.request(path, session, "PUT") as response:
            self.assertEqual(json.load(response)["revision"], 1)
        for export in ("export.json", "instructions.csv", "survey.csv"):
            with self.request(path + "/" + export) as response:
                self.assertEqual(response.status, 200)
        with self.assertRaises(HTTPError) as caught:
            self.request(path, session, "PUT")
        self.assertEqual(caught.exception.code, 409)
        with self.request(path, {"revision": 1}, "DELETE") as response:
            self.assertEqual(response.status, 200)
        with self.assertRaises(HTTPError) as caught:
            self.request(path)
        self.assertEqual(caught.exception.code, 404)

    def test_reject_cross_origin_host_and_invalid_payload(self):
        for headers, body, expected in [
            ({"Origin": "https://example.com"}, {}, 403),
            ({"Host": "example.com"}, {}, 403),
            ({"Content-Type": "text/plain"}, {}, 415),
            ({}, {"participant_id": ""}, 400),
        ]:
            with self.assertRaises(HTTPError) as caught:
                self.request("/api/sessions", body, headers=headers)
            self.assertEqual(caught.exception.code, expected)
        with self.assertRaises(HTTPError) as caught:
            self.request("/../../pyproject.toml")
        self.assertEqual(caught.exception.code, 404)


if __name__ == "__main__":
    unittest.main()

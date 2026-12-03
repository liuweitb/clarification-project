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

from study_gui.server import Conflict, Store, csv_export, make_server, questionnaire_csv_export, survey_csv_export


def event(**changes):
    return {
        "id": uuid4().hex, "condition": "none", "type": "instruction",
        "occurred_at": "2026-11-06T10:00:00-05:00", "attempt": 1,
        "object": "red block", "outcome": "", "source": "retrospective",
        "text": 'Pick up the red block,\nthen say "done".', **changes,
    }


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name))
        self.session = self.store.create("P001")

    def test_default_randomization_and_manual_condition_order(self):
        for _ in range(20):
            session = self.store.create("P-test")
            self.assertEqual(session["condition_order"][0], "none")
            self.assertEqual(session["condition_order"][-1], "combined")
            self.assertEqual(set(session["condition_order"][1:3]), {"verbal", "pointing"})
            self.assertEqual(self.store.read(session["id"]), session)
        order = list(reversed(self.session["condition_order"]))
        changed = self.store.update(self.session["id"], {"revision": 0, "condition_order": order})
        self.assertEqual(changed["condition_order"], order)
        self.assertEqual(changed["condition_order_history"][0]["previous"], self.session["condition_order"])
        reopened = Store(Path(self.temp.name)).read(changed["id"])
        self.assertEqual(reopened["condition_order"], order)
        unchanged = self.store.update(changed["id"], {**changed, "condition_order_history": []})
        self.assertEqual(unchanged["condition_order_history"], changed["condition_order_history"])
        for invalid in ([], ["none"] * 4, [None, "pointing", "verbal", "combined"]):
            with self.assertRaises(ValueError):
                self.store.update(changed["id"], {**unchanged, "condition_order": invalid})

    def test_manual_session_order_and_delete(self):
        second = self.store.create("P002")
        third = self.store.create("P003")
        self.store.move(self.session["id"], "up")
        expected = [third["id"], self.session["id"], second["id"]]
        self.assertEqual([item["id"] for item in self.store.sessions()], expected)
        self.store.update(second["id"], {"revision": 0, "notes": "An edit must not move this session"})
        reopened = Store(Path(self.temp.name))
        self.assertEqual([item["id"] for item in reopened.sessions()], expected)
        with self.assertRaises(Conflict):
            reopened.delete(second["id"], 0)
        with self.assertRaises(ValueError):
            reopened.move(second["id"], "sideways")
        reopened.delete(second["id"], 1)
        self.assertFalse(reopened.path(second["id"]).exists())
        self.assertNotIn(second["id"], (Path(self.temp.name) / ".session-order").read_text())
        self.assertEqual([item["id"] for item in reopened.sessions()], expected[:2])
        with self.assertRaises(FileNotFoundError):
            reopened.update(second["id"], {"revision": 1})
        reopened.move(third["id"], "up")
        self.assertEqual([item["id"] for item in reopened.sessions()], expected[:2])

    def test_edit_reopen_delete_and_timestamps(self):
        item = event()
        saved = self.store.update(self.session["id"], {
            "revision": 0, "written_consent_confirmed": True, "events": [item],
        })
        first = saved["events"][0]
        self.assertNotEqual(first["occurred_at"], first["entered_at"])
        edited = {**first, "text": "Corrected transcript", "entered_at": "forged"}
        changed = self.store.update(saved["id"], {**saved, "events": [edited]})
        reopened = Store(Path(self.temp.name)).read(saved["id"])
        self.assertEqual(reopened, changed)
        self.assertEqual(changed["events"][0]["entered_at"], first["entered_at"])
        self.assertEqual(changed["events"][0]["text"], "Corrected transcript")
        unchanged = self.store.update(saved["id"], changed)
        self.assertEqual(unchanged["events"][0]["updated_at"], changed["events"][0]["updated_at"])
        deleted = self.store.update(saved["id"], {**unchanged, "events": []})
        self.assertEqual(deleted["events"], [])

    def test_validation_and_concurrent_edit_conflict(self):
        with self.assertRaisesRegex(ValueError, "consent"):
            self.store.update(self.session["id"], {"revision": 0, "events": [event()]})
        for bad in [event(occurred_at="not a date"),
                    event(occurred_at="2026-11-06T10:00:00"),
                    event(condition="other"), event(type="other"),
                    event(attempt=-1), event(attempt=True), event(outcome="maybe")]:
            with self.assertRaises(ValueError):
                self.store.update(self.session["id"], {
                    "revision": 0, "written_consent_confirmed": True, "events": [bad],
                })
        self.store.update(self.session["id"], {"revision": 0})
        with self.assertRaises(Conflict):
            self.store.update(self.session["id"], {"revision": 0, "notes": "stale"})
        with self.assertRaises(ValueError):
            self.store.read("../../anything")

    def test_duplicate_event_ids_rejected(self):
        item = event()
        with self.assertRaises(ValueError):
            self.store.update(self.session["id"], {
                "revision": 0, "written_consent_confirmed": True, "events": [item, item],
            })

    def test_questionnaire_edit_export_and_legacy_session(self):
        item = {"id": uuid4().hex, "question": "Approved question\nwith Unicode 信任",
                "condition": "pointing", "kind": "likert", "scale": "Actual approved scale",
                "response_status": "answered", "response": "4"}
        with self.assertRaisesRegex(ValueError, "consent"):
            self.store.update(self.session["id"], {**self.session, "questionnaire": [item]})
        saved = self.store.update(self.session["id"], {
            **self.session, "written_consent_confirmed": True, "questionnaire": [item],
        })
        first = saved["questionnaire"][0]
        edited = {**first, "response_status": "skipped", "response": ""}
        changed = self.store.update(saved["id"], {**saved, "questionnaire": [edited]})
        self.assertEqual(changed["questionnaire"][0]["entered_at"], first["entered_at"])
        reopened = Store(Path(self.temp.name)).read(saved["id"])
        self.assertEqual(reopened["questionnaire"], changed["questionnaire"])
        rows = list(csv.DictReader(io.StringIO(questionnaire_csv_export(reopened))))
        self.assertEqual(rows[0]["question"], item["question"])
        self.assertEqual(rows[0]["response_status"], "skipped")
        self.assertEqual(rows[0]["response"], "")
        for invalid in ({**item, "question": ""}, {**item, "response": ""},
                        {**item, "condition": "invalid"},
                        {**item, "response_status": "missing"}):
            with self.assertRaises(ValueError):
                self.store.update(saved["id"], {**changed, "questionnaire": [invalid]})
        removed = self.store.update(saved["id"], {**changed, "questionnaire": []})
        self.assertEqual(removed["questionnaire"], [])
        legacy = {k: v for k, v in removed.items() if k != "questionnaire"}
        self.store.write(legacy)
        migrated = self.store.update(legacy["id"], legacy)
        self.assertEqual(migrated["questionnaire"], [])

    def test_csv_unicode_multiline_and_formula_safety(self):
        original = event(text='请拿红色积木,\n"please"')
        saved = self.store.update(self.session["id"], {
            "revision": 0, "written_consent_confirmed": True,
            "feedback": "Skipped question 2", "events": [original, event(text="=1+1")],
        })
        rows = list(csv.DictReader(io.StringIO(csv_export(saved))))
        self.assertEqual(rows[0]["text"], original["text"])
        self.assertEqual(rows[0]["feedback"], "Skipped question 2")
        self.assertEqual(rows[1]["text"], "'=1+1")
        self.assertEqual(saved["events"][1]["text"], "=1+1")
        self.assertEqual(len(list(csv.DictReader(io.StringIO(csv_export(self.session))))), 1)

    def test_survey_save_validate_and_export(self):
        self.assertEqual(self.session["survey"]["trials"][0]["attempts"], "")
        data = json.loads(json.dumps(self.session["survey"]))
        data["trials"][1].update(attempts=1, success="yes", clarifications=4)
        data["trials"][0].update(attempts=1, success="no", notes="=bad")
        data["overall"] = "I think I kind of get it."
        data["ratings"]["trust"] = [3, 5, 6, ""]
        saved = self.store.update(self.session["id"], {"revision": 0, "survey": data})
        self.assertEqual(Store(Path(self.temp.name)).read(saved["id"])["survey"], data)
        rows = list(csv.DictReader(io.StringIO(survey_csv_export(saved))))
        self.assertEqual(len(rows), 4)
        self.assertEqual([r["condition"] for r in rows], ["none", "verbal", "pointing", "combined"])
        self.assertEqual((rows[1]["success"], rows[1]["clarifications"], rows[1]["trust"]), ("yes", "4", "5"))
        self.assertEqual(rows[0]["trial_notes"], "'=bad")
        self.assertEqual(rows[3]["overall"], "I think I kind of get it.")
        for bad in (
            {**data, "trials": data["trials"][:3]},
            {**data, "ratings": {**data["ratings"], "trust": [8, 1, 1, 1]}},
            {**data, "ratings": {**data["ratings"], "trust": [True, 1, 1, 1]}},
            {**data, "ratings": {**data["ratings"], "extra": [1, 1, 1, 1]}},
            {**data, "trials": [{**data["trials"][0], "success": "maybe"}, *data["trials"][1:]]},
            {**data, "trials": [{**data["trials"][0], "attempts": 0}, *data["trials"][1:]]},
        ):
            with self.assertRaises(ValueError):
                self.store.update(saved["id"], {"revision": saved["revision"], "survey": bad})

    def test_legacy_session_without_survey(self):
        path = self.store.path(self.session["id"])
        legacy = json.loads(path.read_text())
        del legacy["survey"]
        path.write_text(json.dumps(legacy))
        reopened = self.store.read(self.session["id"])
        self.assertEqual(len(reopened["survey"]["trials"]), 4)
        self.store.update(self.session["id"], {"revision": 0, "notes": "ok"})


class HTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name))
        self.server = make_server(self.store, 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()
        self.temp.cleanup()

    def request(self, path, data=None, method=None, headers=None):
        body = json.dumps(data).encode() if data is not None else None
        req = Request(self.url + path, data=body, method=method,
                      headers={"Content-Type": "application/json", **(headers or {})})
        return urlopen(req, timeout=5)

    def test_http_workflow_and_static_assets(self):
        for path in ("/", "/app.js", "/style.css"):
            with self.request(path) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers["X-Study-API-Version"], "3")
                self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
        with self.request("/api/sessions", {"participant_id": "P-test"}) as response:
            session = json.load(response)
        with self.request("/api/sessions") as response:
            self.assertEqual(json.load(response)[0]["id"], session["id"])
        session.update(written_consent_confirmed=True, events=[event()])
        path = f"/api/sessions/{session['id']}"
        with self.request(path, session, "PUT") as response:
            saved = json.load(response)
            self.assertEqual(saved["revision"], 1)
        for export in ("export.json", "export.csv", "questionnaire.csv", "survey.csv"):
            with self.request(path + "/" + export) as response:
                self.assertEqual(response.status, 200)
        with self.assertRaises(HTTPError) as caught:
            self.request(path, session, "PUT")
        self.assertEqual(caught.exception.code, 409)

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

    def test_http_delete_and_move(self):
        first = self.store.create("P-first")
        second = self.store.create("P-second")
        path = f"/api/sessions/{first['id']}"
        with self.request(path + "/move", {"direction": "up"}) as response:
            self.assertEqual(json.load(response)[0]["id"], first["id"])
        for headers in ({"Origin": "https://example.com"}, {"Host": "example.com"}):
            with self.assertRaises(HTTPError) as caught:
                self.request(path, {"revision": 0}, "DELETE", headers)
            self.assertEqual(caught.exception.code, 403)
        self.assertTrue(self.store.path(first["id"]).exists())
        with self.assertRaises(HTTPError) as caught:
            self.request(path, {"revision": 9}, "DELETE")
        self.assertEqual(caught.exception.code, 409)
        with self.request(path, {"revision": 0}, "DELETE") as response:
            self.assertEqual(response.status, 200)
        for suffix in ("", "/export.json", "/export.csv"):
            with self.assertRaises(HTTPError) as caught:
                self.request(path + suffix)
            self.assertEqual(caught.exception.code, 404)
        self.assertEqual(self.store.sessions()[0]["id"], second["id"])


if __name__ == "__main__":
    unittest.main()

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

from study_gui.server import (CONDITIONS, Conflict, Forbidden, Store, instructions_csv_export, make_server,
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

    def test_create_has_fully_random_order_and_empty_trials(self):
        orders = set()
        for _ in range(200):
            session = self.store.create("P-test")
            self.assertEqual(sorted(session["condition_order"]), sorted(CONDITIONS))
            orders.add(tuple(session["condition_order"]))
            self.assertEqual(session["trials"], {c: [] for c in CONDITIONS})
            self.assertEqual(self.store.read(session["id"]), session)
        # Any condition can come first or last (24 possible orders; 200 draws see most).
        self.assertEqual({order[0] for order in orders}, set(CONDITIONS))
        self.assertEqual({order[-1] for order in orders}, set(CONDITIONS))
        self.assertGreater(len(orders), 15)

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
        bad = json.loads(json.dumps(self.session["survey"]))
        bad["notes"] = {"not_a_question": "x"}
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
        self.assertEqual(session["survey"]["notes"], {key: "" for key in session["survey"]["ratings"]})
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
        survey["notes"]["trust"] = "Hesitated before answering"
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
        self.assertEqual(summary["none"]["trust_note"], "Hesitated before answering")
        self.assertEqual(summary["none"]["instructions"], "0")
        self.assertEqual(summary["none"]["total_attempts"], "")
        self.assertEqual(summary["none"]["succeeded"], "")
        self.assertEqual(summary["none"]["overall"], "Fine, \"mostly\"")

    def test_participant_pin_flow_and_merge(self):
        pin = self.session["participant_pin"]
        self.assertRegex(pin, r"^\d{6}$")
        with self.assertRaises(Forbidden):
            self.store.participant("000000" if pin != "000000" else "111111")
        self.assertEqual(self.store.participant(pin)["screen"], "consent")
        with self.assertRaises(ValueError):  # no trial started yet
            self.store.add_instruction(pin, "Pick up red")
        researcher = self.save(written_consent_confirmed=True, participant_screen="verbal")
        state = self.store.add_instruction(pin, "  Pick up the red block  ")
        self.assertEqual(state["trial"], researcher["condition_order"].index("verbal") + 1)
        self.assertEqual([i["text"] for i in state["instructions"]], ["Pick up the red block"])
        # The researcher's next autosave is based on an older revision: it must merge, not conflict.
        stale = json.loads(json.dumps(researcher))
        stale["trials"]["none"] = [attempt()]
        merged = self.store.update(researcher["id"], stale)
        self.assertEqual([i["instruction"] for i in merged["trials"]["verbal"]], ["Pick up the red block"])
        self.assertEqual(merged["trials"]["verbal"][0]["source"], "participant")
        self.assertEqual(len(merged["trials"]["none"]), 1)
        # Researcher deletes the participant's instruction after seeing it: stays deleted.
        seen = json.loads(json.dumps(merged))
        self.store.add_instruction(pin, "second")
        seen["trials"]["verbal"] = []
        after = self.store.update(seen["id"], seen)
        self.assertEqual([i["instruction"] for i in after["trials"]["verbal"]], ["second"])
        # A second researcher tab with an old revision is still a conflict.
        with self.assertRaises(Conflict):
            self.store.update(after["id"], seen)
        self.save(**{**after, "status": "completed"})
        with self.assertRaises(Forbidden):
            self.store.participant(pin)

    def test_participant_edit_keeps_original_and_wins_merge(self):
        pin = self.session["participant_pin"]
        researcher = self.save(written_consent_confirmed=True, participant_screen="pointing")
        item_id = self.store.add_instruction(pin, "Pick the red")["instructions"][0]["id"]
        seen = self.store.update(researcher["id"], researcher)  # researcher has now seen it
        state = self.store.edit_instruction(pin, item_id, "Pick the dark red one")
        self.assertEqual(state["instructions"][0]["text"], "Pick the dark red one")
        self.store.edit_instruction(pin, item_id, "Pick the dark red block")
        # Researcher saves from the older copy (filling in attempts): edit text must survive.
        stale = json.loads(json.dumps(seen))
        stale["trials"]["pointing"][0]["attempts"] = 2
        merged = self.store.update(seen["id"], stale)["trials"]["pointing"][0]
        self.assertEqual(merged["instruction"], "Pick the dark red block")
        self.assertEqual(merged["original_instruction"], "Pick the red")
        self.assertEqual(merged["attempts"], 2)
        self.assertTrue(merged["edited_at"])
        for bad_id, text in ((item_id, "   "), (str(uuid4()), "x")):
            with self.assertRaises(ValueError):
                self.store.edit_instruction(pin, bad_id, text)
        # Instructions from an earlier trial can no longer be edited.
        self.store.update(seen["id"], {**self.store.read(seen["id"]), "participant_screen": "verbal"})
        with self.assertRaises(ValueError):
            self.store.edit_instruction(pin, item_id, "late change")

    def test_participant_ratings(self):
        pin = self.session["participant_pin"]
        researcher = self.save(written_consent_confirmed=True, participant_screen="verbal")
        with self.assertRaises(ValueError):  # not on a rating screen
            self.store.rate(pin, {"trust": 5})
        researcher = self.save(participant_screen="rate:verbal")
        state = self.store.participant(pin)
        self.assertEqual(state["screen"], "rate")
        self.assertEqual([q["key"] for q in state["questions"]][0], "trust")
        self.assertFalse(state["submitted"])
        for bad in ({"trust": 8}, {"unknown": 3}, {"trust": "5"}, []):
            with self.assertRaises(ValueError):
                self.store.rate(pin, bad)
        state = self.store.rate(pin, {"trust": 6, "effort": 2, "likeability": ""})
        self.assertTrue(state["submitted"])
        self.assertEqual(state["questions"][0]["value"], 6)
        # The researcher's next autosave comes from an older copy: participant answers win.
        stale = json.loads(json.dumps(researcher))
        stale["survey"]["ratings"]["trust"]["none"] = 3
        stale["survey"]["ratings"]["trust"]["verbal"] = 1
        saved = self.store.update(researcher["id"], stale)
        self.assertEqual(saved["survey"]["ratings"]["trust"], {"none": 3, "pointing": "", "verbal": 6, "combined": ""})
        self.assertEqual(saved["survey"]["ratings"]["effort"]["verbal"], 2)
        self.assertIn("verbal", saved["participant_ratings"])
        # Once seen, the researcher can still correct a rating.
        saved["survey"]["ratings"]["trust"]["verbal"] = 5
        self.assertEqual(self.store.update(saved["id"], saved)["survey"]["ratings"]["trust"]["verbal"], 5)

    def test_electronic_consent_is_stored_separately(self):
        pin = self.session["participant_pin"]
        form = self.store.consent_form(pin)["markdown"]
        self.assertIn("Consent Form", form)
        base = {"name": "Alex Example", "agree": True, "audio_opt_out": False,
                "video_opt_out": True, "follow_up": "no"}
        for bad in ({**base, "agree": False}, {**base, "name": "  "},
                    {**base, "video_opt_out": "yes"}, {**base, "follow_up": "maybe"}):
            with self.assertRaises(ValueError):
                self.store.sign_consent(pin, bad)
        stale = self.store.read(self.session["id"])  # researcher's copy before signing
        self.assertEqual(self.store.sign_consent(pin, base)["screen"], "waiting")
        session = self.store.read(self.session["id"])
        self.assertTrue(session["written_consent_confirmed"])
        self.assertEqual((session["audio_permission"], session["video_permission"]), (True, False))
        self.assertNotIn("Alex", json.dumps(session))
        records = self.store.consent_records()
        self.assertEqual(len(records), 1)
        record_text = json.dumps(records[0])
        for identifier in (session["id"], session["participant_id"], pin):
            self.assertNotIn(identifier, record_text)
        self.assertEqual(records[0]["video_recording"], "declined")
        self.assertEqual(len(records[0]["form_sha256"]), 64)
        # Signing twice does not create a second record.
        self.store.sign_consent(pin, base)
        self.assertEqual(len(self.store.consent_records()), 1)
        # The researcher's autosave from before signing must not undo consent.
        saved = self.store.update(stale["id"], {**stale, "notes": "typed during signing"})
        self.assertTrue(saved["written_consent_confirmed"])
        self.assertFalse(saved["video_permission"])
        self.assertEqual(saved["notes"], "typed during signing")

    def test_pin_rate_limit(self):
        for _ in range(10):
            with self.assertRaises(Forbidden):
                self.store.participant("abc")
        with self.assertRaisesRegex(Forbidden, "Too many"):
            self.store.participant(self.session["participant_pin"])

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
        for path in ("/", "/app.js", "/style.css", "/theme.js"):
            with self.request(path) as response:
                self.assertEqual(response.headers["X-Study-API-Version"], "5")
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

    def test_http_participant_endpoints(self):
        with self.request("/api/sessions", {"participant_id": "P-test"}) as response:
            session = json.load(response)
        session.update(written_consent_confirmed=True, participant_screen="none")
        with self.request(f"/api/sessions/{session['id']}", session, "PUT"):
            pass
        pin = session["participant_pin"]
        with self.request("/api/participant/instructions", {"pin": pin, "instruction": "Grab green"}) as r:
            item = json.load(r)["instructions"][0]
        self.assertEqual(item["text"], "Grab green")
        with self.request("/api/participant/edit", {"pin": pin, "id": item["id"], "instruction": "Grab lime"}) as r:
            self.assertEqual(json.load(r)["instructions"][0]["text"], "Grab lime")
        with self.assertRaises(HTTPError) as caught:
            self.request("/api/participant/state", {"pin": "12345x"})
        self.assertEqual(caught.exception.code, 403)
        with self.request("/participant") as response:
            self.assertIn(b"Robot study", response.read())
        with self.request("/api/consent.csv") as response:
            self.assertIn(b"signed_name", response.read())
        with self.request("/api/config") as response:
            self.assertEqual(len(json.load(response)["samples"]), 4)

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

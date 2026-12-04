"""Optional end-to-end smoke check using synthetic records and installed Chrome."""

import sys
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from study_gui.server import Store, make_server  # noqa: E402


def main() -> None:
    with tempfile.TemporaryDirectory() as directory:
        store = Store(Path(directory))
        server = make_server(store, 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(channel="chrome", headless=True)
                page = browser.new_context(viewport={"width": 1440, "height": 1100}, permissions=["clipboard-read", "clipboard-write"]).new_page()
                errors: list[str] = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{server.server_port}")
                page.locator("#new-participant").fill("P-SYNTHETIC")
                page.locator("#create-form button").click()
                expect(page.locator("#workspace")).to_be_visible()
                expect(page.locator("#tabs .tab")).to_have_count(4)
                expect(page.locator("#samples li")).to_have_count(4)
                expect(page.locator("#add-attempt")).to_be_disabled()
                sid = store.sessions()[0]["id"]
                # Orders are random per session; pin one so the steps below are repeatable.
                store.update(sid, {**store.read(sid), "condition_order": ["none", "pointing", "verbal", "combined"]})
                page.reload()
                page.locator("#sessions .session").first.click()
                expect(page.locator("#tabs .tab").first).to_contain_text("No clarification")

                # Participant page in a second window: PIN login, waiting screen, then trial.
                pin = store.read(sid)["participant_pin"]
                expect(page.locator("#invite-text")).to_contain_text(f"/participant in your web browser and enter PIN {pin}.")
                expect(page.locator("#invite-warning")).to_be_visible()
                page.locator("#copy-link").click()
                expect(page.locator("#message")).to_have_text("Link copied")
                assert page.evaluate("navigator.clipboard.readText()").endswith("/participant")
                page.locator("#copy-invite").click()
                expect(page.locator("#message")).to_have_text("Message copied")
                assert page.evaluate("navigator.clipboard.readText()").startswith("Welcome")
                page.locator("#invite-text").locator("..").locator("..").screenshot(path="/tmp/invite.png")
                participant = browser.new_page(viewport={"width": 800, "height": 900})
                participant.on("pageerror", lambda error: errors.append(str(error)))
                participant.goto(f"http://127.0.0.1:{server.server_port}/participant")
                participant.locator("#pin").fill("999999" if pin != "999999" else "888888")
                participant.locator("#login-form button").click()
                expect(participant.locator("#message")).to_contain_text("PIN not recognised")
                participant.locator("#pin").fill(pin)
                participant.locator("#login-form button").click()
                # Consent comes first: the approved form, its choices, and a typed signature.
                expect(participant.locator("#consent")).to_be_visible()
                participant.wait_for_timeout(2500)  # let a status poll run on the consent screen too
                expect(participant.locator("#message")).not_to_have_class("error")
                expect(participant.locator("#consent-text")).to_contain_text("Effects of Physical and Verbal Clarification")
                expect(participant.locator("#consent-text h3").first).to_have_text("What the study is about")
                participant.locator("#consent-form > .consent-actions button").first.click()
                expect(participant.locator("#message")).to_contain_text("read and agree")
                participant.locator("#video-opt-out").check()
                participant.get_by_label("No", exact=True).check()
                participant.locator("#consent-agree").check()
                expect(participant.locator("#consent-form button")).to_have_count(1)
                participant.locator("#consent-name").fill("Synthetic Person")
                participant.screenshot(path="/tmp/participant_consent.png", full_page=True)
                participant.locator("#consent-form > .consent-actions button").first.click()
                expect(participant.locator("#waiting")).to_be_visible()
                expect(participant.locator("#message")).to_have_text("Thank you — consent recorded")
                expect(page.locator("#consent")).to_be_checked(timeout=5000)
                expect(page.locator("#video")).not_to_be_checked()
                expect(page.locator("#audio")).to_be_checked()
                expect(page.locator("#consent-note")).to_contain_text("Signed by the participant")
                expect(page.locator("#add-attempt")).to_be_enabled()
                assert "Synthetic" not in store.path(sid).read_text()
                [record] = store.consent_records()
                assert record["signed_name"] == "Synthetic Person" and record["follow_up_contact"] == "no"
                expect(participant.locator("#samples li")).to_have_count(4)
                page.locator("#participant-screen").select_option(index=1)
                expect(participant.locator("#trial-title")).to_have_text("Trial 1 of 4", timeout=5000)
                participant.locator("#instruction").fill("Grab the blue-ish one")
                participant.locator("#instruction").press("Enter")
                expect(participant.locator("#sent li")).to_have_count(1)
                expect(page.get_by_label("Instruction 1 text")).to_have_value("Grab the blue-ish one", timeout=5000)
                expect(page.locator("#attempts .by-participant")).to_have_count(1)
                # Researcher is typing while a second participant instruction arrives.
                page.get_by_label("Instruction 1 attempts").fill("2")
                participant.locator("#instruction").fill("No, the green one")
                participant.locator("#instruction-form button").click()
                expect(page.get_by_label("Instruction 2 text")).to_have_value("No, the green one", timeout=5000)
                page.wait_for_timeout(800)
                live = store.read(sid)["trials"][store.read(sid)["condition_order"][0]]
                assert [(i["instruction"], i["attempts"]) for i in live] == [
                    ("Grab the blue-ish one", 2), ("No, the green one", "")], live
                # Participant rewords their first instruction; researcher sees it and the original.
                participant.get_by_label("Edit instruction 1").click()
                participant.get_by_label("Edit your instruction").fill("Grab the dark green one")
                participant.get_by_label("Edit your instruction").press("Enter")
                expect(participant.locator("#sent li").first).to_contain_text("Grab the dark green one")
                expect(page.get_by_label("Instruction 1 text")).to_have_value("Grab the dark green one", timeout=5000)
                expect(page.locator("#attempts .original")).to_contain_text("originally: “Grab the blue-ish one”")
                expect(page.get_by_label("Instruction 1 attempts")).to_have_value("2")
                participant.screenshot(path="/tmp/participant_trial.png")
                for _ in range(2):
                    page.once("dialog", lambda d: d.accept())
                    page.get_by_label("Instruction 1 delete").click()
                # Participant answers the rating questions for Trial 1 on their screen.
                first_condition = store.read(sid)["condition_order"][0]
                page.locator("#participant-screen").select_option(f"rate:{first_condition}")
                expect(participant.locator("#rate-title")).to_contain_text("Trial 1 of 4", timeout=5000)
                expect(participant.locator(".likert")).to_have_count(5)
                participant.locator(".likert").nth(0).get_by_text("6", exact=True).click()
                participant.locator(".likert").nth(2).get_by_text("2", exact=True).click()
                participant.screenshot(path="/tmp/participant_rate.png", full_page=True)
                participant.once("dialog", lambda d: d.accept())  # skipped 3 questions
                participant.locator("#rate-form button").click()
                expect(participant.locator("#rate-thanks")).to_be_visible()
                expect(page.locator("#ratings select").first).to_have_value("6", timeout=5000)
                expect(page.locator("#ratings-head")).to_contain_text("answered by participant")
                ratings = store.read(sid)["survey"]["ratings"]
                assert ratings["trust"][first_condition] == 6 and ratings["effort"][first_condition] == 2
                assert ratings["likeability"][first_condition] == ""
                participant.locator("#rate-change").click()
                participant.locator(".likert").nth(0).get_by_text("7", exact=True).click()
                participant.once("dialog", lambda d: d.accept())
                participant.locator("#rate-form button").click()
                expect(page.locator("#ratings select").first).to_have_value("7", timeout=5000)
                page.locator("#participant-screen").select_option("done")
                expect(participant.locator("#done")).to_be_visible(timeout=5000)
                participant.screenshot(path="/tmp/participant.png")
                page.locator("#participant-screen").select_option("")

                # Trial 1 (no clarification): wrong object, then correct.
                page.locator("#add-attempt").click()
                page.get_by_label("Instruction 1 text").fill("Pick up the red block.\n请拿红色积木")
                page.get_by_label("Instruction 1 result").select_option("incorrect")
                page.get_by_label("Instruction 1 attempts").fill("3")
                expect(page.get_by_label("Instruction 1 clarifications")).to_have_count(0)
                page.locator("#add-attempt").click()
                page.get_by_label("Instruction 2 text").fill("The red one on the left.")
                page.get_by_label("Instruction 2 result").select_option("correct")
                expect(page.locator("#tabs .tab").first).to_contain_text("✓ done")

                # Trial 2: has a clarification count.
                page.locator("#tabs .tab").nth(1).click()
                page.locator("#add-attempt").click()
                page.get_by_label("Instruction 1 text").fill("Put orange on green.")
                page.get_by_label("Instruction 1 attempts").fill("2")
                page.locator("#attempts input[type=number]").nth(1).fill("2")
                page.get_by_label("Instruction 1 result").select_option("correct")

                page.locator("#ratings select").first.select_option("6")
                page.locator("#survey-overall").fill("I think I kind of get it.")
                expect(page.locator("#message")).to_contain_text("Saved", timeout=5000)
                page.wait_for_timeout(800)
                expect(page.locator("#message")).to_contain_text("Saved")

                saved = store.read(sid)
                first, second = saved["condition_order"][:2]
                assert [a["instruction"] for a in saved["trials"][first]] == [
                    "Pick up the red block.\n请拿红色积木", "The red one on the left."]
                assert saved["trials"][first][0]["attempts"] == 3
                assert saved["trials"][second][0]["attempts"] == 2
                assert saved["trials"][second][0]["clarifications"] == 2
                assert saved["survey"]["ratings"]["trust"][first] == 6
                assert saved["survey"]["overall"] == "I think I kind of get it."

                # Reorder, reopen, delete an attempt.
                page.locator("#tabs .tab").first.click()
                page.once("dialog", lambda d: d.accept())
                page.locator("#move-later").click()
                page.wait_for_timeout(500)
                assert store.read(sid)["condition_order"][:2] == [first, second][::-1]
                page.reload()
                page.locator("#sessions .session").first.click()
                expect(page.locator("#survey-overall")).to_have_value("I think I kind of get it.")
                page.locator("#tabs .tab").nth(1).click()
                expect(page.locator("#attempts tr")).to_have_count(2)
                page.once("dialog", lambda d: d.accept())
                page.get_by_label("Instruction 1 delete").click()
                page.wait_for_timeout(500)
                assert len(store.read(sid)["trials"][first]) == 1

                with page.expect_download() as download:
                    page.locator("#attempts-export").click()
                assert "The red one on the left." in Path(download.value.path()).read_text(encoding="utf-8-sig")
                page.screenshot(path="/tmp/study_gui.png", full_page=True)

                page.set_viewport_size({"width": 390, "height": 844})
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

                page.once("dialog", lambda d: d.dismiss())
                page.locator("#delete-session").click()
                assert store.path(sid).exists()
                page.once("dialog", lambda d: d.accept())
                page.locator("#delete-session").click()
                expect(page.locator("#workspace")).to_be_hidden()
                assert not store.path(sid).exists()
                assert not errors, errors
                browser.close()
                print("Browser workflow passed.")
        finally:
            server.shutdown()
            thread.join()
            server.server_close()


if __name__ == "__main__":
    main()

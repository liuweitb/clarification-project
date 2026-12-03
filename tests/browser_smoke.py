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
                page = browser.new_page(viewport={"width": 1440, "height": 1100})
                errors: list[str] = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{server.server_port}")
                page.locator("#new-participant").fill("P-SYNTHETIC")
                page.locator("#create-form button").click()
                expect(page.locator("#workspace")).to_be_visible()
                expect(page.locator("#condition-order [data-condition]")).to_have_count(4)
                expect(page.locator("#event-time")).to_have_value("")
                page.locator("#consent").check()
                page.locator("#study-start").fill("2026-11-06T10:00")
                page.locator("#details-form button").click()
                expect(page.locator("#message")).to_contain_text("Saved locally")
                page.locator("#event-time").fill("2026-11-06T10:02:03")
                page.locator("#event-text").fill("Pick up the red block.\n请拿红色积木")
                page.locator("#attempt").fill("1")
                page.locator("#save-event").click()
                expect(page.locator("#events tr")).to_have_count(1)
                page.locator("#events").get_by_role("button", name="Edit", exact=True).click()
                page.locator("#event-text").fill("Corrected instruction")
                page.locator("#event-time").fill("2026-11-06T10:01")
                page.locator("#save-event").click()
                expect(page.locator("#events")).to_contain_text("Corrected instruction")
                page.locator("#event-type").select_option("selection_attempt")
                page.locator("#event-time").fill("2026-11-06T10:03")
                page.locator("#outcome").select_option("incorrect")
                page.locator("#save-event").click()
                expect(page.locator("#events tr")).to_have_count(2)
                page.locator("#survey-attempts-1").fill("1")
                page.locator("#survey-success-1").select_option("yes")
                page.locator("#survey-clarifications-1").fill("4")
                page.locator("#survey-overall").fill("I think I kind of get it.")
                page.locator("#survey-trust-1").select_option("6")
                page.locator("#survey-likeability-3").select_option("2")
                page.locator("#survey-form > button").click()
                expect(page.locator("#message")).to_contain_text("Saved locally")
                survey = store.read(store.sessions()[0]["id"])["survey"]
                assert survey["trials"][1] == {"attempts": 1, "success": "yes", "clarifications": 4, "notes": ""}
                assert survey["ratings"]["trust"] == ["", 6, "", ""]
                assert survey["ratings"]["likeability"][3] == 2
                page.locator("#feedback").fill("Approved question: [sample]. Response: skipped.")
                page.locator("#feedback-form button").click()
                expect(page.locator("#message")).to_contain_text("Saved locally")
                page.locator("#question-wording").fill("Advisor-approved question (synthetic)")
                page.locator("#question-condition").select_option("pointing")
                page.locator("#question-scale").fill("Approved anchors")
                page.locator("#question-response").fill("4")
                page.locator("#save-question").click()
                expect(page.locator("#questionnaire-rows tr")).to_have_count(1)
                page.locator("#questionnaire-rows").get_by_role("button", name="Edit", exact=True).click()
                page.locator("#question-status").select_option("skipped")
                expect(page.locator("#question-response")).to_be_disabled()
                page.locator("#save-question").click()
                expect(page.locator("#questionnaire-rows")).to_contain_text("skipped:")
                saved = store.read(store.sessions()[0]["id"])
                order = saved["condition_order"]
                page.once("dialog", lambda dialog: dialog.accept())
                page.get_by_role("button", name="Move No clarification later", exact=True).click()
                expect(page.locator("#condition-order [data-condition]").nth(1)).to_contain_text("No clarification")
                reordered = store.read(saved["id"])
                assert reordered["condition_order"] != order
                assert len(reordered["condition_order_history"]) == 1
                order = reordered["condition_order"]
                page.reload()
                page.locator("#sessions .open-session").first.click()
                expect(page.locator("#events tr")).to_have_count(2)
                expect(page.locator("#feedback")).to_have_value(saved["feedback"])
                expect(page.locator("#survey-trust-1")).to_have_value("6")
                expect(page.locator("#survey-overall")).to_have_value("I think I kind of get it.")
                page.locator("#survey-form").screenshot(path="/tmp/survey.png")
                expect(page.locator("#questionnaire-rows")).to_contain_text("skipped:")
                with page.expect_download() as questionnaire_download:
                    page.locator("#questionnaire-export").click()
                assert "skipped" in Path(questionnaire_download.value.path()).read_text(encoding="utf-8-sig")
                page.once("dialog", lambda dialog: dialog.accept())
                page.locator("#questionnaire-rows").get_by_role("button", name="Delete", exact=True).click()
                expect(page.locator("#questionnaire-rows tr")).to_have_count(0)
                assert store.read(saved["id"])["condition_order"] == order
                assert saved["events"][0]["text"] == "Corrected instruction"
                assert saved["events"][0]["occurred_at"] != saved["events"][0]["entered_at"]
                with page.expect_download() as download:
                    page.locator("#csv-export").click()
                assert "Corrected instruction" in Path(download.value.path()).read_text(encoding="utf-8-sig")
                page.once("dialog", lambda dialog: dialog.accept())
                page.locator("#events").get_by_role("button", name="Delete", exact=True).first.click()
                expect(page.locator("#events tr")).to_have_count(1)
                page.set_viewport_size({"width": 390, "height": 844})
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                page.locator("#new-participant").fill("P-SECOND")
                page.locator("#create-form button").click()
                expect(page.locator("#participant")).to_have_value("P-SECOND")
                page.get_by_role("button", name="Move P-SYNTHETIC up", exact=True).click()
                expect(page.locator("#sessions .open-session").first).to_contain_text("P-SYNTHETIC")
                page.locator("#sessions .open-session").first.click()
                expect(page.locator("#participant")).to_have_value("P-SYNTHETIC")
                # Cancel must preserve the session and its data.
                page.once("dialog", lambda dialog: dialog.dismiss())
                page.locator("#delete-session").click()
                expect(page.locator("#workspace")).to_be_visible()
                assert store.path(saved["id"]).exists()
                page.once("dialog", lambda dialog: dialog.accept())
                page.locator("#delete-session").click()
                expect(page.locator("#workspace")).to_be_hidden()
                expect(page.locator("#sessions .open-session")).to_have_count(1)
                assert not store.path(saved["id"]).exists()
                page.reload()
                expect(page.locator("#sessions .open-session")).to_have_count(1)
                # Reproduce an old Python process serving new JavaScript: a
                # legacy HTML error must produce restart guidance, not JSON noise.
                page.route("**/api/sessions", lambda route: route.fulfill(
                    status=501, content_type="text/html",
                    body="<!DOCTYPE HTML><title>Unsupported method</title>",
                ))
                page.reload()
                expect(page.locator("#message")).to_contain_text("running server is outdated")
                expect(page.locator("#message")).to_contain_text("Ctrl+C")
                assert not errors, errors
                browser.close()
                print("Browser workflow passed: create, consent, add, edit, outcome, feedback, "
                      "reopen, export, delete event, reorder sessions/conditions, cancel/confirm "
                      "session deletion, narrow layout; no JavaScript errors.")
        finally:
            server.shutdown()
            thread.join()
            server.server_close()


if __name__ == "__main__":
    main()

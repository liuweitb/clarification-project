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
                expect(page.locator("#tabs .tab")).to_have_count(4)
                expect(page.locator("#samples li")).to_have_count(4)
                expect(page.locator("#add-attempt")).to_be_disabled()
                page.locator("#consent").check()
                expect(page.locator("#add-attempt")).to_be_enabled()
                sid = store.sessions()[0]["id"]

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

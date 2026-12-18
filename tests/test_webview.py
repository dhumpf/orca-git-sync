"""The config page in a real Chromium browser, sandboxed the way Orca 2.5 shows it.

ORCA_BROWSER picks the Playwright channel: msedge on Windows CI (the WebView2 engine), chromium
elsewhere. Skipped without Playwright.
"""

import os
import unittest

from helpers import tmpdir
from test_plugin import load_plugin

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

# Stands in for the orca object Orca injects. Every saveConfig reaches the host page.
STUB = (
    "<script>window.orca = {onConfig: cb => cb({}), saveConfig: cfg => parent.postMessage({saved: cfg}, '*')}</script>"
)

HOST = """<!doctype html><html><body>
<iframe id="ui" sandbox="allow-scripts"></iframe>
<script>window.saves = []
addEventListener('message', e => { if (e.data && e.data.saved) window.saves.push(e.data.saved) })</script>
</body></html>"""

# The pre-0.4.2 shape: a form with a submit button. The sandbox has no allow-forms, so Chromium
# drops the submit and nothing is saved. It proves the harness reproduces the Windows bug.
FORM_UI = """<!doctype html><html><head></head><body>
<form id="f"><input name="repo_url"><button type="submit" id="save">Save</button></form>
<script>document.getElementById('f').addEventListener('submit', e => {
  e.preventDefault(); orca.saveConfig({repo_url: e.target.repo_url.value}) })</script>
</body></html>"""


def config_ui():
    with tmpdir() as tmp:
        _, ogs = load_plugin(tmp)
    return ogs.CONFIG_UI


@unittest.skipIf(sync_playwright is None, "needs playwright")
class SandboxedConfigPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        channel = os.environ.get("ORCA_BROWSER", "chromium")
        launch = {} if channel == "chromium" else {"channel": channel}
        cls.browser = cls.pw.chromium.launch(**launch)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def load(self, ui):
        page = self.browser.new_page()
        self.addCleanup(page.close)
        # A real origin: Chrome 158 crashes on a sandboxed srcdoc under about:blank.
        page.route("http://orca.test/", lambda r: r.fulfill(body=HOST, content_type="text/html"))
        page.goto("http://orca.test/")
        doc = ui.replace("<head>", "<head>" + STUB, 1)
        with page.expect_event("framenavigated"):
            page.evaluate("doc => { document.getElementById('ui').srcdoc = doc }", doc)
        frame = page.frame_locator("#ui")
        frame.locator("#save").wait_for()
        return page, frame

    def saves(self, page):
        page.wait_for_timeout(300)
        return page.evaluate("window.saves")

    def test_form_submit_is_dropped(self):
        page, frame = self.load(FORM_UI)
        frame.locator("input[name=repo_url]").fill("https://x/r.git")
        frame.locator("#save").click()
        self.assertEqual(self.saves(page), [], "the harness must reproduce the 0.4.1 bug")

    def test_save_button_saves(self):
        page, frame = self.load(config_ui())
        frame.locator("input[name=repo_url]").fill("https://x/r.git")
        frame.locator("#save").click()
        saves = self.saves(page)
        self.assertEqual(len(saves), 1)
        self.assertEqual(saves[0]["repo_url"], "https://x/r.git")

    def test_enter_saves(self):
        page, frame = self.load(config_ui())
        field = frame.locator("input[name=branch]")
        field.fill("dev")
        field.press("Enter")
        saves = self.saves(page)
        self.assertEqual(len(saves), 1)
        self.assertEqual(saves[0]["branch"], "dev")

    def test_subfolder_switch_saves_a_bool(self):
        page, frame = self.load(config_ui())
        box = frame.locator("input[name=include_subdirs]")
        frame.locator("#save").click()
        box.check()
        frame.locator("#save").click()
        saves = self.saves(page)
        self.assertEqual([s["include_subdirs"] for s in saves], [False, True])


if __name__ == "__main__":
    unittest.main()

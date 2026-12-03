"""Windows and portable installs: the config UI, the data dir and the denied path rule."""

import json
import os
import re
import shutil
import subprocess
import threading
import unittest
from pathlib import Path, PurePosixPath, PureWindowsPath
from unittest import mock

import fake_orca
from helpers import isolate_home, tmpdir
from test_plugin import load_plugin


class ConfigUi(unittest.TestCase):
    # Orca 2.5 shows a custom config UI in an iframe with sandbox="allow-scripts" only. Chromium
    # (WebView2 on Windows) blocks a form submission there before the submit event fires.
    def test_no_form_submit_in_any_page(self):
        with tmpdir() as tmp:
            _, ogs = load_plugin(tmp)
        for name in ("CONFIG_UI", "WINDOW_UI"):
            page = getattr(ogs, name)
            self.assertNotRegex(page, r"(?i)<form\b", name)
            self.assertNotRegex(page, r"(?i)type=.?submit", name)
            self.assertNotRegex(page, r"""['"]submit['"]""", name)

    def test_save_runs_from_a_click_and_from_enter(self):
        with tmpdir() as tmp:
            _, ogs = load_plugin(tmp)
        ui = ogs.CONFIG_UI
        self.assertRegex(ui, r'<button[^>]*type="button"[^>]*id="save"')
        self.assertIn("$('save').onclick = save", ui)
        self.assertIn("e.key === 'Enter'", ui)
        self.assertEqual(len(re.findall(r"orca\.saveConfig\(", ui)), 1)

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_save_message_follows_orca_echo(self):
        with tmpdir() as tmp:
            _, ogs = load_plugin(tmp)
        script = re.search(r"<script>(.*)</script>", ogs.CONFIG_UI, re.S).group(1)
        harness = """
const els = {}, timers = [], out = [];
const el = id => els[id] || (els[id] = {id, textContent: '', value: '', addEventListener() {}});
const inputs = ['repo_url', 'branch'].map(n => Object.assign(el(n), {name: n}));
global.document = {getElementById: el, querySelectorAll: () => inputs};
global.setTimeout = f => timers.push(f);
global.clearTimeout = () => {};
let echo;
global.orca = {onConfig: cb => { echo = cb; cb({}); }, saveConfig: () => {}};
SCRIPT
const text = () => el('msg').textContent;
out.push(text());
el('save').onclick(); out.push(text());
echo({repo_url: 'x'}); out.push(text());
el('save').onclick(); timers[timers.length - 1](); out.push(text());
echo({repo_url: 'x'}); out.push(text());
console.log(JSON.stringify(out));
""".replace("SCRIPT", script)
        proc = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        states = json.loads(proc.stdout)
        self.assertEqual(states[:3], ["", "Saving", "Saved."])
        self.assertIn("not confirmed", states[3])
        self.assertEqual(states[4], "Saved.", "a late echo must still say Saved")

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_enter_that_ends_an_ime_composition_does_not_save(self):
        with tmpdir() as tmp:
            _, ogs = load_plugin(tmp)
        script = re.search(r"<script>(.*)</script>", ogs.CONFIG_UI, re.S).group(1)
        harness = """
const els = {}, keys = [];
let saves = 0;
const el = id => els[id] || (els[id] = {id, textContent: '', value: '', addEventListener(t, f) { keys.push(f); }});
const inputs = ['repo_url'].map(n => Object.assign(el(n), {name: n}));
global.document = {getElementById: el, querySelectorAll: () => inputs};
global.setTimeout = () => 0;
global.clearTimeout = () => {};
global.orca = {onConfig: cb => cb({}), saveConfig: () => { saves++; }};
SCRIPT
const press = e => keys.forEach(f => f(e));
press({key: 'Enter', isComposing: true, keyCode: 229});
press({key: 'Enter', isComposing: false, keyCode: 229});
const duringIme = saves;
press({key: 'Enter', isComposing: false, keyCode: 13});
console.log(JSON.stringify([duringIme, saves]));
""".replace("SCRIPT", script)
        proc = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), [0, 1])

    def test_control_the_old_form_ui_fails_the_check(self):
        old = '<form id="f"><button type="submit">Save</button></form>'
        with self.assertRaises(AssertionError):
            self.assertNotRegex(old, r"(?i)<form\b")
        with self.assertRaises(AssertionError):
            self.assertNotRegex(old, r"(?i)type=.?submit")


class DataRoot(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()
        self.dir = self.tmp.__enter__()
        _, self.ogs = load_plugin(self.dir)

    def tearDown(self):
        self.tmp.__exit__(None, None, None)

    def test_windows_portable_and_installed(self):
        cases = {
            r"D:\OrcaSlicer_portable\data_dir\orca_plugins\orca_git_sync.py": r"D:\OrcaSlicer_portable\data_dir",
            r"D:\Orca Slicer 2.5.3\data_dir\orca_plugins\orca_git_sync.py": r"D:\Orca Slicer 2.5.3\data_dir",
            r"C:\Users\me\AppData\Roaming\OrcaSlicer\orca_plugins\orca_git_sync.py": r"C:\Users\me\AppData\Roaming\OrcaSlicer",
            r"E:\config\Orca\data_dir\orca_plugins\_subscribed\42\orca_git_sync.py": r"E:\config\Orca\data_dir",
        }
        for file, root in cases.items():
            self.assertEqual(self.ogs.data_root(PureWindowsPath(file)), PureWindowsPath(root), file)

    def test_outside_orca_plugins_is_refused(self):
        with self.assertRaisesRegex(RuntimeError, "Plugins dialog"):
            self.ogs.data_root(PureWindowsPath(r"C:\Users\me\Downloads\orca_git_sync.py"))


class DeniedPart(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()
        self.dir = self.tmp.__enter__()
        _, self.ogs = load_plugin(self.dir)

    def tearDown(self):
        self.tmp.__exit__(None, None, None)

    def test_parts_orca_denies_below_the_data_dir(self):
        root = PureWindowsPath(r"D:\Orca\data_dir")
        for rel, part in (
            (r"user\config", "config"),
            (r"user\Certs\x", "Certs"),
            (r"user\presets.ini", "presets.ini"),
            (r"user\a.conf\b", "a.conf"),
            (r"user\SECRET", "SECRET"),
        ):
            self.assertEqual(self.ogs.denied_part(root / rel, root), part, rel)

    def test_parts_above_the_data_dir_and_lookalikes_pass(self):
        root = PureWindowsPath(r"C:\Users\me\config\Orca Portable\data_dir")
        for rel in (r"user\default", r"user\configs", r"orca_plugins\plugin_data\x\git-default\config.worktree"):
            self.assertEqual(self.ogs.denied_part(root / rel, root), "", rel)
        self.assertEqual(self.ogs.denied_part(PurePosixPath("/a/b"), PurePosixPath("/c")), "")

    def test_make_syncer_refuses_a_preset_folder_named_config(self):
        cap = self.ogs.GitSync()
        cap.config = fake_orca.config(repo_url="https://x/y.git", preset_folder="config")
        self.ogs.data_dir = lambda: Path(self.dir)
        with self.assertRaises(self.ogs.GitError) as e:
            cap.make_syncer()
        self.assertIn("'config'", str(e.exception))
        self.assertIn(str(Path(self.dir) / "user" / "config"), str(e.exception))

    def test_blocked_storage_does_not_blame_the_preset_folder(self):
        cap = self.ogs.GitSync()
        cap.config = fake_orca.config(repo_url="https://x/y.git", preset_folder="default")
        cap.storage_dir = Path(self.dir) / "orca_plugins" / "plugin_data" / "config"
        self.ogs.data_dir = lambda: Path(self.dir)
        with self.assertRaises(self.ogs.GitError) as e:
            cap.make_syncer()
        self.assertIn("plugin's own folder", str(e.exception))
        self.assertNotIn("Preset folder", str(e.exception))

    def test_control_make_syncer_accepts_a_plain_folder(self):
        cap = self.ogs.GitSync()
        cap.config = fake_orca.config(repo_url="https://x/y.git", preset_folder="default")
        self.ogs.data_dir = lambda: Path(self.dir)
        self.assertEqual(cap.make_syncer().work_tree, Path(self.dir) / "user" / "default")


class Settings(unittest.TestCase):
    def test_unreadable_config_names_the_problem(self):
        with tmpdir() as tmp:
            _, ogs = load_plugin(tmp)
            cap = ogs.GitSync()
            for bad in ("[1, 2]", "{not json", "null", "0", "false", '""', "[]"):
                cap.config = bad
                with self.assertRaisesRegex(ogs.GitError, "plugin config", msg=bad):
                    cap.settings()
            for empty in (None, "", "  \n"):
                cap.config = empty
                self.assertEqual(cap.settings(), ogs.DEFAULT_CONFIG, repr(empty))
            cap.config = json.dumps({"repo_url": "https://x/y.git"})
            self.assertEqual(cap.settings()["repo_url"], "https://x/y.git")


class SmallPipe(unittest.TestCase):
    # A Windows pipe holds about 4 KB, so stdin written before git starts blocks forever.
    def test_stdin_is_written_while_git_runs(self):
        with tmpdir() as tmp:
            isolate_home(tmp)
            fake_orca.install(tmp)
            import orca_git_sync as ogs

            tree = Path(tmp) / "tree"
            tree.mkdir()
            (Path(tmp) / "git").mkdir()
            s = ogs.Syncer(tree, Path(tmp) / "git", {"repo_url": "https://x.example/a.git"}, git="git")
            started, early = threading.Event(), []
            real_run, real_write = subprocess.run, os.write

            def run(*a, **kw):
                started.set()
                return real_run(*a, **kw)

            def write(fd, data):
                if not started.wait(5):
                    early.append(len(data))
                    raise BlockingIOError("pipe full")
                return real_write(fd, data)

            with mock.patch.object(ogs.subprocess, "run", run), mock.patch.object(ogs.os, "write", write):
                try:
                    s.run("init", stdin=b"x" * 8192)
                except BlockingIOError:
                    pass
            self.assertEqual(early, [], "stdin was written before git started")


if __name__ == "__main__":
    unittest.main()

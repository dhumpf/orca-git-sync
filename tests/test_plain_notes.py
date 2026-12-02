"""Orca Cloud gets the changelog section as plain sentences, no Markdown tables."""

import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "plain_notes.py")

SECTION = """Syncs work again in OrcaSlicer 2.5. Orca refuses any path with a part named `config`.

| | |
|---|---|
| Settings | go to `config.worktree` in the clone. Only git writes `config` now |
| Two Orca windows | a lock file `sync.lock` keeps two **Orca** instances apart. |

### Notes

* see the [README](https://example.com/readme)
"""


def plain(text):
    return subprocess.run([sys.executable, SCRIPT], input=text, capture_output=True, text=True)


class PlainNotesTest(unittest.TestCase):
    def test_table_rows_become_sentences(self):
        r = plain(SECTION)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(
            r.stdout,
            "Syncs work again in OrcaSlicer 2.5. Orca refuses any path with a part named config.\n\n"
            "Settings: go to config.worktree in the clone. Only git writes config now.\n\n"
            "Two Orca windows: a lock file sync.lock keeps two Orca instances apart.\n\n"
            "Notes\n\n"
            "See the README (https://example.com/readme).\n",
        )

    def test_no_markdown_left(self):
        r = plain(SECTION)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = r.stdout
        self.assertTrue(out.strip())
        for mark in ("|", "`", "**", "#", "---", "* "):
            with self.subTest(mark=mark):
                self.assertNotIn(mark, out)

    def test_stray_pipe_fails(self):
        r = plain("Use a | b in prose.\n")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("pipe", r.stderr)

    def test_empty_section_fails(self):
        r = plain("\n\n")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("empty changelog section", r.stderr)
        self.assertEqual(r.stdout, "")

    def test_every_changelog_section_converts(self):
        with open(os.path.join(ROOT, "CHANGELOG.md"), encoding="utf-8") as f:
            sections = f.read().split("\n## ")[1:]
        self.assertTrue(sections)
        for s in sections:
            with self.subTest(version=s.split("\n", 1)[0]):
                r = plain(s.split("\n", 1)[1])
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertNotIn("|", r.stdout)

    def test_make_release_writes_plain_notes(self):
        r = subprocess.run(["make", "-s", "-C", ROOT, "release"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(os.path.join(ROOT, "dist", "orcacloud-notes.md"), encoding="utf-8") as f:
            out = f.read()
        self.assertTrue(out.strip())
        self.assertNotIn("|", out)
        self.assertNotIn("`", out)


if __name__ == "__main__":
    unittest.main()

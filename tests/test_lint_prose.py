"""make lint-prose covers scripts/ and the workflows, proven on a seeded copy."""

import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FLOW = os.path.join(".github", "workflows", "publish-orcacloud.yml")
DASH = chr(0x2014)


def lint(tree):
    return subprocess.run(["make", "-s", "-C", tree, "lint-prose"], capture_output=True, text=True)


class LintProseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.tree = os.path.join(self.tmp, "t")
        shutil.copytree(ROOT, self.tree, ignore=shutil.ignore_patterns(".git", "dist", ".venv", "__pycache__"))

    def seed(self, rel, line):
        with open(os.path.join(self.tree, rel), "a", encoding="utf-8") as f:
            f.write(line + "\n")

    def test_clean_tree_passes(self):
        r = lint(self.tree)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_dash_in_script_fails(self):
        self.seed("scripts/plain_notes.py", f"# a {DASH} b")
        self.assertNotEqual(lint(self.tree).returncode, 0)

    def test_semicolon_in_script_fails(self):
        self.seed("scripts/plain_notes.py", "# a; b")
        self.assertNotEqual(lint(self.tree).returncode, 0)

    def test_dash_in_workflow_fails(self):
        self.seed(FLOW, f"# a {DASH} b")
        self.assertNotEqual(lint(self.tree).returncode, 0)

    def test_semicolon_in_workflow_comment_fails(self):
        self.seed(FLOW, "      # a; b")
        self.assertNotEqual(lint(self.tree).returncode, 0)

    def test_semicolon_in_workflow_shell_passes(self):
        self.seed(FLOW, "          if true; then :; fi")
        r = lint(self.tree)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()

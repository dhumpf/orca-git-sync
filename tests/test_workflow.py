"""The Orca Cloud publish step sends the plain notes file, never the raw release body."""

import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FLOW = os.path.join(ROOT, ".github", "workflows", "publish-orcacloud.yml")


def publish_step():
    with open(FLOW, encoding="utf-8") as f:
        text = f.read()
    m = re.search(r"- name: Publish release to OrcaCloud\n(.*?)(?=\n      - name: |\Z)", text, re.S)
    return m.group(1) if m else ""


class PublishWorkflowTest(unittest.TestCase):
    def test_step_found(self):
        self.assertIn("run: |", publish_step())

    def test_changelog_is_the_plain_notes_file(self):
        self.assertRegex(publish_step(), r"changelog=.*dist/orcacloud-notes\.md")

    def test_raw_release_body_is_not_used(self):
        step = publish_step()
        for old in (".release.body", "GITHUB_EVENT_PATH", "release-notes.md"):
            with self.subTest(old=old):
                self.assertNotIn(old, step)


if __name__ == "__main__":
    unittest.main()

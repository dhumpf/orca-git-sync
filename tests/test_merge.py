"""Merges with files outside the preset dirs, open merges and message size."""

import os
import subprocess
import unittest

import fake_orca
from helpers import (
    Mac,
    bare_repo,
    isolate_home,
    old_clone,
    preset,
    push_files,
    raw_git,
    remote_file,
    remote_files,
    remote_log,
    remote_message,
    tmpdir,
)


class MergeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()
        isolate_home(self.tmp.name)
        fake_orca.install(self.tmp.name)
        self.remote = bare_repo(self.tmp.name)
        self.a = Mac(self.tmp.name, "mac-a", self.remote)
        push_files(
            self.tmp.name,
            self.remote,
            {
                "notes.txt": "base\n",
                "filament/PLA.info": "base ids\n",
                "filament/PLA.json": preset("filament", "PLA", nozzle_temperature=["200"]),
                "process/Fine.json": preset("process", "Fine", layer_height="0.1"),
                "filament/PETG.json": preset("filament", "PETG", nozzle_temperature=["240"]),
            },
        )
        old_clone(self.a, self.remote)

    def tearDown(self):
        self.tmp.cleanup()

    def assertClean(self, result):
        self.assertEqual(result.error, "", result.error)

    def local_commit(self, files, delete=()):
        """An unpushed 0.3.1 commit, which synced every tracked file."""
        for rel, text in files.items():
            (self.a.presets / rel).write_text(text)
        for rel in delete:
            raw_git(self.a, "rm", "-q", rel)
        raw_git(self.a, "add", "-A", ".")
        raw_git(self.a, "commit", "-q", "-m", "0.3.1 sync")

    def assertSettled(self):
        """A second sync is a clean no-op."""
        log = remote_log(self.remote)
        r = self.a.sync()
        self.assertClean(r)
        self.assertEqual((r.committed, r.pulled, r.conflicts), ([], [], []))
        self.assertEqual(remote_log(self.remote), log)
        self.assertFalse((self.a.syncer.git_dir / "MERGE_HEAD").exists())

    def test_non_preset_conflicts_from_an_old_clone_take_the_remote(self):
        self.local_commit(
            {
                "notes.txt": "local\n",
                "filament/PLA.info": "local ids\n",
                "filament/PLA.json": preset("filament", "PLA", nozzle_temperature=["210"]),
            }
        )
        push_files(
            self.tmp.name,
            self.remote,
            {"notes.txt": "remote\n", "process/Fine.json": preset("process", "Fine", layer_height="0.12")},
            delete=["filament/PLA.info"],
        )
        r = self.a.sync()
        self.assertClean(r)
        self.assertTrue(r.pushed)
        self.assertEqual(r.conflicts, [])
        self.assertEqual(remote_file(self.remote, "notes.txt"), "remote\n")
        self.assertNotIn("filament/PLA.info", remote_files(self.remote))
        self.assertIn('"210"', remote_file(self.remote, "filament/PLA.json"))
        self.assertEqual(self.a.read("process", "Fine")["layer_height"], "0.12")
        self.assertFalse((self.a.presets / "notes.txt").exists())
        self.assertFalse((self.a.presets / "filament" / "PLA.info").exists())
        self.assertSettled()

        push_files(self.tmp.name, self.remote, {"notes.txt": "remote again\n"})
        self.assertClean(self.a.sync())
        self.assertFalse((self.a.presets / "notes.txt").exists())
        self.assertSettled()

    def test_non_preset_changed_on_both_sides_takes_the_remote(self):
        self.local_commit({"notes.txt": "local\n"})
        push_files(self.tmp.name, self.remote, {"notes.txt": "remote\n"})
        r = self.a.sync()
        self.assertClean(r)
        self.assertEqual(remote_file(self.remote, "notes.txt"), "remote\n")
        self.assertFalse((self.a.presets / "notes.txt").exists())
        self.assertSettled()

    def test_non_preset_deleted_locally_and_changed_remotely(self):
        self.local_commit({}, delete=["notes.txt"])
        push_files(self.tmp.name, self.remote, {"notes.txt": "remote\n"})
        r = self.a.sync()
        self.assertClean(r)
        self.assertEqual(remote_file(self.remote, "notes.txt"), "remote\n")
        self.assertFalse((self.a.presets / "notes.txt").exists())
        self.assertSettled()

    def test_preset_and_non_preset_conflict_in_one_merge(self):
        self.local_commit(
            {"notes.txt": "local\n", "filament/PETG.json": preset("filament", "PETG", nozzle_temperature=["235"])}
        )
        push_files(
            self.tmp.name,
            self.remote,
            {"filament/PETG.json": preset("filament", "PETG", nozzle_temperature=["245"])},
            delete=["notes.txt"],
        )
        r = self.a.sync()
        self.assertClean(r)
        self.assertEqual(len(r.conflicts), 1)
        path, copy = r.conflicts[0]
        self.assertEqual(path, "filament/PETG.json")
        self.assertRegex(copy, r"^filament/PETG \(git conflict \d{4}-\d\d-\d\d \d{4}\)\.json$")
        self.assertEqual(self.a.read("filament", "PETG")["nozzle_temperature"], ["235"])
        self.assertIn('"245"', (self.a.presets / copy).read_text())
        self.assertIn(copy, remote_files(self.remote))
        self.assertNotIn("notes.txt", remote_files(self.remote))
        self.assertFalse((self.a.presets / "notes.txt").exists())
        self.assertSettled()

    def open_merge(self):
        """The state a crash, or a 0.3.2 run that stopped at the merge commit, leaves behind."""
        self.local_commit(
            {
                "filament/PLA.info": "local ids\n",
                "filament/PETG.json": preset("filament", "PETG", nozzle_temperature=["235"]),
            }
        )
        push_files(
            self.tmp.name,
            self.remote,
            {"filament/PETG.json": preset("filament", "PETG", nozzle_temperature=["245"])},
            delete=["filament/PLA.info"],
        )
        s = self.a.syncer
        s.ensure_repo()
        s.fetch()
        s.run("merge", check=False)
        self.assertTrue((s.git_dir / "MERGE_HEAD").exists())

    def test_open_merge_is_finished_on_the_next_sync(self):
        self.open_merge()
        self.a.save("process", "Saved meanwhile", layer_height="0.3")
        r = self.a.sync()
        self.assertClean(r)
        self.assertTrue(r.pushed)
        self.assertIn("process/Saved meanwhile.json", remote_files(self.remote))
        self.assertEqual([p for p, _ in r.conflicts], ["filament/PETG.json"])
        self.assertNotIn("filament/PLA.info", remote_files(self.remote))
        self.assertEqual(self.a.read("filament", "PETG")["nozzle_temperature"], ["235"])
        self.assertEqual(len(self.a.files("filament")), 3)
        self.assertSettled()

    def test_open_merge_after_conflict_copies_gets_no_second_copy(self):
        self.open_merge()
        s = self.a.syncer
        theirs = remote_file(self.remote, "filament/PETG.json").encode()
        s.write_copy("filament/PETG.json", theirs)
        s.stage()
        r = self.a.sync()
        self.assertClean(r)
        self.assertEqual(r.conflicts, [])
        self.assertEqual(len(self.a.files("filament")), 3, self.a.files("filament"))
        self.assertSettled()

    def test_resume_keeps_a_preset_saved_while_the_merge_was_open(self):
        self.open_merge()
        self.a.save("filament", "PETG", nozzle_temperature=["250"])
        r = self.a.sync()
        self.assertClean(r)
        self.assertTrue(r.pushed)
        self.assertEqual(self.a.read("filament", "PETG")["nozzle_temperature"], ["250"])
        self.assertIn('"250"', remote_file(self.remote, "filament/PETG.json"))
        [(path, copy)] = r.conflicts
        self.assertEqual(path, "filament/PETG.json")
        self.assertIn('"245"', (self.a.presets / copy).read_text())
        self.assertIn('"245"', remote_file(self.remote, copy))
        self.assertSettled()

    def test_resume_keeps_a_save_of_the_merge_result_in_other_line_ends(self):
        fill = {f"k{i}": str(i) for i in range(8)}
        self.local_commit({"filament/PETG.json": preset("filament", "PETG", a="0", **fill, z="0")})
        push_files(self.tmp.name, self.remote, {"filament/PETG.json": preset("filament", "PETG", a="0", **fill, z="0")})
        raw_git(self.a, "fetch", "-q", str(self.remote), "+refs/heads/main:refs/ogs/remote")
        raw_git(self.a, "merge", "-q", "refs/ogs/remote")
        self.local_commit(
            {"filament/PLA.info": "local ids\n", "filament/PETG.json": preset("filament", "PETG", a="1", **fill, z="0")}
        )
        push_files(
            self.tmp.name,
            self.remote,
            {"filament/PETG.json": preset("filament", "PETG", a="2", **fill, z="9")},
            delete=["filament/PLA.info"],
        )
        s = self.a.syncer
        s.ensure_repo()
        s.fetch()
        s.run("merge", check=False)
        self.assertTrue((s.git_dir / "MERGE_HEAD").exists())
        target = self.a.presets / "filament" / "PETG.json"
        merged = target.read_bytes()
        # Orca saves the merged settings on purpose, with the other line ends than git wrote.
        lf = merged.replace(b"\r\n", b"\n")
        target.write_bytes(lf.replace(b"\n", b"\r\n") if merged == lf else lf)
        self.assertClean(self.a.sync())
        self.assertEqual((self.a.read("filament", "PETG")["a"], self.a.read("filament", "PETG")["z"]), ("1", "9"))

    def test_resume_survives_git_failing_to_read_back_a_preset(self):
        fill = {f"k{i}": str(i) for i in range(8)}
        self.local_commit({"filament/PETG.json": preset("filament", "PETG", a="0", **fill, z="0")})
        push_files(self.tmp.name, self.remote, {"filament/PETG.json": preset("filament", "PETG", a="0", **fill, z="0")})
        raw_git(self.a, "fetch", "-q", str(self.remote), "+refs/heads/main:refs/ogs/remote")
        raw_git(self.a, "merge", "-q", "refs/ogs/remote")
        self.local_commit(
            {"filament/PLA.info": "local ids\n", "filament/PETG.json": preset("filament", "PETG", a="1", **fill, z="0")}
        )
        push_files(
            self.tmp.name,
            self.remote,
            {"filament/PETG.json": preset("filament", "PETG", a="2", **fill, z="9")},
            delete=["filament/PLA.info"],
        )
        s = self.a.syncer
        s.ensure_repo()
        s.fetch()
        s.run("merge", check=False)
        self.assertTrue((s.git_dir / "MERGE_HEAD").exists())
        target = self.a.presets / "filament" / "PETG.json"
        merged = target.read_bytes()
        # Orca saves the merged settings on purpose, with the other line ends than git wrote.
        lf = merged.replace(b"\r\n", b"\n")
        target.write_bytes(lf.replace(b"\n", b"\r\n") if merged == lf else lf)
        real = s.run

        def broken(name, *a, **kw):
            if name == "cat_worktree":
                import orca_git_sync as ogs

                raise ogs.GitError("filter failed")
            return real(name, *a, **kw)

        s.run = broken
        self.assertClean(self.a.sync())
        self.assertEqual((self.a.read("filament", "PETG")["a"], self.a.read("filament", "PETG")["z"]), ("1", "9"))

    def test_resume_keeps_a_preset_when_git_cannot_list_the_index(self):
        self.open_merge()
        self.a.save("filament", "PETG", nozzle_temperature=["250"])
        s = self.a.syncer
        real = s.run

        def broken(name, *a, **kw):
            if name == "oids":
                import orca_git_sync as ogs

                raise ogs.GitError("index lookup failed")
            return real(name, *a, **kw)

        s.run = broken
        self.assertClean(self.a.sync())
        self.assertEqual(self.a.read("filament", "PETG")["nozzle_temperature"], ["250"])

    def test_resume_keeps_a_preset_saved_during_the_read_back(self):
        self.open_merge()
        s = self.a.syncer
        real = s.written

        def save_meanwhile(paths):
            out = real(paths)
            self.a.save("filament", "PETG", nozzle_temperature=["250"])
            return out

        s.written = save_meanwhile
        r = self.a.sync()
        self.assertClean(r)
        self.assertEqual(self.a.read("filament", "PETG")["nozzle_temperature"], ["250"])
        [(path, copy)] = r.conflicts
        self.assertEqual(path, "filament/PETG.json")
        self.assertIn('"245"', (self.a.presets / copy).read_text())

    def test_a_backup_beside_an_existing_file_that_is_not_a_preset_stays(self):
        aside = self.a.presets / "notes.txt.ogs-aside"
        aside.write_text("base\n")
        self.assertClean(self.a.sync())
        self.assertEqual(aside.read_text(), "base\n")

    def test_resume_after_a_crash_before_the_write_keeps_your_version(self):
        fill = {f"k{i}": str(i) for i in range(8)}
        self.local_commit({"filament/PETG.json": preset("filament", "PETG", a="0", **fill, z="0")})
        push_files(self.tmp.name, self.remote, {"filament/PETG.json": preset("filament", "PETG", a="0", **fill, z="0")})
        raw_git(self.a, "fetch", "-q", str(self.remote), "+refs/heads/main:refs/ogs/remote")
        raw_git(self.a, "merge", "-q", "refs/ogs/remote")
        self.local_commit(
            {"filament/PLA.info": "local ids\n", "filament/PETG.json": preset("filament", "PETG", a="1", **fill, z="0")}
        )
        push_files(
            self.tmp.name,
            self.remote,
            {"filament/PETG.json": preset("filament", "PETG", a="2", **fill, z="9")},
            delete=["filament/PLA.info"],
        )
        s = self.a.syncer
        s.ensure_repo()
        s.fetch()
        s.run("merge", check=False)
        self.assertTrue((s.git_dir / "MERGE_HEAD").exists())
        self.assertEqual((self.a.read("filament", "PETG")["a"], self.a.read("filament", "PETG")["z"]), ("1", "9"))
        r = self.a.sync()
        self.assertClean(r)
        self.assertEqual((self.a.read("filament", "PETG")["a"], self.a.read("filament", "PETG")["z"]), ("1", "0"))
        [(_, copy)] = r.conflicts
        self.assertIn('"z": "9"', (self.a.presets / copy).read_text())
        self.assertSettled()

    def test_resume_with_a_preset_deleted_on_one_side(self):
        base = preset("process", "Fine Draft", layer_height="0.2")
        self.local_commit({"process/Fine Draft.json": base})
        push_files(self.tmp.name, self.remote, {"process/Fine Draft.json": base})
        raw_git(self.a, "fetch", "-q", str(self.remote), "+refs/heads/main:refs/ogs/remote")
        raw_git(self.a, "merge", "-q", "refs/ogs/remote")
        self.local_commit({"process/Fine Draft.json": preset("process", "Fine Draft", layer_height="0.24")})
        push_files(self.tmp.name, self.remote, {}, delete=["process/Fine Draft.json"])
        s = self.a.syncer
        s.ensure_repo()
        s.fetch()
        s.run("merge", check=False)
        self.assertTrue((s.git_dir / "MERGE_HEAD").exists())
        r = self.a.sync()
        self.assertClean(r)
        self.assertEqual(r.conflicts, [("process/Fine Draft.json", None)])
        self.assertEqual(self.a.read("process", "Fine Draft")["layer_height"], "0.24")
        self.assertIn('"0.24"', remote_file(self.remote, "process/Fine Draft.json"))
        self.assertSettled()

    def test_resume_keeps_a_delete_made_while_the_merge_was_open(self):
        base = preset("process", "Fine Draft", layer_height="0.2")
        self.local_commit({"process/Fine Draft.json": base})
        push_files(self.tmp.name, self.remote, {"process/Fine Draft.json": base})
        raw_git(self.a, "fetch", "-q", str(self.remote), "+refs/heads/main:refs/ogs/remote")
        raw_git(self.a, "merge", "-q", "refs/ogs/remote")
        self.local_commit({"process/Fine Draft.json": preset("process", "Fine Draft", layer_height="0.24")})
        push_files(self.tmp.name, self.remote, {}, delete=["process/Fine Draft.json"])
        s = self.a.syncer
        s.ensure_repo()
        s.fetch()
        s.run("merge", check=False)
        self.assertTrue((s.git_dir / "MERGE_HEAD").exists())
        (self.a.presets / "process" / "Fine Draft.json").unlink()
        r = self.a.sync()
        self.assertClean(r)
        self.assertEqual(r.conflicts, [])
        self.assertFalse((self.a.presets / "process" / "Fine Draft.json").exists())
        self.assertNotIn("process/Fine Draft.json", remote_files(self.remote))
        self.assertTrue(any(line.endswith(" presets: merge") for line in remote_log(self.remote)))
        self.assertFalse(any("kept both" in line for line in remote_log(self.remote)))
        self.assertSettled()

    def open_merge_on_a_both_edit(self):
        """Both machines edited P and another preset stopped the merge. The user then deleted P."""
        base = preset("process", "Fine Draft", layer_height="0.2")
        p = preset("process", "P", layer_height="0.1")
        self.local_commit({"process/Fine Draft.json": base, "process/P.json": p})
        push_files(self.tmp.name, self.remote, {"process/Fine Draft.json": base, "process/P.json": p})
        raw_git(self.a, "fetch", "-q", str(self.remote), "+refs/heads/main:refs/ogs/remote")
        raw_git(self.a, "merge", "-q", "refs/ogs/remote")
        self.local_commit(
            {
                "process/Fine Draft.json": preset("process", "Fine Draft", layer_height="0.24"),
                "process/P.json": preset("process", "P", layer_height="0.3"),
            }
        )
        push_files(
            self.tmp.name,
            self.remote,
            {"process/P.json": preset("process", "P", layer_height="0.4")},
            delete=["process/Fine Draft.json"],
        )
        s = self.a.syncer
        s.ensure_repo()
        s.fetch()
        s.run("merge", check=False)
        self.assertTrue((s.git_dir / "MERGE_HEAD").exists())
        (self.a.presets / "process" / "P.json").unlink()

    def assertBothEditDeleteKept(self, r):
        self.assertClean(r)
        [(path, copy)] = r.deleted
        self.assertEqual(path, "process/P.json")
        self.assertFalse((self.a.presets / path).exists())
        self.assertIn('"0.4"', (self.a.presets / copy).read_text())
        self.assertNotIn(path, remote_files(self.remote))
        self.assertSettled()

    def test_resume_keeps_a_delete_of_a_preset_both_edited(self):
        self.open_merge_on_a_both_edit()
        self.assertBothEditDeleteKept(self.a.sync())

    def test_resume_keeps_a_delete_staged_before_a_failed_commit(self):
        import orca_git_sync as ogs

        self.open_merge_on_a_both_edit()
        s = self.a.syncer
        run = s.run

        def fail_commit(name, *args, **kwargs):
            if name == "commit":
                raise ogs.GitError("commit stopped")
            return run(name, *args, **kwargs)

        s.run = fail_commit
        self.assertIn("commit stopped", self.a.sync().error)
        s.run = run
        self.assertBothEditDeleteKept(self.a.sync())
        self.assertFalse((s.git_dir / ogs.MERGE_DELETES).exists())

    def test_a_preset_saved_again_after_a_failed_commit_is_kept(self):
        import orca_git_sync as ogs

        self.open_merge_on_a_both_edit()
        s = self.a.syncer
        run = s.run

        def fail_commit(name, *args, **kwargs):
            if name == "commit":
                raise ogs.GitError("commit stopped")
            return run(name, *args, **kwargs)

        s.run = fail_commit
        self.assertIn("commit stopped", self.a.sync().error)
        s.run = run
        (self.a.presets / "process" / "P.json").write_text(preset("process", "P", layer_height="0.5"))
        r = self.a.sync()
        self.assertClean(r)
        self.assertEqual(r.deleted, [])
        self.assertIn('"0.5"', remote_file(self.remote, "process/P.json"))
        merged = subprocess.run(
            ["git", "--git-dir", str(self.remote), "show", "main^{/presets: merge}:process/P.json"],
            capture_output=True,
            text=True,
        )
        self.assertIn('"0.5"', merged.stdout, merged.stderr)
        self.assertSettled()

    def test_an_edited_copy_is_not_named_as_the_remote_version(self):
        self.open_merge_on_a_repo_edit()
        s = self.a.syncer
        stale = s.write_copy("filament/PETG.json", preset("filament", "PETG", nozzle_temperature=["1"]).encode())
        r = self.a.sync()
        [(_, copy)] = r.deleted
        self.assertNotEqual(copy, stale)
        self.assertIn('"245"', (self.a.presets / copy).read_text())

    def test_resume_brings_back_a_preset_git_never_wrote(self):
        """Control: a missing preset the index does not hold as a conflict is the merge's to write."""
        base = preset("process", "Fine Draft", layer_height="0.2")
        self.local_commit({"process/Fine Draft.json": base})
        push_files(self.tmp.name, self.remote, {"process/Fine Draft.json": base})
        raw_git(self.a, "fetch", "-q", str(self.remote), "+refs/heads/main:refs/ogs/remote")
        raw_git(self.a, "merge", "-q", "refs/ogs/remote")
        self.local_commit({"process/Fine Draft.json": preset("process", "Fine Draft", layer_height="0.24")})
        push_files(self.tmp.name, self.remote, {}, delete=["process/Fine Draft.json"])
        s = self.a.syncer
        s.ensure_repo()
        s.fetch()
        s.run("merge", check=False)
        (self.a.presets / "process" / "Fine Draft.json").unlink()
        raw_git(self.a, "rm", "-q", "--cached", "process/Fine Draft.json")
        r = self.a.sync()
        self.assertClean(r)
        self.assertEqual(self.a.read("process", "Fine Draft")["layer_height"], "0.24")
        self.assertIn('"0.24"', remote_file(self.remote, "process/Fine Draft.json"))
        self.assertSettled()

    def open_merge_on_a_repo_edit(self):
        """This machine deleted PETG, the repo edited it, the merge stopped and the user deleted it again."""
        self.local_commit({"filament/PLA.info": "local ids\n"}, delete=["filament/PETG.json"])
        push_files(
            self.tmp.name,
            self.remote,
            {"filament/PETG.json": preset("filament", "PETG", nozzle_temperature=["245"])},
            delete=["filament/PLA.info"],
        )
        s = self.a.syncer
        s.ensure_repo()
        s.fetch()
        s.run("merge", check=False)
        self.assertTrue((s.git_dir / "MERGE_HEAD").exists())
        (self.a.presets / "filament" / "PETG.json").unlink()

    def assertDeleteKept(self, r, copy):
        import orca_git_sync as ogs

        path = "filament/PETG.json"
        self.assertClean(r)
        self.assertEqual(r.conflicts, [])
        self.assertEqual(r.deleted, [(path, copy)])
        self.assertFalse((self.a.presets / path).exists())
        self.assertIn('"245"', (self.a.presets / copy).read_text())
        self.assertEqual([f for f in self.a.files("filament") if "PETG" in f], [copy.split("/")[1]])
        self.assertNotIn("both versions", r.summary())
        stem = copy.split("/")[1][: -len(".json")]
        self.assertTrue(
            ogs.GitSync.message(r, False).endswith(
                f"1 deleted here, the other machine's version kept, pushed. Deleted here, the other"
                f" machine's version kept as: {stem}. Delete it if you do not need it"
            ),
            ogs.GitSync.message(r, False),
        )
        files = remote_files(self.remote)
        self.assertNotIn(path, files)
        self.assertIn(copy, files)
        self.assertIn(f"- {path}: deleted here, remote version in {copy}", remote_message(self.remote))
        self.assertSettled()

    def test_resume_keeps_a_second_delete_of_a_repo_edit(self):
        self.open_merge_on_a_repo_edit()
        r = self.a.sync()
        [(_, copy)] = r.deleted
        self.assertDeleteKept(r, copy)

    def test_resume_names_the_copy_an_earlier_resume_wrote(self):
        self.open_merge_on_a_repo_edit()
        s = self.a.syncer
        copy = s.write_copy("filament/PETG.json", remote_file(self.remote, "filament/PETG.json").encode())
        self.assertDeleteKept(self.a.sync(), copy)

    def test_resume_writes_a_copy_even_with_an_older_one(self):
        old = "filament/PETG (git conflict 2026-11-01 1200).json"
        self.local_commit({old: preset("filament", "PETG (git conflict 2026-11-01 1200)", nozzle_temperature=["220"])})
        self.open_merge()
        r = self.a.sync()
        self.assertClean(r)
        [(path, copy)] = r.conflicts
        self.assertNotEqual(copy, old)
        self.assertIn('"245"', (self.a.presets / copy).read_text())
        self.assertIn('"220"', (self.a.presets / old).read_text())
        self.assertIn(copy, remote_files(self.remote))
        self.assertSettled()

    def assertAsideGone(self):
        self.assertEqual([p.name for p in self.a.presets.rglob("*.ogs-aside")], [])

    def test_edited_leftover_changed_remotely_does_not_block_sync(self):
        (self.a.presets / "notes.txt").write_text("my notes\n")
        self.a.save("process", "Mine", layer_height="0.2")
        push_files(
            self.tmp.name,
            self.remote,
            {"notes.txt": "remote\n", "filament/PLA.json": preset("filament", "PLA", nozzle_temperature=["205"])},
        )
        r = self.a.sync()
        self.assertClean(r)
        self.assertTrue(r.pushed)
        self.assertEqual((self.a.presets / "notes.txt").read_text(), "my notes\n")
        self.assertEqual(remote_file(self.remote, "notes.txt"), "remote\n")
        self.assertIn("process/Mine.json", remote_files(self.remote))
        self.assertEqual(self.a.read("filament", "PLA")["nozzle_temperature"], ["205"])
        self.assertFalse((self.a.presets / "filament" / "PLA.info").exists(), "clean leftover stayed")
        self.assertAsideGone()
        self.assertSettled()
        self.assertTrue(raw_git(self.a, "ls-files", "-t", "notes.txt").startswith("S "))

        push_files(self.tmp.name, self.remote, {"notes.txt": "remote again\n"})
        self.assertClean(self.a.sync())
        self.assertEqual((self.a.presets / "notes.txt").read_text(), "my notes\n")
        self.assertEqual(remote_file(self.remote, "notes.txt"), "remote again\n")
        self.assertSettled()

    def test_edited_info_changed_remotely_stays_yours(self):
        info = self.a.presets / "filament" / "PLA.info"
        info.write_text("orca ids\n")
        push_files(self.tmp.name, self.remote, {"filament/PLA.info": "other ids\n"})
        self.a.save("process", "Mine", layer_height="0.2")
        r = self.a.sync()
        self.assertClean(r)
        self.assertTrue(r.pushed)
        self.assertEqual(info.read_text(), "orca ids\n")
        self.assertEqual(remote_file(self.remote, "filament/PLA.info"), "other ids\n")
        self.assertIn("process/Mine.json", remote_files(self.remote))
        self.assertAsideGone()
        self.assertSettled()

    def test_edited_info_deleted_remotely_stays_yours(self):
        info = self.a.presets / "filament" / "PLA.info"
        info.write_text("orca ids\n")
        push_files(
            self.tmp.name,
            self.remote,
            {"process/Fine.json": preset("process", "Fine", layer_height="0.12")},
            delete=["filament/PLA.info"],
        )
        self.a.save("process", "Mine", layer_height="0.2")
        r = self.a.sync()
        self.assertClean(r)
        self.assertTrue(r.pushed)
        self.assertEqual(info.read_text(), "orca ids\n")
        self.assertTrue((self.a.presets / "filament" / "PLA.json").exists(), "lone .info")
        self.assertNotIn("filament/PLA.info", remote_files(self.remote))
        self.assertIn("process/Mine.json", remote_files(self.remote))
        self.assertEqual(self.a.read("process", "Fine")["layer_height"], "0.12")
        self.assertAsideGone()
        self.assertSettled()
        self.a.save("process", "Mine", layer_height="0.24")
        self.assertClean(self.a.sync())
        self.assertNotIn("filament/PLA.info", remote_files(self.remote))
        self.assertEqual(info.read_text(), "orca ids\n")

    def test_a_file_set_aside_by_a_crash_is_put_back(self):
        notes = self.a.presets / "notes.txt"
        notes.rename(self.a.presets / "notes.txt.ogs-aside")
        info = self.a.presets / "filament" / "PLA.info"
        (self.a.presets / "filament" / "PLA.info.ogs-aside").write_text("older ids\n")
        self.a.syncer.settings["repo_url"] = self.tmp.name + "/gone.git"
        self.assertTrue(self.a.sync().offline)
        self.assertEqual(notes.read_text(), "base\n")
        self.assertEqual(info.read_text(), "base ids\n")
        self.assertEqual((self.a.presets / "filament" / "PLA.info.ogs-aside").read_text(), "older ids\n")


class MergeAutocrlfTest(MergeTest):
    """The merge tests again with Git for Windows' default line end conversion."""

    AUTOCRLF = "true"

    def setUp(self):
        for key, value in (
            ("GIT_CONFIG_COUNT", "1"),
            ("GIT_CONFIG_KEY_0", "core.autocrlf"),
            ("GIT_CONFIG_VALUE_0", self.AUTOCRLF),
        ):
            self.addCleanup(self.restore_env, key, os.environ.get(key))
            os.environ[key] = value
        super().setUp()

    @staticmethod
    def restore_env(key, value):
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value

    def test_resume_takes_the_repo_edit_of_a_local_delete_without_a_copy(self):
        self.local_commit({"filament/PLA.info": "local ids\n"}, delete=["filament/PETG.json"])
        push_files(
            self.tmp.name,
            self.remote,
            {"filament/PETG.json": preset("filament", "PETG", nozzle_temperature=["245"])},
            delete=["filament/PLA.info"],
        )
        s = self.a.syncer
        s.ensure_repo()
        s.fetch()
        s.run("merge", check=False)
        self.assertTrue((s.git_dir / "MERGE_HEAD").exists())
        self.assertClean(self.a.sync())
        self.assertEqual(self.a.read("filament", "PETG")["nozzle_temperature"], ["245"])
        self.assertEqual([f for f in self.a.files("filament") if "git conflict" in f], [])


class MergeNoAutocrlfTest(MergeAutocrlfTest):
    """And with conversion off, which a Windows runner does not set on its own."""

    AUTOCRLF = "false"


class MessageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()
        isolate_home(self.tmp.name)
        fake_orca.install(self.tmp.name)
        self.remote = bare_repo(self.tmp.name)
        self.a = Mac(self.tmp.name, "mac-a", self.remote)
        self.b = Mac(self.tmp.name, "mac-b", self.remote, user_id="other-id")

    def tearDown(self):
        self.tmp.cleanup()

    def last_message_bytes(self):
        out = subprocess.run(
            ["git", "--git-dir", str(self.remote), "log", "-1", "--format=%B", "main"], capture_output=True
        ).stdout
        out.decode("utf-8")
        return len(out)

    def test_many_long_unicode_names_stay_under_the_stdin_cap(self):
        import orca_git_sync as ogs

        for i in range(300):
            self.a.save("process", f"{i:03d} " + "Ünïcødé " * 20, layer_height="0.2")
        r = self.a.sync()
        self.assertEqual(r.error, "", r.error)
        self.assertEqual(len(r.committed), 300)
        self.assertLess(self.last_message_bytes(), ogs.MSG_BYTES + 64)

    def test_many_conflicts_stay_under_the_stdin_cap(self):
        import orca_git_sync as ogs

        names = [f"{i:03d} " + "Ünïcødé " * 16 for i in range(120)]
        for n in names:
            self.a.save("filament", n, nozzle_temperature=["200"])
            self.b.save("filament", n, nozzle_temperature=["210"])
        self.assertEqual(self.a.sync().error, "")
        r = self.b.sync()
        self.assertEqual(r.error, "", r.error)
        self.assertEqual(len(r.conflicts), 120)
        self.assertTrue(r.pushed)
        self.assertLess(self.last_message_bytes(), ogs.MSG_BYTES + 64)

    def test_over_long_name_is_cut_on_a_character_boundary(self):
        import orca_git_sync as ogs

        name = "process/" + "€" * 4000 + ".json"
        msg = ogs.commit_message("presets: 1 change(s)", [f"- {name}"])
        text = msg.decode("utf-8")
        self.assertLessEqual(len(msg), ogs.MSG_BYTES)
        line = text.splitlines()[2]
        self.assertLessEqual(len(line.encode()), ogs.LINE_BYTES)
        self.assertTrue(line.endswith("€"), line[-5:])
        self.assertGreater(len(line.encode()), ogs.LINE_BYTES - 3)


if __name__ == "__main__":
    unittest.main()

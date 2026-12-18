"""Presets in subfolders, such as filament/base/, synced only with include_subdirs on."""

import os
import unittest
from pathlib import Path

import fake_orca
from helpers import Mac, bare_repo, isolate_home, preset, push_files, remote_file, remote_files, rmtree, tmpdir


class SubdirsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()
        isolate_home(self.tmp.name)
        fake_orca.install(self.tmp.name)
        self.remote = bare_repo(self.tmp.name)
        self.a = Mac(self.tmp.name, "mac-a", self.remote, include_subdirs=True)
        self.b = Mac(self.tmp.name, "mac-b", self.remote, user_id="other-id", include_subdirs=True)

    def tearDown(self):
        self.tmp.cleanup()

    def assertClean(self, result):
        self.assertEqual(result.error, "", result.error)

    @staticmethod
    def switch(mac, on):
        mac.syncer.settings["include_subdirs"] = on
        mac.syncer.subdirs = on

    def base(self, mac, name, **values):
        path = mac.presets / "filament" / "base" / f"{name}.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(preset("filament", name, **values))
        return path

    def test_is_preset_takes_subfolders_only_when_asked(self):
        import orca_git_sync as ogs

        for path in ("filament/base/x.json", "process/a/b/x.json"):
            self.assertFalse(ogs.is_preset(path), path)
            self.assertTrue(ogs.is_preset(path, subdirs=True), path)
        for path in ("filament/a.json/b.json", "filament/../x.json", "filament//x.json", "filament/base/x.info"):
            self.assertFalse(ogs.is_preset(path, subdirs=True), path)

    def test_the_message_names_a_copy_with_its_subfolder(self):
        import orca_git_sync as ogs

        r = ogs.SyncResult()
        r.deleted = [("filament/base/A.json", "filament/base/A (git conflict x).json"), ("filament/B.json", None)]
        text = ogs.GitSync.message(r, False)
        self.assertIn("2 deleted here, the other machine's version kept for 1.", text)
        self.assertTrue(text.endswith("kept as: base/A (git conflict x). Delete it if you do not need it"), text)

    def test_a_subfolder_preset_goes_both_ways(self):
        self.base(self.a, "My PLA", nozzle_temperature=["205"])
        (self.a.presets / "filament" / "base" / "My PLA.info").write_text("ids\n")
        r = self.a.sync()
        self.assertClean(r)
        self.assertEqual(r.committed, ["filament/base/My PLA.json"])
        self.assertEqual(remote_files(self.remote), ["filament/base/My PLA.json"])
        r = self.b.sync()
        self.assertClean(r)
        self.assertEqual(r.pulled, ["filament/base/My PLA.json"])
        self.base(self.b, "My PLA", nozzle_temperature=["210"])
        self.assertClean(self.b.sync())
        self.assertClean(self.a.sync())
        self.assertIn('"210"', (self.a.presets / "filament" / "base" / "My PLA.json").read_text())

    def test_the_pull_writes_only_subfolder_json(self):
        push_files(
            self.tmp.name,
            self.remote,
            {
                "filament/base/A.json": "{}\n",
                "filament/base/A.info": "ids\n",
                "filament/base/old.json/x.json": "{}\n",
                "filament/base/old.json/notes.txt": "x\n",
                "process/deep/er/B.json": "{}\n",
            },
        )
        r = self.a.sync()
        self.assertClean(r)
        self.assertEqual(r.pulled, ["filament/base/A.json", "process/deep/er/B.json"])
        on_disk = sorted(p.relative_to(self.a.presets).as_posix() for p in self.a.presets.rglob("*") if p.is_file())
        self.assertEqual(on_disk, ["filament/base/A.json", "process/deep/er/B.json"])

    def test_off_by_default_ignores_subfolders(self):
        plain = Mac(self.tmp.name, "mac-c", self.remote, user_id="third")
        self.base(plain, "Local", nozzle_temperature=["200"])
        plain.save("filament", "Top", nozzle_temperature=["200"])
        self.assertClean(plain.sync())
        self.assertEqual(remote_files(self.remote), ["filament/Top.json"])

    def test_turning_it_on_checks_out_and_stages_what_the_repo_has(self):
        self.switch(self.b, False)
        self.base(self.a, "Shared", nozzle_temperature=["200"])
        self.assertClean(self.a.sync())
        self.assertClean(self.b.sync())
        shared = self.b.presets / "filament" / "base" / "Shared.json"
        self.assertFalse(shared.exists())
        self.switch(self.b, True)
        r = self.b.sync()
        self.assertClean(r)
        self.assertTrue(shared.is_file())
        self.base(self.b, "Shared", nozzle_temperature=["215"])
        r = self.b.sync()
        self.assertClean(r)
        self.assertEqual(r.committed, ["filament/base/Shared.json"])
        self.assertIn('"215"', remote_file(self.remote, "filament/base/Shared.json"))

    def test_turning_it_on_keeps_a_local_file_as_the_copy(self):
        self.switch(self.b, False)
        self.base(self.a, "Shared", nozzle_temperature=["200"])
        self.assertClean(self.a.sync())
        self.assertClean(self.b.sync())
        mine = self.base(self.b, "Shared", nozzle_temperature=["230"])
        self.switch(self.b, True)
        r = self.b.sync()
        self.assertClean(r)
        self.assertIn('"200"', mine.read_text())
        (path, copy), *_ = r.conflicts
        self.assertEqual(path, "filament/base/Shared.json")
        self.assertIn('"230"', remote_file(self.remote, copy))
        self.assertIn('"200"', remote_file(self.remote, "filament/base/Shared.json"))

    def test_turning_it_off_keeps_it_on_for_the_clone(self):
        kept = self.base(self.a, "Kept", nozzle_temperature=["200"])
        self.assertClean(self.a.sync())
        self.assertClean(self.b.sync())
        self.switch(self.a, False)
        self.base(self.b, "Kept", nozzle_temperature=["250"])
        self.base(self.b, "New", nozzle_temperature=["1"])
        self.assertClean(self.b.sync())
        self.base(self.a, "New", nozzle_temperature=["2"])
        r = self.a.sync()
        self.assertClean(r)
        self.assertTrue(r.sticky)
        self.assertIn("stays on for this clone", r.summary())
        self.assertIn('"250"', kept.read_text())
        # Both added New: the local one stays and the repo version is kept as a copy.
        self.assertEqual([p for p, _ in r.conflicts], ["filament/base/New.json"])
        self.assertIn('"2"', (self.a.presets / "filament" / "base" / "New.json").read_text())
        self.assertIn('"1"', (self.a.presets / r.conflicts[0][1]).read_text())
        kept.write_text(preset("filament", "Kept", nozzle_temperature=["999"]))
        r = self.a.sync()
        self.assertClean(r)
        self.assertEqual(r.committed, ["filament/base/Kept.json"])
        self.assertIn('"999"', remote_file(self.remote, "filament/base/Kept.json"))

    def test_a_new_clone_resets_it(self):
        kept = self.base(self.a, "Kept", nozzle_temperature=["200"])
        self.assertClean(self.a.sync())
        self.switch(self.a, False)
        rmtree(self.a.syncer.git_dir)
        rmtree(self.a.syncer.run_dir)
        r = self.a.sync()
        self.assertClean(r)
        self.assertFalse(r.sticky)
        self.assertTrue(kept.is_file())
        kept.write_text(preset("filament", "Kept", nozzle_temperature=["999"]))
        r = self.a.sync()
        self.assertClean(r)
        self.assertEqual(r.committed, [])
        self.assertTrue(kept.is_file())

    def test_a_linked_subfolder_stops_the_sync(self):
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        (outside / "Secret.json").write_text("{}\n")
        link = self.a.presets / "filament" / "base"
        os.symlink(str(outside), link)
        push_files(self.tmp.name, self.remote, {"filament/base/Evil.json": "{}\n"})
        r = self.a.sync()
        self.assertIn("filament/base is a link", r.error)
        self.assertTrue(link.is_symlink())
        self.assertEqual(sorted(p.name for p in outside.iterdir()), ["Secret.json"])
        self.assertEqual(remote_files(self.remote), ["filament/base/Evil.json"])
        link.unlink()
        self.assertClean(self.a.sync())
        self.assertTrue((self.a.presets / "filament" / "base" / "Evil.json").is_file())

    def test_a_folder_named_like_a_preset_stays_out_of_status(self):
        folder = self.a.presets / "filament" / "top.json" / "sub"
        folder.mkdir(parents=True)
        (folder.parent / "b.json").write_text("{}\n")
        (folder / "c.json").write_text("{}\n")
        self.a.syncer.ensure_repo()
        self.assertEqual([e for e in self.a.syncer.status() if "top.json" in e], [])

    def test_a_failed_reapply_is_reported_and_retried(self):
        self.switch(self.b, False)
        self.base(self.a, "Shared", nozzle_temperature=["200"])
        self.assertClean(self.a.sync())
        self.assertClean(self.b.sync())
        self.switch(self.b, True)
        run = self.b.syncer.run

        def failing(name, *args, **kwargs):
            if name == "sparse_reapply":
                return run("head", check=False).__class__(["git"], 1, b"", b"boom")
            return run(name, *args, **kwargs)

        self.b.syncer.run = failing
        r = self.b.sync()
        self.assertIn("sparse-checkout reapply: boom", r.error)
        self.b.syncer.run = run
        self.assertClean(self.b.sync())
        self.assertTrue((self.b.presets / "filament" / "base" / "Shared.json").is_file())

    def test_a_conflict_copy_stays_in_the_subfolder(self):
        self.base(self.a, "Both", nozzle_temperature=["200"])
        self.assertClean(self.a.sync())
        self.assertClean(self.b.sync())
        self.base(self.a, "Both", nozzle_temperature=["210"])
        self.assertClean(self.a.sync())
        self.base(self.b, "Both", nozzle_temperature=["220"])
        r = self.b.sync()
        self.assertClean(r)
        self.assertEqual(len(r.conflicts), 1)
        path, copy = r.conflicts[0]
        self.assertEqual(path, "filament/base/Both.json")
        self.assertTrue(copy.startswith("filament/base/Both (git conflict "), copy)
        self.assertTrue((self.b.presets / copy).is_file())

    def test_a_save_during_the_first_pull_is_kept(self):
        self.base(self.a, "Race", nozzle_temperature=["200"])
        self.assertClean(self.a.sync())
        self.base(self.b, "Race", nozzle_temperature=["210"])
        blobs = self.b.syncer.blobs

        def save_then_read(names):
            # Orca saves after the snapshot, before the first pull acts on it.
            self.base(self.b, "Race", nozzle_temperature=["299"])
            return blobs(names)

        self.b.syncer.blobs = save_then_read
        r = self.b.sync()
        self.assertClean(r)
        (path, copy), *_ = r.conflicts
        self.assertEqual(path, "filament/base/Race.json")
        self.assertIn('"299"', (self.b.presets / copy).read_text())

    def test_switching_on_keeps_the_repo_version_of_a_hidden_file(self):
        self.base(self.a, "S", nozzle_temperature=["1"])
        self.assertClean(self.a.sync())
        self.switch(self.b, False)
        self.assertClean(self.b.sync())
        self.base(self.b, "S", nozzle_temperature=["old"])
        self.base(self.a, "S", nozzle_temperature=["2"])
        self.assertClean(self.a.sync())
        self.assertClean(self.b.sync())
        self.switch(self.b, True)
        r = self.b.sync()
        self.assertClean(r)
        self.assertEqual([p for p, _ in r.conflicts], ["filament/base/S.json"])
        self.assertIn('"2"', (self.b.presets / "filament" / "base" / "S.json").read_text())
        self.assertIn('"old"', (self.b.presets / r.conflicts[0][1]).read_text())
        self.assertIn('"2"', remote_file(self.remote, "filament/base/S.json"))

    def test_a_save_during_adoption_goes_to_the_copy(self):
        self.base(self.a, "S", nozzle_temperature=["1"])
        self.assertClean(self.a.sync())
        self.switch(self.b, False)
        self.assertClean(self.b.sync())
        path = self.base(self.b, "S", nozzle_temperature=["old"])
        self.switch(self.b, True)
        blobs = self.b.syncer.blobs
        saved = []

        def save_then_read(names):
            if not saved and ":filament/base/S.json" in names:
                path.write_text(preset("filament", "S", nozzle_temperature=["new"]))
                saved.append(True)
            return blobs(names)

        self.b.syncer.blobs = save_then_read
        r = self.b.sync()
        self.assertClean(r)
        self.assertEqual(saved, [True])
        self.assertEqual([p for p, _ in r.conflicts], ["filament/base/S.json"])
        self.assertIn('"new"', (self.b.presets / r.conflicts[0][1]).read_text())
        self.assertIn('"1"', path.read_text())

    def test_a_file_where_the_repo_has_a_folder_stops_the_merge(self):
        self.base(self.a, "X", nozzle_temperature=["200"])
        self.assertClean(self.a.sync())
        blocker = self.b.presets / "filament" / "base"
        blocker.write_text("notes\n")
        r = self.b.sync()
        self.assertIn("filament/base is a file", r.error)
        self.assertEqual(blocker.read_text(), "notes\n")

    def test_a_file_where_the_repo_has_a_folder_stops_the_first_pull(self):
        (self.a.presets / "filament" / "S.json").write_text(preset("filament", "S", nozzle_temperature=["1"]))
        self.base(self.a, "X", nozzle_temperature=["200"])
        self.assertClean(self.a.sync())
        mine = self.b.presets / "filament" / "S.json"
        mine.write_text(preset("filament", "S", nozzle_temperature=["2"]))
        blocker = self.b.presets / "filament" / "base"
        blocker.write_text("notes\n")
        r = self.b.sync()
        self.assertIn("filament/base is a file", r.error)
        self.assertEqual(blocker.read_text(), "notes\n")
        self.assertIn('"2"', mine.read_text())
        self.assertEqual(sorted(p.name for p in mine.parent.iterdir()), ["S.json", "base"])

    def test_a_file_where_the_repo_has_a_folder_stops_the_reapply(self):
        self.base(self.a, "X", nozzle_temperature=["200"])
        self.assertClean(self.a.sync())
        self.switch(self.b, False)
        self.assertClean(self.b.sync())
        blocker = self.b.presets / "filament" / "base"
        blocker.write_text("notes\n")
        self.switch(self.b, True)
        r = self.b.sync()
        self.assertIn("filament/base is a file", r.error)
        self.assertEqual(blocker.read_text(), "notes\n")
        blocker.unlink()
        self.assertClean(self.b.sync())
        self.assertTrue((blocker / "X.json").is_file())

    def test_a_delete_during_the_first_pull_is_no_error(self):
        self.base(self.a, "Gone", nozzle_temperature=["200"])
        self.assertClean(self.a.sync())
        gone = self.base(self.b, "Gone", nozzle_temperature=["210"])
        blobs = self.b.syncer.blobs

        def delete_then_read(names):
            if gone.exists():
                gone.unlink()
            return blobs(names)

        self.b.syncer.blobs = delete_then_read
        r = self.b.sync()
        self.assertClean(r)
        self.assertEqual(r.conflicts, [])
        self.assertIn('"200"', gone.read_text())

    def test_a_failing_reapply_reverts_no_later_edit(self):
        self.base(self.a, "S", nozzle_temperature=["1"])
        self.assertClean(self.a.sync())
        self.switch(self.b, False)
        self.assertClean(self.b.sync())
        mine = self.base(self.b, "S", nozzle_temperature=["mine1"])
        self.switch(self.b, True)
        run = self.b.syncer.run

        def failing(name, *args, **kwargs):
            if name == "sparse_reapply":
                return run("head", check=False).__class__(["git"], 1, b"", b"boom")
            return run(name, *args, **kwargs)

        self.b.syncer.run = failing
        self.assertIn("boom", self.b.sync().error)
        copies = sorted(p.name for p in mine.parent.glob("S (git conflict *"))
        self.assertEqual(len(copies), 1)
        mine.write_text(preset("filament", "S", nozzle_temperature=["mine2"]))
        self.assertIn("boom", self.b.sync().error)
        self.assertIn('"mine2"', mine.read_text())
        self.assertEqual(sorted(p.name for p in mine.parent.glob("S (git conflict *")), copies)

    def test_a_copy_never_overwrites_an_older_one(self):
        first = self.a.syncer.write_copy("filament/base/X.json", b"{}\n")
        second = self.a.syncer.write_copy("filament/base/X.json", b"{}\n")
        self.assertNotEqual(first, second)
        self.assertTrue((self.a.presets / first).is_file())
        self.assertTrue((self.a.presets / second).is_file())


if __name__ == "__main__":
    unittest.main()

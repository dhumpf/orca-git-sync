# /// script
# requires-python = ">=3.12"
#
# [tool.orcaslicer.plugin]
# name = "Git Sync"
# description = "Sync user presets (printer, filament, process) through a git repo."
# author = "Daniel Humpf"
# version = "0.4.5"
# ///
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sync OrcaSlicer user presets through git. Pull on start, commit and push on save.

The header above is the PEP 723 block the plugin host parses (allow-long-comment).
"""

import datetime
import json
import os
import subprocess
import sys
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

import orca

VERSION = "0.4.5"
PRESET_DIRS = ("filament", "process", "machine")
TRACK_REF = "refs/ogs/remote"
GIT_TIMEOUT = 60
DEBOUNCE_S = 2.0
UNLOAD_WAIT_S = 90
LOCK_POLL_S = 0.1


def exclude_patterns(subdirs=False):
    """Only preset json is tracked. A .info holds per-account cloud ids, and a
    lone .info reads to Orca as a cloud delete request."""
    lines = ["/*"]
    for d in PRESET_DIRS:
        lines += [f"!/{d}/", f"/{d}/*", f"!/{d}/*.json"]
        if subdirs:
            lines += [f"/{d}/**/*", f"!/{d}/**/", f"!/{d}/**/*.json", f"/{d}/**/*.json/"]
    return "\n".join(lines) + "\n"


def sparse_patterns(subdirs=False):
    """A pull checks out only these paths, the rest of the remote tree stays in git.
    The negation drops folders named like a preset and everything inside them."""
    lines = []
    for d in PRESET_DIRS:
        lines.append(f"/{d}/*.json")
        lines += [f"/{d}/**/*.json", f"!/{d}/**/*.json/**"] if subdirs else [f"!/{d}/*/"]
    return "\n".join(lines) + "\n"


# Suffix for an edited leftover file moved out of git's way during a merge.
ASIDE = ".ogs-aside"
OWNED_ASIDES = "ogs-asides.json"
MERGE_DELETES = "ogs-merge-deletes"
UNMERGED = {"DD", "AU", "UD", "UA", "DU", "AA", "UU"}

# Fixed argv per call, so the host grants each one once. URL, branch and
# identity live in the clone's config.worktree, text goes on stdin.
GIT_ARGS = {
    "init": ["init", "-q", "--bare"],
    "drop_remote": ["config", "--remove-section", "remote.origin"],
    "worktree_config": ["config", "extensions.worktreeConfig", "true"],
    "add": ["add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul"],
    "status": ["status", "--porcelain", "-z", "--untracked-files=all"],
    "commit": ["commit", "-q", "-F", "-"],
    "head": ["rev-parse", "-q", "--verify", "HEAD"],
    "fetch": ["fetch", "-q", "origin"],
    "remote_ref": ["for-each-ref", "--format=%(objectname)", TRACK_REF],
    "merge_tree": ["merge-tree", "--write-tree", "-z", "--allow-unrelated-histories", "HEAD", TRACK_REF],
    "merge": ["merge", "-q", "--no-edit", "--allow-unrelated-histories", "-X", "ours", TRACK_REF],
    "index": ["update-index", "-z", "--index-info"],
    "cat": ["cat-file", "--batch"],
    "oids": ["cat-file", "--batch-check"],
    # Reads "<oid> <path>" and prints the bytes git writes there. Its size header is the unconverted one.
    "cat_worktree": ["cat-file", "--batch", "--filters"],
    "push": ["push", "-q", "origin"],
    "credential": ["credential", "approve"],
    # Checks out repo presets that a wider pattern set now covers. Never run to narrow it.
    "sparse_reapply": ["sparse-checkout", "reapply"],
}

# Commit messages stay well under the 16 KB stdin cap of run().
MSG_BYTES = 12288
# Total time a resume spends reading back what git wrote.
WRITTEN_SECONDS = 30
LINE_BYTES = 1024

# Redirects are not followed, so a token never goes to a host the user did not set.
REDIRECT_HINT_ON = "returned error: 30"
REDIRECT_HINT = "The repo URL redirects. Set the final URL (often ending in .git) in the plugin config"

# Orca refuses Python any path with a component named config, so settings go to config.worktree.
# Git reads it after config once extensions.worktreeConfig is on, core.worktree included.
SETTINGS_FILE = "config.worktree"
SETTINGS_HEAD = "# orca-git-sync: rewritten before every sync\n"
# git config --remove-section exits 128 when the section is not there.
NO_SECTION_EXIT = 128
GIT_MISSING = "git was not found. Install git (or Xcode Command Line Tools on macOS) and restart OrcaSlicer"
# What the macOS /usr/bin/git stub prints without the command line tools.
XCRUN_MISSING = b"xcrun: error: invalid active developer path"
QUIT_HELPER = "!f() { echo quit=1; }; f"
QUIT_HINT_ON = "told us to quit"
NO_TOKEN = "no saved token for this repo, save one in the Git Sync window"
AUTHOR = "OrcaSlicer"
AUTHOR_EMAIL = "orca-git-sync@localhost"

DEFAULT_CONFIG = {
    "repo_url": "",
    "branch": "main",
    "username": "",
    "author_name": "",
    "author_email": "",
    "preset_folder": "",
    "include_subdirs": False,
}


GIT_CANDIDATES = {
    "darwin": ("/opt/homebrew/bin/git", "/usr/local/bin/git", "/usr/bin/git"),
    "win32": (r"C:\Program Files\Git\cmd\git.exe", r"C:\Program Files (x86)\Git\cmd\git.exe"),
}
LIBSECRET = (
    "/usr/lib/git-core/git-credential-libsecret",
    "/usr/libexec/git-core/git-credential-libsecret",
    "/usr/lib/git/git-credential-libsecret",
)


def find_git(system=None, exists=os.path.exists):
    system = system or sys.platform
    for candidate in GIT_CANDIDATES.get(system, ("/usr/bin/git", "/usr/local/bin/git")):
        if exists(candidate):
            return candidate
    # The OS looks it up on the path when the process starts.
    return "git"


def credential_helper(system=None, exists=os.path.exists):
    """The OS credential store git keeps the token in."""
    system = system or sys.platform
    if system == "darwin":
        return "osxkeychain"
    if system == "win32":
        return "manager"
    if any(exists(p) for p in LIBSECRET):
        return "libsecret"
    # No keyring helper: memory only, the token is asked again after a logout.
    return "cache --timeout=2592000"


def same_copy(copy, theirs, new, old):
    """True when copy is theirs as write_copy wrote it, with the name changed from old to new."""
    if copy is None or theirs is None:
        return False
    if same_text(copy, theirs):
        return True
    try:
        a, b = json.loads(copy), json.loads(theirs)
    except ValueError:
        return False
    if not isinstance(a, dict) or not isinstance(b, dict):
        return False
    for key in ("name", "print_settings_id", "printer_settings_id"):
        if a.get(key) == new:
            a[key] = old
    ids = a.get("filament_settings_id")
    if isinstance(ids, list) and ids and ids[0] == new:
        ids[0] = old
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def shown(copy):
    """A copy's name as the user finds it: the folder inside the preset folder, no .json."""
    return copy.split("/", 1)[-1].removesuffix(".json")


def is_preset(path, subdirs=False):
    """Only `*.json` inside a preset dir is ever staged or written. Subfolders count only with subdirs."""
    parts = path.split("/")
    folders = parts[1:-1]
    return (
        len(parts) >= 2
        and parts[0] in PRESET_DIRS
        and parts[-1].endswith(".json")
        and (subdirs or not folders)
        and all(f and f not in (".", "..") and not f.endswith(".json") for f in folders)
    )


def clip(text, limit):
    """At most `limit` UTF-8 bytes, cut on a character boundary."""
    return text.encode()[:limit].decode(errors="ignore")


def same_text(a, b):
    """Equal bytes, or equal once CRLF line ends read as LF. Orca and git on Windows may write CRLF."""
    if a is None or b is None:
        return a == b
    return a == b or a.replace(b"\r\n", b"\n") == b.replace(b"\r\n", b"\n")


def same_any(data, *others):
    """True when data has the text of any other that is not None."""
    return data is not None and any(o is not None and same_text(data, o) for o in others)


def chunked(lines, limit=16384):
    """Lists of lines whose newline-joined bytes stay within limit, the stdin cap of run()."""
    chunk, size = [], 0
    for line in lines:
        n = len(line.encode()) + 1
        if chunk and size + n > limit:
            yield chunk
            chunk, size = [], 0
        chunk.append(line)
        size += n
    if chunk:
        yield chunk


def feed_pipe(fd, data):
    """Write data to a pipe and close it. A reader that went away ends the write."""
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view) :]
    except OSError:
        pass
    finally:
        os.close(fd)


def commit_message(title, lines):
    """Title plus as many lines as fit in MSG_BYTES, then a count of the rest."""
    out = clip(title, LINE_BYTES).encode() + b"\n\n"
    for i, line in enumerate(lines):
        item = (clip(line, LINE_BYTES) + "\n").encode()
        if len(out) + len(item) > MSG_BYTES - 64:
            return out + f"- and {len(lines) - i} more\n".encode()
        out += item
    return out


def config_value(text):
    """A git config value in double quotes, so no character in it is read as syntax."""
    for a, b in (("\\", "\\\\"), ('"', '\\"'), ("\n", "\\n"), ("\t", "\\t")):
        text = text.replace(a, b)
    return f'"{text}"'


def render_config(entries):
    """Git config text for (section.key or section.sub.key, value) pairs, in order."""
    out, current = [], None
    for key, value in entries:
        section, _, name = key.rpartition(".")
        head, _, sub = section.partition(".")
        if section != current:
            out.append(f"[{head} {config_value(sub)}]" if sub else f"[{head}]")
            current = section
        out.append(f"\t{name} = {config_value(value)}")
    return "\n".join(out) + "\n"


def git_argv(git, name):
    return [git] + GIT_ARGS[name]


def declared_commands(git):
    """The exact strings the host audit hook sees for each git call."""
    return [str(git_argv(git, name)) for name in GIT_ARGS]


class GitError(RuntimeError):
    pass


@dataclass
class SyncResult:
    committed: list = field(default_factory=list)
    pulled: list = field(default_factory=list)
    conflicts: list = field(default_factory=list)
    pushed: bool = False
    busy: bool = False
    offline: bool = False
    error: str = ""
    skipped: list = field(default_factory=list)
    deleted: list = field(default_factory=list)
    sticky: bool = False

    def summary(self):
        if self.error:
            return f"Git Sync failed: {self.error}"
        if self.busy:
            return "Git Sync skipped: another Orca is syncing this clone"
        parts = []
        if self.committed:
            parts.append(f"committed {len(self.committed)}")
        if self.pulled:
            parts.append(f"pulled {len(self.pulled)}")
        if self.conflicts:
            parts.append(f"{len(self.conflicts)} conflict(s), both versions kept")
        if self.deleted:
            n, m = len(self.deleted), len([c for _, c in self.deleted if c])
            kept = "" if not m else ", the other machine's version kept" + ("" if m == n else f" for {m}")
            parts.append(f"{n} deleted here{kept}")
        if self.pushed:
            parts.append("pushed")
        if self.skipped:
            parts.append(f"skipped {len(self.skipped)} link(s) or folder(s) named like a preset")
        if self.sticky:
            parts.append("Sync subfolders stays on for this clone, see the README to reset it")
        return "Git Sync: " + (", ".join(parts) if parts else "up to date")


class FileLock:
    """Advisory lock on a file in plugin storage, so two Orca instances never sync one clone together."""

    def __init__(self, path):
        self.path = Path(path)
        self.handle = None

    @staticmethod
    def _try(handle):
        try:
            if sys.platform == "win32":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except ImportError:
            return True
        except OSError:
            return False
        return True

    def acquire(self, wait=0.0):
        """True when held. False when another process holds it past the wait."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, "a+")
        end = time.monotonic() + wait
        while not self._try(handle):
            if time.monotonic() >= end:
                handle.close()
                return False
            time.sleep(LOCK_POLL_S)
        self.handle = handle
        return True

    def release(self):
        if self.handle is None:
            return
        handle, self.handle = self.handle, None
        try:
            if sys.platform == "win32":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        except (ImportError, OSError):
            pass
        handle.close()


class Syncer:
    """Git work on one preset folder. Knows nothing about Orca."""

    # Shared by every instance: a save, Sync now and quit can overlap.
    lock = threading.Lock()
    run_lock = threading.Lock()

    def __init__(self, work_tree, git_dir, settings, git=None, hooks_dir=None):
        self.work_tree = Path(work_tree)
        self.git_dir = Path(git_dir)
        self.settings = {**DEFAULT_CONFIG, **(settings or {})}
        self.git = git or find_git()
        self.hooks_dir = Path(hooks_dir) if hooks_dir else self.git_dir.parent / "no-hooks"
        # git runs here. A .git file points at the clone, so git finds it without env or argv.
        self.run_dir = self.git_dir.with_name(self.git_dir.name + "-run")
        self.skipped = []
        self.deleted = []
        self.subdirs = self.settings["include_subdirs"] in (True, "true")
        self.sticky = False
        self.adopted = []

    def config(self):
        branch = self.settings["branch"] or "main"
        # An empty credential.helper clears helpers inherited from the user's git config.
        return [
            ("core.bare", "false"),
            ("core.worktree", str(self.work_tree)),
            ("core.hooksPath", str(self.hooks_dir)),
            ("core.sparseCheckout", "true"),
            ("core.sparseCheckoutCone", "false"),
            ("core.symlinks", "false"),
            ("core.quotePath", "false"),
            ("sparse.expectFilesOutsideOfPatterns", "true"),
            ("remote.origin.url", self.settings["repo_url"]),
            ("remote.origin.fetch", f"+refs/heads/{branch}:{TRACK_REF}"),
            ("remote.origin.push", f"HEAD:refs/heads/{branch}"),
            ("credential.helper", ""),
            ("credential.helper", credential_helper()),
            # Last helper: stop here when the store has no token. Git before 2.47 ignores
            # credential.interactive and would run an inherited askpass program.
            ("credential.helper", QUIT_HELPER),
            ("credential.interactive", "false"),
            ("http.followRedirects", "false"),
            ("commit.gpgSign", "false"),
            ("merge.renames", "false"),
            ("status.renames", "false"),
            ("user.name", self.settings["author_name"] or AUTHOR),
            ("user.email", self.settings["author_email"] or AUTHOR_EMAIL),
        ]

    def write_config(self):
        """Write the plugin's settings to config.worktree. Only git itself writes the clone's config."""
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.replace_text(self.run_dir / ".git", f"gitdir: {self.git_dir}\n")
        path = self.git_dir / SETTINGS_FILE
        if not path.exists():
            # 0.4.0 wrote remote.origin into config, where its url, fetch and push would add to ours.
            drop = self.run("drop_remote", check=False)
            if drop.returncode not in (0, NO_SECTION_EXIT):
                raise GitError(f"git config: {drop.stderr.decode(errors='replace').strip()}")
            self.run("worktree_config")
        self.replace_text(path, SETTINGS_HEAD + render_config(self.config()))

    @staticmethod
    def replace_text(path, text):
        if path.exists() and path.read_text(encoding="utf-8") == text:
            return
        tmp = path.with_name(path.name + ".ogs-tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)

    def prepare(self):
        """Create the clone if needed and write its config. Needs no preset folder."""
        if not (self.git_dir / "HEAD").exists():
            self.git_dir.mkdir(parents=True, exist_ok=True)
            self.run("init")
        self.write_config()

    def run(self, name, stdin=None, check=True, timeout=GIT_TIMEOUT):
        # The host denies open() on a bare fd, which subprocess pipes use. Output goes to
        # files in plugin storage, stdin through a raw pipe so a token never hits disk.
        argv = git_argv(self.git, name)
        data = stdin or b""
        if len(data) > 16384:
            raise GitError(f"git {name}: stdin too large")
        with self.run_lock:
            io_dir = self.git_dir.parent / "io"
            io_dir.mkdir(parents=True, exist_ok=True)
            out_path, err_path = io_dir / "stdout", io_dir / "stderr"
            read_fd, write_fd = os.pipe()
            # A Windows pipe holds about 4 KB, so a thread feeds stdin while git reads it.
            feeder = threading.Thread(target=feed_pipe, args=(write_fd, data), daemon=True)
            feeder.start()
            try:
                # A new session has no terminal, so git cannot stop on a password prompt.
                cwd = str(self.git_dir if name == "init" else self.run_dir)
                with open(out_path, "wb") as out, open(err_path, "wb") as err:
                    code = subprocess.run(
                        argv,
                        stdin=read_fd,
                        stdout=out,
                        stderr=err,
                        cwd=cwd,
                        timeout=timeout,
                        start_new_session=True,
                    ).returncode
            except FileNotFoundError as e:
                # Windows leaves filename empty, so a folder that is there means git is not.
                if e.filename != argv[0] and not (e.filename is None and os.path.isdir(cwd)):
                    raise
                raise GitError(GIT_MISSING) from None
            finally:
                # Closing the read end ends a feeder that git left unread.
                os.close(read_fd)
                feeder.join(5)
            proc = subprocess.CompletedProcess(argv, code, out_path.read_bytes(), err_path.read_bytes())
        if proc.returncode != 0 and XCRUN_MISSING in proc.stderr:
            raise GitError(GIT_MISSING)
        if check and proc.returncode != 0:
            raise GitError(f"git {name}: {proc.stderr.decode(errors='replace').strip()}")
        return proc

    def ensure_repo(self):
        if not self.work_tree.is_dir():
            raise GitError(f"preset folder {self.work_tree} does not exist")
        self.prepare()
        self.hooks_dir.mkdir(parents=True, exist_ok=True)
        (self.git_dir / "info").mkdir(parents=True, exist_ok=True)
        sparse = self.git_dir / "info" / "sparse-checkout"
        old = sparse.read_text() if sparse.exists() else None
        # Once on, a clone stays on: a narrower set makes the next merge delete what it no longer covers.
        if not self.subdirs and old is not None and "/**/" in old:
            self.subdirs = self.sticky = True
        exclude = self.git_dir / "info" / "exclude"
        text = exclude_patterns(self.subdirs)
        if not exclude.exists() or exclude.read_text() != text:
            exclude.write_text(text)
        if self.subdirs:
            self.check_links()
        text = sparse_patterns(self.subdirs)
        if old != text:
            sparse.write_text(text)
        # Repo presets in subfolders stay skip-worktree until a reapply. The marker goes last,
        # so a reapply that stops for any reason runs again next sync.
        applied = self.git_dir / "ogs-sparse-applied"
        if self.subdirs and self.has_head() and not (applied.exists() and applied.read_text() == text):
            # Once per pattern set, so a reapply that keeps failing never touches a later edit.
            adopted = self.git_dir / "ogs-adopted"
            self.check_blockers("HEAD")
            if not (self.git_dir / "MERGE_HEAD").exists() and not (adopted.exists() and adopted.read_text() == text):
                self.adopt()
                self.replace_text(adopted, text)
            proc = self.run("sparse_reapply", check=False)
            if proc.returncode != 0:
                err = proc.stderr.decode(errors="replace").strip()
                raise GitError(f"git sparse-checkout reapply: {err}. Update git to 2.27 or later{self.reset_hint()}")
            self.replace_text(applied, text)

    def reset_hint(self):
        return ", or reset the clone as the README says" if self.sticky else ""

    def adopt(self):
        """A subfolder file git did not check out yet: like a first sync, the repo's version stays
        and a differing local one becomes the copy."""
        # git status lists a changed file it sees. One it hides is skip-worktree. Bytes read
        # first, so a save in between shows in status and is left alone.
        snap = self.snapshot()
        seen = {e[3:] for e in self.status()}
        local = {p: b for p, b in snap.items() if p.count("/") > 1 and p not in seen}
        index = self.blobs([f":{p}" for p in local])
        for p in sorted(local):
            theirs = index.get(f":{p}")
            # Read again, so a save during the object read goes to the copy.
            mine = self.on_disk(p)
            if theirs is not None and mine is not None and not same_text(mine, theirs):
                self.adopted.append((p, self.write_copy(p, mine)))
                self.write(p, theirs)

    @staticmethod
    def is_link(path):
        return path.is_symlink() or path.is_junction()

    def check_links(self):
        """Git replaces a linked folder with a real one when it checks out a subfolder preset."""
        for d in PRESET_DIRS:
            if self.is_link(self.work_tree / d):
                continue
            for root, dirs, _files in os.walk(self.work_tree / d):
                for name in dirs:
                    if self.is_link(Path(root) / name):
                        rel = (Path(root) / name).relative_to(self.work_tree).as_posix()
                        raise GitError(f"{rel} is a link. Sync subfolders needs a real folder there{self.reset_hint()}")

    def check_blockers(self, rev):
        """Git deletes a file that sits where rev has a folder, so the sync stops first."""
        names = []
        for d in PRESET_DIRS:
            if self.is_link(self.work_tree / d):
                continue
            for root, dirs, files in os.walk(self.work_tree / d):
                dirs[:] = [n for n in dirs if not n.endswith(".json") and not self.is_link(Path(root) / n)]
                for name in files:
                    rel = (Path(root) / name).relative_to(self.work_tree).as_posix()
                    if not name.endswith(".json") and "\n" not in rel and rel.isprintable():
                        names.append(rel)
        for chunk in chunked(f"{rev}:{p}" for p in names):
            out = self.run("oids", stdin=("\n".join(chunk) + "\n").encode()).stdout
            for query, head in zip(chunk, out.split(b"\n"), strict=False):
                rel = query[len(rev) + 1 :]
                # A found object reads "<oid> <type> <size>", a missing one "<name> missing".
                parts = head.split(b" ")
                if parts[-1].isdigit() and parts[1] == b"tree":
                    raise GitError(f"{rel} is a file, but the repo has a folder there. Move the file away to sync")

    def safe_path(self, rel):
        """No link or file on the way to rel, and rel itself is no link."""
        here = self.work_tree
        for part in rel.split("/")[:-1]:
            here = here / part
            if self.is_link(here) or (os.path.lexists(here) and not here.is_dir()):
                return False
        return not self.is_link(self.work_tree / rel)

    def has_head(self):
        return self.run("head", check=False).returncode == 0

    def status(self):
        return [e for e in self.run("status").stdout.decode().split("\0") if len(e) > 3]

    def changes(self):
        """Preset paths with changes. Other files, links and folders are never staged."""
        found, self.skipped = [], []
        for path in (e[3:] for e in self.status() if is_preset(e[3:], self.subdirs)):
            target = self.work_tree / path
            if not self.safe_path(path) or (target.exists() and not target.is_file()):
                self.skipped.append(path)
            else:
                found.append(path)
        return found

    def run_batched(self, name, items):
        batch = b""
        for item in items:
            if len(batch) + len(item) > 16384:
                self.run(name, stdin=batch)
                batch = b""
            batch += item
        if batch:
            self.run(name, stdin=batch)

    def stage(self):
        # A delete already staged has no path left for git add to match.
        done = {e[3:] for e in self.status() if e[:2] == "D " and not os.path.lexists(self.work_tree / e[3:])}
        self.run_batched("add", [f":(literal){path}\0".encode() for path in self.changes() if path not in done])

    def staged(self):
        """True when the index differs from HEAD on any path."""
        return any(e[0] not in " ?" for e in self.status())

    def commit_local(self):
        self.stage()
        changed = self.changes()
        if changed:
            title = f"presets: {len(changed)} change(s)"
            self.run("commit", stdin=commit_message(title, [f"- {p}" for p in sorted(changed)]))
        return changed

    def fetch(self):
        """True when the remote branch exists, False when it does not yet."""
        proc = self.run("fetch", check=False)
        if proc.returncode != 0:
            err = proc.stderr.decode(errors="replace")
            if "couldn't find remote ref" in err:
                return False
            if REDIRECT_HINT_ON in err:
                raise GitError(f"git fetch: {err.strip()}. {REDIRECT_HINT}")
            if QUIT_HINT_ON in err:
                raise GitError(f"git fetch: {NO_TOKEN}")
            raise GitError(f"git fetch: {err.strip()}")
        return bool(self.run("remote_ref").stdout.strip())

    def conflicts(self):
        """(merged tree, {path: {stage: (mode, oid)}}) for a merge with the remote."""
        proc = self.run("merge_tree", check=False)
        if proc.returncode not in (0, 1):
            raise GitError(f"git merge-tree: {proc.stderr.decode(errors='replace').strip()}")
        entries = proc.stdout.decode().split("\0")
        found = {}
        if proc.returncode == 0:
            return entries[0], found
        for entry in entries[1:]:
            if not entry:
                break
            meta, _, path = entry.partition("\t")
            mode, oid, stage = meta.split(" ")
            found.setdefault(path, {})[int(stage)] = (mode, oid)
        return entries[0], found

    def blobs(self, names):
        """{name: content} for object names cat-file finds. Missing ones are left out."""
        result = {}
        for chunk in chunked(n for n in names if "\n" not in n):
            out = self.run("cat", stdin=("\n".join(chunk) + "\n").encode()).stdout
            pos = 0
            for name in chunk:
                nl = out.index(b"\n", pos)
                head = out[pos:nl].split(b" ")
                # A found object reads "<oid> <type> <size>", a missing one "<name> missing".
                if not head[-1].isdigit():
                    pos = nl + 1
                    continue
                size = int(head[-1])
                result[name] = out[nl + 1 : nl + 1 + size]
                pos = nl + 1 + size + 1
        return result

    def written(self, paths):
        """{path: bytes git writes for its index entry, line end conversion included}."""
        paths = [p for p in paths if "\n" not in p]
        if not paths:
            return {}
        deadline = time.monotonic() + WRITTEN_SECONDS
        # A path git cannot read back counts as edited, so the file on disk stays.
        failed = (GitError, OSError, subprocess.SubprocessError)
        heads = []
        try:
            for chunk in chunked(f":{p}" for p in paths):
                proc = self.run("oids", stdin=("\n".join(chunk) + "\n").encode(), timeout=self.left(deadline))
                heads += proc.stdout.splitlines()
        except failed:
            return {}
        result = {}
        for path, head in zip(paths, heads, strict=False):
            oid, _, kind = head.decode().partition(" ")
            if not kind.startswith("blob ") or self.left(deadline) <= 0:
                continue
            try:
                proc = self.run(
                    "cat_worktree", stdin=f"{oid} {path}\n".encode(), check=False, timeout=self.left(deadline)
                )
            except failed:
                continue
            if proc.returncode == 0 and b"\n" in proc.stdout:
                result[path] = proc.stdout[proc.stdout.index(b"\n") + 1 : -1]
        return result

    @staticmethod
    def left(deadline):
        return max(0.0, min(GIT_TIMEOUT, deadline - time.monotonic()))

    def on_disk(self, rel):
        target = self.work_tree / rel
        return target.read_bytes() if self.safe_path(rel) and target.is_file() else None

    def head_tree(self):
        out = self.run("cat", stdin=b"HEAD^{tree}\n").stdout
        return out.split(b" ")[0].decode()

    def set_aside(self):
        """Move edited files git still tracks but no longer checks out, so a merge cannot stop on them."""
        for e in self.status():
            if e[0] == " " and e[1] in "MT" and not is_preset(e[3:], self.subdirs):
                src = self.work_tree / e[3:]
                dst = src.with_name(src.name + ASIDE)
                if os.path.lexists(src) and not os.path.lexists(dst):
                    os.rename(src, dst)

    def put_back(self):
        """Set-aside files go back where they were. A preset backup is touched only if Git Sync made it."""
        owned, head = self.owned_asides(), None
        for root, dirs, files in os.walk(self.work_tree):
            dirs[:] = [n for n in dirs if not self.is_link(Path(root) / n)]
            for name in files:
                if not name.endswith(ASIDE):
                    continue
                aside = Path(root) / name
                src = aside.with_name(name[: -len(ASIDE)])
                rel = src.relative_to(self.work_tree).as_posix()
                if is_preset(rel, self.subdirs):
                    if rel not in owned:
                        continue
                    head = self.has_head() if head is None else head
                    if head:
                        # The first checkout finished, so the backup could only undo a later delete.
                        aside.unlink()
                        continue
                if not os.path.lexists(src):
                    os.rename(aside, src)
        if owned:
            self.own_asides({p for p in owned if os.path.lexists(self.work_tree / (p + ASIDE))})

    def owned_asides(self):
        """Preset backups join_remote made, so put_back never acts on a file it did not create."""
        try:
            return set(json.loads((self.git_dir / OWNED_ASIDES).read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            return set()

    def own_asides(self, paths):
        self.replace_text(self.git_dir / OWNED_ASIDES, json.dumps(sorted(paths)))

    def write(self, rel, data):
        if not self.safe_path(rel):
            raise GitError(f"{rel} is below a link or a file. Git Sync never writes through one")
        target = self.work_tree / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".ogs-tmp")
        tmp.write_bytes(data)
        os.replace(tmp, target)

    def fresh_copy(self, rel, fresh, theirs):
        """A copy of theirs among the paths this merge added, not one an older merge committed."""
        p = PurePosixPath(rel)
        start, end = f"{p.stem} (git conflict ", f"){p.suffix}"
        for c in sorted(fresh):
            q = PurePosixPath(c)
            if q.parent == p.parent and q.name.startswith(start) and c.endswith(end):
                if same_copy(self.on_disk(c), theirs, q.stem, p.stem):
                    return c
        return None

    def write_copy(self, rel, data):
        # Repo paths use / on every OS, so the copy matches what git lists.
        p = PurePosixPath(rel)
        stamp = datetime.datetime.now().strftime("%Y-%m-%d %H%M")
        new_rel = str(p.with_name(f"{p.stem} (git conflict {stamp}){p.suffix}"))
        n = 1
        while os.path.lexists(self.work_tree / new_rel):
            n += 1
            new_rel = str(p.with_name(f"{p.stem} (git conflict {stamp} {n}){p.suffix}"))
        old, new = p.stem, PurePosixPath(new_rel).stem
        try:
            doc = json.loads(data)
            for key in ("name", "print_settings_id", "printer_settings_id"):
                if doc.get(key) == old:
                    doc[key] = new
            ids = doc.get("filament_settings_id")
            if isinstance(ids, list) and ids and ids[0] == old:
                ids[0] = new
            data = (json.dumps(doc, indent=4, ensure_ascii=False) + "\n").encode()
        except (ValueError, AttributeError):
            pass
        self.write(new_rel, data)
        return new_rel

    def snapshot(self):
        out = {}
        for d in PRESET_DIRS:
            if self.is_link(self.work_tree / d):
                continue
            for root, dirs, files in os.walk(self.work_tree / d):
                dirs[:] = [n for n in dirs if self.subdirs and not self.is_link(Path(root) / n)]
                for name in files:
                    f = Path(root) / name
                    rel = f.relative_to(self.work_tree).as_posix()
                    if is_preset(rel, self.subdirs) and f.is_file() and not f.is_symlink():
                        out[rel] = f.read_bytes()
        return out

    def take_remote(self, found):
        """Conflicts outside the preset files: the remote's version goes in the index, nothing to the folder."""
        items, lines = [], []
        for path, stages in sorted(found.items()):
            zero = "0" * len(next(iter(stages.values()))[1])
            items.append(f"0 {zero}\t{path}\0".encode())
            if 3 in stages:
                mode, oid = stages[3]
                items.append(f"{mode} {oid}\t{path}\0".encode())
            lines.append(f"- {path}: remote version, not a preset")
        self.run_batched("index", items)
        return lines

    def merge_remote(self, resume=False):
        """Merge the fetched branch, or finish a merge left open. Returns (changed paths, [(path, copy)])."""
        if self.subdirs and not resume:
            self.check_blockers(TRACK_REF)
        before = self.snapshot()
        resolved = []
        if not self.has_head():
            self.run("merge")
        else:
            tree, found = self.conflicts()
            try:
                if not resume and tree != self.head_tree():
                    self.set_aside()
                resolved = self.finish_merge(found, resume)
            finally:
                self.put_back()
        for d in PRESET_DIRS:
            (self.work_tree / d).mkdir(exist_ok=True)
        after = self.snapshot()
        changed = sorted(p for p in after.keys() | before.keys() if after.get(p) != before.get(p))
        return changed, resolved

    def join_remote(self):
        """First pull of a clone with no history: the repo's preset wins, a differing local one becomes the copy."""
        if self.subdirs:
            self.check_blockers(TRACK_REF)
        local = self.snapshot()
        remote = self.blobs([f"{TRACK_REF}:{p}" for p in local])
        both = {p: remote[f"{TRACK_REF}:{p}"] for p in local if f"{TRACK_REF}:{p}" in remote}
        # The copy is on disk before the original goes, so a crash at any step loses nothing.
        resolved, aside, owned = [], [], self.owned_asides()
        for p, theirs in sorted(both.items()):
            src = self.work_tree / p
            dst = src.with_name(src.name + ASIDE)
            # Orca may have saved since the snapshot. Act on the bytes on disk now.
            now = self.on_disk(p)
            if now is None:
                # Deleted since the snapshot: nothing left to keep, the repo's version lands.
                del both[p]
                continue
            local[p] = now
            if p in owned and os.path.lexists(dst) and same_text(local[p], theirs):
                # A stopped first sync left our backup, it still holds the local bytes.
                src.unlink()
                aside.append(p)
            elif not same_text(local[p], theirs) or (local[p] != theirs and os.path.lexists(dst)):
                # A file already at the backup path is not ours, so a copy keeps the local bytes.
                resolved.append((p, self.write_copy(p, local[p])))
                src.unlink()
            elif local[p] != theirs:
                # Same text, other line ends: put_back restores it if the merge never lands.
                self.own_asides(self.owned_asides() | {p})
                os.rename(src, dst)
                aside.append(p)
            else:
                src.unlink()
        changed, _ = self.merge_remote()
        for p in aside:
            if (self.work_tree / (p + ASIDE)).exists():
                (self.work_tree / (p + ASIDE)).unlink()
        if aside:
            self.own_asides(self.owned_asides() - set(aside))
        return [p for p in changed if not same_text(local.get(p), both.get(p, b""))], resolved

    def merge_deletes(self):
        path = self.git_dir / MERGE_DELETES
        text = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
        return {p for p in text.split("\n") if p}

    def finish_merge(self, found, resume):
        # Only regular preset files are written. Links, submodules and other paths go to take_remote.
        presets = {
            p: s
            for p, s in found.items()
            if is_preset(p, self.subdirs) and all(m.startswith("100") for m, _ in s.values())
        }
        outside = {p: os.path.lexists(self.work_tree / p) for p in found if p not in presets}
        if not resume:
            (self.git_dir / MERGE_DELETES).unlink(missing_ok=True)
            # -X ours never leaves conflict markers in a preset file. Orca
            # deletes a preset file it cannot parse.
            proc = self.run("merge", check=False)
            if proc.returncode != 0 and not (self.git_dir / "MERGE_HEAD").exists():
                raise GitError(f"git merge: {proc.stderr.decode(errors='replace').strip()}")
        resolved, lines, deleted = [], [], []
        if found:
            entries = self.status() if resume else []
            fresh = {e[3:] for e in entries if e[0] in "?A"}
            # The merge leaves each preset it handles on disk or staged, so one missing was deleted while the
            # merge was open. Skip-worktree entries never show in status.
            conflicted = {e[3:] for e in entries if e[:2] in UNMERGED or e[1] == "D"}
            # Staging hides such a delete from status, so it is kept on file until the merge commits.
            conflicted |= self.merge_deletes() if resume else set()
            names = [oid for stages in presets.values() for _mode, oid in stages.values()]
            data = self.blobs(sorted(names))
            sides, disks = {}, {}
            for path, stages in presets.items():
                sides[path] = tuple(data.get(stages.get(n, (None, None))[1]) for n in (2, 3))
                disks[path] = self.on_disk(path)
            # Git's own bytes matter only for a file that matches neither side.
            unsure = sorted(p for p, d in disks.items() if d is not None and not same_any(d, *sides[p]))
            written = self.written(unsure) if resume else {}
            for path in sorted(presets):
                (ours, theirs), disk = sides[path], disks[path]
                if (
                    disk is None
                    and path in conflicted
                    and self.safe_path(path)
                    and not os.path.lexists(self.work_tree / path)
                ):
                    copy = None
                    if theirs is not None:
                        copy = self.fresh_copy(path, fresh, theirs) or self.write_copy(path, theirs)
                    deleted.append((path, copy))
                    continue
                # A file saved while the merge was open differs from all the merge left behind. Git's
                # own bytes compare exactly, the sides by text since git may convert their line ends.
                edited = resume and disk is not None and disk != written.get(path) and not same_any(disk, ours, theirs)
                # A save since the read above is an edit too, so the merge does not write over it.
                now = self.on_disk(path)
                if now is not None and now != disk:
                    disk, edited = now, True
                keep = disk if edited else (ours if ours is not None else theirs)
                if not edited and keep is not None:
                    self.write(path, keep)
                if theirs is not None and (ours is not None or edited):
                    if not same_any(keep, theirs) and not self.fresh_copy(path, fresh, theirs):
                        resolved.append((path, self.write_copy(path, theirs)))
                else:
                    resolved.append((path, None))
            lines = [f"- {p}: remote version in {c}" if c else f"- {p}: kept, delete undone" for p, c in resolved]
            lines += [f"- {p}: deleted here" + (f", remote version in {c}" if c else "") for p, c in deleted]
            lines += self.take_remote({p: s for p, s in found.items() if p not in presets})
            for path, existed in outside.items():
                if not existed and (self.work_tree / path).is_file():
                    (self.work_tree / path).unlink()
        if found or resume:
            self.replace_text(self.git_dir / MERGE_DELETES, "".join(f"{p}\n" for p, _ in deleted))
            self.stage()
            if (self.git_dir / "MERGE_HEAD").exists() or self.staged():
                title = "presets: merge, kept both versions" if resolved else "presets: merge"
                self.run("commit", stdin=commit_message(title, lines))
        if not (self.git_dir / "MERGE_HEAD").exists():
            (self.git_dir / MERGE_DELETES).unlink(missing_ok=True)
        self.deleted += deleted
        return resolved

    def sync(self):
        with self.lock:
            result, self.deleted = SyncResult(), []
            self.adopted = []
            try:
                self.sync_into(result)
            except (GitError, OSError, subprocess.TimeoutExpired) as e:
                result.error = str(e)
            result.skipped = list(self.skipped)
            result.deleted = list(self.deleted)
            result.sticky = self.sticky
            result.conflicts = self.adopted + result.conflicts
            return result

    def sync_into(self, result):
        self.ensure_repo()
        self.put_back()
        if (self.git_dir / "MERGE_HEAD").exists():
            result.pulled, result.conflicts = self.merge_remote(resume=True)
        if not self.has_head() and self.settings["repo_url"]:
            try:
                exists = self.fetch()
            except GitError as e:
                result.offline = True
                result.error = f"{e}. Local presets are committed after the first pull"
                return
            if exists:
                result.pulled, result.conflicts = self.join_remote()
        result.committed = self.commit_local()
        if not self.settings["repo_url"]:
            raise GitError("no repo URL set, open the plugin config")
        for _attempt in range(2):
            try:
                exists = self.fetch()
            except GitError as e:
                result.offline = True
                result.error = f"{e}. Local changes stay committed and push next time"
                return
            if exists:
                changed, resolved = self.merge_remote()
                result.pulled += [p for p in changed if p not in result.pulled]
                result.conflicts += resolved
            if not self.has_head():
                return
            proc = self.run("push", check=False)
            if proc.returncode == 0:
                result.pushed = True
                return
            err = proc.stderr.decode(errors="replace").strip()
            if "rejected" not in err and "fetch first" not in err:
                result.offline = True
                result.error = f"git push: {NO_TOKEN if QUIT_HINT_ON in err else err}"
                return
        result.error = "push rejected twice, try Sync now"

    def save_token(self, token):
        url = urllib.parse.urlsplit(self.settings["repo_url"])
        if url.scheme != "https" or not url.hostname:
            raise GitError("a token needs an https repo URL")
        token = token.strip()
        if not token or any(c in token for c in "\r\n"):
            raise GitError("token is empty or has a line break")
        host = url.hostname + (f":{url.port}" if url.port else "")
        user = self.settings["username"] or "git"
        payload = f"protocol=https\nhost={host}\nusername={user}\npassword={token}\n\n"
        # prepare() rewrites the config a running sync reads between fetch and push.
        with self.lock:
            self.prepare()
            self.run("credential", stdin=payload.encode())


# Orca host glue


# PluginAuditManager::is_denied_path_keyword in OrcaSlicer 2.5.0 to 2.5.3: whole parts below data_dir().
DENIED_PARTS = ("secret", "secrets", "cert", "certs", "certificate", "certificates", "conf", "config")


def denied_part(path, root):
    """The first part of path below root that Orca refuses a plugin, or an empty string."""
    try:
        rel = path.relative_to(root)
    except ValueError:
        return ""
    for part in rel.parts:
        name = part.lower()
        if name in DENIED_PARTS or name.endswith((".conf", ".ini")):
            return part
    return ""


def data_root(path):
    """Orca's data folder: everything above orca_plugins in the plugin file's path."""
    parts = path.parts
    if "orca_plugins" not in parts:
        raise RuntimeError("install this file through the OrcaSlicer Plugins dialog")
    return type(path)(*parts[: parts.index("orca_plugins")])


def data_dir():
    return data_root(Path(__file__).resolve())


def preset_folder(root, configured=""):
    """The user preset folder: configured, else the one Orca loads from."""
    user = Path(root) / "user"
    if configured:
        return user / configured
    try:
        bundle = orca.host.preset_bundle()
        for coll in (bundle.filaments, bundle.prints, bundle.printers):
            for i in range(coll.size()):
                preset = coll.preset(i)
                parts = Path(preset.file or "").parts
                if preset.is_user() and "user" in parts:
                    return user / parts[parts.index("user") + 1]
    except Exception:
        pass
    # Signed in to a cloud account, Orca loads user/<account id>, not user/default.
    accounts = [p for p in sorted(user.glob("*")) if p.is_dir() and p.name != "default" and not p.name.startswith(".")]
    if len(accounts) > 1:
        raise GitError("several preset folders under user/, set Preset folder in the plugin config")
    return accounts[0] if accounts else user / "default"


def notify(text, warning=False):
    ui = orca.host.ui
    level = ui.NotificationLevel.WarningNotificationLevel if warning else ui.NotificationLevel.RegularNotificationLevel
    try:
        ui.push_notification(level, text)
        return True
    except Exception:
        return False


CONFIG_UI = r"""<!doctype html><html><head><meta charset="utf-8"><style>
:root { color-scheme: light dark; font: 13px system-ui, sans-serif; }
body { margin: 0; padding: 14px; }
label { display: block; margin: 0 0 10px; }
label span { display: block; margin-bottom: 3px; font-weight: 600; }
input:not([type=checkbox]) { width: 100%; box-sizing: border-box; padding: 5px; font: inherit; }
small { color: GrayText; }
</style></head><body>
<div id="f">
<label><span>Repo URL</span><input name="repo_url" placeholder="https://git.example.com/team/presets.git"></label>
<label><span>Branch</span><input name="branch" placeholder="main"></label>
<label><span>Username</span><input name="username"><small>The token goes to the system credential store from the Git Sync window, never into this config.</small></label>
<label><span>Commit author name</span><input name="author_name" placeholder="OrcaSlicer"></label>
<label><span>Commit author email</span><input name="author_email"></label>
<label><span>Preset folder</span><input name="preset_folder" placeholder="auto"><small>Folder name under user/. Empty picks the one Orca loads.</small></label>
<label><input name="include_subdirs" type="checkbox"> Sync subfolders<small style="display: block">Also sync presets in folders inside filament/, process/ and machine/, such as filament/base/ for custom filaments.</small></label>
<button type="button" id="save">Save</button> <small id="msg"></small>
</div><script>
// No form: Orca sandboxes this page without allow-forms, and WebView2 then never fires submit.
const $ = id => document.getElementById(id);
const fields = [...document.querySelectorAll('input[name]')];
// Orca sends the stored config back only after a save that worked.
let awaiting = false, timer = 0;
orca.onConfig(cfg => {
  for (const el of fields) {
    if (el.type === 'checkbox') el.checked = cfg[el.name] === true || cfg[el.name] === 'true';
    else el.value = cfg[el.name] || '';
  }
  if (awaiting) { awaiting = false; clearTimeout(timer); $('msg').textContent = 'Saved.'; }
});
function save() {
  const cfg = {};
  for (const el of fields) cfg[el.name] = el.type === 'checkbox' ? el.checked : el.value.trim();
  awaiting = true;
  clearTimeout(timer);
  $('msg').textContent = 'Saving';
  timer = setTimeout(() => { $('msg').textContent = 'Orca has not confirmed the save yet. Check the message in the Plugins window.'; }, 3000);
  orca.saveConfig(cfg);
}
$('save').onclick = save;
// Enter that ends an IME composition only confirms the text.
for (const el of fields) el.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.isComposing && e.keyCode !== 229) save(); });
</script></body></html>"""

WINDOW_UI = r"""<!doctype html><html><head><meta charset="utf-8"><style>
:root { color-scheme: light dark; font: 13px system-ui, sans-serif; }
body { margin: 0; padding: 14px; }
pre { white-space: pre-wrap; background: rgba(127,127,127,.12); padding: 8px; border-radius: 6px; min-height: 3em; }
input { width: 100%; box-sizing: border-box; padding: 5px; font: inherit; margin: 6px 0; }
</style></head><body>
<pre id="status">Loading</pre>
<button id="sync">Sync now</button>
<h4>Access token</h4>
<input id="token" type="password" autocomplete="off" placeholder="Forgejo or GitHub token">
<button id="save">Save token</button>
<script>
const $ = id => document.getElementById(id);
$('sync').onclick = () => { $('status').textContent = 'Syncing'; orca.postMessage({command: 'sync'}); };
$('save').onclick = () => { const t = $('token').value; $('token').value = ''; orca.postMessage({command: 'token', token: t}); };
orca.onMessage(m => { if (m && m.status) $('status').textContent = m.status; });
orca.postMessage({command: 'status'});
</script></body></html>"""


class GitSync(orca.script.ScriptPluginCapabilityBase):
    window = None
    timer = None
    pending = None
    storage_dir = None
    last = "Not synced yet."
    # One sync at a time. A trigger during a sync sets rerun and the running sync loops once more.
    gate = threading.Condition()
    running = False
    rerun = False

    def get_name(self):
        return "Git Sync"

    def has_config_ui(self):
        return True

    def get_config_ui(self):
        return CONFIG_UI

    def get_default_config(self):
        return dict(DEFAULT_CONFIG)

    def settings(self):
        text = self.get_config()
        if text is None or (isinstance(text, str) and not text.strip()):
            return dict(DEFAULT_CONFIG)
        try:
            cfg = json.loads(text)
        except (ValueError, TypeError) as e:
            raise GitError(f"plugin config is not readable ({e}), save it again in the plugin config") from None
        if not isinstance(cfg, dict):
            raise GitError("plugin config is not a JSON object, save it again in the plugin config")
        return {**DEFAULT_CONFIG, **cfg}

    def remember_storage(self):
        # Orca 2.5.0 answers storage() only inside a plugin callback, so every callback caches it for the workers.
        try:
            self.storage_dir = Path(orca.host.plugin.storage())
        except Exception:
            pass

    def make_syncer(self):
        cfg = self.settings()
        storage = self.storage_dir or Path(orca.host.plugin.storage())
        root = data_dir()
        work = preset_folder(root, cfg["preset_folder"])
        for path in (work, storage):
            part = denied_part(path, root)
            if part:
                fix = (
                    "Pick another Preset folder"
                    if path == work
                    else "This is the plugin's own folder, please report it"
                )
                raise GitError(f"Orca blocks plugins from {path} because of the folder name '{part}'. {fix}")
        return Syncer(work, storage / f"git-{work.name}", cfg, hooks_dir=storage / "no-hooks")

    def run_sync(self, startup=False, wait=0.0):
        """Sync now, or ask the running sync to go once more. wait: seconds to wait for it."""
        with self.gate:
            if self.running:
                GitSync.rerun = True
                if wait:
                    self.gate.wait_for(lambda: not self.running, timeout=wait)
                return None
            GitSync.running = True
        try:
            while True:
                result = self.sync_once(startup, wait)
                with self.gate:
                    # Read rerun and go idle in one gate block, or a trigger in between is lost.
                    again = GitSync.rerun and not result.busy
                    GitSync.rerun = False
                    if not again:
                        GitSync.running = False
                        self.gate.notify_all()
                        return result
        except BaseException:
            with self.gate:
                GitSync.running = False
                self.gate.notify_all()
            raise

    def sync_once(self, startup, wait):
        lock = None
        try:
            storage = self.storage_dir or Path(orca.host.plugin.storage())
            lock = FileLock(storage / "sync.lock")
            if lock.acquire(wait=min(wait, 10)):
                result = self.make_syncer().sync()
            else:
                result = SyncResult(busy=True)
        except Exception as e:
            result = SyncResult(error=str(e))
        finally:
            if lock is not None:
                lock.release()
        self.last = result.summary()
        text = self.message(result, startup)
        self.log(text)
        if result.error or result.conflicts or result.pulled or result.deleted:
            warn = bool(result.error or result.conflicts or any(c for _, c in result.deleted))
            # Orca 2.5.0 crashes on a notification before the plater exists, so startup only queues it.
            if startup:
                self.pending = (text, warn)
            else:
                threading.Thread(target=notify, args=(text, warn), daemon=True).start()
        self.post_status(text)
        return result

    def log(self, text):
        try:
            path = (self.storage_dir or Path(orca.host.plugin.storage())) / "sync.log"
            stamp = datetime.datetime.now().isoformat(timespec="seconds")
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"{stamp} {text}\n")
        except Exception:
            pass

    @staticmethod
    def message(result, startup):
        text = result.summary()
        copies = [shown(c) for _, c in result.conflicts if c]
        if copies:
            text += ". Kept the other version as: " + ", ".join(copies) + ". Compare and delete the one you do not want"
        kept = [shown(c) for _, c in result.deleted if c]
        if kept:
            text += ". Deleted here, the other machine's version kept as: " + ", ".join(kept)
            text += ". Delete it if you do not need it"
        if startup and result.pulled:
            text += ". Restart Orca if a pulled preset does not show"
        return text

    def flush_pending(self):
        if self.pending:
            text, warn = self.pending
            self.pending = None
            threading.Thread(target=notify, args=(text, warn), daemon=True).start()

    def sync_later(self):
        if self.timer:
            self.timer.cancel()
        self.timer = threading.Timer(DEBOUNCE_S, self.run_sync)
        self.timer.daemon = True
        self.timer.start()

    def on_load(self):
        self.remember_storage()
        threading.Thread(target=self.run_sync, kwargs={"startup": True}, daemon=True).start()

    def on_unload(self):
        self.remember_storage()
        if self.timer:
            self.timer.cancel()
        self.run_sync(wait=UNLOAD_WAIT_S)

    def on_lifecycle_event(self, event, ctx):
        # Lifecycle events come from the plater, so the UI exists now.
        self.remember_storage()
        self.flush_pending()
        if event == orca.LifecycleEvent.PresetSaved:
            self.sync_later()

    def execute(self):
        self.remember_storage()
        self.flush_pending()
        if self.window is not None and self.window.is_open():
            self.post_status()
        else:
            self.window = orca.host.ui.create_window(
                title="Git Sync",
                html=WINDOW_UI,
                width=460,
                height=320,
                on_message=self.on_message,
                on_close=self.on_close,
            )
        return orca.ExecutionResult.success("Git Sync opened.")

    def on_close(self):
        self.window = None

    def post_status(self, text=None):
        if self.window is not None and self.window.is_open():
            self.window.post({"status": text or self.last})

    def on_message(self, message):
        self.remember_storage()
        command = (message or {}).get("command")
        if command == "sync":
            threading.Thread(target=self.run_sync, daemon=True).start()
        elif command == "token":
            token = str(message.get("token") or "")
            threading.Thread(target=self.store_token, args=(token,), daemon=True).start()
        else:
            self.post_status()

    def store_token(self, token):
        try:
            self.make_syncer().save_token(token)
            self.post_status("Token saved to the system credential store.")
        except Exception as e:
            self.post_status(f"Token not saved: {e}")


@orca.plugin
class GitSyncPackage(orca.base):
    def register_capabilities(self):
        orca.request_permissions(process=declared_commands(find_git()), threading=True)
        orca.register_capability(GitSync)

# Changelog

The section for a version becomes its GitHub release notes and, as plain sentences, its Orca Cloud changelog. Keep each paragraph on one line and write each table cell as a sentence.

## 0.4.5

A preset you delete while a sync is stopped halfway through a merge now stays deleted. Before, the next sync brought it back and pushed it again.

| | |
|---|---|
| Interrupted merges | a preset you delete while a merge is left open, for example after Orca closed mid-sync, stays deleted when the next sync finishes the merge. If the other machine edited that preset, its version is kept as the `(git conflict ...)` copy and the sync message says it was deleted here and names the copy |
| Messages | a sync that keeps such a delete shows a notification. A copy in a subfolder is named with its folder, such as `base/PETG (git conflict ...)` |

## 0.4.4

Git Sync can now sync presets in subfolders, such as `filament/base/`, where Orca keeps filaments made with Create Filament. Thanks to sihawken and woisy00, whose pull request and fork this is built on.

| | |
|---|---|
| Sync subfolders | a new switch in the plugin config, off by default. With it on, `*.json` presets in folders inside `filament/`, `process/` and `machine/` sync both ways, like the ones directly inside. `.info` files, other files and folders named like a preset stay out, as before |
| Switching it on | presets the repo already has in subfolders land in the folder on the next sync. A differing local file at the same path becomes the `(git conflict ...)` copy and the repo's version stays, as on a first sync |
| Switching it off | a clone stays on once a sync ran with it on, and the sync message says so. Git cannot stop checking out subfolders without deleting the presets in them. The README says how to reset the clone |
| Links | with Sync subfolders on, a linked folder inside `filament/`, `process/` or `machine/` stops the sync with a message that names it, since git would replace the link with a real folder. Nothing is read, committed or written through a link |
| Files in the way | with Sync subfolders on, a file that has the name of a folder in the repo, such as a file named `base` inside `filament/`, stops the sync with a message that names it, since git would replace the file with the folder |
| Permission | Orca asks once to allow the new git call `sparse-checkout reapply` |
| Downgrade | going back to 0.4.3 or older after Sync subfolders was on removes subfolder presets from the folder on the next pull that brings changes. They stay in the repo |
| First sync | a preset Orca saves while the first pull runs is kept. Before, the pull could act on the copy it read a moment earlier |

## 0.4.3

Git Sync now runs its full test suite on Windows on every change, and that found three Windows bugs. macOS and Linux were not affected.

| | |
|---|---|
| Large syncs | a sync that hands git more than about 4 KB of input, such as a commit with many changed presets, no longer hangs on Windows. Git now reads its input while the plugin writes it |
| Line endings | a preset saved with Windows line endings now counts as the same as the repo's copy. Before, the first sync made a needless `(git conflict ...)` copy, and a sync resumed after a crash during a merge could keep git's merged file instead of yours |
| Conflict copies | the `(git conflict ...)` copy path uses / on Windows too, so the plugin finds it again on the next sync |
| Interrupted syncs | a sync that stops partway, for example when Orca closes, picks up on the next sync. A preset you saved in between stays, a preset you deleted after the first sync stays deleted, and a preset backup the plugin did not make is left alone |
| Tested | every change now runs the tests on Windows, plus the config page in Microsoft Edge in Orca's sandbox |

## 0.4.2

The Save button in the plugin config works on Windows, and a new install no longer overrides the repo on its first sync. Orca shows the config page in a sandbox without form permission, and WebView2 on Windows then drops a form submit before the page sees it, so Save did nothing there. macOS and Linux were not affected.

| | |
|---|---|
| Config page | Save is a plain button now, Enter in a field saves too, except the Enter that confirms IME input. The page shows Saving, then Saved once Orca stored it. Without an answer from Orca within 3 s it says so, and Orca's own error shows in the Plugins window |
| Preset folder | a Preset folder Orca blocks for plugins, such as one named `config`, `cert` or ending in `.ini`, stops the sync with a message that names the folder. Before, every sync failed with "denied path" |
| Plugin config | a config that is not a JSON object stops the sync with a message. An empty config still means the defaults. Before, the plugin fell back to empty settings and said "no repo URL set" |
| First sync | with no history yet and a repo that has presets, the plugin pulls first. The repo's version stays and a differing local preset becomes the `(git conflict ...)` copy. Before, it committed the local folder as a second root and kept every local preset, so switching to the Orca Cloud install brought back old settings and pushed a copy of each repo preset |
| Offline first sync | commits nothing until the first pull works, so a later sync cannot start a second history |
| Large merges | object reads are split by size, so a merge with long preset names stays under the stdin cap |
| Tested | the config page in headless Chromium with Orca's sandbox. Windows itself is still untested, reports welcome |

## 0.4.1

Syncs work again in OrcaSlicer 2.5. Orca refuses a plugin any file whose path has a part named `config`, and 0.4.0 kept its settings in the clone's `config` file, so syncs failed with "denied path".

| | |
|---|---|
| Settings | go to `config.worktree` in the clone, a file the plugin may write. Git reads it after the clone's `config` once `extensions.worktreeConfig` is on. Only git writes `config` now |
| Upgrade | the first sync drops the `remote "origin"` section 0.4.0 wrote into `config`, so the repo URL, fetch and push are not listed twice, then switches the extension on. History and the saved token stay |
| Permissions | `config --remove-section remote.origin` and `config extensions.worktreeConfig true` are new, so Orca asks once more to allow the git commands |
| One at a time | a save, Sync now, startup and quit can start a sync together. Now one runs and a trigger that arrives meanwhile makes it go once more at the end, however many arrive |
| Quit | waits for the running sync, which then makes its final pass, instead of starting a second one |
| Two Orca windows | a lock file `sync.lock` in the plugin's storage folder keeps two Orca instances from syncing one clone at once. The second shows "another Orca is syncing this clone" and skips |

## 0.4.0

The plugin reads no environment variables and no computer name.

| | |
|---|---|
| Settings | repo URL, branch, author and the switches for hooks, signing, credential helpers, redirects and links go into the clone's own config file in the plugin's storage folder, rewritten before each sync. Your global git config is never written |
| Environment | the plugin reads none and passes git none of its own. Git starts with Orca's environment unchanged, so a `GIT_*` variable set there reaches git. Orca started from the Dock or Start menu has none |
| Prompts | git runs without a terminal, with `credential.interactive=false` and a last credential helper that stops git when the store has no token. So for an https repo URL git never waits on a password prompt, and an askpass program from Orca's environment is not run, on git before 2.47 too. An ssh repo URL logs in through ssh, which may still open its own askpass program for a key passphrase. A missing token reads "no saved token for this repo" |
| Token save | waits for a running sync, so a sync never fetches and pushes with different settings |
| Author | the default commit author is `OrcaSlicer`, and a commit reads `presets: N change(s)`, without the computer name. Set Commit author name in the config to tell computers apart |
| Upgrade | an existing clone keeps its history and syncs on as before. The plugin adds its settings below what `git init` wrote. A `git-<folder>-run` folder appears next to the clone |
| Permissions | `init` is now `init -q --bare`, so Orca asks once more to allow the git commands |
| No git | a computer without git (Windows included), or a Mac without the command line tools, gets "git was not found" and what to install instead of an OS error |

## 0.3.2

Sync touches only preset json, and the token goes only to the plugin's credential store.

| | |
|---|---|
| Commits | only `*.json` directly inside `filament/`, `process/` and `machine/` are staged, picked by name. A `.gitignore` in the folder or a file the repo already tracks can no longer get anything else committed. `.info` files are never committed. Links and folders named like a preset are skipped |
| Pulls | only preset json is written to the preset folder. Other files in the repo stay in git. A link in the repo arrives as a plain file, and a folder named like a preset is not checked out. A submodule named like a preset arrives as an empty folder, which is never read or committed |
| Open merges | a merge git left open, for example a preset deleted on one side and edited on the other, is finished on the next sync. A preset you saved in between stays yours, and the other version is kept as a copy. A merge git could finish by itself is committed at once and not reopened. If Orca stops before the conflict copy for it is written, the copy is not made later, and the other version stays only in the repo history |
| Extra tracked files | files in the repo other than preset json no longer sync. They stay in the repo as they are. Ones an older version checked out are removed from the folder on the next pull that brings changes. Ones you or Orca edited, `.info` files included, stay in the folder and no longer stop the sync, unless Orca rewrites one while a pull has it set aside and the repo changed it too. Syncs then stop with git's "local changes would be overwritten" until you remove the leftover `<name>.ogs-aside` copy by hand. Only clones made by 0.3.1 or older have such files. The plugin never stages them or deletes them from the repo. When an unpushed commit from an older version changed one and the repo changed it too, the repo's version wins and nothing is written to the folder. A file you name `<name>.ogs-aside` in the preset folder is renamed back to `<name>` on the next sync, if no `<name>` is there |
| Large syncs | the commit message lists changed paths up to about 12 KB and then counts the rest, so a normal sync or merge with hundreds of presets no longer fails. The exception is an open merge finished on the next sync with very many long preset names (seen at about 100 presets with 100-character names). That sync fails each time until the open merge is aborted by hand in the plugin's storage folder |
| Token | credential helpers from your own git config are cleared for the plugin's git calls. A global `store` helper no longer gets a copy. If you relied on your own helper and never saved a token in the Git Sync window, save it there once |
| Redirects | not followed. A moved or renamed repo, or a URL your host redirects, now fails with a message. Set the final URL, often the one ending in `.git` |
| Permissions | the `add` and `status` commands changed and `update-index -z --index-info` is new, so Orca asks once more to allow the git commands |

## 0.3.1

Releases publish themselves.

| | |
|---|---|
| Orca Cloud | each release also goes to the Git Sync listing on Orca Cloud. Subscribed users get it through the Update button in Plugins |
| Plugin | no change to the sync itself |
| Moving to Orca Cloud | remove the local install before you subscribe. The two may keep separate plugin storage, so the token, the clone and the log would start fresh, and two copies could sync the same folder |

## 0.3.0

Git gets only what it needs from your environment.

| | |
|---|---|
| Environment | git sees `PATH`, `HOME`, `LANG`, `TMPDIR`, plus the credential helper variables on Windows (`SYSTEMROOT`, `USERPROFILE`, `APPDATA`, `LOCALAPPDATA`) and Linux (`DBUS_SESSION_BUS_ADDRESS`, `XDG_RUNTIME_DIR`). Tokens and API keys in your shell never reach git |
| Plugin review | still lists "Reads environment variables": the allowlist is read from the environment, see the README |
| Tested | macOS and Linux. Windows is untested, reports welcome |

## 0.2.0

Runs on Windows and Linux too.

| | |
|---|---|
| git | found per OS: Homebrew or Xcode git on macOS, Git for Windows, the distro git on Linux |
| Token | stored by the OS credential store: macOS keychain, Windows Credential Manager, libsecret on Linux (in-memory cache when libsecret is missing) |
| Tested | macOS and Linux. Windows is untested, reports welcome |

## 0.1.0

First release. Syncs OrcaSlicer user presets (printers, filaments, processes) through a git repo, so two Macs or two people share one set of presets with full history.

| | |
|---|---|
| Orca | 2.5 plugin API (experimental upstream) |
| Install | download `orca_git_sync.py`, Orca > Plugins > Browse plugins > Install local plugin |
| Needs | git on the Mac (Xcode command line tools or Homebrew) |
| Auth | HTTPS token in the macOS keychain |

Conflicts keep both versions (`<name> (git conflict <date>)`), a delete against an edit keeps the edit, and it never force-pushes. See the README for the details.

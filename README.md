# myclaude

**One terminal launcher for every Claude Code account you have, with one shared session list,
and pinned sessions that come back after a reboot.**

`myclaude` is a single Python file with no dependencies beyond Python 3 and Claude Code
itself. Type `myclaude` instead of `claude`. A full-screen picker shows every Claude Code
session for the current folder, from **every** profile (account) on the machine. Pick one,
pick the profile to run it with, and you are back in the conversation, even if a different
account started it.

```
myclaude · /home/me/code/webshop
Pick a session  (Enter choose · p pin · P pinned only · a all folders · r refresh · q quit)
    updated  pid        profile        session   title
   ＋ New session
●       now  48211      work           d207c085  Checkout refactor
 ⟳   7m ago             personal       fb2fdb61  Flaky payment test
    20m ago             api-01         f3399e9b  Migrate to the new tax API
     1d ago             work           8ee388e1  Add the order-export endpoint
───────────────────────────────────────────────────────────────────────────────
Flaky payment test    folder: ~/code/webshop
first: the payment test fails one run in ten, find out why
last:  ok, now pin the seed and rerun it 50 times
~/code/webshop  ·  branch main  ·  812 KB  ·  ran in: personal, work
⟳ auto-restart · profile personal · model profile default · this session
```

---

## Contents

- [Why](#why)
- [Features](#features)
- [Requirements](#requirements)
- [Install](#install)
- [Profiles: how myclaude finds your accounts](#profiles-how-myclaude-finds-your-accounts)
- [Using the picker](#using-the-picker)
- [All folders, and moving your shell there](#all-folders-and-moving-your-shell-there)
- [Shared sessions: any profile can resume any session](#shared-sessions-any-profile-can-resume-any-session)
- [Pins: sessions that restart after a reboot](#pins-sessions-that-restart-after-a-reboot)
- [Command-line reference](#command-line-reference)
- [Files myclaude reads and writes](#files-myclaude-reads-and-writes)
- [Environment variables](#environment-variables)
- [How it works inside](#how-it-works-inside)
- [Tests](#tests)
- [Troubleshooting](#troubleshooting)
- [Limitations](#limitations)
- [License](#license)

---

## Why

Claude Code keeps everything (logins, settings and session transcripts) in one config
folder, `~/.claude` by default. With `CLAUDE_CONFIG_DIR` you can run several separate
installs side by side: a work subscription, a personal one, a few API-key accounts. That
works, but:

- `claude --resume` only shows sessions of **the profile you started it with**. A
  conversation begun on one account is invisible to the others.
- When one account hits its usage limit in the middle of a task, you cannot simply carry on
  with another account.
- You have to remember which profile, which folder and which session id you were in.
- After a reboot, the five sessions you had open are gone and must be found and resumed one
  by one.

`myclaude` fixes all four.

## Features

- **One list, every profile.** Sessions for the current folder from `~/.claude` and every
  profile under `~/.claude-profiles/`, newest first, with title, first and last prompt,
  git branch, size, and which profiles have run it.
- **Live status.** A session that is open right now in some terminal is marked `●` with
  its process id, so you don't resume the same conversation twice by accident.
- **Resume with any profile.** The session is made resumable in the profile you pick,
  using hard links, so all profiles keep sharing one history (see below).
- **All folders.** Press `a` to see recent sessions of every folder, with a folder column.
  Picking one moves to that folder first: claude always runs there, and with the optional
  shell function your shell moves there too.
- **Pins.** Press `p` to pin a session: it reopens in its own terminal tab after every
  login, with the profile and model you chose, either exactly that session or the newest
  session of its folder (so `/clear` does not leave the pin behind).
- **Profile overview.** Each profile is shown as a claude.ai login or an API-key profile,
  and marked when it is not logged in or has no key yet.
- **No dependencies.** One file, the Python 3 standard library (`curses`), nothing to
  install with pip.

## Requirements

- Linux or macOS with **Python 3.8+** (the `curses` module ships with Python there).
  Windows is not supported (no `curses` and no hard links on most setups); WSL works.
- **Claude Code** (`claude`) on your `PATH`.
- For pins that restart at login: a **GNOME** desktop with the
  [**Ptyxis**](https://gitlab.gnome.org/chergert/ptyxis) terminal (the default terminal
  in recent Ubuntu and Fedora), and a desktop that honours
  `~/.config/autostart/*.desktop` entries. Everything else works without them.

## Install

```sh
git clone https://github.com/Filprots/myclaude.git ~/src/myclaude
mkdir -p ~/.local/bin
ln -s ~/src/myclaude/myclaude ~/.local/bin/myclaude    # ~/.local/bin must be on your PATH
```

Then, optionally:

```sh
# let a picked session from another folder move your shell there first (bash or zsh)
echo 'eval "$(myclaude --shell-init)"' >> ~/.bashrc     # or ~/.zshrc

# restart pinned sessions at every login (GNOME + Ptyxis)
myclaude --install-autostart
```

To update: `git -C ~/src/myclaude pull`. To uninstall: `myclaude --uninstall-autostart`,
remove the symlink and the `eval` line, and delete `~/.claude-profiles/myclaude-*.json`.

## Profiles: how myclaude finds your accounts

A **profile** is a Claude Code config folder. `myclaude` finds:

| Profile name | Folder | Notes |
|---|---|---|
| `default` | `~/.claude` | the normal Claude Code install |
| `<name>` | `~/.claude-profiles/<name>/` | any sub-folder that has a `settings.json` or a `projects/` folder |

Set `CLAUDE_PROFILES_DIR` to use another parent folder instead of `~/.claude-profiles`.

### Making a profile

A profile is just a folder that Claude Code was started with:

```sh
mkdir -p ~/.claude-profiles/work/projects
CLAUDE_CONFIG_DIR=~/.claude-profiles/work claude      # log in once with /login
```

An **API-key profile** bills an Anthropic API key instead of a claude.ai subscription. Put
an `apiKeyHelper` in its `settings.json` that prints the key, for example from a file
only you can read:

```sh
mkdir -p ~/.claude-profiles/api-01/projects
install -m 600 /dev/null ~/.claude-profiles/api-01/api-key   # paste the key into this file
cat > ~/.claude-profiles/api-01/settings.json <<'EOF'
{ "apiKeyHelper": "cat ~/.claude-profiles/api-01/api-key" }
EOF
```

The profile picker labels each profile:

| Label | Meaning |
|---|---|
| `login` | a claude.ai login is stored |
| `login (not logged in yet)` | no credentials yet: run `/login` once in that profile |
| `api` | `apiKeyHelper` is set and the `api-key` file is not empty (or there is none) |
| `api (no key yet)` | `apiKeyHelper` is set but `<profile>/api-key` is empty |

Profiles without credentials are shown in red. `myclaude` never reads, prints or copies a
key or a credential; it only checks whether the files exist.

## Using the picker

Run `myclaude` in a project folder. There are two steps.

**1. Pick a session.** The first row, **＋ New session**, starts a fresh conversation here.
Every other row is an earlier session:

| Column | Meaning |
|---|---|
| `●` | the session is open right now (yellow row) |
| `⟳` / `·` | the session is pinned, with auto-restart on / off |
| `updated` | when its transcript last changed |
| `pid` | the process running it now; `bg` = a background session |
| `profile` | the profile with the newest copy of it |
| `session` | the first 8 characters of its id |
| `folder` | (all-folders and pinned views) the folder it belongs to |
| `title` | the `/rename` title, else Claude's generated title, else the first prompt |

The panel at the bottom shows the highlighted session in full: title and folder, first and
last prompt, path, git branch, size, every profile that has run it, and its pin.

**2. Pick a profile.** The profile that ran the session (or, for a new session, the one you
used last) is preselected. Enter starts `claude`, or `claude --resume <id>`, with it.

### Keys

| Key | Where | Action |
|---|---|---|
| `↑` `↓` / `j` `k` | lists | move |
| `PgUp` `PgDn` `Home` | lists | move faster / to the top |
| `Enter` / `→` | lists | choose |
| `a` | sessions | toggle this folder / all folders |
| `P` | sessions | toggle pinned sessions only (from every folder) |
| `p` | sessions | open the pin form for the highlighted session |
| `r` | sessions | re-read sessions, profiles and pins |
| `Esc` `Backspace` `←` | profiles | back to sessions |
| `Esc` / `q` | sessions | quit without starting anything |

Anything after `--` is passed to `claude` unchanged:

```sh
myclaude -- --permission-mode plan
```

## All folders, and moving your shell there

`a` (or `myclaude --all`) lists the 60 most recent sessions of **every** folder, with a
`folder` column (`~` for your home, cut from the left when long), and the detail panel
names the folder in full. If it is not where you are, it says
`(Enter moves there first)`.

When you pick a session that belongs to another folder:

- **claude always runs in the session's folder.** Claude Code stores sessions per folder,
  and a session resumed elsewhere would not be found.
- **Your shell can move there too**, so that when claude exits (or you suspend it with
  `Ctrl+Z`) you are in the project, not where you started. A program cannot change the
  folder of the shell that started it, so this needs a small shell function. Add it to
  `~/.bashrc` or `~/.zshrc`:

  ```sh
  eval "$(myclaude --shell-init)"
  ```

  It defines a `myclaude` function that runs the real `myclaude`. If you pick a session in
  another folder, `myclaude` writes the folder and the launch to a temporary hand-off
  file and exits. The function then `cd`s your shell there and runs
  `myclaude --resume-session <id> --profile <name>`, which resumes it. Sessions in the
  current folder, and new sessions, start directly as before.

Without the function, `myclaude` prints a one-line reminder of how to add it, and still
runs claude in the right folder.

## Shared sessions: any profile can resume any session

Claude Code only resumes sessions stored in its own config folder
(`<profile>/projects/<encoded-folder>/<session-id>.jsonl`). Before resuming, `myclaude`
**hard-links** the transcript into the chosen profile, together with:

- the session's sub-folder (sub-agent transcripts, tool results), and
- its `file-history/<session-id>/` checkpoints (used by `/rewind`).

A hard link is one file with two names, so whichever profile continues the conversation,
every profile sees the same, growing history. Nothing is copied, and no extra disk space is used.

If Claude Code ever rewrites a transcript instead of appending to it, the two names become two
different files. `myclaude` notices: it treats the **newest** copy as the session, and moves
the older one aside as `<id>.jsonl.split-<time>`. Nothing is deleted.

Hard links only work inside one filesystem: keep `~/.claude` and `~/.claude-profiles` on the
same disk.

## Pins: sessions that restart after a reboot

Highlight a session and press **`p`**:

| Field | Values |
|---|---|
| Auto-restart after reboot | on / off (an off pin is kept, but not started) |
| Profile | any profile; marked `(missing!)` if it no longer exists |
| Model | the profile's default, `fable`, `opus`, `sonnet` or `haiku` (passed as `--model`) |
| Resume | **exactly this session**, or **the newest session in its folder**: it follows you after `/clear` or a fork |
| Tab title | the terminal tab's title (default: the session title) |

`↑`/`↓` choose a field, `←`/`→` or `Space` change it, `Enter` on the title edits it, **`s`**
saves, **`x`** removes the pin, `Esc` cancels.

At login (after `myclaude --install-autostart`), `myclaude --autostart` opens **one Ptyxis
window with one tab per enabled pin**. Each tab starts in the pin's folder, resumes the
session with the pin's profile and model, and drops to a normal shell when claude exits.
It skips:

- a pin whose session is **already open** (so a session is never resumed twice),
- a pin whose folder no longer exists,
- a pin with auto-restart off.

If a pinned session was deleted, its tab starts a new session in the pin's folder instead.

`myclaude --pins` lists the pins in the shell; `myclaude --autostart --dry-run` prints the
terminal commands it would run, without running them.

## Command-line reference

| Command | What it does |
|---|---|
| `myclaude` | open the picker for the current folder |
| `myclaude --all` | open the picker on all folders |
| `myclaude -- <args>` | pass `<args>` to `claude` |
| `myclaude --resume-session <id> [--profile NAME] [--model M] [-- <args>]` | resume a session without the picker, in its own folder; `<id>` may be a unique prefix; the profile defaults to the one with the newest copy |
| `myclaude --shell-init` | print the bash/zsh function for `eval` (see above) |
| `myclaude --pins` | list pinned sessions |
| `myclaude --launch-pin <id>` | start one pin in the current terminal (what each tab runs) |
| `myclaude --autostart [--delay N] [--dry-run]` | open every enabled pin as a Ptyxis tab, after waiting `N` seconds |
| `myclaude --install-autostart` | write `~/.config/autostart/myclaude-pins.desktop` (runs `--autostart --delay 5` at login) |
| `myclaude --uninstall-autostart` | remove it |
| `myclaude --help` | short help |

## Files myclaude reads and writes

| Path | Read / write | Contents |
|---|---|---|
| `~/.claude/`, `~/.claude-profiles/*/` | read | `settings.json`, `projects/**/*.jsonl` (transcripts), `sessions/*.json` (running sessions); the existence of `.credentials.json`, `.claude.json`, `api-key` |
| `<profile>/projects/…`, `<profile>/file-history/…` | **write** (hard links only) | when a session is resumed with a profile that did not have it |
| `~/.claude-profiles/myclaude-state.json` | read / write | the last profile you used |
| `~/.claude-profiles/myclaude-pins.json` | read / write | your pins |
| `~/.config/autostart/myclaude-pins.desktop` | write | the login entry (only with `--install-autostart`) |
| `$TMPDIR/myclaude-handoff.*` | write / delete | the shell function's one-time hand-off file |

`myclaude` never sends anything over the network.

`myclaude-pins.json` looks like this:

```json
{"pins": {
  "fb2fdb61-…": {"enabled": true, "profile": "personal", "model": null,
                 "follow": "session", "cwd": "/home/me/code/webshop",
                 "title": "Flaky payment test", "pinned_at": "2026-12-06 17:20"}
}}
```

## Environment variables

| Variable | Effect |
|---|---|
| `CLAUDE_PROFILES_DIR` | the parent folder of the profiles (default `~/.claude-profiles`) |
| `CLAUDE_CONFIG_DIR` | set by `myclaude` for the claude it starts (removed for `default`) |
| `MYCLAUDE_HANDOFF` | set by the shell function; not for direct use |
| `ESCDELAY` | set to 25 ms if unset, so `Esc` reacts at once |

## How it works inside

- **Reading sessions.** For each transcript, `myclaude` reads the first real user prompt
  from the top and the last one from the end, without parsing the whole file, so large
  sessions list quickly. Sub-agent and SDK sessions, empty sessions and system messages
  (`<system-reminder>` and the like) are left out. A `/rename` title wins over the
  generated title.
- **One session, many copies.** The same session id can live in several profiles; the newest
  copy decides the row, and `ran in:` lists all of them.
- **Running sessions** come from each profile's `sessions/*.json` whose process is still
  alive.
- **Launching** replaces `myclaude` with `claude` (`exec`), so there is no wrapper process
  left over, and signals and the terminal go straight to claude.
- **Autostart** starts the first Ptyxis window detached and waits for it to register on the
  session bus before adding tabs (a first Ptyxis instance never returns otherwise).

## Tests

```sh
pip install pexpect          # the only test dependency
python3 tests/test_myclaude_pins.py
```

The test builds a throwaway `HOME` with two profiles and a few sessions, puts a fake
`claude` on `PATH` that just prints its folder, profile and arguments, and drives the real
terminal UI with keystrokes. It covers pinning, the pinned view, `--pins`, `--launch-pin`,
`--autostart --dry-run`, the login entry, the all-folders folder column, the shell
function moving the shell, and `--resume-session`. It touches nothing outside its temp
folder.

## Troubleshooting

- **A session is missing from the list.** Only interactive sessions with at least one real
  prompt are shown. In all-folders view only the 60 newest; use `myclaude` in that folder
  instead.
- **"Resuming it twice makes two branches of one conversation."** The session is open in
  another terminal. Resuming it again is allowed, but the two will diverge.
- **A profile is red.** Log in once with `CLAUDE_CONFIG_DIR=<profile> claude` and `/login`,
  or paste the key into `<profile>/api-key`.
- **Pins did not open after login.** Check `~/.config/autostart/myclaude-pins.desktop`
  exists (`myclaude --pins` says so), that `ptyxis` is installed, and try
  `myclaude --autostart --dry-run`.
- **The shell did not move.** Open a new terminal after adding the `eval` line, and check
  `type myclaude` says it is a function.
- **`Invalid cross-device link`.** `~/.claude` and the profiles are on different
  filesystems; hard links cannot span them.

## Limitations

- Pins at login need GNOME and Ptyxis; other terminals are not supported yet.
- Shell integration covers bash and zsh, not fish.
- `myclaude` relies on Claude Code's on-disk layout (`projects/`, `sessions/`,
  `file-history/`). It is not an official interface and may change with a Claude Code
  release.
- Not affiliated with or endorsed by Anthropic. "Claude" and "Claude Code" are Anthropic's.

## License

MIT, see [LICENSE](LICENSE).

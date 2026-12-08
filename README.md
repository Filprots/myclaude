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
- [Live sessions: mirror a running session from another terminal or machine](#live-sessions-mirror-a-running-session-from-another-terminal-or-machine)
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
- **Live sessions (mirroring).** Every claude that `myclaude` starts can be attached from
  another terminal: on the same machine, or from another of your machines over ssh. All
  attached terminals show the same screen and can type; the size follows the terminal that
  typed last. Press `R` to see the live sessions on all your machines.
- **Profile overview.** Each profile is shown as a claude.ai login or an API-key profile,
  and marked when it is not logged in or has no key yet.
- **No dependencies.** Two files (`myclaude` and `myclaude_live.py`, kept side by side), the
  Python 3 standard library, nothing to install with pip (the optional manual test harness
  uses `pyte` in its own venv).

## Requirements

- Linux or macOS with **Python 3.8+** (the `curses` module ships with Python there).
  Windows is not supported (no `curses` and no hard links on most setups); WSL works.
- **Claude Code** (`claude`) on your `PATH`.
- For pins that restart at login: a **GNOME** desktop with the
  [**Ptyxis**](https://gitlab.gnome.org/chergert/ptyxis) terminal (the default terminal
  in recent Ubuntu and Fedora), and a desktop that honours
  `~/.config/autostart/*.desktop` entries. Everything else works without them.
- For live sessions on other machines: `ssh` from each machine to the others with a key
  (no password prompt), as the user who runs the sessions there, and `myclaude` installed
  there too. Machines are found with [Tailscale](https://tailscale.com) (`tailscale status`)
  or listed by hand. Live sessions on the same machine need nothing extra.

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
| `R` | sessions | live sessions on this machine and your other machines |
| `Enter` / `w` | live | attach (interactive) / watch only |
| `r` | live | ask the machines again |
| `Esc` `Backspace` `←` `R` | live | back to sessions |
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

## Live sessions: mirror a running session from another terminal or machine

You started a long task in a terminal on one computer and walked over to another. With
myclaude you open the same session there, live: the same screen, and you can type into it.

```sh
myclaude            # then press R, pick the session, Enter
# or directly:
myclaude --live --remote                 # what runs here and on the other machines
myclaude --attach workbox:fb2fdb61       # attach to a session on the machine "workbox"
myclaude --attach fb2fdb61 --watch       # a session on this machine, view only
```

Detach with **`Ctrl+\` twice**: the session goes on where it runs. When the session ends,
every attached terminal is told and returns to its shell.

### How it works

A terminal program cannot be taken over once it runs in some terminal window: only that
window can show it. So `myclaude` no longer replaces itself with `claude`. It starts claude
under a small **holder**: claude runs on the holder's own pseudo-terminal, and the holder
passes everything through to the terminal you started it in. Nothing changes there: same
keys, colours, mouse, clipboard. The holder also listens on a unix socket,
`~/.claude-profiles/live/<pid>.sock`, readable and writable only by you. `myclaude --attach`
connects a terminal to that socket. For another machine, it runs `ssh <machine> myclaude
--bridge <id>`, which only relays bytes between ssh and the socket; your terminal and the
viewer stay on your machine. ssh logs in and encrypts, and no network port is opened.

A terminal that attaches later first gets the terminal modes claude has switched on
(bracketed paste, cursor keys, focus reports, the alternate screen, kitty keyboard /
modifyOtherKeys), so pasting and keys behave as in the starting terminal. Detaching switches
them off again and leaves your shell screen as it was.

### Images from the machine you are on

Claude reads a pasted image (`Ctrl+V`) from the clipboard of the machine it runs on, and a
dragged-in file names a path on your computer. So when you are attached **from another
machine**, myclaude handles both on your side:

- `Ctrl+V` with an image on **your** clipboard (Wayland `wl-paste`, or X11 `xclip`) sends the
  image to the session's machine; the holder saves it in `~/.claude-profiles/live/pastes/`
  (owner only) and pastes its path, and claude attaches it (`[Image #1]`). With no image on
  your clipboard, `Ctrl+V` goes to claude unchanged.
- Dropping image files (png, jpg, gif, webp) into the terminal sends them the same way.
- The saved images are deleted when the session ends.

On the same machine nothing is intercepted: claude already sees your clipboard and files.
Voice input (hold Space) records with the microphone of the machine claude runs on; it is
not forwarded.

### The size of the screen

A text UI like Claude Code is drawn for one terminal size at a time; it cannot show 120
columns in one window and 80 in another. So the session has one size, and the rule is:
**the terminal that typed last decides it.**

- When you attach, the session takes your size, and claude redraws for it. Your own
  window looks right at once.
- When someone types in the original terminal again, the size goes back to that one.
  Each terminal that is not the "driver" shows the screen drawn for the other size until it
  types.
- When the driving terminal resizes its window, claude follows.
- When the driver detaches, the size goes back to the terminal where the session started.
- `--watch` (or `w` in the live list) attaches **view only**: it never types and never
  changes the size. Its window title says which size the session has and who set it, and
  warns when your window is smaller than that (make it bigger to see everything), with
  claude's own title inside it. Mouse reporting is off in a watch window, so the mouse
  selects text there.

Answers a terminal sends by itself (to claude's questions about the terminal, focus in or
out) are not "typing": only the original terminal answers claude, and they never move the
size.

### Finding your machines

`R` and `--live --remote` ask every machine at once, over ssh with a 4-second timeout
(`ssh <machine> myclaude --live --json`). The machines are:

- the lines of `~/.claude-profiles/myclaude-hosts.conf` if that file exists: one ssh target
  per line (`workbox`, `me@10.0.0.7`, an alias from `~/.ssh/config`), `#` comments allowed;
- otherwise, the online Linux machines in `tailscale status`.

A machine that does not answer is listed as unreachable with ssh's reason. ssh must log in
without a prompt (a key, `BatchMode`), as the user who runs the sessions there. On the
remote side `myclaude` is looked up on `PATH`, then in `~/.local/bin`; `myclaude` itself
finds `claude` the same way (also `~/.claude/local`), so it works from a plain
`ssh <machine> myclaude …` too.

### Ctrl+Z

Claude's own suspend cannot work under a holder (it would have no shell to return to), so
the holder does it: `Ctrl+Z` in the original terminal stops claude and the holder together
and gives you your shell; `fg` brings both back and redraws. An attached terminal cannot
suspend the session.

### Limits

- Only sessions started by this version of `myclaude` can be attached. A session started
  earlier, or with plain `claude`, is listed as "not mirrorable"; restart it through
  myclaude once.
- A terminal that attaches later sees the screen as claude draws it now. Claude redraws
  the conversation on a size change, but what scrolled out of claude's own view before you
  attached is in its history (`Ctrl+O`, the transcript), not in your scrollback.
- A view-only window smaller than the session shows it wrapped. Make the window bigger, or
  attach interactively so the session takes your size.
- Images from another machine need `wl-paste` or `xclip` there; macOS clipboards are not read
  yet (dropping a file works).
- Closing the original terminal ends the session, as it always did; attached terminals
  are told.
- `MYCLAUDE_HOLD=0` starts claude without a holder (the old `exec`).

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
| `myclaude --live [--remote] [--json]` | the sessions running now on this machine (and, with `--remote`, on your other machines); `--json` is what `R` asks the other machines for |
| `myclaude --attach [machine:]<id> [--watch]` | attach this terminal to a live session; `<id>` is a session id (a unique prefix is enough) or a holder pid; `Ctrl+\` twice detaches |
| `myclaude --hosts` | the machines `R` and `--remote` ask |
| `myclaude --bridge <id>` | relay a holder's socket over stdin/stdout (what `--attach machine:id` runs there over ssh) |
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
| `~/.claude-profiles/live/<pid>.sock`, `<pid>.json` | write / delete | a running holder's socket (mode 600, folder 700) and its description: session, folder, profile, size, who drives, who watches |
| `~/.claude-profiles/myclaude-hosts.conf` | read | optional list of machines for `R` and `--remote` |

`myclaude` sends nothing over the network itself. Only `R`, `--live --remote` and
`--attach machine:…` run `ssh` (and `tailscale status` to find machines).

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
| `MYCLAUDE_HOLD` | `0` starts claude without a holder (it cannot be attached then) |
| `MYCLAUDE_HOLDER` | set by the holder for the claude it runs (its pid) |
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
- **Launching** runs `claude` under the holder (see *Live sessions*): one small Python
  process that relays bytes between claude's pseudo-terminal, your terminal and any
  attached terminals. Without a terminal (stdin or stdout not a tty) or with
  `MYCLAUDE_HOLD=0` it replaces itself with `claude` (`exec`) as before.
- **The socket protocol** is frames of one type byte, a 4-byte length and a payload:
  hello / input / window size from a viewer; output / size / exit from the holder. A viewer
  that stops reading is dropped, never the session.
- **Autostart** starts the first Ptyxis window detached and waits for it to register on the
  session bus before adding tabs (a first Ptyxis instance never returns otherwise).

## Tests

```sh
pip install pexpect          # the only test dependency (pins tests)
python3 tests/test_myclaude_pins.py
python3 tests/test_myclaude_live.py    # standard library only
```

The test builds a throwaway `HOME` with two profiles and a few sessions, puts a fake
`claude` on `PATH` that just prints its folder, profile and arguments, and drives the real
terminal UI with keystrokes. It covers pinning, the pinned view, `--pins`, `--launch-pin`,
`--autostart --dry-run`, the login entry, the all-folders folder column, the shell
function moving the shell, and `--resume-session`. It touches nothing outside its temp
folder.

`test_myclaude_live.py` runs the holder around a tiny fake terminal program that prints its
size whenever it changes and echoes what it reads, and attaches viewers through real
pseudo-terminals. It checks pass-through, attaching, the size rule (attach takes the size,
typing takes it back, `--watch` never types or resizes, the size returns after a detach),
terminal answers not counting as typing, `Ctrl+\` twice, `Ctrl+Z` and `fg` in a real
shell, the socket's permissions, `--live --json`, clean-up when the program ends, and the
whole path through the picker: start a session, find it with `R`, attach with `Enter`. It also
covers the terminal modes a late viewer gets, the watch title and mouse, a viewer through
`--bridge` sending an image from its clipboard and a dropped image file, `Ctrl+V` without an
image, and finding `claude` in `~/.local/bin` past a dead link on `PATH`.

`tests/tools/ptyd` is a harness for checking the real Claude Code by hand: named terminals of
any size whose screens you can read row by row (it uses `pyte`, which `tests/tools/ptyd`
installs into `tests/tools/.venv` on first use).

```sh
tests/tools/ptyd serve &
tests/tools/ptyd spawn A 120 40 && tests/tools/ptyd send A 'myclaude\r'
tests/tools/ptyd spawn B 80 24  && tests/tools/ptyd send B 'myclaude --attach <id>\r'
tests/tools/ptyd screen B        # what B shows; also: wait, diff A B, resize, typelat
tests/tools/ptyd quit
```

Two things to know when driving Claude Code with it: Claude runs in the alternate screen
with mouse tracking (scroll its history with wheel events, not the terminal's scrollback),
and it puts a no-break space after the `❯` prompt.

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
- **`R` says a machine is unreachable.** Try `ssh -o BatchMode=yes <machine> true`: it
  must log in without asking anything. Then `ssh <machine> myclaude --live` must work
  there.
- **A live session says "not mirrorable".** It was started before this version, or with
  plain `claude`. Quit it and resume it through `myclaude`.
- **The attached screen looks garbled.** Your window is a different size and someone else
  is driving: type a character and delete it to take the
  size, or make a view-only window bigger.
- **`Invalid cross-device link`.** `~/.claude` and the profiles are on different
  filesystems; hard links cannot span them.

## Limitations

- Pins at login need GNOME and Ptyxis; other terminals are not supported yet.
- Shell integration covers bash and zsh, not fish.
- Live sessions on other machines need ssh between them; Windows is not supported.
- `myclaude` relies on Claude Code's on-disk layout (`projects/`, `sessions/`,
  `file-history/`). It is not an official interface and may change with a Claude Code
  release.
- Not affiliated with or endorsed by Anthropic. "Claude" and "Claude Code" are Anthropic's.

## License

MIT, see [LICENSE](LICENSE).

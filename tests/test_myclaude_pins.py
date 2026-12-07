#!/usr/bin/env python3
"""Tests for myclaude pins (auto-restart after reboot), run in a throwaway HOME.

    python3 desktop/claude-profiles/tests/test_myclaude_pins.py

Builds a fake HOME with two profiles and three sessions, a fake `claude` on PATH that
prints its arguments and CLAUDE_CONFIG_DIR, then drives the TUI with pexpect (keys in,
the pins file out) and checks --pins, --autostart --dry-run, --launch-pin and
--install-autostart. Touches nothing outside the temp folder. Needs pexpect.
"""
import json, os, shutil, subprocess, sys, tempfile, time
import pexpect

MYCLAUDE = os.path.realpath(os.path.join(os.path.dirname(__file__), "..", "myclaude"))
T = tempfile.mkdtemp(prefix="myclaude-test-")
HOME = os.path.join(T, "home")
PROFS = os.path.join(HOME, ".claude-profiles")
BIN = os.path.join(T, "bin")
W1 = os.path.join(T, "work", "alpha")
W2 = os.path.join(T, "work", "beta")
S_OLD, S_NEW, S_B = "aaaaaaaa-0000-0000-0000-000000000001", "aaaaaaaa-0000-0000-0000-000000000002", "bbbbbbbb-0000-0000-0000-000000000003"
fails = []


def enc(p):
    import re
    return re.sub(r"[^A-Za-z0-9]", "-", p)


def session(profile, cwd, sid, prompt, mtime):
    # Claude writes compact JSON, and myclaude matches '"type":"user"' without spaces
    d = os.path.join(PROFS, profile, "projects", enc(cwd))
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, sid + ".jsonl")
    with open(p, "w") as f:
        f.write(json.dumps({"type": "user", "cwd": cwd, "entrypoint": "cli", "gitBranch": "main",
                            "message": {"role": "user", "content": prompt}}, separators=(",", ":")) + "\n")
        f.write(json.dumps({"type": "ai-title", "aiTitle": prompt.title()}, separators=(",", ":")) + "\n")
    os.utime(p, (mtime, mtime))


def setup():
    for d in (W1, W2, BIN, os.path.join(HOME, ".claude")):
        os.makedirs(d, exist_ok=True)
    for n in ("team-a", "team-b"):
        os.makedirs(os.path.join(PROFS, n), exist_ok=True)
        json.dump({}, open(os.path.join(PROFS, n, "settings.json"), "w"))
        open(os.path.join(PROFS, n, ".credentials.json"), "w").write("{}")
    now = time.time()
    session("team-a", W1, S_OLD, "old alpha work", now - 3600)
    session("team-a", W1, S_NEW, "new alpha work", now - 60)
    session("team-b", W2, S_B, "beta work", now - 120)
    with open(os.path.join(BIN, "claude"), "w") as f:
        f.write('#!/bin/sh\necho "FAKECLAUDE pwd=$(pwd) cfg=$CLAUDE_CONFIG_DIR args=$*"\n')
    os.chmod(os.path.join(BIN, "claude"), 0o755)


def env():
    e = dict(os.environ, HOME=HOME, PATH=BIN + ":" + os.environ["PATH"], TERM="xterm-256color")
    e.pop("CLAUDE_PROFILES_DIR", None)
    e.pop("CLAUDE_CONFIG_DIR", None)
    return e


def run(*args):
    return subprocess.run([MYCLAUDE, *args], env=env(), capture_output=True, text=True, timeout=30)


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else "  -- " + str(detail)[:600]))
    if not ok:
        fails.append(name)


def pins():
    try:
        return json.load(open(os.path.join(PROFS, "myclaude-pins.json")))["pins"]
    except FileNotFoundError:
        return {}


def tui(cwd, keys, settle=0.4):
    c = pexpect.spawn(MYCLAUDE, cwd=cwd, env=env(), dimensions=(40, 160), encoding="utf-8", timeout=10)
    time.sleep(1.0)
    for k in keys:
        c.send(k)
        time.sleep(settle)
    try:
        c.expect(pexpect.EOF, timeout=5)
    except pexpect.TIMEOUT:
        c.terminate(force=True)
    return c.before or ""


# j/l/h, not arrow escapes: in keypad mode a terminal sends ESC O B, and a bare ESC quits
DOWN, RIGHT, LEFT, ESC = "j", "l", "h", "\x1b"


def main():
    setup()

    # 1. pin the newest alpha session (row 2: New session is row 1): p, field moves, s
    #    fields: enabled, profile, model, follow, title
    tui(W1, [DOWN, "p",            # pin form for S_NEW
             DOWN, RIGHT,          # profile team-a -> team-b
             DOWN, RIGHT, RIGHT,   # model default -> fable -> opus
             DOWN, " ",            # follow -> latest
             DOWN, "\r", "\x7f" * 60, "ALPHA", "\r",  # title -> ALPHA
             "s", "q"])
    p = pins()
    pin = p.get(S_NEW, {})
    check("TUI: p + s saves a pin for the highlighted session", S_NEW in p, p)
    check("TUI: pin fields set by keys", pin.get("profile") == "team-b" and pin.get("model") == "opus"
          and pin.get("follow") == "latest" and pin.get("title") == "ALPHA" and pin.get("enabled") is True, pin)
    check("TUI: pin keeps the session's folder", pin.get("cwd") == W1, pin)

    # 2. Esc in the form cancels; x removes
    tui(W1, [DOWN, DOWN, "p", " ", ESC, "q"])
    check("TUI: Esc in the pin form saves nothing", S_OLD not in pins(), pins())
    tui(W2, [DOWN, "p", " ", "s", "q"])  # beta pinned with auto-restart OFF
    check("TUI: auto-restart off is saved", pins().get(S_B, {}).get("enabled") is False, pins())

    # 3. pinned-only view lists pins from every folder (beta pinned while looking from alpha)
    out = tui(W1, ["P", DOWN, DOWN, "p", "x", "q"])  # in pinned view: rows are New, S_NEW, S_B (newest first)
    check("TUI: P view + x removes a pin from another folder", S_B not in pins() and S_NEW in pins(), pins())

    # 3b. the old flow still works: Enter on a session, Enter on a profile -> claude --resume
    out = tui(W1, [DOWN, "\r", "\r"])
    check("TUI: Enter, Enter still resumes the session with its profile",
          f"--resume {S_NEW}" in out and "cfg=" + os.path.join(PROFS, "team-a") in out, out[-400:])

    # 4. --pins
    r = run("--pins")
    check("--pins lists the pin with its settings", "ALPHA" in r.stdout and "team-b" in r.stdout
          and "opus" in r.stdout and "install-autostart" in r.stdout, r.stdout + r.stderr)

    # 5. --launch-pin: follow=latest resumes the newest session of the folder, links it into team-b
    session("team-a", W1, "cccccccc-0000-0000-0000-000000000004", "after clear", time.time())
    r = run("--launch-pin", S_NEW)
    check("--launch-pin (follow latest) resumes the folder's newest session with profile+model",
          "--resume cccccccc-0000-0000-0000-000000000004" in r.stdout and "--model opus" in r.stdout
          and "cfg=" + os.path.join(PROFS, "team-b") in r.stdout and "pwd=" + W1 in r.stdout, r.stdout + r.stderr)
    check("--launch-pin makes the session resumable in the pinned profile",
          os.path.exists(os.path.join(PROFS, "team-b", "projects", enc(W1), "cccccccc-0000-0000-0000-000000000004.jsonl")))

    # 6. follow=session resumes exactly the pinned one; short id works
    p = pins(); p[S_NEW]["follow"] = "session"; p[S_NEW]["model"] = None
    json.dump({"pins": p}, open(os.path.join(PROFS, "myclaude-pins.json"), "w"))
    r = run("--launch-pin", S_NEW[:8])
    check("--launch-pin (exact session, short id, no model)", f"--resume {S_NEW}" in r.stdout
          and "--model" not in r.stdout, r.stdout + r.stderr)

    # 7. a pinned session that is gone -> a new session in its folder
    p[S_NEW]["follow"] = "session"; p["dddddddd-gone"] = dict(p[S_NEW], title="GONE")
    json.dump({"pins": p}, open(os.path.join(PROFS, "myclaude-pins.json"), "w"))
    r = run("--launch-pin", "dddddddd-gone")
    check("--launch-pin of a deleted session starts fresh in its folder",
          "not found" in r.stdout and "--resume" not in r.stdout and "pwd=" + W1 in r.stdout, r.stdout + r.stderr)
    del p["dddddddd-gone"]
    json.dump({"pins": p}, open(os.path.join(PROFS, "myclaude-pins.json"), "w"))

    # 8. --autostart --dry-run: one window for the first enabled pin, tabs for the rest, off pins skipped
    p["eeeeeeee-off"] = dict(p[S_NEW], enabled=False, title="OFF")
    p[S_B] = {"enabled": True, "profile": "team-a", "model": "fable", "follow": "session", "cwd": W2, "title": "BETA"}
    json.dump({"pins": p}, open(os.path.join(PROFS, "myclaude-pins.json"), "w"))
    r = run("--autostart", "--dry-run")
    lines = r.stdout.strip().splitlines()
    check("--autostart --dry-run: new window then tab, off pin skipped",
          len(lines) == 2 and "--new-window" in lines[0] and "--tab" in lines[1] and "OFF" not in r.stdout
          and "--launch-pin" in lines[0] and "-d " + W2 in r.stdout, r.stdout + r.stderr)

    # 9. a pin whose session is open right now is skipped
    sd = os.path.join(PROFS, "team-a", "sessions"); os.makedirs(sd, exist_ok=True)
    json.dump({"pid": os.getpid(), "sessionId": S_B, "kind": "interactive"}, open(os.path.join(sd, "x.json"), "w"))
    r = run("--autostart", "--dry-run")
    check("--autostart skips a pin that is already open", "already open" in r.stdout and "BETA" not in
          "".join(l for l in r.stdout.splitlines() if l.startswith("ptyxis")), r.stdout)

    # 10. install / uninstall the login entry (in the fake HOME)
    r = run("--install-autostart")
    f = os.path.join(HOME, ".config", "autostart", "myclaude-pins.desktop")
    check("--install-autostart writes the login entry", os.path.exists(f) and "--autostart" in open(f).read(), r.stdout)
    run("--uninstall-autostart")
    check("--uninstall-autostart removes it", not os.path.exists(f))

    # 11. all-folders view shows each session's folder in its own column, and the detail line
    out = tui(W1, ["a", DOWN, DOWN, "q"])
    check("TUI: all-folders list has a folder column with the session's path",
          "folder" in out and "work/beta" in out and "work/alpha" in out, out[-800:])

    # 12. picking a session of ANOTHER folder from the shell function: shell cds first, then resumes
    os.symlink(MYCLAUDE, os.path.join(BIN, "myclaude"))
    sh = pexpect.spawn("bash", ["--norc", "--noprofile"], cwd=W1, env=env(), dimensions=(40, 160),
                       encoding="utf-8", timeout=10)
    sh.sendline('eval "$(myclaude --shell-init)"; PS1="$ "')
    time.sleep(0.5)
    sh.sendline("myclaude --all")
    time.sleep(1.2)
    # walk down until the highlighted session's detail line shows the beta folder
    for _ in range(6):
        sh.send(DOWN); time.sleep(0.3)
        try:
            sh.expect("folder: .*work/beta", timeout=0.5); break
        except pexpect.TIMEOUT:
            continue
    sh.send("\r"); time.sleep(0.5); sh.send("\r"); time.sleep(1.0)
    sh.sendline("echo SHELLPWD=$(pwd)")
    try:
        sh.expect("SHELLPWD=(/\\S+)", timeout=5)
        shell_pwd = sh.match.group(1)
    except pexpect.TIMEOUT:
        shell_pwd = ""
    log = sh.before or ""
    sh.terminate(force=True)
    check("shell function: shell moved to the session's folder", shell_pwd == W2, shell_pwd + " | " + log[-500:])
    check("shell function: claude resumed there", f"pwd={W2}" in log and f"--resume {S_B}" in log, log[-600:])

    # 13. --resume-session (what the shell function runs after its cd) works on its own
    r = run("--resume-session", S_B[:8], "--profile", "team-a", "--", "--verbose")
    check("--resume-session: short id, chosen profile, extra args, runs in the session folder",
          f"--resume {S_B}" in r.stdout and "pwd=" + W2 in r.stdout and "--verbose" in r.stdout
          and "cfg=" + os.path.join(PROFS, "team-a") in r.stdout, r.stdout + r.stderr)

    shutil.rmtree(T, ignore_errors=True)
    print(f"\n{'ALL PASS' if not fails else str(len(fails)) + ' FAILED'}")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Tests for myclaude live (session holder + attach), stdlib only, in a throwaway folder.

    python3 tests/test_myclaude_live.py

Runs a holder around a tiny fake TUI (it prints its size on every SIGWINCH and echoes what it
reads), attaches viewers through real pseudo-terminals and checks: pass-through, a second
terminal sees the output, typing moves the size to the typist, --watch never types or
resizes, the size returns when a driver detaches, Ctrl+\\ twice detaches, the socket is
owner-only, --live --json lists the holder, and the holder cleans up when the program ends.
"""
import fcntl, json, os, pty, select, signal, stat, struct, subprocess, sys, tempfile, termios, time

REPO = os.path.realpath(os.path.join(os.path.dirname(__file__), ".."))
T = tempfile.mkdtemp(prefix="myclaude-live-test-")
PROFS = os.path.join(T, "profiles")
os.makedirs(PROFS)
FAKE = os.path.join(T, "fake_tui.py")
open(FAKE, "w").write(r'''
import fcntl, os, signal, struct, sys, termios, tty
def size():
    r, c = struct.unpack("HHHH", fcntl.ioctl(0, termios.TIOCGWINSZ, b"\0" * 8))[:2]
    return c, r
def show(*_):
    os.write(1, ("\x1b[2J\x1b[HSIZE=%dx%d\r\n" % size()).encode())
signal.signal(signal.SIGWINCH, show)
tty.setraw(0)
show()
while True:
    try:
        d = os.read(0, 1024)
    except InterruptedError:
        continue
    if not d or b"Q" in d:
        break
    os.write(1, b"GOT[" + d + b"]\r\n")
''')
fails = []
ENV = dict(os.environ, CLAUDE_PROFILES_DIR=PROFS, PYTHONPATH=REPO)


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else "  " + detail))
    if not ok:
        fails.append(name)


class Term:
    """A program on a real pseudo-terminal of a given size; collects its screen output."""
    def __init__(self, argv, cols, rows):
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.execvpe(argv[0], argv, ENV)
        self.resize(cols, rows)
        self.buf = b""

    def resize(self, cols, rows):
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        try:
            os.kill(self.pid, signal.SIGWINCH)
        except ProcessLookupError:
            pass

    def pump(self, secs=0.3):
        end = time.time() + secs
        while time.time() < end:
            r, _, _ = select.select([self.fd], [], [], max(0, end - time.time()))
            if r:
                try:
                    d = os.read(self.fd, 65536)
                except OSError:
                    return
                if not d:
                    return
                self.buf += d

    def wait_for(self, needle, secs=4):
        end = time.time() + secs
        while time.time() < end:
            if needle.encode() in self.buf:
                return True
            self.pump(0.1)
        return needle.encode() in self.buf

    def send(self, b):
        os.write(self.fd, b)

    def last_size(self):
        i = self.buf.rfind(b"SIZE=")
        return self.buf[i + 5:self.buf.find(b"\r", i)].decode() if i >= 0 else ""

    def exited(self, secs=4):
        end = time.time() + secs
        while time.time() < end:
            self.pump(0.1)
            p, st = os.waitpid(self.pid, os.WNOHANG)
            if p:
                return True
        return False


HOLD = [sys.executable, "-c", "import os,sys,myclaude_live; myclaude_live.host(sys.argv[1:], dict(os.environ), "
        "{'sid':'cafe0000-1111','profile':'p1','cwd':'/x','title':'fake'})", sys.executable, FAKE]
ATTACH = [sys.executable, "-c", "import sys,myclaude_live; sys.exit(myclaude_live.attach(sys.argv[1], "
          "sys.argv[2]=='ro', 'tester-' + sys.argv[2]))"]

owner = Term(HOLD, 100, 30)
check("owner terminal sees the program at its own size", owner.wait_for("SIZE=100x30"), owner.buf[-200:])
owner.send(b"hello")
check("owner typing reaches the program", owner.wait_for("GOT[hello]"))

live = os.path.join(PROFS, "live")
socks = [f for f in os.listdir(live) if f.endswith(".sock")] if os.path.isdir(live) else []
check("holder made one socket", len(socks) == 1, str(socks))
sock = os.path.join(live, socks[0])
check("socket and folder are owner-only",
      stat.S_IMODE(os.stat(sock).st_mode) == 0o600 and stat.S_IMODE(os.stat(live).st_mode) == 0o700)
meta = json.load(open(sock[:-5] + ".json"))
check("meta names the session and size", meta["sid"] == "cafe0000-1111" and (meta["cols"], meta["rows"]) == (100, 30), str(meta))

# an interactive viewer takes the size at once
v1 = Term(ATTACH + [sock, "rw"], 80, 20)
check("interactive viewer gets a repaint at its size", v1.wait_for("SIZE=80x20"), v1.buf[-200:])
owner.pump()
check("owner sees the size the viewer set", owner.last_size() == "80x20", owner.last_size())
v1.send(b"from-v1")
check("viewer typing reaches the program", v1.wait_for("GOT[from-v1]"))
check("owner sees the viewer's typing echoed", owner.wait_for("GOT[from-v1]"))
meta = json.load(open(sock[:-5] + ".json"))
check("meta lists the viewer as driver", meta["driver"] == "tester-rw" and "tester-rw" in meta["viewers"], str(meta))

# owner types: size goes back to the owner
owner.send(b"x")
owner.pump(0.5)
check("owner typing takes the size back", owner.last_size() == "100x30", owner.last_size())
v1.pump()
check("viewer is redrawn at the owner's size", v1.last_size() == "100x30", v1.last_size())

# a watcher never types and never resizes
w = Term(ATTACH + [sock, "ro"], 60, 15)
check("watcher sees a repaint", w.wait_for("SIZE="))
w.send(b"nope")
w.resize(50, 12)
w.pump(0.6)
owner.pump()
check("watcher typing is ignored", b"GOT[nope]" not in owner.buf)
check("watcher resize is ignored", owner.last_size() == "100x30", owner.last_size())
check("watcher window title says the source size", b"myclaude watch" in w.buf and b"100x30" in w.buf)

# a viewer terminal's automatic answers (device attributes, focus) are not typing
v1.send(b"\x1b[?1;2c\x1b[I")
v1.pump(0.5)
owner.pump()
check("a viewer's terminal answers are dropped and do not take the size",
      b"GOT[\x1b[?1;2c" not in owner.buf and owner.last_size() == "100x30", owner.last_size())

# viewer drives again, then resizes its window: follows; then detaches: size returns
v1.send(b"y")
v1.wait_for("SIZE=80x20")
v1.resize(90, 25)
check("driver's window resize follows", v1.wait_for("SIZE=90x25"))
v1.send(b"\x1c")
time.sleep(0.2)
v1.send(b"\x1c")
check("Ctrl+\\ twice detaches the viewer", v1.exited() and b"detached" in v1.buf, v1.buf[-200:])
check("size returns to the owner after the driver detaches", owner.wait_for("SIZE=100x30") and owner.last_size() == "100x30", owner.last_size())

# a single Ctrl+\ followed by something else is passed through
w2 = Term(ATTACH + [sock, "rw"], 100, 30)
w2.wait_for("SIZE=")
w2.send(b"\x1c")
time.sleep(0.1)
w2.send(b"z")
check("a lone Ctrl+\\ is passed on to the program", owner.wait_for("GOT[\x1cz]") or owner.wait_for("GOT[\x1c]"))

# the --live listing (fake claude session file so the child maps to a session)
out = subprocess.run([os.path.join(REPO, "myclaude"), "--live", "--json"], capture_output=True, text=True, env=ENV)
try:
    rows = json.loads(out.stdout)
except Exception:
    rows = []
check("--live --json lists the held session", any(r["mirror"] and r["sid"] == "cafe0000-1111" for r in rows), out.stdout + out.stderr)

# program ends: everyone is told, files are removed
owner.send(b"Q")
check("owner's holder exits with the program", owner.exited())
check("viewers are told the session ended", w.exited() and b"session ended" in w.buf and w2.exited())
check("socket and meta are removed", not [f for f in os.listdir(live) if not f.startswith(".")], str(os.listdir(live)))

# Ctrl+Z in the starting terminal suspends claude and the holder to the shell; fg resumes
sh = Term(["bash", "--norc", "-i"], 100, 30)
sh.pump(0.8)
sh.send(("PYTHONPATH=%s %s -c \"import os,sys,myclaude_live; myclaude_live.host([sys.executable, '%s'], "
         "dict(os.environ), {})\"\n" % (REPO, sys.executable, FAKE)).encode())
sh.wait_for("SIZE=100x30")
n = len(sh.buf)
sh.send(b"\x1a")
sh.pump(1)
check("Ctrl+Z suspends to the shell with a note", b"claude is suspended" in sh.buf[n:] and b"Stopped" in sh.buf[n:],
      sh.buf[n:][-300:])
n = len(sh.buf)
sh.send(b"fg\n")
sh.pump(1.5)
check("fg resumes and redraws", b"SIZE=100x30" in sh.buf[n:], sh.buf[n:][-300:])
sh.send(b"after")
check("typing works after fg", sh.wait_for("GOT[after]"))
sh.send(b"Q")
sh.pump(0.5)
sh.send(b"exit\n")
sh.exited()

# end to end through the launcher: the picker starts a held session (fake `claude` on PATH),
# a second picker finds it with R and attaches with Enter
H = os.path.join(T, "home")
os.makedirs(os.path.join(H, ".claude-profiles", "p1", "projects"))
os.makedirs(os.path.join(T, "bin")); os.makedirs(os.path.join(T, "work"))
open(os.path.join(T, "bin", "claude"), "w").write("#!" + sys.executable + "\n" + open(FAKE).read())
os.chmod(os.path.join(T, "bin", "claude"), 0o755)
open(os.path.join(H, ".claude-profiles", "myclaude-hosts.conf"), "w").write("nonexistent-host.invalid\n")
ENV.clear()
ENV.update(os.environ, HOME=H, PATH=os.path.join(T, "bin") + ":" + os.environ["PATH"],
           CLAUDE_PROFILES_DIR=os.path.join(H, ".claude-profiles"), TERM="xterm-256color")
ENV.pop("PYTHONPATH", None)
os.chdir(os.path.join(T, "work"))
MC = os.path.join(REPO, "myclaude")
o = Term([MC], 110, 35)
o.wait_for("New session"); o.send(b"\r"); o.wait_for("Pick a profile"); o.send(b"\r")
check("the picker starts claude held, at the terminal's size", o.wait_for("SIZE=110x35"), o.buf[-300:])
v = Term([MC], 90, 28)
v.wait_for("New session"); v.send(b"R")
check("R lists the live session on this machine", v.wait_for("(here)", 15) and v.wait_for("110x35", 5), v.buf[-500:])
check("R shows a machine that does not answer as unreachable", v.wait_for("unreachable", 15))
v.send(b"\r")
check("Enter in R attaches at the viewer's size", v.wait_for("SIZE=90x28", 6))
v.send(b"hi")
check("typing in the attached picker reaches claude", o.wait_for("GOT[hi]"))
o.send(b"Q")
check("both end when claude ends", o.exited() and v.exited())

subprocess.run(["rm", "-rf", T])
print(f"\n{'FAILED: ' + ', '.join(fails) if fails else 'all passed'}")
sys.exit(1 if fails else 0)

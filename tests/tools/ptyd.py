#!/usr/bin/env python3
"""ptyd — a tester's terminal farm: real pseudo-terminals of chosen sizes, each with a screen
emulator (pyte) so a test can READ what the terminal shows, driven one command at a time.

Built to test myclaude live by hand: two or more terminals of different sizes running the
real Claude Code, attached to each other, compared screen by screen.

  tests/tools/ptyd serve &                      start the daemon (one per user; socket below)
  tests/tools/ptyd spawn A 120 40               a bash login shell on a 120x40 pty, named A
  tests/tools/ptyd send A 'myclaude\\r'          type (python escapes: \\r \\x1c \\x1b[A ...)
  tests/tools/ptyd wait A 'regex' [secs]        wait until A's screen matches
  tests/tools/ptyd screen A [--scrollback] [--save file]  print A's screen (title, size, cursor, rows)
  tests/tools/ptyd typelat A 'hello' ['❯ ']     type key by key, time until each shows on screen
  tests/tools/ptyd diff A B                    compare two screens (top-left region both have)
  tests/tools/ptyd resize A 100 30              resize the pty (SIGWINCH) and the emulator
  tests/tools/ptyd list | kill A | quit

Every terminal also keeps its raw output in $PTYD_DIR/<name>.raw (evidence, replayable).
Terminal answers (device attributes, cursor position) are produced by pyte like a real
terminal would. The spawned shell gets the caller's environment minus Claude Code's own
session variables (CLAUDE*, AI_AGENT, MYCLAUDE_*), so a claude started in it is a fresh,
top-level session.

Needs pyte: tests/tools/.venv (python3 -m venv tests/tools/.venv && .venv/bin/pip install pyte);
the `ptyd` wrapper picks that venv.
"""
import ast, codecs, fcntl, json, os, pty, re, signal, socket, struct, sys, termios, threading, time

import pyte

DIR = os.environ.get("PTYD_DIR", os.path.expanduser("~/tmp/ptyd"))
SOCK = os.path.join(DIR, "ptyd.sock")


def clean_env():
    env = {k: v for k, v in os.environ.items()
           if not (k.startswith("CLAUDE") or k.startswith("MYCLAUDE") or k == "AI_AGENT")}
    env["TERM"] = "xterm-256color"
    return env


class Screen(pyte.HistoryScreen):
    """pyte screen with scrollback that answers the program's queries (device attributes, cursor
    position) and does what xterm/VTE do where pyte does not:
      - CSI n S / CSI n T (scroll up/down inside the scroll region) — Claude Code uses them;
      - a line scrolled off the top goes to the scrollback only when the region starts at row 0;
      - ESC [3J clears the scrollback (HistoryScreen does that already)."""
    def __init__(self, cols, rows, reply=None):
        super().__init__(cols, rows, history=100000, ratio=0.5)
        self._reply = reply

    def write_process_input(self, data):
        if self._reply:
            self._reply(data.encode())

    def index(self):
        top, bottom = self.margins or pyte.screens.Margins(0, self.lines - 1)
        if self.cursor.y == bottom and top == 0:
            self.history.top.append(self.buffer[top])
        pyte.Screen.index(self)

    def scroll_up(self, count=None, *args, **kwargs):
        top, bottom = self.margins or pyte.screens.Margins(0, self.lines - 1)
        y, x = self.cursor.y, self.cursor.x
        for _ in range(count or 1):
            self.cursor.y = bottom
            self.index()
        self.cursor.y, self.cursor.x = y, x

    def scroll_down(self, count=None, *args, **kwargs):
        top, bottom = self.margins or pyte.screens.Margins(0, self.lines - 1)
        y, x = self.cursor.y, self.cursor.x
        for _ in range(count or 1):
            self.cursor.y = top
            pyte.Screen.reverse_index(self)
        self.cursor.y, self.cursor.x = y, x

    def scrollback(self):
        return ["".join(line[x].data for x in range(self.columns)).rstrip() for line in self.history.top]


class Stream(pyte.ByteStream):
    csi = dict(pyte.ByteStream.csi, S="scroll_up", T="scroll_down")


class T:
    def __init__(self, name, cols, rows, argv):
        self.name, self.lock = name, threading.Lock()
        self.screen = Screen(cols, rows, self.reply)
        self.stream = Stream(self.screen)
        self.raw = open(os.path.join(DIR, name + ".raw"), "ab")
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.chdir(os.path.expanduser("~"))
            os.execvpe(argv[0], argv, clean_env())
        self.set_winsize(cols, rows)
        self.alive, self.exit = True, None
        self.last_out = time.time()
        threading.Thread(target=self.pump, daemon=True).start()

    def reply(self, b):
        try:
            os.write(self.fd, b)
        except OSError:
            pass

    def set_winsize(self, cols, rows):
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def pump(self):
        while True:
            try:
                d = os.read(self.fd, 65536)
            except OSError:
                d = b""
            if not d:
                break
            self.raw.write(d)
            self.raw.flush()
            with self.lock:
                self.stream.feed(d)
                self.last_out = time.time()
        self.alive = False
        try:
            _, st = os.waitpid(self.pid, 0)
            self.exit = os.waitstatus_to_exitcode(st)
        except ChildProcessError:
            pass

    def resize(self, cols, rows):
        with self.lock:
            self.screen.resize(rows, cols)
        self.set_winsize(cols, rows)
        # the shell's foreground process group gets SIGWINCH from the kernel

    def text(self):
        with self.lock:
            s = self.screen
            return {"name": self.name, "cols": s.columns, "rows": s.lines, "title": s.title,
                    "cursor": [s.cursor.x, s.cursor.y], "alive": self.alive, "exit": self.exit,
                    "idle": round(time.time() - self.last_out, 2), "lines": list(s.display),
                    "scrollback": s.scrollback(),
                    "modes": sorted(m >> 5 for m in s.mode if m >= 32)}


TERMS = {}


def handle(req):
    op = req["op"]
    if op == "spawn":
        n = req["name"]
        if n in TERMS and TERMS[n].alive:
            return {"error": f"{n} exists"}
        argv = req.get("argv") or ["bash", "-l"]
        TERMS[n] = T(n, int(req["cols"]), int(req["rows"]), argv)
        return {"ok": n, "pid": TERMS[n].pid}
    if op == "list":
        return {"terms": {n: {"alive": t.alive, "size": f"{t.screen.columns}x{t.screen.lines}", "pid": t.pid}
                          for n, t in TERMS.items()}}
    if op == "quit":
        for t in TERMS.values():
            if t.alive:
                os.kill(t.pid, signal.SIGHUP)
        threading.Timer(0.2, lambda: os._exit(0)).start()
        return {"ok": "bye"}
    t = TERMS.get(req.get("name"))
    if not t:
        return {"error": f"no terminal {req.get('name')}"}
    if op == "send":
        os.write(t.fd, req["data"].encode("latin-1"))
        return {"ok": len(req["data"])}
    if op == "screen":
        return t.text()
    if op == "resize":
        t.resize(int(req["cols"]), int(req["rows"]))
        return {"ok": f"{req['cols']}x{req['rows']}"}
    if op == "kill":
        os.kill(t.pid, signal.SIGHUP if req.get("sig") is None else int(req["sig"]))
        return {"ok": "sent"}
    return {"error": f"bad op {op}"}


def serve():
    os.makedirs(DIR, mode=0o700, exist_ok=True)
    try:
        os.unlink(SOCK)
    except FileNotFoundError:
        pass
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(SOCK)
    os.chmod(SOCK, 0o600)
    srv.listen(8)
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    while True:
        c, _ = srv.accept()
        with c:
            data = b""
            while not data.endswith(b"\n"):
                d = c.recv(65536)
                if not d:
                    break
                data += d
            try:
                out = handle(json.loads(data))
            except Exception as e:
                out = {"error": repr(e)}
            c.sendall(json.dumps(out).encode() + b"\n")


def call(req):
    c = socket.socket(socket.AF_UNIX)
    c.connect(SOCK)
    c.sendall(json.dumps(req).encode() + b"\n")
    data = b""
    while not data.endswith(b"\n"):
        d = c.recv(1 << 20)
        if not d:
            break
        data += d
    return json.loads(data)


def unescape(s):
    return codecs.decode(s.encode("latin-1", "backslashreplace"), "unicode_escape").encode("utf-8").decode("latin-1")


def render(r, scrollback=False):
    w = r["cols"]
    head = (f"== {r['name']} {r['cols']}x{r['rows']} cursor={r['cursor']} idle={r['idle']}s "
            f"alive={r['alive']} exit={r['exit']}\n== title: {r['title']!r}\n"
            f"== private modes on: {r.get('modes')}  (2004 bracketed paste, 1000-1006 mouse, 1004 focus)\n")
    bar = "   +" + "-" * w + "+\n"
    body = "".join(f"{i:2d} |{l}|\n" for i, l in enumerate(r["lines"]))
    sb = r.get("scrollback") or []
    if scrollback:
        head += f"== scrollback: {len(sb)} lines\n" + "".join(f"   :{l}\n" for l in sb)
    else:
        head += f"== scrollback: {len(sb)} lines (screen --scrollback shows them)\n"
    return head + bar + body + bar


def main(a):
    if not a or a[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    op = a[0]
    if op == "serve":
        serve()
    elif op == "spawn":
        r = call({"op": "spawn", "name": a[1], "cols": a[2], "rows": a[3], "argv": a[4:] or None})
    elif op == "send":
        r = call({"op": "send", "name": a[1], "data": unescape(a[2])})
    elif op == "screen":
        r = call({"op": "screen", "name": a[1]})
        if "error" not in r:
            txt = render(r, "--scrollback" in a)
            if "--save" in a:
                p = a[a.index("--save") + 1]
                with open(p, "w") as f:
                    f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + txt)
            print(txt, end="")
            return 0
    elif op == "wait":
        secs = float(a[3]) if len(a) > 3 else 30
        rx, end = re.compile(a[2], re.M), time.time() + secs
        while True:
            r = call({"op": "screen", "name": a[1]})
            if "error" in r:
                break
            if rx.search("\n".join(l.rstrip() for l in r["lines"]) + "\n" + (r["title"] or "")):
                print(f"matched after {secs - (end - time.time()):.1f}s")
                return 0
            if time.time() > end:
                print(render(r), end="")
                print(f"TIMEOUT waiting for {a[2]!r}")
                return 1
            time.sleep(0.2)
    elif op == "typelat":  # type TEXT one key at a time; time until the screen shows MARK+typed-so-far
        mark = a[3] if len(a) > 3 else "❯ "
        res = []
        for i, ch in enumerate(a[2]):
            want = mark + a[2][:i + 1]
            t0 = time.time()
            call({"op": "send", "name": a[1], "data": ch})
            while time.time() - t0 < 5:
                r = call({"op": "screen", "name": a[1]})
                if any(want in l.replace("\xa0", " ") for l in r["lines"]):  # Claude puts a no-break space after ❯
                    break
                time.sleep(0.005)
            else:
                res.append(None)
                print(f"key {ch!r}: NOT SHOWN after 5 s")
                continue
            res.append(time.time() - t0)
            print(f"key {ch!r}: shown after {res[-1] * 1000:.0f} ms")
        ok = [x for x in res if x is not None]
        if ok:
            print(f"{len(ok)}/{len(res)} keys shown; median {sorted(ok)[len(ok) // 2] * 1000:.0f} ms, "
                  f"max {max(ok) * 1000:.0f} ms")
        return 0 if len(ok) == len(res) else 1
    elif op == "diff":  # compare two screens over the top-left region both have
        x, y = call({"op": "screen", "name": a[1]}), call({"op": "screen", "name": a[2]})
        w, h = min(x["cols"], y["cols"]), min(x["rows"], y["rows"])
        bad = [i for i in range(h) if x["lines"][i][:w].rstrip() != y["lines"][i][:w].rstrip()]
        for i in bad:
            print(f"row {i:2d} {a[1]}: |{x['lines'][i][:w].rstrip()}|\n       {a[2]}: |{y['lines'][i][:w].rstrip()}|")
        print(f"{a[1]} {x['cols']}x{x['rows']} vs {a[2]} {y['cols']}x{y['rows']}: compared {w}x{h}, "
              f"{h - len(bad)}/{h} rows identical")
        return 1 if bad else 0
    elif op == "resize":
        r = call({"op": "resize", "name": a[1], "cols": a[2], "rows": a[3]})
    elif op == "kill":
        r = call({"op": "kill", "name": a[1], "sig": a[2] if len(a) > 2 else None})
    elif op in ("list", "quit"):
        r = call({"op": op})
    else:
        print(__doc__)
        return 2
    print(json.dumps(r))
    return 1 if "error" in r else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

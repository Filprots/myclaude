"""myclaude live: run claude under a session holder that other terminals can attach to.

The holder starts claude on its own pseudo-terminal, passes it through to the terminal it
was started in (nothing changes there), and listens on a unix socket in LIVE_DIR (owner
only). Any terminal of the same user can attach — on this machine, or on another one over
ssh — and sees the same screen.

Size: a text UI is drawn for one size at a time. The terminal that typed last DRIVES the
size; claude redraws for it. A view-only viewer (--watch) never types and never resizes.

Protocol on the socket: frames of 1 type byte + 4 byte big-endian length + payload.
  viewer -> holder   H hello (json: mode rw|ro, cols, rows, who)   I input   W size (json)
  holder -> viewer   O output   S size (json: cols, rows, driver)   X exit (json: code)
"""
import errno, fcntl, json, os, pty, re, selectors, signal, socket, struct, subprocess, sys, termios, \
    threading, time, tty

HOME = os.path.expanduser("~")
PROFILES_DIR = os.environ.get("CLAUDE_PROFILES_DIR", os.path.join(HOME, ".claude-profiles"))
LIVE_DIR = os.path.join(PROFILES_DIR, "live")
HOSTS_CONF = os.path.join(PROFILES_DIR, "myclaude-hosts.conf")
DETACH = b"\x1c"  # Ctrl+\ twice detaches a viewer
LOCAL = "local"


# ---------------------------------------------------------------- frames
def frame(kind, payload=b""):
    if isinstance(payload, (dict, list)):
        payload = json.dumps(payload).encode()
    return kind + struct.pack(">I", len(payload)) + payload


class Reader:
    """Splits a byte stream into (kind, payload) frames."""
    def __init__(self):
        self.buf = b""

    def feed(self, data):
        self.buf += data
        out = []
        while len(self.buf) >= 5:
            n = struct.unpack(">I", self.buf[1:5])[0]
            if len(self.buf) < 5 + n:
                break
            out.append((self.buf[:1], self.buf[5:5 + n]))
            self.buf = self.buf[5 + n:]
        return out


# What a terminal sends by itself, not typed: answers to claude's queries (device attributes,
# version, mode reports, cursor position, colours) and focus in/out. Only the starting terminal
# answers claude; a viewer's answers are dropped, and none of them counts as typing.
REPLY = re.compile(rb"\x1b\[[?>][\d;]*\$?[a-zA-Z]|\x1b\[\d+;\d+R|\x1bP.*?\x1b\\|\x1b\].*?(?:\x07|\x1b\\)|\x1b\[[IO]",
                   re.S)


# Ctrl+Z as a terminal may send it (plain, kitty keyboard, xterm modifyOtherKeys). Under the
# holder claude's own suspend cannot work (its process group has no shell to return to), so
# the holder suspends claude and itself; `fg` brings both back. From a viewer it is dropped.
CTRL_Z = re.compile(rb"\x1a|\x1b\[122;5u|\x1b\[27;5;122~")


def typed(data):
    """data without the terminal's own answers."""
    return REPLY.sub(b"", data)


def term_size(fd):
    try:
        rows, cols = struct.unpack("HHHH", fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\0" * 8))[:2]
        if rows and cols:
            return cols, rows
    except OSError:
        pass
    return 80, 24


def set_size(fd, cols, rows):
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


# ---------------------------------------------------------------- the holder
class Holder:
    def __init__(self, cmd, env, meta):
        self.cmd, self.env, self.meta = cmd, env, dict(meta)
        self.viewers = {}  # socket -> {"mode", "cols", "rows", "who", "reader", "out"}
        self.local_fd = sys.stdin.fileno()
        self.local_size = term_size(self.local_fd)
        self.driver = LOCAL
        self.size = self.local_size
        self.sel = selectors.DefaultSelector()
        self.wake_r, self.wake_w = os.pipe()
        self.local_gone = False

    # paths
    def paths(self):
        os.makedirs(LIVE_DIR, mode=0o700, exist_ok=True)
        os.chmod(LIVE_DIR, 0o700)
        base = os.path.join(LIVE_DIR, str(os.getpid()))
        return base + ".sock", base + ".json"

    def write_meta(self):
        self.meta.update(pid=os.getpid(), child=self.child, cols=self.size[0], rows=self.size[1],
                         driver=self.driver_name(), viewers=[v["who"] + (" (watch)" if v["mode"] == "ro" else "")
                                                             for v in self.viewers.values()])
        tmp = self.meta_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.meta, f)
        os.replace(tmp, self.meta_path)

    def driver_name(self):
        if self.driver == LOCAL:
            return "local terminal"
        v = self.viewers.get(self.driver)
        return v["who"] if v else "?"

    def resize(self, cols, rows, force_repaint=False):
        """Set the pty size; with force_repaint, nudge it so claude redraws even at the same size."""
        if force_repaint and (cols, rows) == self.size:
            set_size(self.master, cols, max(1, rows - 1))
            os.kill(self.child, signal.SIGWINCH)
            time.sleep(0.05)
        set_size(self.master, cols, rows)
        try:
            os.kill(self.child, signal.SIGWINCH)
        except ProcessLookupError:
            pass
        self.size = (cols, rows)
        info = frame(b"S", {"cols": cols, "rows": rows, "driver": self.driver_name()})
        for v in self.viewers.values():
            v["out"] += info
        self.write_meta()

    def take_drive(self, who):
        if who == self.driver:
            return
        self.driver = who
        if who == LOCAL:
            self.resize(*self.local_size)
        else:
            v = self.viewers[who]
            self.resize(v["cols"], v["rows"])

    # main
    def run(self):
        self.sock_path, self.meta_path = self.paths()
        old = self.old = termios.tcgetattr(self.local_fd)
        cols, rows = self.local_size
        self.child, self.master = pty.fork()
        if self.child == 0:
            os.execvpe(self.cmd[0], self.cmd, self.env)
        set_size(self.master, cols, rows)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            os.unlink(self.sock_path)
        except FileNotFoundError:
            pass
        umask = os.umask(0o177)
        srv.bind(self.sock_path)
        os.umask(umask)
        srv.listen(8)
        srv.setblocking(False)
        self.write_meta()
        signal.signal(signal.SIGWINCH, lambda *_: os.write(self.wake_w, b"w"))
        for s in (signal.SIGHUP, signal.SIGTERM):
            signal.signal(s, lambda *_: os.write(self.wake_w, b"h"))
        tty.setraw(self.local_fd)
        self.sel.register(self.local_fd, selectors.EVENT_READ, "local")
        self.sel.register(self.master, selectors.EVENT_READ, "pty")
        self.sel.register(srv, selectors.EVENT_READ, "accept")
        self.sel.register(self.wake_r, selectors.EVENT_READ, "wake")
        code = 1
        try:
            code = self.loop(srv)
        finally:
            try:
                termios.tcsetattr(self.local_fd, termios.TCSAFLUSH, old)
            except termios.error:
                pass
            for s in list(self.viewers):
                try:
                    s.setblocking(True)
                    s.sendall(frame(b"X", {"code": code}))
                    s.close()
                except OSError:
                    pass
            for p in (self.sock_path, self.meta_path):
                try:
                    os.unlink(p)
                except FileNotFoundError:
                    pass
        return code

    def loop(self, srv):
        while True:
            for v_sock, v in list(self.viewers.items()):  # flush pending output
                if v["out"]:
                    try:
                        n = v_sock.send(v["out"])
                        v["out"] = v["out"][n:]
                    except BlockingIOError:
                        pass
                    except OSError:
                        self.drop(v_sock)
                        continue
                    if len(v["out"]) > 8 << 20:  # a stuck viewer is dropped, never the session
                        self.drop(v_sock)
            for key, _ in self.sel.select(timeout=0.02 if any(v["out"] for v in self.viewers.values()) else None):
                what = key.data
                if what == "pty":
                    try:
                        data = os.read(self.master, 65536)
                    except OSError:
                        data = b""
                    if not data:
                        return self.reap()
                    if not self.local_gone:
                        self.write_local(data)
                    for v in self.viewers.values():
                        v["out"] += frame(b"O", data)
                elif what == "local":
                    try:
                        data = os.read(self.local_fd, 65536)
                    except OSError:
                        data = b""
                    if not data:
                        self.lose_local()
                        continue
                    data, suspends = CTRL_Z.subn(b"", data)
                    if typed(data):
                        self.take_drive(LOCAL)
                    if data:
                        os.write(self.master, data)
                    if suspends:
                        self.suspend()
                elif what == "wake":
                    sigs = os.read(self.wake_r, 64)
                    if b"h" in sigs:
                        self.lose_local()
                    if b"w" in sigs and not self.local_gone:
                        self.local_size = term_size(self.local_fd)
                        if self.driver == LOCAL:
                            self.resize(*self.local_size)
                elif what == "accept":
                    try:
                        c, _ = srv.accept()
                    except OSError:
                        continue
                    c.setblocking(False)
                    self.viewers[c] = {"mode": "ro", "cols": 80, "rows": 24, "who": "viewer",
                                       "reader": Reader(), "out": b"", "hello": False}
                    self.sel.register(c, selectors.EVENT_READ, "viewer")
                elif what == "viewer":
                    self.on_viewer(key.fileobj)

    def write_local(self, data):
        try:
            while data:
                n = os.write(sys.stdout.fileno(), data)
                data = data[n:]
        except OSError:
            self.lose_local()

    def suspend(self):
        """Ctrl+Z in the starting terminal: stop claude and the holder; `fg` resumes both."""
        termios.tcsetattr(self.local_fd, termios.TCSAFLUSH, self.old)
        os.write(sys.stdout.fileno(), b"\x1b[?1049l\x1b[?25h\r\nmyclaude: claude is suspended. Run `fg` to bring it back.\r\n")
        os.kill(self.child, signal.SIGSTOP)
        signal.signal(signal.SIGTSTP, signal.SIG_DFL)
        os.kill(os.getpid(), signal.SIGTSTP)  # stops here; ignored when no shell can resume us
        tty.setraw(self.local_fd)
        os.kill(self.child, signal.SIGCONT)
        self.local_size = term_size(self.local_fd)
        if self.driver == LOCAL:
            self.resize(*self.local_size, force_repaint=True)
        else:
            self.resize(*self.size, force_repaint=True)

    def lose_local(self):
        """The starting terminal closed: claude gets the hang-up it always got."""
        if self.local_gone:
            return
        self.local_gone = True
        try:
            self.sel.unregister(self.local_fd)
        except (KeyError, ValueError):
            pass
        try:
            os.kill(self.child, signal.SIGHUP)
        except ProcessLookupError:
            pass

    def on_viewer(self, s):
        v = self.viewers.get(s)
        if v is None:
            return
        try:
            data = s.recv(65536)
        except BlockingIOError:
            return
        except OSError:
            data = b""
        if not data:
            return self.drop(s)
        for kind, payload in v["reader"].feed(data):
            if kind == b"H":
                h = json.loads(payload or b"{}")
                v.update(mode="rw" if h.get("mode") == "rw" else "ro", cols=int(h.get("cols", 80)),
                         rows=int(h.get("rows", 24)), who=str(h.get("who", "viewer"))[:60], hello=True)
                v["out"] += frame(b"S", {"cols": self.size[0], "rows": self.size[1], "driver": self.driver_name()})
                if v["mode"] == "rw":  # attaching to work is an intent: take the size now
                    self.driver = s
                    self.resize(v["cols"], v["rows"], force_repaint=True)
                else:
                    self.resize(*self.size, force_repaint=True)
            elif kind == b"W":
                w = json.loads(payload)
                v["cols"], v["rows"] = int(w["cols"]), int(w["rows"])
                if self.driver is s:
                    self.resize(v["cols"], v["rows"])
            elif kind == b"I" and v["mode"] == "rw":
                payload = CTRL_Z.sub(b"", typed(payload))
                if payload:
                    self.take_drive(s)
                    os.write(self.master, payload)

    def drop(self, s):
        self.viewers.pop(s, None)
        try:
            self.sel.unregister(s)
        except (KeyError, ValueError):
            pass
        s.close()
        if self.driver is s:  # the size goes back to the starting terminal
            self.driver = LOCAL
            if not self.local_gone:
                self.resize(*self.local_size)
        self.write_meta()

    def reap(self):
        try:
            _, status = os.waitpid(self.child, 0)
            return os.waitstatus_to_exitcode(status)
        except ChildProcessError:
            return 0


def host(cmd, env, meta):
    """Run cmd held (never returns). Falls back to a plain exec when there is no terminal."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()) or os.environ.get("MYCLAUDE_HOLD") == "0":
        os.execvpe(cmd[0], cmd, env)
    env = dict(env, MYCLAUDE_HOLDER=str(os.getpid()))
    sys.exit(Holder(cmd, env, meta).run())


# ---------------------------------------------------------------- local listing
def held():
    """Holders running on this machine: list of their meta dicts (stale files removed)."""
    out = []
    if not os.path.isdir(LIVE_DIR):
        return out
    for f in os.listdir(LIVE_DIR):
        if not f.endswith(".json"):
            continue
        p = os.path.join(LIVE_DIR, f)
        try:
            m = json.load(open(p))
        except Exception:
            continue
        if not alive(int(m.get("pid", 0))):
            for q in (p, p[:-5] + ".sock"):
                try:
                    os.unlink(q)
                except OSError:
                    pass
            continue
        m["sock"] = p[:-5] + ".sock"
        out.append(m)
    return out


def find_holder(ident, sessions_of_child):
    """A holder by session id (prefix) or holder pid. sessions_of_child: child pid -> sid."""
    hs = held()
    for m in hs:
        m["sid"] = sessions_of_child.get(m.get("child")) or m.get("sid", "")
    exact = [m for m in hs if ident in (str(m["pid"]), m["sid"])]
    if exact:
        return exact[0]
    pre = [m for m in hs if m["sid"].startswith(ident)]
    if len(pre) == 1:
        return pre[0]
    if len(pre) > 1:
        sys.exit(f"myclaude: {ident} matches {len(pre)} live sessions; give more of the id")
    sys.exit(f"myclaude: no live mirrorable session {ident} here (see myclaude --live)")


# ---------------------------------------------------------------- the viewer
def attach(sock_path, watch=False, who=None):
    """Attach this terminal to a holder's socket until detach (Ctrl+\\ twice) or the session ends."""
    fd = sys.stdin.fileno()
    if not os.isatty(fd):
        sys.exit("myclaude: --attach needs a terminal")
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.connect(sock_path)
    except OSError as e:
        sys.exit(f"myclaude: cannot attach: {e}")
    who = who or f"{os.environ.get('USER', '?')}@{socket.gethostname()}"
    cols, rows = term_size(fd)
    s.sendall(frame(b"H", {"mode": "ro" if watch else "rw", "cols": cols, "rows": rows, "who": who}))
    wake_r, wake_w = os.pipe()
    signal.signal(signal.SIGWINCH, lambda *_: os.write(wake_w, b"w"))
    old = termios.tcgetattr(fd)
    tty.setraw(fd)
    out = sys.stdout.fileno()
    os.write(out, b"\x1b[H\x1b[2J")
    reader, held_key, code, src = Reader(), 0.0, None, None
    sel = selectors.DefaultSelector()
    sel.register(fd, selectors.EVENT_READ, "in")
    sel.register(s, selectors.EVENT_READ, "sock")
    sel.register(wake_r, selectors.EVENT_READ, "wake")
    reason = "detached"
    try:
        while code is None:
            for key, _ in sel.select():
                if key.data == "in":
                    data = os.read(fd, 65536)
                    if not data:
                        code = 0
                        break
                    if held_key:  # the first Ctrl+\ waits for the second
                        if data.startswith(DETACH) and time.time() - held_key < 1.5:
                            code = 0
                            break
                        data, held_key = DETACH + data, 0.0
                    if DETACH * 2 in data:
                        code = 0
                        break
                    if data.endswith(DETACH):
                        data, held_key = data[:-1], time.time()
                    if data and not watch:
                        s.sendall(frame(b"I", data))
                elif key.data == "wake":
                    os.read(wake_r, 64)
                    cols, rows = term_size(fd)
                    s.sendall(frame(b"W", {"cols": cols, "rows": rows}))
                    if watch and src:
                        title(out, src, (cols, rows))
                else:
                    data = s.recv(65536)
                    if not data:
                        code, reason = 1, "the session's holder went away"
                        break
                    for kind, payload in reader.feed(data):
                        if kind == b"O":
                            os.write(out, payload)
                        elif kind == b"S":
                            src = json.loads(payload)
                            if watch:
                                title(out, src, term_size(fd))
                        elif kind == b"X":
                            code, reason = 0, "the session ended"
    finally:
        termios.tcsetattr(fd, termios.TCSAFLUSH, old)
        s.close()
    os.write(out, b"\x1b[0m\x1b[?25h\x1b[?1049l\x1b[?1000l\x1b[?1006l\x1b[?2004l\r\n")
    print(f"myclaude: {reason}.")
    return code


def title(out, src, mine):
    """A view-only viewer: say in the window title whose size it is and whether it fits."""
    fit = "" if mine[0] >= src["cols"] and mine[1] >= src["rows"] else \
        f" — your window is smaller ({mine[0]}x{mine[1]}): enlarge it to see everything"
    os.write(out, f"\x1b]2;myclaude watch · {src['cols']}x{src['rows']} set by {src['driver']}{fit}\x07".encode())


# ---------------------------------------------------------------- other machines
def hosts():
    """Machines to look on: myclaude-hosts.conf if it exists, else online Linux tailnet peers."""
    me = socket.gethostname().split(".")[0]
    if os.path.isfile(HOSTS_CONF):
        hs = [l.split("#")[0].strip() for l in open(HOSTS_CONF) if l.split("#")[0].strip()]
        return [h for h in hs if h.split("@")[-1].split(".")[0] != me]  # this machine is listed as "here"
    try:
        st = json.loads(subprocess.run(["tailscale", "status", "--json"], capture_output=True,
                                       text=True, timeout=5).stdout)
    except Exception:
        return []
    out = []
    for p in (st.get("Peer") or {}).values():
        if p.get("Online") and p.get("OS") == "linux":
            out.append((p.get("DNSName") or "").split(".")[0] or p.get("HostName"))
    return sorted(h for h in out if h and h != me)


REMOTE = 'm=$(command -v myclaude || echo "$HOME/.local/bin/myclaude"); exec "$m" '


def ssh_base(host):
    return ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=4", host]


def remote_live(hostnames):
    """host -> list of live sessions there (or {"error": …}), asked in parallel over ssh."""
    res = {}

    def ask(h):
        try:
            p = subprocess.run(ssh_base(h) + [REMOTE + "--live --json"], capture_output=True,
                               text=True, timeout=12)
            if p.returncode != 0:
                err = (p.stderr.strip().splitlines() or [f"exit {p.returncode}"])[-1]
                res[h] = {"error": err[:120]}
            else:
                res[h] = json.loads(p.stdout)
        except Exception as e:
            res[h] = {"error": str(e)[:120]}
    ts = [threading.Thread(target=ask, args=(h,), daemon=True) for h in hostnames]
    for t in ts:
        t.start()
    for t in ts:
        t.join(15)
    return res


def attach_remote(host, ident, watch=False):
    """Attach to a session on another machine: ssh -t there and attach locally on that side."""
    import re
    if not re.fullmatch(r"[A-Za-z0-9-]+", ident) or not re.fullmatch(r"[A-Za-z0-9_.@-]+", host):
        sys.exit(f"myclaude: bad host or session id: {host}:{ident}")
    cmd = ["ssh", "-t", "-o", "ConnectTimeout=6", host,
           REMOTE + "--attach " + ident + (" --watch" if watch else "")
           + " --who " + re.sub(r"[^A-Za-z0-9_.@-]", "", f"{os.environ.get('USER', '?')}@{socket.gethostname()}")]
    os.execvp("ssh", cmd)

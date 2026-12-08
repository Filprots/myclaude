"""myclaude live: run claude under a session holder that other terminals can attach to.

The holder starts claude on its own pseudo-terminal, passes it through to the terminal it
was started in (nothing changes there), and listens on a unix socket in LIVE_DIR (owner
only). Any terminal of the same user can attach — on this machine, or on another one over
ssh — and sees the same screen.

Size: a text UI is drawn for one size at a time. The terminal that typed last DRIVES the
size; claude redraws for it. A view-only viewer (--watch) never types and never resizes.

Protocol on the socket: frames of 1 type byte + 4 byte big-endian length + payload.
  viewer -> holder   H hello (json: mode rw|ro, cols, rows, who)   I input   W size (json)
                     P image (json header line {"ext": "png"}, newline, the image bytes)
  holder -> viewer   O output   S size (json: cols, rows, driver)   X exit (json: code)

A viewer on another machine speaks the same frames through `ssh <machine> myclaude --bridge
<id>`, which only relays bytes between ssh and the socket. Its own terminal stays local, so it
can send an image from ITS clipboard (Ctrl+V) or a dropped image file: the holder saves it on
the session's machine and pastes the path, which claude attaches.
"""
import errno, fcntl, json, os, pty, re, selectors, signal, socket, struct, subprocess, sys, termios, \
    threading, time, tty

HOME = os.path.expanduser("~")
PROFILES_DIR = os.environ.get("CLAUDE_PROFILES_DIR", os.path.join(HOME, ".claude-profiles"))
LIVE_DIR = os.path.join(PROFILES_DIR, "live")
HOSTS_CONF = os.path.join(PROFILES_DIR, "myclaude-hosts.conf")
DETACH = b"\x1c"  # Ctrl+\ twice detaches a viewer
PASTE_DIR = os.path.join(LIVE_DIR, "pastes")
IMAGE_MAX = 30 << 20
IMAGE_EXT = ("png", "jpg", "jpeg", "gif", "webp")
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


# Terminal modes claude switches on its pty. A viewer that attaches later gets the current set
# first, so its terminal behaves like the starting one (bracketed paste, cursor keys, mouse,
# focus, alternate screen, kitty keyboard / modifyOtherKeys).
MODE_SEQ = re.compile(rb"\x1b\[\?([\d;]+)([hl])|\x1b\[([<>=])([\d;]*)u|\x1b\[>4(?:;(\d+))?m")
TRACKED = (1049, 1047, 47, 1, 25, 1000, 1002, 1003, 1005, 1006, 1015, 1004, 2004, 2031)
MOUSE = {"1000", "1002", "1003", "1005", "1006", "1015"}
RESET = (b"\x1b[=0;1u\x1b[>4m\x1b[?1l\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?1015l"
         b"\x1b[?1004l\x1b[?2004l\x1b[?2031l\x1b[0m\x1b[?25h\x1b[?1049l")


class Modes:
    def __init__(self):
        self.on, self.kitty, self.mok, self.carry = {}, [], None, b""

    def feed(self, data):
        data, self.carry = self.carry + data, b""
        i = data.rfind(b"\x1b")
        if i >= 0 and len(data) - i < 64 and re.fullmatch(rb"\x1b(\[[\d;?<>=]*)?", data[i:]):
            self.carry, data = data[i:], data[:i]  # a sequence cut in two by the read
        for m in MODE_SEQ.finditer(data):
            if m.group(1):
                for n in m.group(1).split(b";"):
                    if n.isdigit() and int(n) in TRACKED:
                        self.on[int(n)] = m.group(2) == b"h"
            elif m.group(3):
                args = [int(x) for x in m.group(4).split(b";") if x.isdigit()]
                if m.group(3) == b">":
                    self.kitty.append(args[0] if args else 0)
                elif m.group(3) == b"<":
                    del self.kitty[len(self.kitty) - min(len(self.kitty), args[0] if args else 1):]
                elif self.kitty:
                    self.kitty[-1] = args[0] if args else 0
                else:
                    self.kitty.append(args[0] if args else 0)
            else:
                self.mok = int(m.group(5)) if m.group(5) else None

    def replay(self):
        out = b""
        alt = [n for n in (1049, 1047, 47) if self.on.get(n)]
        if alt:
            out += b"\x1b[?%dh" % alt[0]
        for n in TRACKED:
            if n not in (1049, 1047, 47) and n in self.on:
                out += b"\x1b[?%d%s" % (n, b"h" if self.on[n] else b"l")
        for f in self.kitty:
            out += b"\x1b[>%du" % f
        if self.mok is not None:
            out += b"\x1b[>4;%dm" % self.mok
        return out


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
        self.modes = Modes()
        self.pastes = []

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
            for p in [self.sock_path, self.meta_path] + self.pastes:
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
                    self.modes.feed(data)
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
                v["out"] += frame(b"O", self.modes.replay())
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
            elif kind == b"P" and v["mode"] == "rw":
                self.take_drive(s)
                self.paste_image(payload)
            elif kind == b"I" and v["mode"] == "rw":
                payload = CTRL_Z.sub(b"", typed(payload))
                if payload:
                    self.take_drive(s)
                    os.write(self.master, payload)

    def paste_image(self, payload):
        """An image from a viewer's machine: save it here and paste its path; claude attaches it."""
        head, _, data = payload.partition(b"\n")
        try:
            ext = json.loads(head).get("ext", "png").lower()
        except ValueError:
            return
        if ext not in IMAGE_EXT or not data or len(data) > IMAGE_MAX:
            return
        os.makedirs(PASTE_DIR, mode=0o700, exist_ok=True)
        path = os.path.join(PASTE_DIR, f"{os.getpid()}-{len(self.pastes) + 1}-{int(time.time())}.{ext}")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        self.pastes.append(path)
        text = path.encode() + b" "
        if self.modes.on.get(2004):
            text = b"\x1b[200~" + text + b"\x1b[201~"
        os.write(self.master, text)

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
class SockConn:
    """The holder's socket on this machine."""
    def __init__(self, path):
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.s.connect(path)

    def fileno(self):
        return self.s.fileno()

    def sendall(self, b):
        self.s.sendall(b)

    def recv(self, n):
        return self.s.recv(n)

    def close(self):
        self.s.close()

    def why(self):
        return ""


class PipeConn:
    """The holder's socket on another machine, through `ssh <machine> myclaude --bridge <id>`."""
    def __init__(self, argv):
        self.p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, bufsize=0)

    def fileno(self):
        return self.p.stdout.fileno()

    def sendall(self, b):
        self.p.stdin.write(b)
        self.p.stdin.flush()

    def recv(self, n):
        return os.read(self.p.stdout.fileno(), n)

    def close(self):
        try:
            self.p.stdin.close()
        except OSError:
            pass
        try:
            self.p.wait(3)
        except subprocess.TimeoutExpired:
            self.p.terminate()

    def why(self):
        try:
            return (self.p.stderr.read() or b"").decode(errors="replace").strip()
        except Exception:
            return ""


CTRL_V = re.compile(rb"\x16|\x1b\[118;5u|\x1b\[27;5;118~")
PASTE = re.compile(rb"\x1b\[200~(.*?)\x1b\[201~", re.S)
TITLE = re.compile(rb"\x1b\][012];(.*?)(?:\x07|\x1b\\)", re.S)
MOUSE_ON = re.compile(rb"\x1b\[\?([\d;]+)h")


def clipboard_image():
    """(ext, bytes) of an image on this machine's clipboard, or None (Wayland or X11)."""
    tools = []
    if os.environ.get("WAYLAND_DISPLAY"):
        tools.append((["wl-paste", "--list-types"], lambda t: ["wl-paste", "--no-newline", "--type", t]))
    if os.environ.get("DISPLAY"):
        tools.append((["xclip", "-selection", "clipboard", "-t", "TARGETS", "-o"],
                      lambda t: ["xclip", "-selection", "clipboard", "-t", t, "-o"]))
    for lst, get in tools:
        try:
            types = subprocess.run(lst, capture_output=True, text=True, timeout=3).stdout.split()
            for t in ("image/png", "image/jpeg", "image/webp", "image/gif"):
                if t in types:
                    data = subprocess.run(get(t), capture_output=True, timeout=10).stdout
                    if data:
                        return t.split("/")[1].replace("jpeg", "jpg"), data
        except (OSError, subprocess.SubprocessError):
            continue
    return None


def dropped_images(text):
    """Local image files a terminal pasted as a drop (paths, quoted or file:// URIs), else None."""
    import shlex, urllib.parse
    try:
        words = shlex.split(text.decode(errors="replace"))
    except ValueError:
        return None
    paths = []
    for w in words:
        if w.startswith("file://"):
            w = urllib.parse.unquote(urllib.parse.urlparse(w).path)
        w = os.path.expanduser(w)
        if not (os.path.isfile(w) and w.rsplit(".", 1)[-1].lower() in IMAGE_EXT):
            return None
        paths.append(w)
    return paths or None


def image_frame(ext, data):
    return frame(b"P", json.dumps({"ext": ext}).encode() + b"\n" + data)


def attach(conn, watch=False, who=None, remote=False):
    """Attach this terminal to a holder until detach (Ctrl+\\ twice) or the session ends.
    remote: the holder is on another machine — Ctrl+V and dropped image files send this
    machine's image there."""
    fd = sys.stdin.fileno()
    if not os.isatty(fd):
        sys.exit("myclaude: --attach needs a terminal")
    who = who or f"{os.environ.get('USER', '?')}@{socket.gethostname()}"
    cols, rows = term_size(fd)
    conn.sendall(frame(b"H", {"mode": "ro" if watch else "rw", "cols": cols, "rows": rows, "who": who}))
    wake_r, wake_w = os.pipe()
    signal.signal(signal.SIGWINCH, lambda *_: os.write(wake_w, b"w"))
    old = termios.tcgetattr(fd)
    tty.setraw(fd)
    out = sys.stdout.fileno()
    os.write(out, b"\x1b[H\x1b[2J")
    reader, held_key, code, src, ctitle = Reader(), 0.0, None, None, ""
    sel = selectors.DefaultSelector()
    sel.register(fd, selectors.EVENT_READ, "in")
    sel.register(conn, selectors.EVENT_READ, "conn")
    sel.register(wake_r, selectors.EVENT_READ, "wake")
    reason = "detached"

    def send_input(data):
        if remote:  # images from THIS machine: Ctrl+V with an image on the clipboard, or a dropped file
            pos = 0
            for m in CTRL_V.finditer(data):
                img = clipboard_image()
                if img:  # no image here: the key goes on to claude as it is
                    if data[pos:m.start()]:
                        conn.sendall(frame(b"I", data[pos:m.start()]))
                    conn.sendall(image_frame(*img))
                    pos = m.end()
            data = data[pos:]

            def drop(m):
                paths = dropped_images(m.group(1))
                if not paths:
                    return m.group(0)
                for p in paths:
                    conn.sendall(image_frame(p.rsplit(".", 1)[-1].lower(), open(p, "rb").read()))
                return b""
            data = PASTE.sub(drop, data)
        if data:
            conn.sendall(frame(b"I", data))

    def show(data):
        nonlocal ctitle
        if watch:
            def keep(m):  # claude's own title goes into ours instead of replacing it
                nonlocal ctitle
                ctitle = m.group(1).decode(errors="replace")
                return b""
            data = TITLE.sub(keep, data)
            # no mouse reporting in a watch window: the mouse selects text there
            data = MOUSE_ON.sub(lambda m: (b"\x1b[?" + b";".join(n for n in m.group(1).split(b";")
                                                                 if n.decode() not in MOUSE) + b"h")
                                if any(n.decode() not in MOUSE for n in m.group(1).split(b";")) else b"", data)
        os.write(out, data)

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
                        send_input(data)
                elif key.data == "wake":
                    os.read(wake_r, 64)
                    cols, rows = term_size(fd)
                    conn.sendall(frame(b"W", {"cols": cols, "rows": rows}))
                    if watch and src:
                        title(out, src, (cols, rows), ctitle)
                else:
                    data = conn.recv(65536)
                    if not data:
                        code, reason = 1, "the session's holder went away"
                        break
                    for kind, payload in reader.feed(data):
                        if kind == b"O":
                            t0 = ctitle
                            show(payload)
                            if watch and src and ctitle != t0:
                                title(out, src, term_size(fd), ctitle)
                        elif kind == b"S":
                            src = json.loads(payload)
                            if watch:
                                title(out, src, term_size(fd), ctitle)
                        elif kind == b"X":
                            code, reason = 0, "the session ended"
    except (BrokenPipeError, ConnectionError):
        code, reason = 1, "the connection was lost"
    finally:
        termios.tcsetattr(fd, termios.TCSAFLUSH, old)
        os.write(out, RESET + b"\x1b]2;\x07\r\n")
        conn.close()
    why = conn.why()
    print(f"myclaude: {reason}." + (f" ({why.splitlines()[-1]})" if why and code else ""))
    return code


def title(out, src, mine, ctitle=""):
    """A view-only viewer: say in the window title whose size it is and whether it fits."""
    fit = "" if mine[0] >= src["cols"] and mine[1] >= src["rows"] else \
        f" — your window is smaller ({mine[0]}x{mine[1]}): enlarge it to see everything"
    name = f"{ctitle} · " if ctitle else ""
    os.write(out, f"\x1b]2;myclaude watch · {name}{src['cols']}x{src['rows']} set by {src['driver']}{fit}\x07".encode())


def bridge(sock_path):
    """--bridge: relay bytes between stdin/stdout (an ssh session) and a holder's socket."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.connect(sock_path)
    except OSError as e:
        sys.exit(f"myclaude: cannot attach: {e}")
    i, o = sys.stdin.fileno(), sys.stdout.fileno()
    sel = selectors.DefaultSelector()
    sel.register(i, selectors.EVENT_READ, "in")
    sel.register(s, selectors.EVENT_READ, "sock")
    while True:
        for key, _ in sel.select():
            if key.data == "in":
                d = os.read(i, 65536)
                if not d:
                    return 0
                s.sendall(d)
            else:
                d = s.recv(65536)
                if not d:
                    return 0
                while d:
                    d = d[os.write(o, d):]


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
    """Attach to a session on another machine: this terminal stays here (so Ctrl+V can send an
    image from this machine), the frames go through `ssh <machine> myclaude --bridge <id>`."""
    if not re.fullmatch(r"[A-Za-z0-9-]+", ident) or not re.fullmatch(r"[A-Za-z0-9_.@-]+", host):
        sys.exit(f"myclaude: bad host or session id: {host}:{ident}")
    conn = PipeConn(["ssh", "-o", "ConnectTimeout=6", "-o", "BatchMode=yes", host, REMOTE + "--bridge " + ident])
    return attach(conn, watch, remote=True)

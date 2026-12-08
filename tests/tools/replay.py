#!/usr/bin/env python3
"""replay — feed a ptyd raw log (or any terminal byte capture) into ptyd's screen emulator
(pyte + scrollback + CSI S/T) and print the scrollback above the final screen: what a person
would see by scrolling up in a real terminal. Checks that a redraw kept the conversation history.

  tests/tools/ptyd-replay ~/tmp/ptyd/C.raw 80 24 [--from BYTE_OFFSET]

The size is fixed for the whole replay: replay a stretch recorded at one size (--from).
"""
import os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ptyd import Screen, Stream  # noqa: E402


def main(a):
    path, cols, rows = a[0], int(a[1]), int(a[2])
    data = open(path, "rb").read()
    if "--from" in a:
        data = data[int(a[a.index("--from") + 1]):]
    s = Screen(cols, rows)
    Stream(s).feed(data)
    sb = s.scrollback()
    print(f"== scrollback ({len(sb)} lines)")
    for l in sb:
        print(f"   :{l}")
    print(f"== screen {cols}x{rows}")
    for i, l in enumerate(s.display):
        print(f"{i:2d} |{l.rstrip()}")


if __name__ == "__main__":
    main(sys.argv[1:])

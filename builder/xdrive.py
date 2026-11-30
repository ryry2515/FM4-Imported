"""
xdrive.py - drive Forza Horizon in Xenia with keyboard input and screenshots, for automated car testing.

Needs keyboard_mode = 1 in xenia-canary.config.toml (Xenia then maps keys to the pad, per [HID.WinKey]).

  python xdrive.py start                 launch Xenia with FH1 (Games on Demand file)
  python xdrive.py keys "A A down B"     press pad buttons in order (names below), ~0.4 s apart
  python xdrive.py shot out.png          screenshot of the Xenia window
  python xdrive.py log [N]               last N interesting lines of xenia.log (crash check)
  python xdrive.py stop                  close Xenia

Pad names: A B X Y start back up down left right lb rb lt rt (key bindings from the user's config:
A=';'  B='\\''  X=L  Y=P  start=X  back=Z  LB=1  RB=3  LT=Q  RT=E  d-pad/left stick=W A S D).
"""

from __future__ import annotations

import ctypes
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

XENIA_DIR = Path(__import__("os").environ.get("XENIA_DIR", "xenia_canary_windows"))   # folder with xenia_canary.exe; set the XENIA_DIR environment variable
GAME = Path(__file__).resolve().parent.parent / "inputs" / "4D5309C9" / "00007000" / "DD04A22D0F8E35E0C3EE744E2B7A1346"

VK = {"A": 0xBA, "B": 0xDE, "X": ord("L"), "Y": ord("P"), "START": ord("X"), "BACK": ord("Z"),
      "UP": ord("W"), "DOWN": ord("S"), "LEFT": ord("A"), "RIGHT": ord("D"),
      "LB": ord("1"), "RB": ord("3"), "LT": ord("Q"), "RT": ord("E")}

user32 = ctypes.WinDLL("user32", use_last_error=True)
KEYEVENTF_KEYUP, KEYEVENTF_SCANCODE = 0x2, 0x8


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("pad", ctypes.c_byte * 32)]
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


def _send(vk: int, up: bool):
    scan = user32.MapVirtualKeyW(vk, 0)
    inp = INPUT(type=1)
    inp.ki = KEYBDINPUT(vk, scan, KEYEVENTF_KEYUP if up else 0, 0, 0)
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def xenia_window():
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        n = user32.GetWindowTextLengthW(hwnd)
        if n and user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if "xenia" in buf.value.lower():
                found.append((hwnd, buf.value))
        return True
    user32.EnumWindows(cb, 0)
    return found[0] if found else (None, None)


def focus():
    hwnd, _ = xenia_window()
    if not hwnd:
        raise SystemExit("Xenia window not found")
    user32.ShowWindow(hwnd, 9)                      # SW_RESTORE
    user32.keybd_event(0x12, 0, 0, 0); user32.keybd_event(0x12, 0, 2, 0)   # Alt tap lets SetForegroundWindow work
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.3)
    return hwnd


def keys(seq: str, gap: float = 0.4, hold: float = 0.12):
    focus()
    for name in seq.split():
        if name.lower().startswith("wait"):
            time.sleep(float(name[4:] or 1)); continue
        vk = VK[name.upper()]
        _send(vk, False); time.sleep(hold); _send(vk, True); time.sleep(gap)


def shot(path: str, scale: float = 0.5):
    from PIL import ImageGrab
    hwnd = focus()
    r = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    img = ImageGrab.grab(bbox=(r.left, r.top, r.right, r.bottom), all_screens=True)
    if scale != 1:
        img = img.resize((int(img.width * scale), int(img.height * scale)))
    img.save(path)
    print(path, img.size)


def log(n: int = 15):
    lines = (XENIA_DIR / "xenia.log").read_text(encoding="utf-8", errors="replace").splitlines()
    hits = [l for l in lines if any(k in l for k in ("CRASH", "Access Violation", "failed - ", "Adding:"))]
    print("\n".join(hits[-n:]) or "(nothing notable)")
    print("log lines:", len(lines))


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "start":
        subprocess.Popen([str(XENIA_DIR / "xenia_canary.exe"), str(GAME)], cwd=XENIA_DIR)
        for _ in range(60):
            time.sleep(1)
            if xenia_window()[0]:
                print("Xenia window:", xenia_window()[1]); return
        print("no window after 60 s")
    elif cmd == "keys":
        keys(" ".join(sys.argv[2:]))
    elif cmd == "shot":
        shot(sys.argv[2], float(sys.argv[3]) if len(sys.argv) > 3 else 0.5)
    elif cmd == "log":
        log(int(sys.argv[2]) if len(sys.argv) > 2 else 15)
    elif cmd == "stop":
        subprocess.run(["taskkill", "/IM", "xenia_canary.exe"], capture_output=True)
    else:
        print(__doc__)


if __name__ == "__main__":
    main()

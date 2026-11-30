"""
fh1_lights_tool.py - switch Forza Horizon (running in Xenia) to night, dusk or day while you play, so the car
lights come on whenever you want to check them. Nothing on disk changes: no game files, no save.

  python fh1_lights_tool.py            small window with buttons
  python fh1_lights_tool.py 22         CLI: hold 22:00 until Ctrl+C
  python fh1_lights_tool.py release    CLI: give the clock back to the game

How it works (from the Pinyon Shift reverse-engineering notes, docs "Game objects > Time of day"):
FH1 has no headlight switch - every car's lights follow the time of day (on before 08:02 and after 18:50, the
track's SwitchOnLights curve). The clock is one float, seconds since midnight, in the time-of-day object:
  world = [[[0x832DF024] + 4] + 4]   (title update v4: 0x833CAAE4)
  time-of-day object = [world + 232], seconds = f32 at +10488
The tool writes that float about 10 times a second while a time is held. Xenia keeps the guest's address space
at a fixed host base (0x100000000), so the guest addresses can be read and written from outside with
ReadProcessMemory / WriteProcessMemory. Guest memory is big-endian.
"""

from __future__ import annotations

import ctypes
import struct
import sys
import threading
import time
from ctypes import wintypes

GLOBALS = {"base disc": 0x832DF024, "title update v4": 0x833CAAE4}
TOD_OFFSET, SECONDS_OFFSET = 232, 10488
MEMBASES = (0x100000000,)                     # Xenia's guest virtual membase
PRESETS = [("Night - lights on (22:00)", 22.0), ("Dusk - lights on (19:30)", 19.5),
           ("Dawn - lights on (06:30)", 6.5), ("Day - lights off (13:00)", 13.0)]

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
PROCESS_VM_READ, PROCESS_VM_WRITE, PROCESS_VM_OPERATION, PROCESS_QUERY_INFORMATION = 0x10, 0x20, 0x8, 0x400


def _find_xenia_pid() -> int | None:
    TH32CS_SNAPPROCESS = 0x2

    class PE(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", ctypes.c_char * 260)]
    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    e = PE(); e.dwSize = ctypes.sizeof(PE)
    pid = None
    ok = k32.Process32First(snap, ctypes.byref(e))
    while ok:
        if e.szExeFile.decode(errors="ignore").lower().startswith("xenia"):
            pid = e.th32ProcessID
            break
        ok = k32.Process32Next(snap, ctypes.byref(e))
    k32.CloseHandle(snap)
    return pid


class Guest:
    """Read/write FH1's memory inside Xenia."""

    def __init__(self):
        pid = _find_xenia_pid()
        if not pid:
            raise RuntimeError("Xenia isn't running - start Forza Horizon first")
        self.h = k32.OpenProcess(PROCESS_VM_READ | PROCESS_VM_WRITE | PROCESS_VM_OPERATION |
                                 PROCESS_QUERY_INFORMATION, False, pid)
        if not self.h:
            raise RuntimeError("couldn't open Xenia (try running this as administrator)")
        self.base = next((b for b in MEMBASES if self._raw(b + 0x82000000, 2) == b"MZ"), None)
        if self.base is None:
            raise RuntimeError("Forza Horizon isn't loaded in Xenia yet (no game image found)")

    def _raw(self, host: int, n: int) -> bytes | None:
        buf = ctypes.create_string_buffer(n); got = ctypes.c_size_t()
        ok = k32.ReadProcessMemory(self.h, ctypes.c_void_p(host), buf, n, ctypes.byref(got))
        return buf.raw if ok and got.value == n else None

    def _host(self, addr: int) -> int:
        return self.base + addr + (0x1000 if addr >= 0xE0000000 else 0)    # Xenia's 0xE0000000 range offset

    def u32(self, addr: int) -> int | None:
        b = self._raw(self._host(addr), 4)
        return struct.unpack(">I", b)[0] if b else None

    def f32(self, addr: int) -> float | None:
        b = self._raw(self._host(addr), 4)
        return struct.unpack(">f", b)[0] if b else None

    def write_f32(self, addr: int, v: float) -> bool:
        data = struct.pack(">f", v); n = ctypes.c_size_t()
        return bool(k32.WriteProcessMemory(self.h, ctypes.c_void_p(self._host(addr)), data, 4, ctypes.byref(n)))

    def clock_address(self) -> tuple[int, str] | None:
        """Address of the seconds-since-midnight float, or None outside free roam / while loading.
        self.debug keeps what every step read, so a failure can be diagnosed (written to fh1_lights_tool.log)."""
        self.debug = []
        for label, g in GLOBALS.items():
            ok = lambda v: bool(v and 0x1000 < v < 0xF0000000)
            p0 = self.u32(g)
            p1 = self.u32(p0 + 4) if ok(p0) else None
            world = self.u32(p1 + 4) if ok(p1) else None
            tod = self.u32(world + TOD_OFFSET) if ok(world) else None
            secs = self.f32(tod + SECONDS_OFFSET) if ok(tod) else None
            h = lambda v: "None" if v is None else f"0x{v:08X}"
            self.debug.append(f"{label}: [G={g:#x}]={h(p0)} -> +4={h(p1)} -> +4 (world)={h(world)} -> +{TOD_OFFSET} (tod)={h(tod)} -> secs@+{SECONDS_OFFSET}={secs}")
            if tod and secs is not None and 0.0 <= secs <= 90000.0:
                return tod + SECONDS_OFFSET, label
        # fallback: the object layout may differ in another title update - look for the clock float near the known offsets
        for label, g in GLOBALS.items():
            ok = lambda v: bool(v and 0x1000 < v < 0xF0000000)
            p0 = self.u32(g)
            p1 = self.u32(p0 + 4) if ok(p0) else None
            world = self.u32(p1 + 4) if ok(p1) else None
            if not ok(world):
                continue
            found = []
            for to in range(TOD_OFFSET - 64, TOD_OFFSET + 66, 2 if False else 4):
                tod = self.u32(world + to)
                if not ok(tod):
                    continue
                for so in range(SECONDS_OFFSET - 1024, SECONDS_OFFSET + 1028, 4):
                    v = self.f32(tod + so)
                    if v is not None and v == v and 1.0 <= v <= 86399.0 and abs(v - round(v)) > 1e-6:
                        found.append((to, so, v))
            self.debug.append(f"{label}: fallback scan found {len(found)} possible clock floats: " + ", ".join(f"(+{a},+{b})={c:.1f}" for a, b, c in found[:12]))
        return None


_last_log = [None]


def _log(lines):
    """Write the last failed attempt next to the script (only when it changes), so it can be sent back for diagnosis."""
    text = chr(10).join(lines)
    if text == _last_log[0]:
        return
    _last_log[0] = text
    try:
        import os
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fh1_lights_tool.log"), "w", encoding="utf8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S") + chr(10) + text + chr(10))
    except OSError:
        pass


class Holder:
    """Keeps writing the chosen time while held."""

    def __init__(self):
        self.target: float | None = None
        self.status = "starting"
        self.guest: Guest | None = None
        self._stop = False
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while not self._stop:
            try:
                if self.guest is None:
                    self.guest = Guest()
                at = self.guest.clock_address()
                if at is None:
                    self.status = "game found - waiting for free roam (not in a menu or loading screen). Details: fh1_lights_tool.log"
                    _log(getattr(self.guest, "debug", []))
                else:
                    addr, build = at
                    if self.target is not None:
                        self.guest.write_f32(addr, self.target * 3600.0)
                    now = self.guest.f32(addr) or 0.0
                    hold = f"holding {fmt(self.target)}" if self.target is not None else "normal clock"
                    self.status = f"game time {fmt(now / 3600.0)} ({hold}, {build})"
            except Exception as e:                       # noqa: BLE001 - keep retrying while the user plays
                self.guest = None
                self.status = str(e)
            time.sleep(0.1)

    def stop(self):
        self._stop = True


def fmt(hours: float | None) -> str:
    if hours is None:
        return "-"
    h = int(hours) % 24
    return f"{h:02d}:{int(round((hours - int(hours)) * 60)) % 60:02d}"


def gui():
    import tkinter as tk
    hold = Holder()
    root = tk.Tk(); root.title("FH1 time of day - car lights"); root.resizable(False, False)
    tk.Label(root, text="Forza Horizon in Xenia: pick a time. Car lights are on from 18:50 to 08:02.",
             wraplength=330, justify="left").pack(padx=12, pady=(12, 6), anchor="w")
    for label, h in PRESETS:
        tk.Button(root, text=label, width=34, command=lambda h=h: setattr(hold, "target", h)).pack(padx=12, pady=2)
    row = tk.Frame(root); row.pack(padx=12, pady=(8, 2), fill="x")
    tk.Label(row, text="Custom hour:").pack(side="left")
    hour = tk.Scale(row, from_=0, to=23.75, resolution=0.25, orient="horizontal", length=200)
    hour.set(21); hour.pack(side="left")
    tk.Button(root, text="Hold custom hour", width=34,
              command=lambda: setattr(hold, "target", float(hour.get()))).pack(padx=12, pady=2)
    tk.Button(root, text="Normal clock (release)", width=34,
              command=lambda: setattr(hold, "target", None)).pack(padx=12, pady=(2, 8))
    status = tk.Label(root, text="", fg="#555", wraplength=330, justify="left")
    status.pack(padx=12, pady=(0, 12), anchor="w")

    def tick():
        status.config(text=hold.status)
        root.after(250, tick)
    tick()
    root.protocol("WM_DELETE_WINDOW", lambda: (hold.stop(), root.destroy()))
    root.mainloop()


def cli(arg: str):
    hold = Holder()
    if arg.lower() != "release":
        hold.target = float(arg)
    try:
        last = ""
        while True:
            if hold.status != last:
                print(hold.status); last = hold.status
            if arg.lower() == "release":
                break
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    hold.stop()


if __name__ == "__main__":
    if len(sys.argv) > 1:
        cli(sys.argv[1])
    else:
        gui()

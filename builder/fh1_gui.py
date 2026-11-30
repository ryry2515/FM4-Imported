#!/usr/bin/env python3
"""FH1 Car Importer - one window: FM4 car package in, FH1 DLC (console STFS + Xenia folder) out."""

from __future__ import annotations

import json
import queue
import shutil
import tempfile
import threading
import traceback
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import fh1_sources as srcmod
import fm4_import

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SETTINGS = HERE / "gui_settings.json"

THEMES = {
    "dark": dict(bg="#1e1f22", panel="#2b2d31", fg="#e6e6e6", sub="#a0a4ab", accent="#5b8def", entry="#383a40",
                 log_bg="#111214", log_fg="#d7dae0", ok="#3ba55d", warn="#faa61a"),
    "light": dict(bg="#f3f4f6", panel="#ffffff", fg="#1f2328", sub="#59636e", accent="#2f6feb", entry="#ffffff",
                  log_bg="#ffffff", log_fg="#1f2328", ok="#1a7f37", warn="#9a6700"),
}

DEFAULTS = {
    "fm4": str(ROOT / "inputs" / "MiataFE_FH6_STFS_v4.zip"),
    "fh1_game": str(ROOT / "inputs" / "4D5309C9"),
    "fm4_game": str(ROOT / "inputs" / "4D530910"),
    "content": "",
    "extra": str(ROOT / "inputs" / "UDLCv1.2"),
    "out": str(ROOT / "output_fm4"),
    "xenia": str(Path.home() / "Downloads" / "xenia_canary_windows"),
    "theme": "dark",
    "fh1_name": True,
    "offer": 3000,
    "fh6_cars": r"E:/XboxGames/Forza Horizon 6/Content/media/cars",
    "drag_to_race": True,
    "flame_pitch": "",
    "fh6_geometry": True,
}


def load_settings():
    s = dict(DEFAULTS)
    try:
        s.update(json.loads(SETTINGS.read_text()))
    except Exception:                                      # noqa: BLE001
        pass
    return s


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("FH1 Car Importer")
        self.geometry("980x720")
        self.minsize(820, 600)
        self.s = load_settings()
        self.q = queue.Queue()
        self.last = None
        self.vars = {k: tk.StringVar(value=str(self.s[k])) for k in ("fm4", "fh1_game", "fm4_game", "fh6_cars", "content", "extra", "out", "xenia")}
        self.fh1_name = tk.BooleanVar(value=bool(self.s["fh1_name"]))
        self.offer = tk.StringVar(value=str(self.s["offer"]))
        self.drag_to_race = tk.BooleanVar(value=bool(self.s.get("drag_to_race", True)))
        self.flame_pitch = tk.StringVar(value=str(self.s.get("flame_pitch", "")))
        self.fh6_geometry = tk.BooleanVar(value=bool(self.s.get("fh6_geometry", True)))
        self.car = tk.StringVar()
        self.style = ttk.Style(self)
        self.style.theme_use("clam")
        self._build()
        self.apply_theme(self.s["theme"])
        self.after(100, self._pump)
        self.after(300, self.scan_package)

    # ---------------------------------------------------------------- layout
    def _build(self):
        top = ttk.Frame(self, style="Bg.TFrame", padding=(16, 12)); top.pack(fill="x")
        ttk.Label(top, text="FH1 Car Importer", style="Title.TLabel").pack(side="left")
        ttk.Label(top, text="  Forza Motorsport 4 car  →  Forza Horizon 1 DLC", style="Sub.TLabel").pack(side="left")
        self.theme_btn = ttk.Button(top, text="☀ Light", command=self.toggle_theme, style="Ghost.TButton")
        self.theme_btn.pack(side="right")

        card = ttk.Frame(self, style="Card.TFrame", padding=14); card.pack(fill="x", padx=16)
        rows = [("FM4 car package", "fm4", "file", "STFS file, extracted folder, or the mod's .zip"),
                ("FH1 game (Games on Demand)", "fh1_game", "dir", "folder containing 00007000"),
                ("FM4 game (optional)", "fm4_game", "dir", "used to map FM4-only engine swaps onto FH1 engines"),
                ("Installed DLC folder (optional)", "content", "dir", "…/0000000000000000/4D5309C9 - avoids ID clashes"),
                ("Other DLC packages (optional)", "extra", "dir", "folder with STFS files such as UDLC"),
                ("FH6 cars folder (optional)", "fh6_cars", "dir", "media/cars - puts backfire flames at the real exhaust outlets"),
                ("Output folder", "out", "dir", ""),
                ("Xenia folder (optional)", "xenia", "dir", "folder with xenia_canary.exe - for one-click install")]
        for r, (label, key, kind, hint) in enumerate(rows):
            ttk.Label(card, text=label, style="Card.TLabel").grid(row=r, column=0, sticky="w", pady=3)
            e = ttk.Entry(card, textvariable=self.vars[key]); e.grid(row=r, column=1, sticky="we", padx=8)
            ttk.Button(card, text="Browse", style="Ghost.TButton",
                       command=lambda k=key, t=kind: self.browse(k, t)).grid(row=r, column=2)
            if hint:
                ttk.Label(card, text=hint, style="Hint.TLabel").grid(row=r, column=3, sticky="w", padx=(8, 0))
        card.columnconfigure(1, weight=1)

        opts = ttk.Frame(self, style="Card.TFrame", padding=14); opts.pack(fill="x", padx=16, pady=(10, 0))
        ttk.Label(opts, text="Car", style="Card.TLabel").grid(row=0, column=0, sticky="w")
        self.car_box = ttk.Combobox(opts, textvariable=self.car, state="readonly", width=34)
        self.car_box.grid(row=0, column=1, sticky="w", padx=8)
        ttk.Button(opts, text="Rescan", style="Ghost.TButton", command=self.scan_package).grid(row=0, column=2)
        ttk.Label(opts, text="Offer #", style="Card.TLabel").grid(row=0, column=3, padx=(24, 4))
        ttk.Entry(opts, textvariable=self.offer, width=7).grid(row=0, column=4)
        ttk.Checkbutton(opts, text="Swap FM4 stock drag tires for race tires (FH1 drag tires grip far less)",
                        variable=self.drag_to_race, style="Card.TCheckbutton").grid(row=2, column=0, columnspan=5, sticky="w", pady=(4, 0))
        ttk.Label(opts, text="Flame pitch (radians, blank = default)", style="Card.TLabel").grid(row=3, column=0, columnspan=2, sticky="w", pady=(6, 0))
        ttk.Entry(opts, textvariable=self.flame_pitch, width=8).grid(row=3, column=2, sticky="w", pady=(6, 0))
        ttk.Checkbutton(opts, text="Use the car's geometry straight from FH6 (needs the FH6 cars folder)",
                        variable=self.fh6_geometry, style="Card.TCheckbutton").grid(row=4, column=0, columnspan=5, sticky="w", pady=(4, 0))
        ttk.Checkbutton(opts, text="Show FH1's name for the base car (FM4 names can't be shown yet)",
                        variable=self.fh1_name, style="Card.TCheckbutton").grid(row=1, column=0, columnspan=5, sticky="w", pady=(8, 0))

        bar = ttk.Frame(self, style="Bg.TFrame", padding=(16, 10)); bar.pack(fill="x")
        self.go = ttk.Button(bar, text="Import car", style="Accent.TButton", command=self.start)
        self.go.pack(side="left")
        self.inst = ttk.Button(bar, text="Install to Xenia", style="Ghost.TButton", command=self.install_xenia, state="disabled")
        self.inst.pack(side="left", padx=8)
        self.open_out = ttk.Button(bar, text="Open output", style="Ghost.TButton", command=self.open_output)
        self.open_out.pack(side="left")
        self.status = ttk.Label(bar, text="", style="Status.TLabel"); self.status.pack(side="right")
        self.prog = ttk.Progressbar(self, mode="indeterminate", style="Accent.Horizontal.TProgressbar")
        self.prog.pack(fill="x", padx=16)

        logf = ttk.Frame(self, style="Bg.TFrame", padding=(16, 10)); logf.pack(fill="both", expand=True)
        self.logbox = tk.Text(logf, height=14, relief="flat", borderwidth=0, font=("Consolas", 9), wrap="word")
        sb = ttk.Scrollbar(logf, command=self.logbox.yview); self.logbox.configure(yscrollcommand=sb.set)
        self.logbox.pack(side="left", fill="both", expand=True); sb.pack(side="right", fill="y")

    # ---------------------------------------------------------------- theme
    def apply_theme(self, name):
        t = THEMES[name]; self.s["theme"] = name
        st = self.style
        self.configure(bg=t["bg"])
        st.configure("Bg.TFrame", background=t["bg"])
        st.configure("Card.TFrame", background=t["panel"])
        st.configure("Title.TLabel", background=t["bg"], foreground=t["fg"], font=("Segoe UI Semibold", 15))
        st.configure("Sub.TLabel", background=t["bg"], foreground=t["sub"], font=("Segoe UI", 10))
        st.configure("Card.TLabel", background=t["panel"], foreground=t["fg"], font=("Segoe UI", 10))
        st.configure("Hint.TLabel", background=t["panel"], foreground=t["sub"], font=("Segoe UI", 8))
        st.configure("Status.TLabel", background=t["bg"], foreground=t["sub"], font=("Segoe UI", 10))
        st.configure("Card.TCheckbutton", background=t["panel"], foreground=t["fg"])
        st.map("Card.TCheckbutton", background=[("active", t["panel"])])
        st.configure("TEntry", fieldbackground=t["entry"], foreground=t["fg"], insertcolor=t["fg"], bordercolor=t["entry"])
        st.configure("TCombobox", fieldbackground=t["entry"], foreground=t["fg"], background=t["entry"])
        st.map("TCombobox", fieldbackground=[("readonly", t["entry"])], foreground=[("readonly", t["fg"])])
        st.configure("Accent.TButton", background=t["accent"], foreground="#ffffff", borderwidth=0,
                     font=("Segoe UI Semibold", 10), padding=(18, 8))
        st.map("Accent.TButton", background=[("disabled", t["sub"]), ("active", t["accent"])])
        st.configure("Ghost.TButton", background=t["panel"], foreground=t["fg"], borderwidth=1, padding=(10, 5))
        st.map("Ghost.TButton", background=[("active", t["entry"])], foreground=[("disabled", t["sub"])])
        st.configure("Accent.Horizontal.TProgressbar", background=t["accent"], troughcolor=t["bg"], borderwidth=0)
        self.logbox.configure(bg=t["log_bg"], fg=t["log_fg"], insertbackground=t["log_fg"])
        self.logbox.tag_configure("ok", foreground=t["ok"]); self.logbox.tag_configure("warn", foreground=t["warn"])
        self.theme_btn.configure(text="☀ Light" if name == "dark" else "☾ Dark")

    def toggle_theme(self):
        self.apply_theme("light" if self.s["theme"] == "dark" else "dark"); self.save()

    # ---------------------------------------------------------------- helpers
    def browse(self, key, kind):
        cur = self.vars[key].get()
        if kind == "file":
            p = filedialog.askopenfilename(initialdir=str(Path(cur).parent) if cur else None)
        else:
            p = filedialog.askdirectory(initialdir=cur or None)
        if p:
            self.vars[key].set(p)
            if key == "fm4":
                self.scan_package()

    def save(self):
        for k, v in self.vars.items():
            self.s[k] = v.get()
        self.s["fh1_name"] = self.fh1_name.get()
        self.s["drag_to_race"] = self.drag_to_race.get()
        self.s["flame_pitch"] = self.flame_pitch.get()
        self.s["fh6_geometry"] = self.fh6_geometry.get()
        try:
            self.s["offer"] = int(self.offer.get())
        except ValueError:
            pass
        try:
            SETTINGS.write_text(json.dumps(self.s, indent=2))
        except Exception:                                  # noqa: BLE001
            pass

    def log(self, msg):
        self.q.put(str(msg))

    def _pump(self):
        while not self.q.empty():
            m = self.q.get()
            if isinstance(m, tuple):
                kind, payload = m
                if kind == "cars":
                    self.car_box["values"] = payload
                    if payload and self.car.get() not in payload:
                        self.car.set(payload[0])
                elif kind == "done":
                    self.prog.stop(); self.go["state"] = "normal"
                    self.status.configure(text=payload)
                    if self.last:
                        self.inst["state"] = "normal"
                continue
            tag = "ok" if ("OK" in m or m.startswith("Done")) else "warn" if ("FAILED" in m or "dropped" in m) else None
            self.logbox.insert("end", m + "\n", tag); self.logbox.see("end")
        self.after(100, self._pump)

    def scan_package(self):
        def job():
            try:
                cars = fm4_import.FM4Package(Path(self.vars["fm4"].get())).cars()
                self.q.put(("cars", cars)); self.log(f"Package contains: {', '.join(cars) or 'no cars'}")
            except Exception as e:                         # noqa: BLE001
                self.log(f"Could not read package: {e}")
        threading.Thread(target=job, daemon=True).start()

    # ---------------------------------------------------------------- actions
    def start(self):
        if not self.car.get():
            messagebox.showwarning("FH1 Car Importer", "Pick an FM4 car package that contains a car first.")
            return
        self.save()
        self.go["state"] = "disabled"; self.inst["state"] = "disabled"
        self.status.configure(text="Working…"); self.prog.start(12)
        threading.Thread(target=self.worker, daemon=True).start()

    def worker(self):
        fm4_import.LOG_HOOK = self.log
        try:
            extra = []
            ex = self.vars["extra"].get()
            if ex and Path(ex).is_dir():
                for p in Path(ex).iterdir():
                    try:
                        if p.is_file() and p.open("rb").read(4) in (b"LIVE", b"PIRS", b"CON "):
                            extra.append(p)
                    except OSError:
                        pass
            fm4_db = None
            g = self.vars["fm4_game"].get()
            if g and Path(g).exists():
                try:
                    f = tempfile.NamedTemporaryFile(suffix=".slt", delete=False)
                    f.write(srcmod.open_fh1_game(g).sv.read("media/db/gamedb.slt")); f.close(); fm4_db = Path(f.name)
                except Exception as e:                     # noqa: BLE001 - optional input
                    self.log(f"FM4 game not usable ({str(e).splitlines()[0]}); engine swaps to FM4-only engines will be dropped")
            content = self.vars["content"].get()
            rep = fm4_import.import_car(
                Path(self.vars["fm4"].get()), self.car.get(), Path(self.vars["fh1_game"].get()), Path(self.vars["out"].get()),
                content_dir=Path(content) if content else None, extra_packages=extra,
                offer_start=int(self.offer.get() or 3000), use_fh1_name=self.fh1_name.get(), fm4_base_db=fm4_db,
                fh6_cars_dir=Path(self.vars["fh6_cars"].get()) if self.vars["fh6_cars"].get() else None,
                drag_to_race=self.drag_to_race.get(),
                flame_pitch=float(self.flame_pitch.get()) if self.flame_pitch.get().strip() else None,
                fh6_geometry=self.fh6_geometry.get())
            self.last = rep
            self.log("")
            self.log(f"Done. Console/USB package: {rep['stfs']}")
            self.log(f"      Xenia folder:        {rep['xenia_folder']}")
            self.log("      Console: copy the package file to Content\\0000000000000000\\4D5309C9\\00000002\\ (RGH/JTAG).")
            self.q.put(("done", f"Imported {rep['media']} as offer {rep['offer']}"))
        except ValueError as e:                            # input problems: plain message, no traceback
            self.log(f"FAILED: {e}")
            self.q.put(("done", "Failed - see log"))
        except Exception:                                  # noqa: BLE001
            self.log("FAILED:\n" + traceback.format_exc())
            self.q.put(("done", "Failed - see log"))

    def install_xenia(self):
        if not self.last:
            return
        import xenia_install
        root = self.vars["xenia"].get()
        if not root:
            messagebox.showinfo("Install to Xenia", "Set the Xenia folder first (the one with xenia_canary.exe).")
            return
        if not messagebox.askyesno("Install to Xenia", f"Install {self.last['package']} into\n{root}?\n\n"
                                   "To uninstall, delete it from content\\0000000000000000\\4D5309C9\\00000002."):
            return
        dest = xenia_install.install(Path(self.last["xenia_folder"]), Path(root), f"FH6 Port: {self.last['media']}")
        self.log(f"Installed to Xenia: {dest} OK")

    def open_output(self):
        import os
        p = Path(self.vars["out"].get())
        p.mkdir(parents=True, exist_ok=True)
        os.startfile(p)                                    # noqa: S606 - Windows only, user-chosen folder


if __name__ == "__main__":
    App().mainloop()

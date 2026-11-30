"""
build_all_fm4.py - build the FM4 car DLC for Forza Horizon 1 (one package, offer 3060) from your own game files.

  python build_all_fm4.py --fm4-game PATH --fm4-content PATH --fh1-game PATH [--out PATH]

  --fm4-game      FM4 disc 1: the Games on Demand folder (4D530910, containing 00007000), an extracted
                  folder or a disc image (.iso)
  --fm4-content   FM4's installed content packages: the folder ...\\Content\\0000000000000000\\4D530910
                  (it holds 00000002\\4d530910000000NN). Optional, but without it the content-disc cars are missing
  --fh1-game      Forza Horizon 1: Games on Demand folder (4D5309C9), extracted folder or .iso
  --out           output folder (default: output_all next to the converter folder)
  --cars-file     list of MediaNames to build, one per line (default: fm4_cars.txt next to this script,
                  the 446 cars of the shared build; pass --cars-file "" to build every car)
  --udlc / --extra-package   other DLC to check ids against (optional)
  --icon PNG      the packages' icon in the 360's storage menu (default: branding\\FM4_Imported_icon_64.png next to this
                  script). A build that finds no icon stops; --no-icon builds with a blank one. --title-icon PNG sets
                  the header's title image slot too (default: the same image as the icon).

Car ids are fixed, so everyone who builds with the same car list gets the same DLC and the same car ids: test
notes and saves carry over between builds. They come from builder/fm4_car_ids.json (FM4's own id, 50000 + id when
another car uses it, UDLC's id for a car UDLC has: what the set builder uses), or with --legacy-ids they are
FM4 id + 20000 as in FM4 Imported v1.x and v2, so saves from those versions carry over. Wheels are FM4 id + 60000
either way.

Output: OUT\\console\\4D5309C900003060 (console/USB, or Xenia File > Install Content) and
        OUT\\xenia\\4D5309C900003060 (Xenia content folder).
Race cars (CarTypeID 3) are included. The Tesla Roadster and the Leaf (pure electric, v2) are in the shared list.
"""
import argparse
import hashlib
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
# optional per-machine defaults, never published: build_paths.local.json = {"fm4_content": [...], "fh6_cars": "..."}
_LOCAL_FILE = HERE / "build_paths.local.json"
LOCAL = __import__("json").loads(_LOCAL_FILE.read_text()) if _LOCAL_FILE.exists() else {}
OFFER = 3060
# The DLC's icon in the 360's storage menu: a 64x64 PNG in each package header. Looked for, in this order, in the
# builder's own branding folder (it ships with the builder), the project's branding folder, and the generic FM4 icon
# of the car set builder. A build that finds none stops; it used to leave the icon out without a word.
ICON_NAME = "FM4_Imported_icon_64.png"
ICON_CANDIDATES = (HERE / "branding" / ICON_NAME, ROOT / "branding" / ICON_NAME, ROOT / "packs" / "icons" / "fm4.png")


def resolve_icons(icon=None, title_icon=None, no_icon=False, candidates=ICON_CANDIDATES):
    """(icon path, title image path or None) for the package headers; (None, None) with no_icon.
    Stops the build (SystemExit) when no icon can be found or it is not a usable PNG - at the start, not after
    hours of conversion."""
    import stfs
    if no_icon:
        if icon or title_icon:
            raise SystemExit("--no-icon cannot be combined with --icon or --title-icon")
        print("note: --no-icon: the console packages get a blank icon in the 360's storage menu", flush=True)
        return None, None
    if icon:
        icon_path = Path(icon)
        if not icon_path.is_file():
            raise SystemExit(f"--icon: file not found: {icon}")
    else:
        icon_path = next((p for p in candidates if p.is_file()), None)
        if icon_path is None:
            raise SystemExit("package icon not found (looked for: " + ", ".join(str(p) for p in candidates)
                             + "). Put a 64x64 PNG there, pass --icon FILE, or pass --no-icon to build with a blank icon.")
    title_path = None
    if title_icon:
        title_path = Path(title_icon)
        if not title_path.is_file():
            raise SystemExit(f"--title-icon: file not found: {title_icon}")
    for path, what in ((icon_path, "package icon"), (title_path, "title icon")):
        if path is None:
            continue
        try:
            w, h = stfs.check_png(path.read_bytes(), f"{what} {path}")
        except ValueError as e:
            raise SystemExit(str(e))
        if (w, h) != (64, 64):
            print(f"warning: {what} {path} is {w}x{h}, not 64x64", flush=True)
    return icon_path, title_path


def check_release_icons(console_dir: Path, icon_path: Path, title_path: Path | None = None) -> None:
    """Read the header of every console package that ships and confirm the icon is in it. fh1_pack checks each part as
    it writes it; this looks at the finished files that end up in output/release."""
    import stfs
    parts = sorted(console_dir.glob("4D5309C9*"))
    if not parts:
        raise SystemExit(f"no console packages in {console_dir}: nothing to check the icon on")
    icon = icon_path.read_bytes()
    title = title_path.read_bytes() if title_path else None
    bad = [m for p in parts for m in stfs.check_icons(p, icon, title)]
    if bad:
        raise SystemExit("package icon check failed:\n  " + "\n  ".join(bad))
    print(f"icon check: {len(parts)} console package(s) carry {icon_path.name} in the storage-menu slot", flush=True)


def _is_stfs(path: Path) -> bool:
    try:
        with path.open("rb") as f:
            return path.is_file() and f.read(4) in (b"LIVE", b"PIRS", b"CON ")
    except OSError:
        return False


def expand_udlc(entries, explicit=True) -> list[str]:
    """The UDLC packages that --udlc names. An entry is a package (an STFS file, or an extracted folder with Media inside)
    or a folder holding packages (4D5309C9... STFS files and/or extracted folders); "none" skips it.
    A folder with only STFS files in it used to give no package at all, so the build ran without UDLC and left UDLC's car
    names out of the string tables (UDLC's cars then show no name once both are installed). With explicit=True (--udlc
    was given) an entry that is missing or holds no package stops the build; otherwise (paths remembered from an earlier
    build, the default folder) it is skipped with a note."""
    out = []
    for u in entries:
        if not u or u.lower() == "none":
            continue
        q = Path(u)
        if q.is_file() or (q.is_dir() and (q / "Media").exists()):
            out.append(u)
            continue
        found = [str(c) for c in sorted(q.glob("4D5309C9*")) if c.is_dir() or _is_stfs(c)] if q.is_dir() else []
        if found:
            out += found
        elif explicit:
            raise SystemExit(f"--udlc {u}: " + ("not found" if not q.exists() else "no UDLC package (a 4D5309C9... file or "
                             "folder) in it") + "; pass --udlc none to build without UDLC")
        else:
            print(f"note: no UDLC package at {u}: skipped", flush=True)
    return out


def _free_ram_gb() -> float:
    try:
        import ctypes

        class MS(ctypes.Structure):
            _fields_ = [("len", ctypes.c_ulong), ("load", ctypes.c_ulong)] + \
                       [(n, ctypes.c_ulonglong) for n in ("total", "avail", "pt", "pa", "vt", "va", "ve")]
        m = MS(); m.len = ctypes.sizeof(MS)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        return m.avail / 2 ** 30
    except Exception:                                     # noqa: BLE001 - not Windows
        return 8.0


# one worker per spare CPU thread, but at most one per ~1.5 GB of free RAM (a worker peaks around 1.2 GB)
WORKERS = max(1, min((os.cpu_count() or 8) - 2, int(_free_ram_gb() / 1.5), 14))


def build_key(a) -> str:
    """Changes whenever any converter source or an input folder setting changes."""
    h = hashlib.sha1()
    for p in sorted(HERE.glob("*.py")):
        if p.name not in ("build_all_fm4.py", "fh1_pack.py", "validate_dlc.py", "db_check.py", "xdrive.py"):
            h.update(p.name.encode() + p.read_bytes())
    ids = HERE / "fm4_car_ids.json"                     # fixed car ids: a change rebuilds every car
    if ids.exists():
        h.update(ids.read_bytes())
    h.update(repr((a.fm4_game, a.fm4_content, a.fh1_game, a.fh6_cars, a.udlc, a.extra_package)).encode())
    if getattr(a, "legacy_ids", False):                 # other car ids: every cached car has to be built again
        h.update(b"legacy-ids")
    return h.hexdigest()


def car_of(folder: Path) -> str | None:
    db = next(folder.glob("Media/DLCZips/*_pri_99/Media/db/patch/*_merge.slt"), None)
    if not db:
        return None
    con = sqlite3.connect(db)
    row = con.execute("select MediaName from Data_Car").fetchone()
    con.close()
    return row[0] if row else None


def available_cars(fm4_game, fm4_content):
    from fm4_game import FM4GameSource
    return {c.lower() for c in FM4GameSource(Path(fm4_game), content=[Path(c) for c in fm4_content]).cars()}


def main():
    started = time.perf_counter()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--fm4-game", default=None)
    ap.add_argument("--fm4-content", action="append", default=None,
                    help="repeatable: the content disc folder and/or DLC car pack folders")
    ap.add_argument("--fh1-game", default=None)
    ap.add_argument("--out", default=str(ROOT / "output_all"))
    ap.add_argument("--cars-file", default=str(HERE / "fm4_cars.txt"))
    ap.add_argument("--udlc", action="append", default=None)
    ap.add_argument("--extra-package", action="append", default=[])
    ap.add_argument("--fh6-cars", default=LOCAL.get("fh6_cars", ""))
    ap.add_argument("--official-dlc", action="append", default=None, metavar="FOLDER",
                    help="folder holding the official FH1 DLC packages (the 00000002 folder). Cars it already ships "
                         "stay in the database but are hidden from the Autoshow, and its model files are used "
                         "instead of ours (default: the 00000002 folder inside --fh1-game's folder, if any)")
    ap.add_argument("--workers", type=int, default=WORKERS)
    ap.add_argument("--allow-missing", action="store_true", help="build even if a content folder is missing")
    ap.add_argument("--legacy-ids", action="store_true",
                    help="car ids = FM4 id + 20000 as in FM4 Imported v1.x and v2, so saves from those versions carry over "
                         "(default: the ids of builder/fm4_car_ids.json, which the set builder uses)")
    ap.add_argument("--drl-color", choices=("white", "amber"), default=None,
                    help="angel-eye / LED DRL colour: white (default) or amber (FH1's sidelight orange)")
    ap.add_argument("--only", default="", help="comma-separated MediaNames: rebuild only these (plus any car not "
                                               "cached yet) and reuse the cache for the rest, even after code changes")
    ap.add_argument("--offer", type=int, default=OFFER, help="first offer number of the packages (default "
                    f"{OFFER}; the Forza Imported DLC Maker car set uses 830)")
    ap.add_argument("--quick", action="store_true", help="test build: Xenia folder only, no console package")
    ap.add_argument("--icon", default=None, metavar="PNG",
                    help=f"64x64 PNG for the packages' icon in the 360's storage menu (default: branding\\{ICON_NAME} "
                         "next to this script)")
    ap.add_argument("--title-icon", default=None, metavar="PNG",
                    help="PNG for the title image slot of the package header (default: the same image as the icon)")
    ap.add_argument("--no-icon", action="store_true",
                    help="build without a package icon (blank in the 360's storage menu); without this flag a "
                         "missing icon stops the build")
    ap.add_argument("--install", nargs="?", const=LOCAL.get("xenia", ""), default=None, metavar="XENIA",
                    help="install into Xenia when done (the Xenia folder; default: \"xenia\" in build_paths.local.json)")
    a = ap.parse_args()
    udlc_given = a.udlc is not None                      # before the paths of the last build are filled in
    icon_path, title_path = resolve_icons(a.icon, a.title_icon, a.no_icon)
    # folders not given on the command line come from the last build into this --out (output/build_paths.json),
    # so fast rebuilds and the DRL .bat files work with just --out; then the project's own defaults
    saved_file = Path(a.out) / "build_paths.json"
    saved = __import__("json").loads(saved_file.read_text()) if saved_file.exists() else {}
    a.fm4_game = a.fm4_game or saved.get("fm4_game") or str(ROOT / "inputs" / "4D530910")
    a.fh1_game = a.fh1_game or saved.get("fh1_game") or str(ROOT / "inputs" / "4D5309C9")
    if a.fm4_content is None and "fm4_content" in saved:
        a.fm4_content = saved["fm4_content"]
    if a.udlc is None and "udlc" in saved:
        a.udlc = saved["udlc"]
    if a.install is not None and not a.install:
        raise SystemExit("--install: give the Xenia folder, or set \"xenia\" in build_paths.local.json")
    if a.drl_color:
        os.environ["FH1_DRL_COLOR"] = a.drl_color          # read by drl_geometry in every worker
    if a.fm4_content is None:
        a.fm4_content = list(LOCAL.get("fm4_content", []))
    a.fm4_content = [c for c in a.fm4_content if c and c.lower() != "none"]
    gone = [c for c in a.fm4_content if not Path(c).exists()]
    if gone and not a.allow_missing:     # an unplugged drive silently dropped 106 cars once
        raise SystemExit(f"FM4 content folder not found: {', '.join(gone)} - connect the drive, or pass "
                         f"--allow-missing to build without it")
    a.fm4_content = [c for c in a.fm4_content if Path(c).exists()]
    Path(a.out).mkdir(parents=True, exist_ok=True)
    saved_file.write_text(__import__("json").dumps({"fm4_game": a.fm4_game, "fh1_game": a.fh1_game,
                                                    "fm4_content": a.fm4_content, "udlc": a.udlc or []}, indent=2))

    for label, p in (("FM4 game", a.fm4_game), ("FH1 game", a.fh1_game)):
        if not Path(p).exists():
            raise SystemExit(f"{label} not found: {p}")
    official = []
    dirs = a.official_dlc if a.official_dlc is not None else [str(d) for d in Path(a.fh1_game).glob("**/00000002")
                                                              if d.parent.name.lower() == "4d5309c9"]
    import fh1_sources as _srcmod
    for d in dirs:
        official += [str(p.path) for p in _srcmod.list_packages(Path(d))]
    if official:
        print(f"official DLC packages: {len(official)}", flush=True)
    udlc = a.udlc if a.udlc is not None else [str(p) for p in (ROOT / "inputs" / "UDLCv1.2").glob("4D5309C9*")]
    # --udlc may name UDLC's packages or a folder holding them (4D5309C9... STFS files or package folders); "none" skips
    udlc = expand_udlc(udlc, explicit=udlc_given)
    print("UDLC: " + (", ".join(Path(p).name for p in udlc) if udlc
                      else "none (UDLC's car names are not merged into the string tables)"), flush=True)
    others = [p for p in a.extra_package if Path(p).exists()]
    out = Path(a.out)
    cars_out = out / "cars"
    # every temp file of this build (database copies, ~50 MB per car) goes here and is removed at the end;
    # left in %TEMP% they once piled up to 20 GB
    tmp = out / "tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    os.environ["TMP"] = os.environ["TEMP"] = str(tmp)
    os.environ["FH_PKG_CACHE"] = str(out / "pkg_cache")     # DLC pack zips unpacked once, shared by workers
    import tempfile
    tempfile.tempdir = str(tmp)
    import atexit
    atexit.register(shutil.rmtree, tmp, True)

    base = [sys.executable, "-W", "ignore", str(HERE / "fm4_batch.py"), "--fm4-game", a.fm4_game,
            "--fh1-game", a.fh1_game, "--no-stfs", "--stable-ids", "--include-race", "--allow-media-clash",   # race cars buy fine now
            *(["--legacy-ids"] if a.legacy_ids else [])]
    for c in a.fm4_content:
        base += ["--fm4-content", c]
    if not a.fm4_content:
        print("note: no FM4 content folder - the content-disc cars will be missing")
    for p in udlc + others:
        base += ["--extra-package", p]
    if a.fh6_cars and Path(a.fh6_cars).exists():
        base += ["--fh6-cars", a.fh6_cars]

    if a.cars_file and Path(a.cars_file).exists():
        # the shared list: every builder gets the same cars, whatever other DLC they have installed
        wanted = [l.strip() for l in Path(a.cars_file).read_text().splitlines() if l.strip()]
        cached = (lambda c: (out / "car_cache" / c / "pkg").is_dir()) if a.only else (lambda c: False)
        # A targeted cached rebuild needs no full FM4 inventory scan. The worker
        # opens the sources for any explicitly selected car it actually converts.
        have = set() if all(cached(c) for c in wanted) else available_cars(a.fm4_game, a.fm4_content)
        cars = [c for c in wanted if c.lower() in have or cached(c)]      # --only: a cached car needs no source
        missing = [c for c in wanted if c not in cars]
        if missing:
            print(f"{len(missing)} listed cars are not in your FM4 files (skipped): {', '.join(missing[:10])}"
                  f"{' ...' if len(missing) > 10 else ''}", flush=True)
    else:
        listing = subprocess.run(base + ["--out", str(cars_out), "--list-only"], check=True, capture_output=True, text=True)
        cars = [l.strip() for l in listing.stdout.splitlines() if l.strip() and " " not in l.strip()]
    # per-car cache: a car is only converted again when the converter code or the inputs changed
    cache = out / "car_cache"
    key = build_key(a)
    if a.only:      # a fix that only touches some cars: rebuild just those, keep every other cached car as it is
        want = {c.strip().lower() for c in a.only.split(",") if c.strip()}
        todo = [c for c in cars if c.lower() in want or not (cache / c / "pkg").is_dir()]
    else:
        todo = [c for c in cars if not (cache / c / "key.txt").exists() or (cache / c / "key.txt").read_text() != key]
    workers = max(1, min(a.workers, len(todo)))
    print(f"{len(cars)} cars: {len(cars) - len(todo)} unchanged (cached), {len(todo)} to convert with {workers} workers",
          flush=True)
    if cars_out.exists():               # leftovers from a bigger earlier build would be packed in twice
        shutil.rmtree(cars_out)
    if todo:
        for p in udlc + others:             # only conversion workers need pre-warming
            import fh1_sources as srcmod
            srcmod.DLCPackage(Path(p)).zips
        chunks = [todo[k::workers] for k in range(workers)]
        procs = [subprocess.Popen(base + ["--out", str(cars_out / f"w{k}"), "--offer", "3200", "--cars", ",".join(chunk)])
                 for k, chunk in enumerate(chunks) if chunk]
        results = [p.wait() for p in procs]  # reap every worker, even when an earlier one fails
        if any(results):
            raise SystemExit("a worker failed")
        for w in cars_out.glob("w*"):
            for p in (w / "xenia").iterdir():
                media = car_of(p)
                if media:
                    dst = cache / media
                    if dst.exists():
                        shutil.rmtree(dst)
                    dst.mkdir(parents=True)
                    shutil.move(str(p), str(dst / "pkg"))
                    (dst / "key.txt").write_text(key)
    folders = [str(cache / c / "pkg") for c in cars if (cache / c / "pkg").is_dir()]
    if len(folders) != len(cars):
        raise SystemExit('incomplete car cache: refusing to publish a partial pack')
    print(f'prepare/convert: {time.perf_counter() - started:.1f}s', flush=True)
    folder_list = tmp / "folders.txt"
    folder_list.write_text("\n".join(folders))
    pack = [sys.executable, "-W", "ignore", str(HERE / "fh1_pack.py"), "--out", str(out), "--offer", str(a.offer),
            "--name", "FM4 Imported", "--fh1-game", a.fh1_game, "--fm4-game", a.fm4_game,
            *[x for c in a.fm4_content for x in ("--fm4-content", c)],
            *[x for p in udlc + others for x in ("--other-package", p)],
            *[x for p in official for x in ("--official-dlc", p)], "--folders-file", str(folder_list),
            *(["--icon", str(icon_path)] if icon_path else []),
            *(["--title-icon", str(title_path)] if title_path else [])]
    # Xenia working copy: one package (any size, --quick tests only). Release: the whole pack is ~5 GB, written as
    # parts of at most 2 GB each (offers 3060, 3061, ...); console and Xenia users install those same parts
    subprocess.run(pack + ["--no-console"], check=True)
    split = out / "console_split"
    if not a.quick:
        shutil.rmtree(split / "console", ignore_errors=True)
        subprocess.run(pack + ["--split-console", str(split)], check=True)
        stale = out / "console" / f"4D5309C9{a.offer:08d}"          # an old single >4 GB console file: unusable
        if stale.exists():
            stale.unlink()
        if icon_path:                   # the files that ship carry the icon (read back from their headers)
            check_release_icons(split / "console", icon_path, title_path)
    check = [sys.executable, "-W", "ignore", str(HERE / "db_check.py"), "--fh1-game", a.fh1_game]
    for p in udlc + others + official:
        check += ["--package", p]
    subprocess.run(check + [str(next((out / "xenia" / f"4D5309C9{a.offer:08d}").glob(
        "Media/DLCZips/*_pri_99/Media/db/patch/*.slt")))], check=True)
    if not a.quick:                     # the console parts together, against FH1 and the other packs
        subprocess.run(check + [str(p) for p in sorted((split / "xenia").glob(
            "4D5309C9*/Media/DLCZips/*_pri_99/Media/db/patch/*.slt"))], check=True)
    print(f'total build: {time.perf_counter() - started:.1f}s', flush=True)
    print(f"\nDONE: Xenia {out / 'xenia' / f'4D5309C9{a.offer:08d}'}  ({len(folders)} cars)")
    if not a.quick:
        print(f"      console parts: {', '.join(str(p) for p in sorted((split / 'console').glob('4D5309C9*')))}")
    if not a.quick:
        make_release(out, split)
        print(f"      ready to copy: {out / 'release'}")
    if a.install:
        import xenia_install
        dest = xenia_install.install(out / "xenia" / f"4D5309C9{a.offer:08d}", Path(a.install), "FM4 Imported")
        print(f"installed {dest}")


def make_release(out: Path, split: Path):
    """out/release: ONE folder, Content\\0000000000000000\\4D5309C9\\00000002\\<parts>, to drag onto the 360's hard drive (Hdd1:\\), plus the install
    notes. Hard links (no extra disk space) where possible. Xenia users install the same files with File > Install Content, so there is no
    separate Xenia folder (the Xenia-layout package in out/xenia is only the builder's working copy)."""
    import xenia_install
    rel = out / "release"
    shutil.rmtree(rel, ignore_errors=True)
    con = rel / "Content" / "0000000000000000" / "4D5309C9" / "00000002"
    con.mkdir(parents=True)
    for f in sorted((split / "console").glob("4D5309C9*")):
        xenia_install._link_or_copy(f, con / f.name)
    notes = HERE / "README - INSTALL.txt"
    if notes.exists():
        # the number of parts depends on the size of the pack (at most 2 GB each), so the notes name the parts that were
        # really built: @PARTS@ = one line per package file, @COUNT@ = how many
        parts = sorted((split / "console").glob("4D5309C9*"))
        listing = "\n".join(f"    Content\\0000000000000000\\4D5309C9\\00000002\\{p.name}" for p in parts)
        text = notes.read_text(encoding="utf-8-sig").replace("@PARTS@", listing).replace("@COUNT@", str(len(parts)))
        (rel / notes.name).write_text(text, encoding="utf-8", newline="\r\n")


if __name__ == "__main__":
    main()

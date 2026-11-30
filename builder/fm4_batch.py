"""
fm4_batch.py - import every FM4 car that FH1 (and the installed/extra DLC) doesn't have, one DLC package per car.

  python fm4_batch.py --fm4-game ..\\4D530910 --fh1-game ..\\4D5309C9 --out ..\\output_batch
                      [--extra-package ..\\UDLCv1.2] [--cars NIS_240SX_94,TOY_MR2SC_89] [--limit 5]
                      [--offer 3100] [--xenia C:\\...\\xenia_canary_windows] [--fh6-cars E:\\...\\media\\cars]

Writes out\\batch_report.json (per car: ok / error, offer, log tail) and, with --xenia, installs each package.
"""

from __future__ import annotations

import argparse
import json
import re
import time
import traceback
from pathlib import Path

import fh1_sources as srcmod
import fm4_import as fi
from fm4_game import FM4GameSource


def pretty_name(media: str) -> str:
    s = re.sub(r"_\d\d$", "", media.split("_", 1)[-1])
    s = re.sub(r"^\d+_", "", s)                                   # race number (AST_007_DBR9_06)
    return re.sub(r"(?<=[a-z])(?=[A-Z0-9])", " ", s)


def missing_cars(src: FM4GameSource, used: dict) -> list[str]:
    return [c for c in src.cars() if c.lower() not in used["media"]]


def car_id_map(legacy: bool = False) -> dict | None:
    """{FM4 car id: FH1 car id} from fm4_car_ids.json (tools/make_fm4_car_ids.py): FM4's own id, 50000 + id when another
    car uses it, UDLC's id for a car UDLC has. None when the file is missing or legacy is set (--legacy-ids): every car then
    gets FM4 id + 20000, the ids of FM4 Imported v1.x and v2, so a save that holds one of those cars keeps working."""
    ids = Path(__file__).with_name("fm4_car_ids.json")
    if legacy or not ids.exists():
        return None
    return {int(k): v["id"] for k, v in json.loads(ids.read_text(encoding="utf-8")).items()}


def run(a) -> dict:
    fi.LOG_HOOK = lambda m: None                                  # keep the console to one line per car
    if a.id_offset is not None:
        fi.ID_OFFSET = a.id_offset
    if a.stable_ids:
        fi.STABLE_IDS = fi.STABLE_BASES
        fi.CAR_IDS = car_id_map(getattr(a, "legacy_ids", False))
    src = FM4GameSource(Path(a.fm4_game), [Path(d) for d in a.fm4_disc], [Path(c) for c in a.fm4_content])
    base = srcmod.open_fh1_game(Path(a.fh1_game))
    pkgs = [srcmod.DLCPackage(Path(p)) for p in a.extra_package]
    content = a.content
    if not content and a.xenia:      # what is installed in Xenia counts too (other people's / older mods)
        content = Path(a.xenia) / "content" / "0000000000000000" / "4D5309C9"
    if content and Path(content).exists():
        pkgs += srcmod.list_packages(Path(content))
    used = srcmod.scan_used_ids(base, pkgs, lambda m: None)
    todo = [c.strip() for c in a.cars.split(",")] if a.cars else missing_cars(src, used)
    if not a.include_race:
        # FM4 race cars (CarTypeID 3: #007 DBR9 ...) soft-lock FH1's Autoshow purchase; FH1/UDLC ship none
        race = {r[0].lower() for r in src.db.execute("select MediaName from Data_Car where CarTypeID=3")}
        skipped = [c for c in todo if c.lower() in race]
        todo = [c for c in todo if c.lower() not in race]
        if skipped:
            print(f"skipping {len(skipped)} race cars (they soft-lock the Autoshow purchase; --include-race to keep)")
    if a.allow_media_clash:
        # cars the user asked for by name are built even when an installed DLC (UDLC's traffic cars, which have no
        # upgrades) already uses the MediaName; only the base game's own cars stay off limits
        basemedia = {Path(p).stem.lower() for p in base.car_media_names()}
        # the base game's traffic-only cars (its own row can't be selected: Prius, Leaf, ...) have no upgrades either
        import sqlite3, tempfile
        raw = base.gamedb if isinstance(base.gamedb, bytes) else Path(base.gamedb).read_bytes()
        with tempfile.NamedTemporaryFile(suffix=".slt", delete=False) as tf:
            tf.write(raw)
        con = sqlite3.connect(tf.name)
        traffic = {r[0].lower() for r in con.execute(
            "select MediaName from Data_Car where IsSelectable=0 and MediaName <> 'NUL_Car_00'")}
        con.close(); Path(tf.name).unlink(missing_ok=True)
        used["media"] -= {c.lower() for c in todo} - (basemedia - traffic)
    if a.limit:
        todo = todo[:a.limit]
    if a.list_only:
        print("\n".join(todo))
        return {}
    print(f"{len(todo)} cars to import")
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    report = {}
    for i, car in enumerate(todo, 1):
        t = time.time()
        try:
            rep = fi.import_car(src, car, Path(a.fh1_game), out, offer_start=a.offer, use_fh1_name=False,
                                fm4_base_db=src.db_path, fh6_cars_dir=Path(a.fh6_cars) if a.fh6_cars else None,
                                base=base, used=used, make_stfs=not a.no_stfs)
            entry = {"ok": True, "offer": rep.get("offer"), "xenia_folder": str(rep.get("xenia_folder")),
                     "stfs": str(rep.get("stfs")), "log": fi.LOG[-12:]}
            if a.xenia:
                import xenia_install
                names = src.display_names(car)
                xenia_install.install(Path(rep["xenia_folder"]), Path(a.xenia), names[1] if names else pretty_name(car))
            print(f"[{i}/{len(todo)}] OK    {car} ({time.time() - t:.0f}s)")
        except Exception as e:                                    # noqa: BLE001 - keep going, report it
            entry = {"ok": False, "error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()[-2000:],
                     "log": fi.LOG[-12:]}
            print(f"[{i}/{len(todo)}] FAIL  {car}: {type(e).__name__}: {str(e)[:150]}")
        report[car] = entry
        (out / "batch_report.json").write_text(json.dumps(report, indent=1, default=str))
    ok = sum(r["ok"] for r in report.values())
    print(f"done: {ok}/{len(report)} imported -> {out}")
    return report


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--fm4-game", required=True)
    ap.add_argument("--fm4-disc", action="append", default=[], help="FM4's second (content/DLC) disc: ISO or folder")
    ap.add_argument("--fm4-content", action="append", default=[], help="FM4 content folder (.../4D530910) or package files: installed content disc / car packs")
    ap.add_argument("--fh1-game", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--extra-package", action="append", default=[])
    ap.add_argument("--content")
    ap.add_argument("--cars", help="comma-separated MediaNames (default: every FM4 car FH1 lacks)")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--include-race", action="store_true", help="also import FM4 race cars (currently soft-lock purchase)")
    ap.add_argument("--offer", type=int, default=3100)
    ap.add_argument("--xenia", help="Xenia folder: install each package")
    ap.add_argument("--no-stfs", action="store_true", help="skip the per-car console file (packs make their own)")
    ap.add_argument("--stable-ids", action="store_true", help="car/engine/drivetrain id = FM4 id + 20000, wheel = FM4 id + 60000 "
                                                              "(car ids from builder/fm4_car_ids.json when it exists)")
    ap.add_argument("--legacy-ids", action="store_true",
                    help="with --stable-ids: ignore fm4_car_ids.json, every car id = FM4 id + 20000 as in FM4 Imported v1.x / v2")
    ap.add_argument("--id-offset", type=int, help="parallel worker: allocate fresh ids from 3000/30000 + this")
    ap.add_argument("--allow-media-clash", action="store_true",
                    help="build the listed cars even if UDLC/other DLC already uses their MediaName")
    ap.add_argument("--list-only", action="store_true", help="print the cars that would be imported, one per line")
    ap.add_argument("--fh6-cars", help="FH6 media/cars folder (exhaust outlets/upgrade slots when FH6 has the car)")
    report = run(ap.parse_args())
    if any(not entry['ok'] for entry in report.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()

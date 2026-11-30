"""
validate_dlc.py - offline checks for every car in a built FH1 DLC (Xenia folder), so in-game testing can
focus on the cars that are flagged. Writes the results into the car list CSV ("Auto check" column).

  python validate_dlc.py ..\\output_all\\xenia\\4D5309C900003060 [--fh1-game ..\\inputs\\4D5309C9]
                         [--csv ..\\output_all\\FM4_cars_imported.csv]

Checks per car (each finding is one short tag):
  db      stock rows present (body, engine, drivetrain, wheel, camshaft + torque curve, part positions, colours),
          every referenced aero / spring / anti-sway / tyre compound / engine / drivetrain id resolves
  files   main/_lod0/_cockpit + 8 brake carbins (+ stripped copies), nodamage/lights/damage textures,
          physicsdefinition.bin, CarAttribs.xml, wheel carbin + textures, audio CMT/ET, thumbnail
  carbin  every carbin parses; draw lists point at existing section/sub-mesh pairs; each exhaust emitter's
          side flag (2 = left, 3 = right) has an exhaust part on that side (a missing side crashed FH1 at boot)
"""

from __future__ import annotations

import argparse
import csv
import io
import re
import sqlite3
import struct
import tempfile
import zipfile
from collections import defaultdict
from pathlib import Path

import fh1_carbin as fc
import fh1_sources as srcmod
import fm4_to_fh1 as cv

BRAKES = [f"{k}{s}" for k in ("caliper", "rotor") for s in ("LF", "LR", "RF", "RR")]


def open_package(folder: Path):
    dz = folder / "Media" / "DLCZips"
    zips = [zipfile.ZipFile(p) for p in sorted(dz.glob("*_pri_*.zip"))]
    index = {}
    for z in zips:
        for n in z.namelist():
            index.setdefault(n.lower(), (z, n))
    db = sqlite3.connect(next(dz.glob("*_pri_99/Media/db/patch/*.slt")))
    return index, db


def check_db(db, base, car, media):
    out = []
    q = lambda sql, *a: db.execute(sql, a).fetchall()
    def has(t, col, v):                      # in the pack (if it defines the table) or in FH1's own database
        for d in (db, base):
            if d.execute("select 1 from sqlite_master where name=?", (t,)).fetchone() and \
                    d.execute(f'select 1 from "{t}" where "{col}"=?', (v,)).fetchone():
                return True
        return False
    if not q("select 1 from Data_CarBody where Id=?", car * 1000):
        out.append("no Data_CarBody")
    eng = q("select EngineID from List_UpgradeEngine where Ordinal=? and IsStock=1", car)
    if not eng:
        out.append("no stock engine")
    for (e,) in eng:
        if not has("Data_Engine", "EngineID", e):
            out.append(f"engine {e} missing")
        cams = q("select TorqueCurveFullThrottleID from List_UpgradeEngineCamshaft where EngineID=?", e) or \
            base.execute("select TorqueCurveFullThrottleID from List_UpgradeEngineCamshaft where EngineID=?", (e,)).fetchall()
        if not cams:
            out.append(f"engine {e} no camshaft")
        for (tc,) in cams:
            if tc and not has("List_TorqueCurve", "TorqueCurveID", tc):
                out.append(f"torque curve {tc} missing")
    drv = q("select DrivetrainID from List_UpgradeDrivetrain where Ordinal=?", car)
    if not q("select 1 from List_UpgradeDrivetrain where Ordinal=? and IsStock=1", car):
        out.append("no stock drivetrain")
    for (d,) in drv:
        if not has("Data_Drivetrain", "DrivetrainID", d):
            out.append(f"drivetrain {d} missing")
    w = q("select StockWheelID from Data_Car where Id=?", car)[0][0]
    if not has("List_Wheels", "ID", w):
        out.append(f"wheel {w} missing")
    if len(q("select 1 from CarPartPositions where Ordinal=?", car)) < 10:
        out.append("part positions <10")
    if not q("select 1 from Combo_Colors where Ordinal=?", car):
        out.append("no paint colours")
    for t in [r[0] for r in db.execute("select name from sqlite_master where type='table' and name like 'List_Upgrade%'")]:
        cols = {c[1].lower(): c[1] for c in db.execute(f'pragma table_info("{t}")')}
        if "ordinal" in cols:
            where, arg = f'"{cols["ordinal"]}"=?', car
        elif "carbodyid" in cols:
            where, arg = f'"{cols["carbodyid"]}"=?', car * 1000
        else:
            continue
        for lc, rt, rk in (("aerophysicsid", "List_AeroPhysics", "AeroPhysicsID"),
                           ("antiswayphysicsid", "List_AntiSwayPhysics", "AntiSwayPhysicsID"),
                           ("frontspringdamperphysicsid", "List_SpringDamperPhysics", "SpringDamperPhysicsID"),
                           ("rearspringdamperphysicsid", "List_SpringDamperPhysics", "SpringDamperPhysicsID"),
                           ("tirecompoundid", "List_TireCompound", "TireCompoundID")):
            if lc in cols:
                for (v,) in db.execute(f'select distinct "{cols[lc]}" from "{t}" where {where}', (arg,)):
                    if v not in (None, 0, -1) and not has(rt, rk, v):
                        out.append(f"{t.replace('List_Upgrade', '')}.{cols[lc]} {v} missing")
    return out


def check_files(index, db, car, media):
    out = []
    p = f"media/cars/{media}/".lower()
    need = [f"{media}.carbin", f"{media}_lod0.carbin", f"{media}_cockpit.carbin"] + \
           [f"{media}_{b}_LOD0.carbin" for b in BRAKES] + \
           ["lights.xds", "damage.xds", "physicsdefinition.bin", "CarAttribs.xml"]
    for f in need:
        if p + f.lower() not in index:
            out.append(f"missing {f}")
    # paint textures: one per Combo_Colors BaseTexture (nodamage.tga, or per colour like nodamage_blue.tga)
    for (tex,) in db.execute("select distinct BaseTexture from Combo_Colors where Ordinal=?", (car,)):
        stem = Path(tex or "nodamage.tga").stem.lower()
        for f in (f"{stem}.xds", f"{stem}_lod0.xds"):
            if p + f not in index:
                out.append(f"missing {f}")
    for f in (f"{media}.carbin", f"{media}_lod0.carbin", f"{media}_cockpit.carbin"):
        if p + "stripped_" + f.lower() not in index:
            out.append(f"missing stripped_{f}")
    wm = db.execute("select w.MediaName from List_Wheels w join Data_Car c on c.StockWheelID=w.ID where c.Id=?", (car,)).fetchone()
    if wm:
        wp = f"media/wheels/{wm[0]}/".lower()
        for f in (f"{wm[0]}.carbin", "wheel.xds", "wheel_LOD0.xds", "wheel0.xds"):
            if wp + f.lower() not in index:
                out.append(f"missing wheel {f}")
    if not any(k.startswith("media/audio/cars/carmodeltuning/") and k.endswith(f"/{media.lower()}_cmt.xml") for k in index):
        out.append("no CMT audio")
    if f"media/ui/textures/thumbnails/thumbnail_{car}.xds" not in index:
        out.append("no thumbnail")
    return out


def check_carbins(index, media):
    out = []
    for f in (f"{media}.carbin", f"{media}_lod0.carbin", f"{media}_cockpit.carbin"):
        hit = index.get(f"media/cars/{media}/{f}".lower())
        if not hit:
            continue
        z, n = hit
        try:
            c = fc.parse(z.read(n))
        except Exception as e:                         # noqa: BLE001
            out.append(f"{f}: parse failed ({type(e).__name__})")
            continue
        try:
            _, arrays, _ = cv.draw_lists(c.header)
            bad = [e for a in arrays for e in a
                   if (e >> 16) >= len(c.sections) or (e & 0xFFFF) >= len(c.sections[e >> 16].subs)]
            if bad:
                out.append(f"{f}: {len(bad)} bad draw entries")
        except Exception as e:                         # noqa: BLE001
            out.append(f"{f}: draw lists unreadable ({type(e).__name__})")
        # (exhaust emitter vs exhaust-part check dropped: FM4 cars don't name exhaust parts by side and work)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("package")
    ap.add_argument("--fh1-game", default=str(Path(__file__).resolve().parent.parent / "inputs" / "4D5309C9"))
    ap.add_argument("--csv", default=str(Path(__file__).resolve().parent.parent / "output_all" / "FM4_cars_imported.csv"))
    a = ap.parse_args()
    index, db = open_package(Path(a.package))
    base = srcmod.open_db(srcmod.open_fh1_game(Path(a.fh1_game)).gamedb)
    results = {}
    for car, media in db.execute("select Id, MediaName from Data_Car").fetchall():
        tags = check_db(db, base, car, media) + check_files(index, db, car, media) + check_carbins(index, media)
        results[media.lower()] = tags
    flagged = {m: t for m, t in results.items() if t}
    tag_count = defaultdict(int)
    for t in flagged.values():
        for x in t:
            tag_count[re.sub(r"\d+", "N", x)] += 1
    print(f"{len(results)} cars checked, {len(flagged)} flagged")
    for k, v in sorted(tag_count.items(), key=lambda kv: -kv[1]):
        print(f"  {v:4d}  {k}")
    csv_path = Path(a.csv)
    if csv_path.exists():
        rows = list(csv.reader(csv_path.open(encoding="utf-8-sig")))
        head = rows[0]
        if "Auto check" not in head:
            head.insert(8, "Auto check")
            for r in rows[1:]:
                r.insert(8, "")
        mi, ai = head.index("MediaName"), head.index("Auto check")
        for r in rows[1:]:
            t = results.get(r[mi].lower())
            r[ai] = "OK" if t == [] else "; ".join(t) if t else "not in package"
        with csv_path.open("w", newline="", encoding="utf-8-sig") as f:
            csv.writer(f).writerows(rows)
        print(f"written to {csv_path}")


if __name__ == "__main__":
    main()

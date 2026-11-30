#!/usr/bin/env python3
"""
fm4_import.py - import a complete Forza Motorsport 4 car (e.g. the MiataFE_FH6 mod) into
Forza Horizon 1 as a UDLC-style DLC (STFS LIVE package + Xenia folder).

  python fm4_import.py --fm4 "MiataFE_FH6_STFS_v4.zip" --fh1-game "...\\4D5309C9" --out out\\

Taken from the FM4 car itself: every model (body, LOD0, cockpit, wheels, calipers, rotors,
all LODs, pop-up headlight up/down parts), all textures, CarAttribs/Shader/MAX XML, livery
masks, engine audio tuning, thumbnail, and the whole database (engine, torque curves, turbos,
gearing, suspension, upgrades) translated into FH1's schema.
FH1-only data with no FM4 equivalent: physicsdefinition.bin and the header light list, taken
from FH1's version of the same base car when it exists (MAZ_MiataFE_94 -> MAZ_Miata_94).
"""

from __future__ import annotations

import argparse
import copy
import io
import json
import math
import os
import random
import re
import sqlite3
import struct
import tempfile
import zipfile
from pathlib import Path

import fh1_carbin as fc
import fh1_port_textures as tx
import fh1_sources as srcmod
import fm4_carbin as f4
import fm4_to_fh1 as cv
import stfs
import xlzx

LOG = []
LOG_HOOK = print
# Stable ids (fm4_batch --stable-ids): FM4 id + a fixed base, chosen clear of FH1 (<1600), UDLC (<52000 cars,
# wheels <16000), the Focus mod (3001) and the Miata FE (9350/90550): car/engine/drivetrain 20000+, wheel 60000+.
STABLE_IDS = None
STABLE_BASES = {3000: 20000, 30000: 60000}       # keyed by free()'s 'lo' argument
ID_OFFSET = None        # set by parallel batch workers (fm4_batch --id-offset): never keep source ids
# Fixed Data_Car ids {FM4 car id: FH1 car id} from builder/fm4_car_ids.json (tools/make_fm4_car_ids.py): FM4's own id
# unless another car uses it (then 50000 + id) or UDLC has the same car (UDLC's id). Set by fm4_batch --stable-ids.
CAR_IDS = None


def log(m):
    LOG_HOOK(m); LOG.append(m)


# UDLC v1.2's merge table set (proven to load as custom DLC in FH1)
UDLC_TABLES = [
    "CameraOverrides", "CarExceptions", "CarPartPositions", "Combo_Colors", "Combo_Colors_Exceptions", "ContentOffers", "ContentOffersMapping",
    "Data_Car", "Data_CarBody", "Data_Drivetrain", "Data_Engine", "List_AeroPhysics", "List_AntiSwayPhysics",
    "List_CarMake", "List_SpringDamperPhysics", "List_TorqueCurve", "List_UpgradeAntiSwayFront",
    "List_UpgradeAntiSwayRear", "List_UpgradeBrakes", "List_UpgradeCarBody", "List_UpgradeCarBodyChassisStiffness",
    "List_UpgradeCarBodyFrontBumper", "List_UpgradeCarBodyHood", "List_UpgradeCarBodyRearBumper",
    "List_UpgradeCarBodySideSkirt", "List_UpgradeCarBodyTireWidthFront", "List_UpgradeCarBodyTireWidthRear",
    "List_UpgradeCarBodyWeight", "List_UpgradeDrivetrain", "List_UpgradeDrivetrainClutch",
    "List_UpgradeDrivetrainDifferential", "List_UpgradeDrivetrainDriveline", "List_UpgradeDrivetrainTransmission",
    "List_UpgradeEngine", "List_UpgradeEngineCSC", "List_UpgradeEngineCamshaft", "List_UpgradeEngineDSC",
    "List_UpgradeEngineDisplacement", "List_UpgradeEngineExhaust", "List_UpgradeEngineFlywheel",
    "List_UpgradeEngineFuelSystem", "List_UpgradeEngineIgnition", "List_UpgradeEngineIntake",
    "List_UpgradeEngineIntercooler", "List_UpgradeEngineManifold", "List_UpgradeEngineOilCooling",
    "List_UpgradeEnginePistonsCompression", "List_UpgradeEngineRestrictorPlate", "List_UpgradeEngineTurboSingle",
    "List_UpgradeEngineTurboTwin", "List_UpgradeEngineValves", "List_UpgradeRearWing", "List_UpgradeRimSizeFront",
    "List_UpgradeRimSizeRear", "List_UpgradeSpringDamper", "List_UpgradeTireCompound", "List_Wheels",
    # FM4's electric motor tables (FH1 has them, empty): only electric cars bring rows
    "Data_Motor", "List_UpgradeMotor", "List_UpgradeMotorParts",
]
# FH1-only Data_Car columns -> value (UDLC's values for all its cars)
FH1_DATA_CAR_DEFAULTS = {"IsSelectable": 1, "Specials": None, "IsRentable": 1, "OffRoadEnginePowerScale": 1.0,
                         "OffRoadFrontWheelGripScale": 1.0, "OffRoadRearWheelGripScale": 1.0,
                         "OffRoadTCSFullEffectMultiplier": 1.0, "IsCameraCollidable": 0, "UseBoxCameraCollision": 0}

FH1_TEXTURE_NAMES = ["damage.xds", "damagelights.xds", "damagelights_LOD0.xds", "damage_LOD0.xds",
                     "interior_emissive_LOD0.xds", "interior_LOD0.xds", "lights.xds", "lights_LOD0.xds",
                     "nodamage.xds", "nodamage_LOD0.xds"]


# ---------------------------------------------------------------------------
# FM4 package access (folder, STFS file, or a .zip wrapping an STFS file)
# ---------------------------------------------------------------------------

class FM4Package:
    def __init__(self, path: Path):
        path = Path(path)
        self._tmp = None
        if path.is_file() and zipfile.is_zipfile(path):
            zf = zipfile.ZipFile(path)
            inner = max((i for i in zf.infolist() if not i.is_dir()), key=lambda i: i.file_size)
            self._tmp = tempfile.NamedTemporaryFile(delete=False, suffix="_fm4pkg")
            self._tmp.write(zf.read(inner)); self._tmp.close()
            path = Path(self._tmp.name)
        self.pkg = srcmod.DLCPackage(path)
        self.zips = self.pkg.zips

    def cars(self) -> list[str]:
        out = set()
        for zf in self.zips.values():
            for n in zf.namelist():
                m = re.match(r"media/cars/([^/]+)/\1\.carbin$", n, re.I)
                if m:
                    out.add(n.split("/")[2])
        return sorted(out)

    def car_files(self, media: str) -> dict[str, bytes]:
        pre = f"media/cars/{media}/".lower()
        for zf in self.zips.values():
            hits = [n for n in zf.namelist() if n.lower().startswith(pre) and not n.endswith("/")]
            if hits:
                return {n[len(pre):]: xlzx.read_member(zf, n) for n in hits}
        return {}

    def wheel_files(self, wmedia: str) -> dict[str, bytes]:
        pre = f"media/wheels/{wmedia}/".lower()
        for zf in self.zips.values():
            hits = [n for n in zf.namelist() if n.lower().startswith(pre) and not n.endswith("/")]
            if hits:
                return {n[len(pre):]: xlzx.read_member(zf, n) for n in hits}
        return {}

    def find(self, suffix: str) -> bytes | None:
        for zf in self.zips.values():
            for n in zf.namelist():
                if n.lower().endswith(suffix.lower()):
                    return xlzx.read_member(zf, n)
        for n in self.pkg.names():
            if n.lower().endswith(suffix.lower()):
                return self.pkg.read(n)
        return None

    def merge(self, media: str) -> bytes:
        for blob in self.pkg.merges():
            con = srcmod.open_db(blob)
            ok = con.execute("select 1 from Data_Car where MediaName=? collate nocase", (media,)).fetchone()
            con.close()
            if ok:
                return blob
        raise KeyError(f"no merge database defines {media}")


# ---------------------------------------------------------------------------
# database translation
# ---------------------------------------------------------------------------

def resolve_foreign_engines(src, schema, fm4_base_db: Path | None, log_=None) -> dict:
    """Engine swaps that point at FM4-only engines -> closest FH1 engine of the same kind (or None = drop)."""
    defined = {r[0] for r in src.execute("select EngineID from Data_Engine")}
    fh1 = {r[0] for r in schema.execute("select EngineID from Data_Engine")}
    out = {}
    refs = {r[0] for r in src.execute("select EngineID from List_UpgradeEngine")} - defined - fh1
    fm4 = sqlite3.connect(fm4_base_db) if fm4_base_db and Path(fm4_base_db).exists() else None
    for e in sorted(refs):
        row = fm4.execute("select EngineName, ConfigID, CylinderID, AspirationID_Stock, Rotary, EngineGraphingMaxPower "
                          "from Data_Engine where EngineID=?", (e,)).fetchone() if fm4 else None
        best = None
        if row:
            code = row[0].split("-")[0].strip()
            cands = schema.execute("select EngineID, EngineName, ConfigID, CylinderID, AspirationID_Stock, Rotary, "
                                   "EngineGraphingMaxPower from Data_Engine").fetchall()
            def score(c):
                return ((c[1].split("-")[0].strip() == code) * 4 + (c[5] == row[4]) * 3 + (c[2] == row[1]) * 2
                        + (c[3] == row[2]) * 2 + (c[4] == row[3]) - abs((c[6] or 0) - (row[5] or 0)) / 1000.0)
            c = max(cands, key=score)
            if score(c) >= 7:
                best = c[0]
            if log_:
                log_(f"[db] engine swap {e} ({row[0].strip()}) -> " + (f"FH1 {best} ({c[1].strip()})" if best else "dropped (no FH1 equivalent)"))
        elif log_:
            log_(f"[db] engine swap {e}: unknown FM4 engine -> dropped")
        out[e] = best
    return out


def downforce_fit(fm4_base_db: Path | None, fh1_db) -> tuple | None:
    """FH1 retuned every car's body downforce (FM4: mostly negative = lift; FH1: all positive).
    Linear fit FH1 = a + b*FM4 over the cars that exist in both games (front, rear)."""
    if not fm4_base_db or not Path(fm4_base_db).exists():
        return None
    import numpy as np
    f = sqlite3.connect(fm4_base_db)
    q = "select MediaName, BodyAeroForwardDownforceFront, BodyAeroForwardDownforceRear from Data_Car"
    fm = {m.lower(): (a, b) for m, a, b in f.execute(q)}
    pairs = [(fm[m.lower()], (a, b)) for m, a, b in fh1_db.execute(q) if m.lower() in fm]
    if len(pairs) < 10:
        return None
    x = np.array([p[0] for p in pairs], float); y = np.array([p[1] for p in pairs], float)
    fits = []
    for k in range(2):
        A = np.column_stack([np.ones(len(x)), x[:, k]])
        fits.append(tuple(np.linalg.lstsq(A, y[:, k], rcond=None)[0]))
    return tuple(fits)


FH6_SLOT_TABLES = {"FrontBumper": "List_UpgradeCarBodyFrontBumper", "RearBumper": "List_UpgradeCarBodyRearBumper",
                   "SideSkirts": "List_UpgradeCarBodySideSkirt", "Hood": "List_UpgradeCarBodyHood",
                   "RearWing": "List_UpgradeRearWing"}


def fh6_upgrade_slots(fh6_cars_dir: Path | None, media: str) -> dict | None:
    """{PartEnum: number of non-stock options} from the same car's FH6 Manifest.xml."""
    if not fh6_cars_dir or not (Path(fh6_cars_dir) / f"{media}.zip").exists():
        return None
    import xml.etree.ElementTree as ET
    root = ET.fromstring(zipfile.ZipFile(Path(fh6_cars_dir) / f"{media}.zip").read("Manifest.xml"))
    counts = {}
    for p in root:
        if p.tag == "UpgradeablePart":
            counts.setdefault(p.get("PartEnum"), []).append(int(p.get("PartId", "0")))
    return {k: max(len(v) - 1, 0) for k, v in counts.items()}          # lowest PartId = stock


def trim_body_upgrades(out, slots: dict):
    """Drop body-kit upgrades the FM4 mod inherited from the stock car: keep what FH6 offers."""
    for enum, table in FH6_SLOT_TABLES.items():
        keep_n = slots.get(enum, 0)
        rows = out.execute(f'select Id, Level from "{table}" where IsStock=0 order by Level desc, Id desc').fetchall()
        drop = rows[keep_n:]
        for (rid, _) in drop:
            out.execute(f'delete from "{table}" where Id=?', (rid,))
        if drop:
            log(f"[upgrades] {table}: kept stock + {min(keep_n, len(rows))} (FH6 offers {keep_n}), removed {len(drop)} stock-car kit(s)")


def apply_fh1_tuning(out, media: str, ref_row: dict | None, fit, drag_to_race: bool):
    """Values FH1 retuned relative to FM4 (measured over 103 shared cars; everything else is identical)."""
    cur = out.execute("select Id, BodyAeroForwardDownforceFront, BodyAeroForwardDownforceRear, HandlingRating, "
                      "BrakingRating from Data_Car").fetchone()
    cid, df, dr, hr, br = cur
    if ref_row:
        nf, nr = ref_row["BodyAeroForwardDownforceFront"], ref_row["BodyAeroForwardDownforceRear"]
        src_ = f"FH1 {ref_row['MediaName']}"
    elif fit:
        nf, nr = fit[0][0] + fit[0][1] * df, fit[1][0] + fit[1][1] * dr
        src_ = "FM4->FH1 fit"
    else:
        nf, nr = (abs(df) if df < 0 else df), (abs(dr) * 2.3 if dr < 0 else dr)
        src_ = "sign flip"
    nf, nr = max(nf, 0.0), max(nr, 0.0)
    out.execute("update Data_Car set BodyAeroForwardDownforceFront=?, BodyAeroForwardDownforceRear=?, "
                "HandlingRating=?, BrakingRating=? where Id=?",
                (nf, nr, min(10.0, hr * 1.634), min(10.0, br * 1.61), cid))
    log(f"[tune] downforce {df:.1f}/{dr:.1f} -> {nf:.1f}/{nr:.1f} ({src_}); ratings rescaled to FH1")
    out.execute("update List_UpgradeBrakes set ReleasePointABSRearNoSteer=ReleasePointABSRearNoSteer*1.25, "
                "ReleasePointABSRearFullSteer=ReleasePointABSRearFullSteer*2.25")
    if drag_to_race:
        stock = out.execute("select Id from List_UpgradeTireCompound where Ordinal=? and IsStock=1 and TireCompoundID=9",
                            (cid,)).fetchall()
        if stock:
            race = out.execute("select Id from List_UpgradeTireCompound where Ordinal=? and TireCompoundID=8", (cid,)).fetchall()
            out.execute("update List_UpgradeTireCompound set TireCompoundID=8 where Id=?", (stock[0][0],))
            for (rid,) in race:                           # keep drag radials available as the upgrade
                out.execute("update List_UpgradeTireCompound set TireCompoundID=9 where Id=?", (rid,))
            log("[tune] stock tires: FM4 drag radials -> race slicks (FH1 drag tires have ~25% less cornering grip)")


def add_car_make(out, schema, fm4_base_db: Path | None):
    """A make FH1 doesn't have (SEAT, Saab, Acura, AMC, ...) left the car with no brand or hid it. FH1 already
    ships every FM4 make logo, so add FM4's List_CarMake row (name as plain text, like the car names); a make
    FH1 has under another id (FM4 Eagle 87 = FH1 Eagle 102) is remapped instead."""
    make = out.execute("select MakeID from Data_Car").fetchone()
    if not make:
        return
    fh1_make = schema.execute("select DisplayName, IconPathBase from List_CarMake where ID=?", make).fetchone()
    d = None
    if fm4_base_db and Path(fm4_base_db).exists():
        f = sqlite3.connect(fm4_base_db)
        cols = [c[1] for c in f.execute("pragma table_info(List_CarMake)")]
        row = f.execute("select * from List_CarMake where ID=?", make).fetchone()
        f.close()
        d = dict(zip(cols, row)) if row else None
    # Numeric make IDs differ between the games (FM4 Lincoln 105 is FH1 Viper 105): the ID alone says nothing about
    # the brand, so compare the brand's icon name before trusting FH1's row.
    if fh1_make and (d is None or d["IconPathBase"].lower() == fh1_make[1].lower()):
        out.execute("update Data_Car set MakeName=?", (fh1_make[0],))     # the Autoshow sorts makes by this string
        return
    if d is None:
        log(f"[make] MakeID {make[0]} not in FH1 and no FM4 database to copy it from")
        return
    same = schema.execute("select ID from List_CarMake where lower(IconPathBase)=lower(?)", (d["IconPathBase"],)).fetchone()
    if same:
        out.execute("update Data_Car set MakeID=?, MakeName=(select ?)",
                    (same[0], schema.execute("select DisplayName from List_CarMake where ID=?", same).fetchone()[0]))
        log(f"[make] {d['IconPathBase']}: FM4 make {make[0]} -> FH1 make {same[0]}")
        return
    if fh1_make:            # the ID is taken by another FH1 brand: reserve a source-specific one (saves keep car ids)
        new_id = 20000 + make[0]
        taken = schema.execute("select IconPathBase from List_CarMake where ID=?", (new_id,)).fetchone()
        if taken and taken[0].lower() != d["IconPathBase"].lower():
            raise ValueError(f"manufacturer ID {new_id} already belongs to {taken[0]}")
        d["ID"] = new_id
        # FM4's name/profile text keys are derived from the make id, so they are FH1's text for that id (Lincoln's
        # name key 45197 is FH1's "Viper"). Reserved keys, predictable from the id so every package part agrees;
        # fh1_pack.make_string_tables writes FM4's text under them
        for slot, field in enumerate(("DisplayName", "Profile")):
            ref = int(d[field][2:])
            d[field] = "_&" + str((ref & ~0xFFFF) | (60000 + 2 * make[0] + slot))
        out.execute("update Data_Car set MakeID=?", (new_id,))
        log(f"[make] FM4 make {make[0]} ({d['IconPathBase']}) collides with FH1 {fh1_make[1]}: using ID {new_id}")
    # FM4's "_&N" name/profile references stay: fh1_pack ships them in a List_CarMake string table, which is
    # what the Autoshow sorts makes by (plain-text names all landed in id order next to each other)
    name = d["DisplayName"]
    fh1_cols = [c[1] for c in schema.execute("pragma table_info(List_CarMake)")]
    rec = {c: d.get(c) for c in fh1_cols}
    out.execute(f'insert into List_CarMake ({",".join(rec)}) values ({",".join("?" * len(rec))})', list(rec.values()))
    out.execute("update Data_Car set MakeName=?", (name,))
    log(f"[make] added List_CarMake {make[0]} {d['IconPathBase']} {name} (logo {Path(d['IconPath'].replace(chr(92), '/')).name})")


LOGO_FOLDERS = ["Manufacturer_Logos", "Manufacturer_Logos_I", "Manufacturer_Logos_kinect", "Manufacturer_Logos_LG",
                "Manufacturer_Logos_SM", "Manufacturer_Logos_SM_wtbg"]


def make_logos_missing(db_blob: bytes, base) -> list[str]:
    """UI texture paths (UI4/Logos/<size>/L_MAN_x_Logo.xds) of an added make that FH1's Textures.zip lacks."""
    con = srcmod.open_db(db_blob)
    rows = con.execute("select IconPath from List_CarMake").fetchall()
    con.close()
    if not rows:
        return []
    have = {n.lower() for n in base.ui_textures.namelist()}
    out = []
    for (icon,) in rows:
        stem = Path(icon.replace("\\", "/")).stem
        for fold in LOGO_FOLDERS:
            rel = f"UI4/Logos/{fold}/{stem}.xds"
            if rel.lower() not in have:
                out.append(rel)
    return out


def fm4_ui_texture(pkg, rel: str) -> bytes | None:
    want = f"media/ui/textures/{rel}".lower()               # DLC makes (Porsche) bring their logos loose
    for p in getattr(pkg, "packages", []):
        for zf in p.zips.values():
            n = next((n for n in zf.namelist() if n.lower() == want), None)
            if n:
                return xlzx.read_member(zf, n)
    try:
        z = pkg.game.zip(next(p for (p, _, _) in pkg.game.sv.entries.values() if p.lower() == "media/ui/textures.zip"))
        name = next(n for n in z.namelist() if n.lower() == rel.lower())
        return xlzx.read_member(z, name)
    except (StopIteration, AttributeError, KeyError):
        return None


def add_engine_sounds(et: bytes, pkg, base, files: dict, loose: dict):
    """FM4 DLC engines use harmonic tunings (*_HT.xml) and sound banks (*.fsb) that only their DLC pack has.
    Copy every one FH1 lacks: tunings into the zip, banks loose under <offer>_pri_99/Media/audio/..."""
    ht_have = {n.lower() for n in base.zip("media/audio/cars/Engines/HarmonicTuning.zip").namelist()}
    fsb_have = {Path(p).name.lower() for (p, _, _) in base.sv.entries.values() if p.lower().endswith(".fsb")}
    for ht in sorted(set(re.findall(r'"([^"]+_HT\.xml)"', et.decode("utf-8", "replace")))):
        if ht.lower() in ht_have:
            continue
        blob = pkg.find(ht)
        if not blob:
            log(f"[audio] {ht} not found in FM4 either")
            continue
        files[f"media/audio/cars/Engines/HarmonicTuning/{ht}"] = blob
        for bank in set(re.findall(r'"([^"/\\]+\.fsb)"', blob.decode("utf-8", "replace"))):
            if bank.lower() in fsb_have or any(k.lower().endswith("/" + bank.lower()) for k in loose):
                continue
            hit = pkg.find_loose(bank) if hasattr(pkg, "find_loose") else None
            if hit:
                rel, data = hit
                loose[rel] = data
            else:
                log(f"[audio] sound bank {bank} not found")


_PI_FIT = {}


def fh1_class(out, schema, fm4_base_db: Path | None):
    """FM4 and FH1 rate the same car differently (Golf R: PI 0.385 in FM4, 0.613 in FH1), so FM4 numbers
    put every car a class or two low. Map PI through a cubic fitted on the cars both games share, then take
    the class whose CarClasses.MaxPerformanceIndex holds it."""
    import numpy as np
    if not fm4_base_db or not Path(fm4_base_db).exists():
        return
    key = str(fm4_base_db)
    if key not in _PI_FIT:
        f = sqlite3.connect(fm4_base_db)
        pts = []
        for m, pi in schema.execute("select MediaName, PerformanceIndex from Data_Car"):
            r = f.execute("select PerformanceIndex from Data_Car where MediaName=? collate nocase", (m,)).fetchone()
            if r and r[0] and pi:
                pts.append((r[0], pi))
        f.close()
        _PI_FIT[key] = np.polyfit(*np.array(pts).T, 3) if len(pts) >= 20 else None
    fit = _PI_FIT[key]
    if fit is None:
        return
    car, pi, old_cls = out.execute("select Id, PerformanceIndex, ClassID from Data_Car").fetchone()
    new = float(np.clip(np.polyval(fit, pi or 0.0), 0.01, 0.999))
    limits = schema.execute("select Id, MaxPerformanceIndex from CarClasses where Id between 1 and 9 order by Id").fetchall()
    cls = next((i for i, mx in limits if new <= mx), limits[-1][0])
    out.execute("update Data_Car set PerformanceIndex=?, ClassID=?", (new, cls))
    log(f"[class] PI {pi:.3f} (FM4) -> {new:.3f} (FH1), class {old_cls} -> {cls}")


# FH1_EV_STOCK_ONLY=1: empty Engine tab (stock part only) + the Leaf gets its own engine. NOT proven in game (boot crash 1 Nov 2026),
# so it is off by default: the variant that was tested (Tesla drove) keeps all upgrade rows and the Leaf borrows FH1's engine.
# FH1_EV_STOCK_ONLY is a comma list of FM4 MediaNames (TES_RoadsterS_11 and/or NIS_Leaf_11); "1" = both. Bisecting the boot crash:
# the variant with BOTH crashed at boot; the Tesla alone is tried first.
_se = __import__("os").environ.get("FH1_EV_STOCK_ONLY", "1")   # default ON since v2: proven in game (ev_s9: boots, drives, reloads) once the garage holds no race engine parts
STOCK_ONLY = {"TES_RoadsterS_11", "NIS_Leaf_11"} if _se == "1" else {s.strip() for s in _se.split(",") if s.strip() and s != "0"}


def electric_as_leaf(out, schema, donor: str = "NIS_Leaf_11"):
    """FM4's electric cars (Tesla Roadster) have no engine rows - FH1 loads them to a grey screen. FH1's own
    Leaf is dressed as a petrol car (1.2 L, 5 gears, a real engine row), so an engine-less car gets the Leaf's
    stock engine (its upgrades, torque curves and sound are in FH1), its engine-type fields and its gearbox."""
    car = out.execute("select Id from Data_Car").fetchone()[0]
    if out.execute("select 1 from List_UpgradeEngine where Ordinal=? and IsStock=1", (car,)).fetchone():
        return
    # A motor-only car (Tesla, Leaf) MUST get one stock engine row: the game builds the engine-tuning file name from the car's
    # stock engine, and with no engine record the lookup returns the error text and the game asks for a file called
    # "Attempt to access invalid field or record_ET.xml" (grey world on spawn, seen in the Xenia log 1 Nov 2026). The row is
    # only a name tag for that lookup: no engine UPGRADE rows are added, the car keeps its FM4 motor rows (Motor and Battery
    # upgrades), electric torque curve and single gear.
    leaf = schema.execute("select Id from Data_Car where MediaName=?", (donor,)).fetchone()
    if not leaf:
        log(f"[ev] no engine and no {donor} in FH1 to borrow one from")
        return
    leaf = leaf[0]
    q = lambda db, sql, *a: (lambda c: (lambda r: dict(zip([d[0] for d in c.description], r)) if r else None)(c.fetchone()))(db.execute(sql, a))
    eng = q(schema, "select * from List_UpgradeEngine where Ordinal=? and IsStock=1", leaf)
    eng.update(Id=car * 1000, Ordinal=car)
    out.execute(f'insert into List_UpgradeEngine ({",".join(eng)}) values ({",".join("?" * len(eng))})', list(eng.values()))
    lc = q(schema, "select * from Data_Car where Id=?", leaf)
    # the Sim* engine figures too: the motor's peak torque at 0 rpm (SimPeakTorqueAngVel 0) and a 14,000 rpm
    # redline sent the car to a NaN position (grey world, 999,999,999 mi) - use the Leaf engine's numbers
    keep = ("NumGears", "PowertrainID", "AspirationTypeId", "CylinderID", "EngineConfigID", "Displacement",
            "SimPeakPower", "SimPeakAngVel", "SimPeakTorque", "SimPeakTorqueAngVel", "SimRedlineAngVel")
    out.execute(f"update Data_Car set {', '.join(f'{k}=?' for k in keep)}", [lc[k] for k in keep])
    ld = q(schema, "select * from List_UpgradeDrivetrain where Ordinal=? and IsStock=1", leaf)
    out.execute("update List_UpgradeDrivetrain set PowertrainId=?", (ld["PowertrainId"],))
    lt = q(schema, "select * from List_UpgradeDrivetrainTransmission where DrivetrainID=? and IsStock=1", ld["DrivetrainID"])
    if lt:
        gear = [k for k in lt if k.startswith("GearRatio") or k in ("NumGears", "FinalDriveRatio", "GearShiftTime",
                                                                       "CVTShiftTime", "MomentInertia")]
        out.execute(f"update List_UpgradeDrivetrainTransmission set {', '.join(f'{k}=?' for k in gear)}",
                    [lt[k] for k in gear])
    log(f"[ev] electric car: given FH1's {donor} engine {eng['EngineID']}, {lc['NumGears']}-speed gearbox")
    spec = EV_SPECS.get(lc and out.execute("select MediaName from Data_Car").fetchone()[0])
    if spec:
        electric_motor(out, schema, car, eng["EngineID"], spec)


LEAF_HP, LEAF_NM = 107.0, 280.0       # FH1's NIS_Leaf_11, the template motor
# real figures for FM4's electric cars; without an entry a car just keeps the Leaf engine
# FH1 caps: redline 11,000 rpm and torque curves to 12,000 rpm on every car it ships - a 14,000 rpm motor crashed
# the boot - so the motor revs to 11,000 and the reduction gear is scaled to keep the real ~125 mph top speed
ENGINE_SHARE = 0.02      # the engine row's torque as a share of the motor's (see electric_motor)
# Tesla: the real 8.27:1 reduction; the motor (Data_Motor, 14,000 rpm) is what drives the car, so no rescaling for the engine row's redline
# (measured in game 1 Nov 2026: 8.27:1 gave only 99 mph - the game limits revs at the engine row's 10,500 rpm, not the motor's 14,000 -
#  so the ratio for the real 125 mph is 8.27 x 99 / 125 = 6.55)
EV_SPECS = {"TES_RoadsterS_11": dict(hp=288, nm=400, redline=10500, ratio=6.55, top_mph=125,
                                     engine_name="Electric   -   Tesla Roadster Sport '11"),
            # the Leaf: its own stock-only engine copy (FH1's Leaf engine 825 is shared with FH1's own Leaf); real 107 hp / 280 Nm,
            # motor max 10,390 rpm, 7.94:1 reduction
            "NIS_Leaf_11": dict(hp=107, nm=280, redline=10390, ratio=7.94, top_mph=90,
                                engine_name="Electric   -   Nissan Leaf '11")}
if "NIS_Leaf_11" not in STOCK_ONLY:
    EV_SPECS.pop("NIS_Leaf_11")


def electric_motor(out, schema, car: int, template: int, spec: dict):
    """Give an electric car its own motor, built on the (FH1-proven) Leaf engine rows: the torque curve is the
    motor's - full torque from 0 rpm to the base speed, then constant power to a 14,000 rpm redline - and the
    gearbox a single reduction gear. Engine id 30000 + car (clear of FM4 engines 20000+, below 32768)."""
    import math
    eid = 30000 + car % 20000          # engine ids are 16-bit in FH1 (41313 crashed the boot): stay below 32768
    q = lambda sql, *a: [dict(zip([d[0] for d in c.description], r)) for c in [schema.execute(sql, a)] for r in c.fetchall()]
    ins = lambda t, rec: out.execute(f'insert into "{t}" ({",".join(chr(34) + k + chr(34) for k in rec)}) '
                                     f'values ({",".join("?" * len(rec))})', list(rec.values()))
    de = q("select * from Data_Engine where EngineID=?", template)[0]
    media = out.execute("select MediaName from Data_Car").fetchone()[0]
    kw = spec["hp"] * 0.7457
    # FH1's own figures for the template car scale linearly (Leaf: 107 hp / 280 Nm)
    hp_k, nm_k = spec["hp"] / LEAF_HP, spec["nm"] / LEAF_NM
    # a DLC engine needs EngineName text like FM4's ("V6TT   -   Audi S4 '00"): the Leaf's is empty (FH1 names
    # its own engines elsewhere) and an empty one crashed the boot reading the Tesla's engine
    de["EngineName"] = spec.get("engine_name") or f"Electric   -   {media}"
    de.update(EngineID=eid, MediaName=media, EngineGraphingMaxTorque=de["EngineGraphingMaxTorque"] * nm_k,
              EngineGraphingMaxPower=de["EngineGraphingMaxPower"] * hp_k)
    ins("Data_Engine", de)
    for t in [r[0] for r in schema.execute("select name from sqlite_master where name like 'List_UpgradeEngine%'")]:
        if t == "List_UpgradeEngine":
            continue
        cols = [c[1] for c in schema.execute(f'pragma table_info("{t}")')]
        if "EngineID" not in cols:
            continue
        for r in q(f'select * from "{t}" where EngineID=?', template):
            if media in STOCK_ONLY and "IsStock" in r and not r["IsStock"]:
                continue        # the stock part is the ONLY part of every engine category: nothing to upgrade, so the Engine tab is empty (Warshack's trick)
            lvl = r["Id"] % 1000
            r.update(Id=eid * 1000 + lvl, EngineID=eid)
            if t == "List_UpgradeEngineCamshaft":
                top = min(spec["redline"] + 250 * (r["Level"] - 1), 11000)
                # StallRPM / StartRPM stay the Leaf's: only the rev range and the curve change
                r.update(RedlineRPM=float(top), TorqueCurveMaxRPM=12000.0, TorqueCurveFullThrottleID=eid * 1000 + lvl)
                tc = (q("select * from List_TorqueCurve where TorqueCurveID=?", template * 1000 + lvl)
                      or q("select * from List_TorqueCurve where TorqueCurveID=?", template * 1000))[0]
                # FH1 torque figures are not newtons (the Leaf: 110 for its real 280 Nm). The first motor used the
                # Tesla's 400 straight - ~3.6x the Leaf in FH1 units against a graph maximum sized for 1.4x - and
                # crashed the boot reading that graph maximum. Everything here is the Leaf's own figures scaled:
                # torque x 400/280, peak power x 288/107
                leaf_cam = q("select * from List_UpgradeEngineCamshaft where EngineID=? and Level=?", template, r["Level"])[0]
                ln = int(tc["NumTorqueValues"]); lstep = leaf_cam["TorqueCurveMaxRPM"] / (ln - 1)
                leaf_power = max(tc["TorqueScale"] * tc[f"v{i}"] * i * lstep for i in range(ln - 1)
                                 if i * lstep <= leaf_cam["RedlineRPM"])
                # With the hybrids' engine config (9) the game ADDS the engine row's power to the motor's (Tesla showed 419 hp /
                # 563 lb-ft instead of 288 / 295). The engine row only has to exist for the tuning lookup: give it ~no torque.
                scale = tc["TorqueScale"] * nm_k * ENGINE_SHARE
                base_rpm = min(leaf_power * hp_k / scale, top * 0.9)           # full torque up to here, then
                n = ln; step = r["TorqueCurveMaxRPM"] / (n - 1)                # constant power to the redline
                for i in range(n):
                    rpm = i * step
                    tc[f"v{i}"] = 1.0 if rpm <= base_rpm else base_rpm / rpm
                tc[f"v{n - 1}"] = -2.63                                         # FH1 curves end with this
                tc.update(TorqueCurveID=eid * 1000 + lvl, TorqueScale=scale,
                          ZeroThrottleTorqueScale=tc["ZeroThrottleTorqueScale"] * nm_k * ENGINE_SHARE)
                ins("List_TorqueCurve", tc)
            if media in STOCK_ONLY and "Level" in r:
                # FH1's own engines with a single part in a category (21 of 176 for the camshaft) store that stock part at
                # LEVEL 3, the top level. At Level 1 the game looks for the top level, gets no row, reads curve id 0 and crashes
                # at boot (null record in the torque-curve loader, 82BEBF28, 1 Nov 2026).
                r["Level"] = 3
            ins(t, r)
    out.execute("update List_UpgradeEngine set EngineID=? where Ordinal=?", (eid, car))
    # one forward gear. The transmission's NumGears counts reverse (FM4's Tesla: 2 = reverse + 1; the Leaf: 6 for
    # a 5-speed) - NumGears 1 left no forward gear and crashed the boot. FM4's layout: reverse -6.0, a 3.12 final
    # drive, and the forward gear making up the overall reduction
    final = 3.12
    rest = {f"GearRatio{i}": -1.0 for i in range(2, 9)}
    out.execute(f"update List_UpgradeDrivetrainTransmission set NumGears=2, FinalDriveRatio=?, GearRatio0=-6.0, "
                f"GearRatio1=?, {', '.join(f'{k}=?' for k in rest)}", [final, spec["ratio"] / final, *rest.values()])
    w = 2 * math.pi / 60
    lc = q("select SimPeakPower, SimPeakTorque from Data_Car where MediaName='NIS_Leaf_11'")[0]
    out.execute("update Data_Car set NumGears=1, SimPeakPower=?, SimPeakTorque=?, SimPeakTorqueAngVel=?, "
                "SimPeakAngVel=?, SimRedlineAngVel=?",
                (lc["SimPeakPower"] * hp_k, lc["SimPeakTorque"] * nm_k,       # never 0 rpm: that NaN'd the physics
                 2000 * w, spec["redline"] * 0.9 * w, spec["redline"] * w))
    out.execute("update Data_Car set Displacement=0.0")         # an electric car has no displacement (it showed the Leaf's 1.2 L)
    log(f"[ev] {media}: own motor {eid} - {spec['nm']} Nm to {base_rpm:.0f} rpm, {spec['hp']} hp to "
        f"{spec['redline']} rpm, 1 gear {spec['ratio']}:1")


def translate_db(fm4_blob: bytes, fh1_schema_blob: bytes, media: str, used: dict, offer: int, offer_id64: int,
                 name_strings: tuple[str, str] | None, fm4_base_db: Path | None = None,
                 ref_row: dict | None = None, drag_to_race: bool = True,
                 upgrade_slots: dict | None = None) -> tuple[bytes, dict]:
    src = srcmod.open_db(fm4_blob)
    schema = srcmod.open_db(fh1_schema_blob)
    foreign_engines = resolve_foreign_engines(src, schema, fm4_base_db, log)
    fit = None if ref_row else downforce_fit(fm4_base_db, schema)
    car = src.execute("select Id, StockWheelID from Data_Car where MediaName=? collate nocase", (media,)).fetchone()
    old_car, old_wheel = car
    engines = [r[0] for r in src.execute("select EngineID from Data_Engine")]
    drivetrains = [r[0] for r in src.execute("select DrivetrainID from Data_Drivetrain")]
    wheels = [r[0] for r in src.execute("select ID from List_Wheels")]

    def free(v, pool, lo):
        if STABLE_IDS:                   # same id on every build (saves keep working); FM4 ids are unique,
            x = STABLE_IDS[lo] + v       # a shared FM4 engine gives identical rows that the packer dedupes
            pool.add(x); return x
        if ID_OFFSET is None and v not in pool:
            pool.add(v); return v
        x = lo + (ID_OFFSET or 0)        # parallel batch workers: fresh ids from each worker's own block
        while x in pool:
            x += 1
        pool.add(x); return x

    if CAR_IDS and old_car in CAR_IDS:
        m_car = {old_car: CAR_IDS[old_car]}
        used["car"].add(CAR_IDS[old_car])
    else:
        m_car = {old_car: free(old_car, used["car"], 3000)}
    m_eng = {e: free(e, used["engine"], 3000) for e in engines}
    m_drv = {d: free(d, used["drivetrain"], 3000) for d in drivetrains}
    m_whl = {w: free(w, used["wheel"], 30000) for w in wheels}
    new_car = m_car[old_car]

    def remap(table, col, v):
        if not isinstance(v, int):
            return v
        c = col.lower()
        if c in ("ordinal", "carid", "modelid", "contentid") or (c == "id" and table in (
                "Data_Car", "CarExceptions", "CameraOverrides", "CarTrackOffsets")):
            return m_car.get(v, v)
        if table == "Combo_Colors_Exceptions" and c == "id":
            # flat global ids, not car*1000+sequence (the Veyron's factory secondary colours): move them out of
            # FH1's range, keeping rows that share a sequence
            return 20_000_000 + v
        if c == "engineid":
            return m_eng.get(v, v)
        if c == "drivetrainid":
            return m_drv.get(v, v)
        if c == "stockwheelid" or (table == "List_Wheels" and c == "id"):
            return m_whl.get(v, v)
        if "id" in c and v >= 1000:
            hi, lo = divmod(v, 1000)
            if hi in m_car and (table.startswith(("List_UpgradeCarBody", "Data_CarBody", "List_Upgrade", "List_AntiSway",
                                                  "List_SpringDamper", "List_AeroPhysics", "CarPartPositions", "Combo_Colors"))
                                and not table.startswith(("List_UpgradeEngine", "List_UpgradeDrivetrain"))
                                or table in ("List_UpgradeEngine", "List_UpgradeDrivetrain")):
                return m_car[hi] * 1000 + lo
            if hi in m_eng and (table.startswith("List_UpgradeEngine") or c.startswith("torquecurve")
                                or table == "List_TorqueCurve"):
                return m_eng[hi] * 1000 + lo
            if hi in m_drv and table.startswith("List_UpgradeDrivetrain"):
                return m_drv[hi] * 1000 + lo
            if c == "aerophysicsid" and CAR_IDS and hi in CAR_IDS:
                return CAR_IDS[hi] * 1000 + lo     # an aero setup borrowed from another FM4 car: that car's id
            if c == "aerophysicsid" and STABLE_IDS and hi < STABLE_IDS[3000]:
                # an aero setup borrowed from another FM4 car keeps that car's stable number: its raw FM4 id
                # (1541400) is an unrelated FH1 car's row
                return (hi + STABLE_IDS[3000]) * 1000 + lo
        return v

    tmp = tempfile.NamedTemporaryFile(suffix=".slt", delete=False); tmp.close()
    out = sqlite3.connect(tmp.name)
    counts = {}
    src_tables = {r[0] for r in src.execute("select name from sqlite_master where type='table'")}
    for t in UDLC_TABLES:
        sql = schema.execute("select sql from sqlite_master where type='table' and name=?", (t,)).fetchone()
        if not sql:
            continue
        out.execute(sql[0])
        if t not in src_tables or t in ("ContentOffers", "ContentOffersMapping"):
            continue
        fh1_cols = [c[1] for c in schema.execute(f'pragma table_info("{t}")')]
        s_cols = [c[1] for c in src.execute(f'pragma table_info("{t}")')]
        n = 0
        for row in src.execute(f'select * from "{t}"'):
            d = dict(zip(s_cols, row))
            rec = {}
            for c in fh1_cols:
                if c in d:
                    rec[c] = remap(t, c, d[c])
                elif t == "Data_Car" and c in FH1_DATA_CAR_DEFAULTS:
                    rec[c] = FH1_DATA_CAR_DEFAULTS[c]
            if t == "List_UpgradeEngine" and d.get("EngineID") in foreign_engines:
                if foreign_engines[d["EngineID"]] is None:
                    continue
                rec["EngineID"] = foreign_engines[d["EngineID"]]
            if t == "Data_Car":
                if rec.get("MediaName", "").lower() != media.lower():
                    continue
                if "IsUnicorn" in fh1_cols:
                    rec["IsUnicorn"] = 0            # unicorns are never sold in the Autoshow (FM4 RX-7 Spirit R)
                if rec.get("CarTypeID") == 3:       # FM4 race car: FH1's only type-3 car is the tour bus and
                    rec["CarTypeID"] = 1            # buying the DBR9 as type 3 soft-locked - sell it as a road car
                # HasRaceLivery stays as FM4 has it: the livery is baked into nodamage exactly like FH1's own
                # race-livery cars (Zonda R, DS3 Racing); clearing it let the paint colour cover the livery
                # (MINE'S R32/R34, Top Secret S15). Clearing it never fixed the DBR9 freeze either.
                if "Specials" in fh1_cols and rec.get("Specials") is None:
                    rec["Specials"] = ""            # FH1 uses '' everywhere, FM4 race cars NULL
                rec.update(IsPurchased=1, IsInstalled=1, IsDrivable=1, IsSelectable=1, ContentId=0,
                           Thumbnail=f"game:\\Media\\UI\\Textures\\Thumbnails\\Thumbnail_{new_car}.xds")
                if name_strings:
                    rec["DisplayName"], rec["ModelShort"] = name_strings
            out.execute(f'insert into "{t}" ({",".join(chr(34) + c + chr(34) for c in rec)}) values ({",".join("?" * len(rec))})',
                        list(rec.values()))
            n += 1
        if n:
            counts[t] = n
    add_car_make(out, schema, fm4_base_db)
    electric_as_leaf(out, schema)
    fh1_class(out, schema, fm4_base_db)
    apply_fh1_tuning(out, media, ref_row, fit, drag_to_race)
    if upgrade_slots is not None:
        trim_body_upgrades(out, upgrade_slots)
    # UDLC-style content offer: pre-purchased, installed, no license check
    oc = [c[1] for c in schema.execute('pragma table_info("ContentOffers")')]
    offer_row = {"ID": f"{offer_id64:016X}", "OfferId": offer_id64, "DisplayName": "_&3100679226",
                 "Description": "_&3100698288", "PubOfferingID": offer, "LicenseLevel": 2, "LicenseMask": 0,
                 "IsDLC": 1, "ImagePath": "", "ThumbPath": "", "IsInstalled": 1, "IsPurchased": 1, "IsVIP": 0,
                 "Hidden": 0, "IsALaCarte": 0, "SeasonPassOffer": 0}
    offer_row = {k: v for k, v in offer_row.items() if k in oc}
    out.execute(f'insert into ContentOffers ({",".join(offer_row)}) values ({",".join("?" * len(offer_row))})',
                list(offer_row.values()))
    out.execute("insert into ContentOffersMapping (Id, OfferId, ContentId, ContentType) values (?,?,?,1)",
                (offer * 1000, offer_id64, new_car))
    out.commit(); out.execute("vacuum"); out.close()
    ids = {"car": new_car, "engine": m_eng, "drivetrain": m_drv, "wheel": m_whl, "old_car": old_car,
           "stock_wheel_old": old_wheel}
    blob = Path(tmp.name).read_bytes()
    return blob, {"ids": ids, "rows": counts}


# ---------------------------------------------------------------------------
# main import
# ---------------------------------------------------------------------------

def fh6_exhausts(fh6_cars_dir: Path | None, media: str) -> list[tuple[float, float, float]]:
    """Exhaust outlet positions from the same car in FH6 (Locators.xml carLocator_Exhaust_*),
    converted to FH1 space (x, y, -z)."""
    if not fh6_cars_dir:
        return []
    z = Path(fh6_cars_dir) / f"{media}.zip"
    if not z.exists():
        return []
    loc = zipfile.ZipFile(z).read("Locators.xml").decode("utf-8", "replace")
    out = []
    for m in re.finditer(r'<Name value="([^"]+)"/>\s*<SceneTransform ([^/]+)/>', loc):
        if re.match(r"carLocator_Exhaust", m.group(1), re.I):
            v = dict(re.findall(r'value\._(\d\d)="([^"]+)"', m.group(2)))
            pos = (float(v["41"]), float(v["42"]), -float(v["43"]))
            direction = (float(v["31"]), float(v["32"]), -float(v["33"]))   # locator local Z = outlet direction
            out.append((pos, direction))
    return out


def size_matched_fh1_car(base, fm4_merge: bytes, media: str) -> str | None:
    """The FH1 base-game car closest in wheelbase, track and weight (same powertrain preferred)."""
    src = srcmod.open_db(fm4_merge)
    me = src.execute("select b.ModelWheelbase, b.ModelFrontTrackOuter, c.CurbWeight, c.PowertrainID from Data_Car c "
                     "join Data_CarBody b on b.Id = c.Id * 1000 where c.MediaName=? collate nocase", (media,)).fetchone()
    src.close()
    if not me:
        return None
    fh1 = srcmod.open_db(base.gamedb)
    have = {Path(p).stem.lower() for p in base.car_media_names()}
    best = None
    for name, wb, tr, wt, pt in fh1.execute("select c.MediaName, b.ModelWheelbase, b.ModelFrontTrackOuter, c.CurbWeight, "
                                             "c.PowertrainID from Data_Car c join Data_CarBody b on b.Id = c.Id * 1000"):
        if not name or name.lower() not in have or None in (wb, tr, wt):
            continue
        score = (abs(wb - me[0]) / max(me[0], 1e-3) + abs(tr - me[1]) / max(me[1], 1e-3)
                 + 0.5 * abs(wt - me[2]) / max(me[2], 1) + (0.1 if pt != me[3] else 0))
        if best is None or score < best[0]:
            best = (score, name)
    fh1.close()
    return best[1] if best else None


LIGHT_TEXTURES = {"lights.xds", "lights_lod0.xds", "damagelights.xds", "damagelights_lod0.xds"}
POPUP_DONOR = "LAM_Countach_88"     # FH1 pop-ups: same headlight?up / ?down parts as FM4, plus an animation set
POPUP_FILES = ("caranimationevents.xml", "car_animations_LOD05.gr2", "car_skeleton_LOD05.gr2")


def retarget_driver_hands(attributes: bytes, cockpit: bytes, donor_cockpit: bytes) -> bytes:
    """Move a fallback donor's cockpit hand target onto the imported wheel pivot.

    DriverHandsOffset and steering_wheel.offset share the car's metre axes;
    preserve the donor's calibrated grip offset relative to its steering pivot.
    This only applies when borrowing missing CarAttribs, never to source tuning.
    """
    def wheel(blob):
        car = fc.parse(blob)
        sec = next(s for s in car.sections if s.name.lower() == 'steering_wheel')
        pts = cv._world(sec, sec.lod0 if sec.lod0.count else sec.lod)
        return sec.offset, float(pts[:, 0].max() - pts[:, 0].min())

    (target, target_w), (donor, donor_w) = wheel(cockpit), wheel(donor_cockpit)
    delta = [a - b for a, b in zip(target, donor)]
    if not all(math.isfinite(v) and abs(v) < 2 for v in delta):
        raise ValueError('invalid steering-wheel pivot difference')
    text = attributes.decode('utf-8')
    match = re.search(r'<DriverHandsOffset\b[^>]*/>', text)
    if not match:
        raise ValueError('fallback CarAttribs has no DriverHandsOffset')
    tag = match.group(0)
    for axis, shift in zip('xyz', delta):
        pattern = rf'(value\.{axis}=")([^"]+)(")'
        tag, count = re.subn(pattern, lambda m: f'{m[1]}{float(m[2]) + shift:.6f}{m[3]}', tag)
        if count != 1:
            raise ValueError(f'fallback DriverHandsOffset missing {axis}')
    log(f'[driver] fallback hand target moved by {tuple(round(v, 4) for v in delta)} m onto own steering wheel')
    text = text[:match.start()] + tag + text[match.end():]
    # DriverHandsSteeringWheelOverride is the hands' grip width: on FH1's 50 cars that set it, it follows the
    # wheel's width (r = 0.90, 2.305 per metre). The 599XX's 0.43 left the hands outside the GT4's smaller rim
    # (29.4 cm wide vs 34.9 cm), so shift the donor's value by the width difference. 0 = game default, kept.
    m = re.search(r'(<DriverHandsSteeringWheelOverride\s+value=")([^"]+)(")', text)
    if m and float(m[2]) > 0.01:
        grip = max(0.2, float(m[2]) + 2.305 * (target_w - donor_w))
        text = text[:m.start()] + f'{m[1]}{grip:.6f}{m[3]}' + text[m.end():]
        log(f'[driver] grip width {float(m[2]):.3f} -> {grip:.3f} (wheel {donor_w * 100:.1f} -> {target_w * 100:.1f} cm)')
    return text.encode('utf-8')


def add_popup_lights(files: dict, media: str, base) -> bytes | None:
    """FM4 pop-up cars carry headlightLup/Rup (open) + Ldown/Rdown (closed) parts and FM4 swaps them. FH1 swings
    the lid parts on a skeleton instead (LAM_Countach_88's hinge_headlight?_LOD0 bones, ~59 degrees about the
    lateral axis, closed = rest pose) on the 'down' parts. So each car gets its own hinge, measured from FM4's closed and
    open lids: the open lid is rotated back into the closed pose about that hinge for the animated 'down' parts (main model,
    cockpit), the closed lid is dropped in LOD0, the LOD0 'up' pods stay OPEN (as in FH1's Countach), and the Countach's
    skeleton/animation are retargeted to the car's pivot and opening angle.
    The main driving model needs complete lamp assemblies in its animated down parts too.
    Lids that don't fit one hinge stay open (no animation). Returns the close-up model as it was before the lids
    were rotated (the headlight placement needs the open lamps), or None if the car has no pop-ups."""
    import popup_hinge
    l0 = f"media/cars/{media}/{media}_lod0.carbin"
    if l0 not in files:
        return None
    original_l0 = files[l0]
    c = fc.parse(original_l0)
    names = [s.name.lower() for s in c.sections]
    if not any(re.fullmatch(r"headlight[lr]up", n) for n in names):
        return None
    hinges, rms = popup_hinge.measure_robust(original_l0)
    z = base.zip(f"media/cars/{POPUP_DONOR}.zip")
    zn = {n.lower(): n for n in z.namelist()}
    for key in [k for k in files if k.rsplit("/", 1)[-1].lower() in {f.lower() for f in POPUP_FILES}]:
        del files[key]                                     # never a stale/foreign animation set
    if hinges:
        skel, anim = popup_hinge.retarget(xlzx.read_member(z, zn["car_skeleton_lod05.gr2"]),
                                          xlzx.read_member(z, zn["car_animations_lod05.gr2"]), hinges)
        files[f"media/cars/{media}/car_skeleton_LOD05.gr2"] = skel
        files[f"media/cars/{media}/car_animations_LOD05.gr2"] = anim
        files[f"media/cars/{media}/caranimationevents.xml"] = xlzx.read_member(z, zn["caranimationevents.xml"])
    # LOD0 animates the up parts; driving LODs use the down parts. Native FH1
    # Countach/M1 down parts include the complete lamp, unlike FM4's lid-only down
    # parts. Keep the static open parts and build complete closed-pose down parts.
    lids = {}                                 # side -> (closed-pose lid section, its close-up draw entries)
    for key in (l0, f"media/cars/{media}/{media}.carbin"):
        if key not in files:
            continue
        car = fc.parse(files[key])
        down = {i for i, s in enumerate(car.sections) if re.fullmatch(r"headlight[lr]down", s.name, re.I)}
        _, arrays, _ = cv.draw_lists(car.header)
        if hinges and key != l0:
            for side in "LR":
                ui = next(i for i, s in enumerate(car.sections) if s.name.lower() == f"headlight{side.lower()}up")
                di = next(i for i, s in enumerate(car.sections) if s.name.lower() == f"headlight{side.lower()}down")
                original_down = car.sections[di]
                sec = copy.deepcopy(car.sections[ui])
                sec.name = f"headlight{side}down"
                # Retain the down part's unique buffer keys: sharing the up key
                # for different vertex data can alias the GPU resources.
                sec.lod.bone = original_down.lod.bone.copy()
                sec.lod0.bone = original_down.lod0.bone.copy()
                angle, pivot, *axis = hinges[side]
                popup_hinge.rotate_section(sec, -angle, pivot, axis[0] if axis else None)
                car.sections[di] = sec
                car.sections[ui].name = f"headlight{side}up"
                arrays = [[e for e in a if (e >> 16) != di] +
                          [(di << 16) | (e & 0xFFFF) for e in a if (e >> 16) == ui] for a in arrays]
            car.header = cv.set_draw_lists(car.header, arrays)
        if hinges and key == l0:
            for i, s in enumerate(car.sections):
                m = re.fullmatch(r"headlight([lr])up", s.name, re.I)
                if m:
                    angle, pivot, *axis = hinges[m.group(1).upper()]
                    # The LOD0 'up' pods stay OPEN, like FH1's own pop-up cars (the Countach stores them open and upright; its
                    # skeleton only drives the 'down' parts). Rotating them closed left photo mode / menus showing a thin lens
                    # strip under the lid (Z06, 31 Oct 2026). Only the cockpit's closed lid is a rotated COPY.
                    closed = copy.deepcopy(s)
                    popup_hinge.rotate_section(closed, -angle, pivot, axis[0] if axis else None)
                    lids[m.group(1).upper()] = (closed, [[e & 0xFFFF for e in a if (e >> 16) == i] for a in arrays])
        if down and key == l0:
            car.header = cv.set_draw_lists(car.header, [[e for e in a if (e >> 16) not in down] for a in arrays])
        files[key] = fc.build(car)
        files[f"media/cars/{media}/stripped_{key.rsplit('/', 1)[-1].lower()}"] = fc.build(car, stripped=True)
    # FM4's cockpit models have no lids (only the bonnet), so they were missing from the interior camera; FH1's
    # own pop-up cockpits carry them (the Countach and M1 as headlight?down): add the closed-pose lids
    ck = f"media/cars/{media}/{media}_cockpit.carbin"
    if lids and ck in files:
        car = fc.parse(files[ck])
        if not any(re.match(r"headlight", s.name, re.I) for s in car.sections):
            _, arrays, _ = cv.draw_lists(car.header)
            import popup_open
            taken = {p.bone[1] for c2 in (car, fc.parse(files[l0])) for s in c2.sections
                     for p in (s.lod, s.lod0) if len(p.bone) > 1}
            for side, (sec, entries) in sorted(lids.items()):
                si = len(car.sections)
                sec.name = f"headlight{side}down"
                if len(sec.lod0.bone) > 1:      # own buffer key: this lid is closed, the LOD0 'up' pod it was copied from is open
                    sec.lod0.bone = [sec.lod0.bone[0], popup_open.new_key(media, side, taken)]
                    taken.add(sec.lod0.bone[1])
                car.sections.append(sec)
                for k, subs in enumerate(entries):
                    if subs and arrays:
                        arrays[k % len(arrays)] += [(si << 16) | b for b in subs]
            car.header = cv.set_draw_lists(car.header, arrays)
            files[ck] = fc.build(car)
            files[f"media/cars/{media}/stripped_{ck.rsplit('/', 1)[-1].lower()}"] = fc.build(car, stripped=True)
    if not hinges:
        log(f"[lights] pop-up headlights: lids don't fit one hinge (rms {(rms or 0) * 1000:.0f} mm) - left open")
        return original_l0
    # the animation set alone does nothing: FH1 plays it from CarAttribs.xml (the Countach's <Animations> block,
    # right after <General .../>), and its partDrop entries keep the 'down' lids from falling off
    ca_key = f"media/cars/{media}/CarAttribs.xml"
    if ca_key in files:
        ca = files[ca_key].decode("utf-8", "replace")
        # FM4 writes CarAttributes Version 15, and FH1 only reads <Animations> from v17+ files: every stock car
        # with an animation is v17/v21 with a versioned <General> and <DamageScrape>, and no v15 car has one.
        # Upgrade to v17 with the donor's General and DamageScrape lines (the v15 scrape values use other units).
        dz = {n.lower(): n for n in z.namelist()}
        donor_ca = xlzx.read_member(z, dz["carattribs.xml"]).decode("utf-8", "replace")
        ca = re.sub(r'(<CarAttributes\s+Version=")\d+(")', r"\g<1>17\2", ca, count=1)
        for tag in ("General", "DamageScrape"):
            m = re.search(rf"<{tag}\b[^>]*/>", donor_ca)
            if m:
                ca = re.sub(rf"<{tag}\b[^>]*/>", lambda _: m.group(0), ca, count=1)
        if "<Animations>" not in ca:
            block = ('  <Animations>\n'
                     '    <animation Version="2" triggerName="lightsdown_to_lightsup" startTime="0.000000" '
                     'endTime="1.660000" rootbone="headlight" inrace="1"/>\n'
                     '    <animation Version="2" triggerName="lightsup_to_lightsdown" startTime="1.660000" '
                     'endTime="3.330000" rootbone="headlight" inrace="1"/>\n'
                     '  </Animations>\n')
            m = re.search(r"<General\b[^>]*/>\s*\n", ca)
            ca = ca[:m.end()] + block + ca[m.end():] if m else ca.replace("</CarAttributes>", block + "</CarAttributes>")
        drops = "".join(f'      <partDrop partName="headlight{s}down" dropValue="0.000000"/>\n' for s in "LR"
                        if f'partName="headlight{s}down"' not in ca)
        if drops and "<PartDropValues>" in ca:      # FM4's files use CRLF line ends
            ca = re.sub(r"<PartDropValues>\r?\n", lambda m: m.group(0) + drops, ca, count=1)
        files[ca_key] = ca.encode("utf-8")
    log(f"[lights] pop-up headlights: own hinges L {math.degrees(hinges['L'][0]):.1f} / R "
        f"{math.degrees(hinges['R'][0]):.1f} deg at {tuple(round(v, 3) for v in hinges['L'][1])} "
        f"(fit {rms * 1000:.1f} mm), {POPUP_DONOR} skeleton retargeted")
    return original_l0


def glow_mask_xds(data: bytes, keep=None) -> bytes:
    """FH1 reads a lights texture's alpha as its glow mask (white only on the bulbs and lamps); FM4's alpha is
    nearly all white, so with the lights on the whole lamp area - and through bloom the whole car - lit up
    (M5, Golf). Rebuild the alpha of every DXT5 block from its own colours: glow = max(R, G, B) ^ 1.5, fitted
    on FH1's own lights textures (mean 0.40 vs FH1's 0.41). Only the alpha half of each block is rewritten, so
    colours, tiling and mipmaps stay as they are."""
    import numpy as np
    from fh1_port_textures import xds_info
    from fh6_to_fh1 import _encode_alpha
    if xds_info(data)["fmt"] not in (20, 53):                       # DXT5 only
        return data
    head, body = data[:52], data[52:]
    n = len(body) // 16
    blk = np.frombuffer(body[:n * 16], np.uint8).reshape(-1, 2)[:, ::-1].reshape(n, 16).copy()   # 8in16 swap
    c0 = blk[:, 8].astype(np.uint32) | (blk[:, 9].astype(np.uint32) << 8)
    c1 = blk[:, 10].astype(np.uint32) | (blk[:, 11].astype(np.uint32) << 8)
    bits = blk[:, 12:16].copy().view("<u4").ravel()
    def rgb(c):
        return np.stack([((c >> 11) & 31) * 255 / 31, ((c >> 5) & 63) * 255 / 63, (c & 31) * 255 / 31], 1)
    p0, p1 = rgb(c0), rgb(c1)
    pal = np.stack([p0, p1, (2 * p0 + p1) / 3, (p0 + 2 * p1) / 3], 1)                       # (n, 4, 3)
    idx = (bits[:, None] >> (2 * np.arange(16, dtype=np.uint32))) & 3                        # (n, 16)
    texel = np.take_along_axis(pal, idx[..., None].astype(np.int64).repeat(3, -1), 1)       # (n, 16, 3)
    alpha = 255.0 * (texel.max(-1) / 255.0) ** 1.5
    blocks = np.zeros((n, 16, 4), np.float32); blocks[..., 3] = alpha
    original = blk[:, 0:8].copy()
    blk[:, 0:8] = _encode_alpha(blocks)
    if keep is not None and keep.any():
        # the lens glass reads the same texture's alpha as its opacity: keep FM4's alpha (~0.95) on the blocks the
        # glass uses, in the full-size image and its mip copies (each level follows the last, aligned to 32
        # blocks, tiled; checked by decoding: 0.99+ match with a shrunk base). The small packed mip tail keeps
        # the glow mask
        import fh6_to_fh1 as f6
        info = xds_info(data)
        tiled = struct.unpack_from(">I", data, 28)[0] >> 31
        bw, bh = (info["w"] + 3) // 4, (info["h"] + 3) // 4
        start, k = 0, keep
        while bw >= 32 and bh >= 32 and k.shape == (bh, bw):
            aw, ah = (bw + 31) & ~31, (bh + 31) & ~31
            yy, xx = np.nonzero(k)
            idx_k = (f6.xg_address_2d_tiled_offset(xx.astype(np.int64), yy.astype(np.int64), aw, 16) if tiled
                     else yy.astype(np.int64) * bw + xx)
            idx_k = idx_k[start + idx_k < n] + start
            blk[idx_k, 0:8] = original[idx_k]
            start += aw * ah
            bw, bh = bw // 2, bh // 2
            k = k[:bh * 2, :bw * 2].reshape(bh, 2, bw, 2).any(axis=(1, 3))
    out = blk.reshape(-1, 2)[:, ::-1].tobytes()
    return head + out + body[n * 16:]


GLASS_MATERIALS = re.compile(r"(lights_glass|detail_glass|^glass$|_glass$)", re.I)


def glass_blocks(carbin: bytes, lod0: bool, w: int, h: int):
    """Blocks (h/4 x w/4) of a lights texture that the model's lamp-glass materials map onto (uv0 through each
    sub-mesh's uvxf transform), for keeping their alpha in glow_mask_xds."""
    import numpy as np
    bw, bh = (w + 3) // 4, (h + 3) // 4
    keep = np.zeros((bh, bw), bool)
    for sec in fc.parse(carbin).sections:
        pool = sec.lod0 if lod0 else sec.lod
        if not pool.count:
            continue
        v = pool.vertices()
        uv = np.ascontiguousarray(v[:, 8:12]).view(">u2").reshape(-1, 2).astype(np.float64) / 65535
        for sub in sec.subs:
            if (sub.lod == 0) != lod0 or not GLASS_MATERIALS.search(sub.name):
                continue
            restart = 0xFFFF if sub.index_size == 2 else 0x00FFFFFF
            tri = (fc.strip_to_list(np.asarray(sub.indices), restart) if sub.index_type == 6
                   else np.asarray(sub.indices).reshape(-1, 3))
            tri = tri[np.all(tri < len(uv), axis=1)]
            if not len(tri):
                continue
            U = (sub.uvxf[0] + uv[:, 0] * sub.uvxf[1]) * bw
            V = (sub.uvxf[2] + uv[:, 1] * sub.uvxf[3]) * bh
            for a, b, c in tri:
                xs, ys = np.array([U[a], U[b], U[c]]), np.array([V[a], V[b], V[c]])
                x0, x1 = int(max(0, np.floor(xs.min()))), int(min(bw - 1, np.floor(xs.max())))
                y0, y1 = int(max(0, np.floor(ys.min()))), int(min(bh - 1, np.floor(ys.max())))
                if x1 < x0 or y1 < y0:
                    continue
                if (x1 - x0 + 1) * (y1 - y0 + 1) <= 4:
                    keep[y0:y1 + 1, x0:x1 + 1] = True
                    continue
                gy, gx = np.mgrid[y0:y1 + 1, x0:x1 + 1]
                px, py = gx + 0.5, gy + 0.5
                d = (ys[1] - ys[2]) * (xs[0] - xs[2]) + (xs[2] - xs[1]) * (ys[0] - ys[2])
                if abs(d) < 1e-12:
                    continue
                l1 = ((ys[1] - ys[2]) * (px - xs[2]) + (xs[2] - xs[1]) * (py - ys[2])) / d
                l2 = ((ys[2] - ys[0]) * (px - xs[2]) + (xs[0] - xs[2]) * (py - ys[2])) / d
                inside = (l1 >= -0.05) & (l2 >= -0.05) & (1 - l1 - l2 >= -0.05)
                keep[gy[inside], gx[inside]] = True
                for xv, yv in zip(xs, ys):
                    keep[int(min(bh - 1, max(0, yv))), int(min(bw - 1, max(0, xv)))] = True
    return keep


def _lens_points(lod0: bytes) -> dict:
    """(front?, side sign) -> lens vertices in light space (x, y, +z = front) from glass?HL/TL + head/taillight?."""
    import numpy as np
    c = fc.parse(lod0)
    out = {}
    for front, pat in ((True, "glass{s}HL|headlight{s}"), (False, "glass{s}TL|taillight{s}")):
        for side, sgn in (("L", -1), ("R", 1)):
            pts = [cv._world(sec, sec.lod0) for sec in c.sections
                   if re.match("(" + pat.format(s=side) + ")", sec.name, re.I) and sec.lod0.count]
            if pts:
                p = np.vstack(pts)
                out[(front, sgn)] = np.column_stack([p[:, 0], p[:, 1], -p[:, 2]])
    return out


LAMP_DEPTH = 0.55      # how far from the back of the lens to the front a lamp sits (fitted on FH1 cars)


def _taillight_emitters(lod0: bytes) -> dict:
    """(False, side sign) -> points (light space, +z = front) on FM4's lit tail-lamp surfaces (tail_light*,
    brake* materials in the tail-lamp and boot-lid parts)."""
    import numpy as np
    out = {}
    for sec in fc.parse(lod0).sections:
        if not sec.lod0.count or not re.match(r"(taillight|trunk|bumperr|glass[lr]tl)", sec.name, re.I):
            continue
        P = cv._world(sec, sec.lod0)
        for sub in sec.subs:
            kind = ("rev" if re.match(r"reverse", sub.name, re.I) else
                    "tail" if re.match(r"(tail_light|brake)", sub.name, re.I) else None)
            if sub.lod != 0 or not kind:
                continue
            i = np.unique(np.asarray(sub.indices, np.int64))
            i = i[i < len(P)]
            p = P[i]
            p = p[p[:, 2] > 0.2]                                   # rear half only
            for sgn in (-1, 1):
                q = p[np.sign(p[:, 0]) == sgn]
                if len(q):
                    key = (False, sgn) if kind == "tail" else (False, sgn, "rev")
                    out.setdefault(key, []).append(np.column_stack([q[:, 0], q[:, 1], -q[:, 2]]))
    return {k: np.vstack(v) for k, v in out.items()}


def _headlight_bulbs(lod0: bytes) -> dict:
    """Find actual emissive bulb surfaces, excluding glass, housings and reflectors.

    A headlamp assembly can contain several separate round bulbs. Keep separate
    surface islands so their midpoint cannot put a sprite between the bulbs.
    """
    import numpy as np
    result = {}
    for sec in fc.parse(lod0).sections:
        match = re.match(r"headlight([lr])", sec.name, re.I)
        if (not match and sec.name.lower() not in {"body", "bumperfa"}) or not sec.lod0.count:
            continue
        if re.search(r"headlight[lr]down", sec.name, re.I):
            continue
        points = cv._world(sec, sec.lod0)
        parent = np.arange(len(points))

        def root(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return int(i)

        used = set()
        welded = {}
        for sub in sec.subs:
            if sub.lod != 0 or sub.name.lower() not in {
                    "head_light", "head_light2", "head_light_lod0", "xenonhead", "hidhead", "halogenhead"}:
                continue
            restart = 0xFFFF if sub.index_size == 2 else 0x00FFFFFF
            triangles = (fc.strip_to_list(np.asarray(sub.indices), restart) if sub.index_type == 6
                         else np.asarray(sub.indices).reshape(-1, 3))
            for triangle in triangles:
                if np.any(triangle >= len(points)) or len(set(triangle)) < 3:
                    continue
                a, b, c = (int(i) for i in triangle)
                parent[root(b)] = root(a)
                parent[root(c)] = root(a)
                used.update((a, b, c))
        for i in used:
            key = tuple(np.round(points[i] / 0.0005).astype(int))
            if key in welded:
                parent[root(i)] = root(welded[key])
            else:
                welded[key] = i
        islands = {}
        for i in used:
            islands.setdefault(root(i), []).append(i)
        for indices in islands.values():
            p = points[indices]
            if len(indices) < 3 or np.ptp(p, axis=0).max() < 0.01:
                continue
            centre = (p.min(0) + p.max(0)) / 2
            if centre[2] >= -0.2 or abs(centre[0]) < 0.05:
                continue
            key = (True, -1 if centre[0] < 0 else 1)
            result.setdefault(key, []).append((float(centre[0]), float(centre[1]), float(-centre[2])))
    return result


ANGEL_EYE_MODELS = {
    "bmw_m5_09", "bmw_m5e39_03", "bmw_m6_10", "bmw_m6design_10", "bmw_x6m_10",
    "bmw_135icoupe_09", "bmw_m3design_08", "bmw_m5design_12", "bmw_z4mcoupe_08", "bmw_z4design_08",
}


def add_angel_eye_drls(data: bytes, media: str) -> tuple[bytes, int]:
    """Use original BMW annular lamp surfaces with FH1's daytime shader.

    FM4 labels these rings as textured reflectors. Only the identified BMW
    families are enabled; circular trim alone is not evidence of factory DRLs.
    No new geometry is invented and the reflector bowls remain reflectors.
    """
    if media.lower() not in ANGEL_EYE_MODELS:
        return data, 0
    import copy
    import numpy as np
    car = fc.parse(data)
    additions = {}
    count = 0
    for section_index, section in enumerate(car.sections):
        if not re.fullmatch(r"headlight[lr]", section.name, re.I):
            continue
        for sub_index, sub in enumerate(list(section.subs)):
            if sub.name.lower() != "textured_reflector":
                continue
            pool = section.lod0 if sub.lod == 0 else section.lod
            if not pool.count:
                continue
            points = cv._world(section, pool)
            restart = 0xFFFF if sub.index_size == 2 else 0x00FFFFFF
            triangles = (fc.strip_to_list(sub.indices, restart) if sub.index_type == 6
                         else np.asarray(sub.indices).reshape(-1, 3))
            valid = np.all(triangles < len(points), axis=1)
            triangles = triangles[valid]
            parent = np.arange(len(points))

            def root(i):
                while parent[i] != i:
                    parent[i] = parent[parent[i]]
                    i = parent[i]
                return int(i)

            for a, b, c in triangles:
                parent[root(b)] = root(a)
                parent[root(c)] = root(a)
            islands = {}
            for i in np.unique(triangles):
                islands.setdefault(root(i), []).append(i)
            rings = set()
            for key, indices in islands.items():
                p = points[indices]
                extent = np.ptp(p, axis=0)
                if len(indices) < 12 or extent[0] < 0.06 or extent[1] < 0.06:
                    continue
                centre = (p.min(0) + p.max(0)) / 2
                radii = np.linalg.norm(p[:, :2] - centre[:2], axis=1)
                if (0.8 < extent[0] / extent[1] < 1.2 and extent[2] < 0.025
                        and 0.03 < radii.max() < 0.09 and radii.min() / radii.max() > 0.70):
                    rings.add(key)
            selected = np.array([root(int(t[0])) in rings for t in triangles], dtype=bool)
            if not selected.any():
                continue
            drl = copy.deepcopy(sub)
            drl.name = "drlwhite"
            drl.index_type = sub.index_type = 4
            drl.index_size = sub.index_size = 4
            drl.indices = triangles[selected].ravel().astype(np.uint32)
            sub.indices = triangles[~selected].ravel().astype(np.uint32)
            additions[(section_index << 16) | sub_index] = (section_index << 16) | len(section.subs)
            section.subs.append(drl)
            count += len(rings)
    if not additions:
        return data, 0
    _, arrays, _ = cv.draw_lists(car.header)
    car.header = cv.set_draw_lists(car.header, [
        [v for entry in array for v in ([entry, additions[entry]] if entry in additions else [entry])]
        for array in arrays])
    return fc.build(car), count


# Cockpit entries FH1's car shader settings carry and FM4's don't (FH1 tunes the cockpit versions of materials
# separately): without them glossy dash trim mirrored the sky (blue) and gauges looked off. Values from FH1's own
# 2012 M5 - the same car FM4 ships as the Design Challenge M5 - added only where the car's FM4 file has none
COCKPIT_DEFAULTS = {
    "cockpit_reflector": '    <FresnelScalar value="0.025000" />\n',
    "cockpit_gauge_emissive": '    <GaugeAmbientAmt value="0.030000"/>\n    <CockpitGaugesMipBias value="-0.500000"/>\n',
    "cockpit_digital_gauge": '    <DigitalGaugeScale value="0.250000"/>\n',
}


def fix_cockpit_look(files: dict, media: str):
    """Each car keeps its own FM4 ShaderSettings.xml, plus FH1's cockpit entries it lacks; FM4's gauge needles use
    the gauge material as FH1's do (with FH1's settings they and the trim looked right on the M5)."""
    key = next((k for k in files if k.lower() == f"media/cars/{media}/shadersettings.xml".lower()), None)
    if key is None:                    # FM4 ships none for 68 cars (mostly race cars); every FH1 car has one
        key = f"media/cars/{media}/ShaderSettings.xml"
        files[key] = b"<ShaderSettings>\n</ShaderSettings>\n"
    if key:
        x = files[key].decode("utf-8", "replace")
        add = "".join(f"  <{tag}>\n{body}  </{tag}>\n" for tag, body in COCKPIT_DEFAULTS.items()
                      if f"<{tag}>" not in x)
        if add and "</ShaderSettings>" in x:
            x = x.replace("</ShaderSettings>", add + "</ShaderSettings>")
        # reverse lights: on the 119 cars both games share Playground halved FM4's ReverseLightColor (median 0.5);
        # every other value (brake lights included) it mostly kept as FM4 had it
        def half(m):
            return re.sub(r'([rgb])="([-\d.]+)"', lambda a: f'{a[1]}="{float(a[2]) * 0.5:.6f}"', m.group(0))
        x = re.sub(r"<ReverseLightColor\b[^>]*/>", half, x)
        files[key] = x.encode("utf-8")
    ck = f"media/cars/{media}/{media}_cockpit.carbin"
    if ck in files:
        car = fc.parse(files[ck]); renamed = 0
        for s in car.sections:
            for b in s.subs:
                if b.name.lower() == "gauge_needle":
                    b.name = "gauge_emissive"; renamed += 1
        if renamed:
            files[ck] = fc.build(car)
            files[f"media/cars/{media}/stripped_{ck.rsplit('/', 1)[-1].lower()}"] = fc.build(car, stripped=True)


def lights_to_lenses(lights: bytes, n: int, lod0: bytes, donor_lod0: bytes | None = None,
                     year: int = 0, parts: dict | None = None) -> tuple[bytes, list[str]]:
    """Move the FH1 reference car's light emitters onto this car's own head- and taillight lenses.

    Light records (32 bytes): 3 x f32 position (+z = front, unlike the meshes), 3 x i16 beam direction
    (z > 0 = a front lamp, angled lamps too), byte 19 = role (4 = the projected headlight beam), bytes 22-24 =
    RGB, byte 25 = glow size.

    Headlights use their emissive bulb surface wherever available. CarPartPositions
    and the whole lens bounds describe the assembly and can put sprites between
    bulbs or toward the grille. Database and lens positions remain fallbacks for
    cars without identifiable bulb geometry. Rear lights retain the existing fit.
    """
    import numpy as np
    lens = _lens_points(lod0)
    bulbs = _headlight_bulbs(lod0)
    emit = _taillight_emitters(lod0)
    for k in list(emit):               # only the lit surface inside the tail-lamp lens (the Focus ST's bumper fog
        lk = k[:2]                     # lamp uses the same material, 0.5 m lower)
        if lk in lens:
            lo, hi = lens[lk].min(0) - 0.03, lens[lk].max(0) + 0.03
            q = emit[k]
            emit[k] = q[np.all((q >= lo) & (q <= hi), axis=1)]
    out, moved = bytearray(lights), []

    def is_reverse(i):                 # white/grey record = reverse lamp (the rest of the rear lamps are red)
        r, g, b = out[i * 32 + 22:i * 32 + 25]
        return g > 0x40 and b > 0x40
    # FH1 spreads a tail lamp's records (tail, brake, ...) over the lamp's segments, outer to inner (its M5: three
    # spots per side), where a single point made the whole lamp glow from a dot. Keep the reference car's
    # outer-to-inner order and spread the red records over this car's own lit FM4 surface; reverse records go on
    # FM4's reverse-lamp surface (the NSX's were on the tail-lamp's inner end)
    span = {}
    for i in range(n):
        x, y, z = struct.unpack_from(">3f", lights, i * 32)
        dz, = struct.unpack_from(">h", lights, i * 32 + 16)
        if not (dz > 0 if dz else z > 0) and not is_reverse(i):
            span.setdefault(-1 if x < 0 else 1, []).append(abs(x))
    for i in range(n):
        x, y, z = struct.unpack_from(">3f", out, i * 32)
        dz, = struct.unpack_from(">h", out, i * 32 + 16)
        front = dz > 0 if dz else z > 0
        key = (front, -1 if x < 0 else 1)
        if front:                                        # warm halogen like FH1's Abarth, small glow
            role = out[i * 32 + 19]
            if year >= 2006:                             # xenon / LED era: FH1's cool white (BMW M3 E92)
                out[i * 32 + 22:i * 32 + 25] = bytes((0xC8, 0xC8, 0xF0) if role == 4 else (0xDC, 0xDC, 0xFF))
            else:                                        # halogen: FH1's Abarth
                out[i * 32 + 22:i * 32 + 25] = bytes((0xE6, 0xE6, 0x7D) if role == 4 else (0xA0, 0xA0, 0x8C))
            if role != 4:
                out[i * 32 + 25] = min(out[i * 32 + 25], 19)      # FH1's own headlight glow (its M5: 19)
        elif is_reverse(i) and len(emit.get(key + ("rev",), ())) >= 3:
            tx, ty, tz = (float(v) for v in np.median(emit[key + ("rev",)], axis=0))
            struct.pack_into(">3f", out, i * 32, tx, ty, tz)
            moved.append(f"{i}: ({x:.2f},{y:.2f},{z:.2f})->({tx:.2f},{ty:.2f},{tz:.2f}) reverse-lamp surface")
            continue
        elif not is_reverse(i) and key in emit and len(emit[key]) >= 3 and key[1] in span:
            q = emit[key]; ax = np.abs(q[:, 0])
            lo_d, hi_d = min(span[key[1]]), max(span[key[1]])
            t = (abs(x) - lo_d) / (hi_d - lo_d) if hi_d - lo_d > 0.01 else 0.5
            target = ax.min() + t * (ax.max() - ax.min())
            near = q[np.abs(ax - target) < max(0.015, 0.12 * (ax.max() - ax.min()))]
            if not len(near):
                near = q[np.argsort(np.abs(ax - target))[:8]]
            tx, ty, tz = (float(v) for v in np.median(near, axis=0))
            struct.pack_into(">3f", out, i * 32, tx, ty, tz)
            moved.append(f"{i}: ({x:.2f},{y:.2f},{z:.2f})->({tx:.2f},{ty:.2f},{tz:.2f}) lit tail-lamp surface")
            continue
        part = (0 if key[1] < 0 else 1) if front else (2 if key[1] < 0 else 3)
        fm4 = parts.get(part) if parts else None
        if fm4 is not None:
            # FM4's CarPartPositions aren't reliable on every car (the Golf's "right tail light" sits inside the
            # car, the Cygnet's are the centre brake light): trust one only on the right side and end of the
            # car, and on that lamp's lens (within 8 cm) when the lens is known
            fx, fy, fz = (float(v) for v in fm4)
            good = (fx < 0) == (key[1] < 0) and (fz > 0) == front and abs(fx) > 0.2
            if good and key in lens:
                lo, hi = lens[key].min(0) - 0.08, lens[key].max(0) + 0.08
                good = bool(np.all(lo <= (fx, fy, fz)) and np.all((fx, fy, fz) <= hi))
            if not good:
                fm4 = None
        if key in bulbs:
            if fm4 is not None:
                target = np.asarray(fm4, dtype=float)
            elif key in lens:                            # aim at the lens middle, not the donor car's old spot
                lp = lens[key]
                target = np.array([lp[:, 0].mean(), (lp[:, 1].min() + lp[:, 1].max()) / 2, np.median(lp[:, 2])])
            else:
                target = np.asarray((x, y, z), dtype=float)
            tx, ty, tz = min(bulbs[key], key=lambda point: float(np.linalg.norm(np.asarray(point) - target)))
            if out[i * 32 + 19] == 4:
                tz += 0.02                               # FH1 projects the beam from 2 cm ahead of the glow (its M5)
            struct.pack_into(">3f", out, i * 32, tx, ty, tz)
            moved.append(f"{i}: ({x:.2f},{y:.2f},{z:.2f})->({tx:.2f},{ty:.2f},{tz:.2f}) bulb surface")
            continue
        if key not in lens:
            # no lens found under the usual names (race cars, odd part names): still use FM4's own lamp position
            # rather than leaving the lamp where the donor car had it (up to a metre off on 14 cars)
            if fm4 is not None:
                tx, ty, tz = (float(v) for v in fm4)
                struct.pack_into(">3f", out, i * 32, tx, ty, tz)
                moved.append(f"{i}: ({x:.2f},{y:.2f},{z:.2f})->({tx:.2f},{ty:.2f},{tz:.2f}) FM4 part {part} (no lens)")
            continue
        p = lens[key]
        # the lens centre, as FH1's own cars place lamps (tested on 40: ~1 cm vertical error): across, the mean of
        # the lens points; vertically the middle of its extent - FM4 lenses carry more geometry low down (the
        # M5's put the lamp on the bottom edge), and the donor's own spread only moved lamps further off
        tx, ty = float(p[:, 0].mean()), float((p[:, 1].min() + p[:, 1].max()) / 2)
        size = np.ptp(p[:, :2], axis=0)
        if fm4 is not None:
            # FM4's own bulb position for this lamp (CarPartPositions 0/1 headlights, 2/3 tail lights - FH1's
            # lamps sit within ~5 cm of its own): exact even for split lamps like the Continental's twin rounds
            tx, ty, tz = (float(v) for v in fm4)
            if abs(x - tx) + abs(y - ty) + abs(z - tz) > 0.01:
                struct.pack_into(">3f", out, i * 32, tx, ty, tz)
                moved.append(f"{i}: ({x:.2f},{y:.2f},{z:.2f})->({tx:.2f},{ty:.2f},{tz:.2f}) FM4 part {part}")
            continue
        near = p[np.hypot(p[:, 0] - tx, p[:, 1] - ty) < max(0.04, 0.25 * float(size[0]))]
        if not len(near):
            near = p
        outer, inner = (near[:, 2].max(), near[:, 2].min()) if front else (near[:, 2].min(), near[:, 2].max())
        tz = float(inner + LAMP_DEPTH * (outer - inner))
        if abs(x - tx) + abs(y - ty) + abs(z - tz) > 0.03:
            struct.pack_into(">3f", out, i * 32, float(tx), float(ty), tz)
            moved.append(f"{i}: ({x:.2f},{y:.2f},{z:.2f})->({tx:.2f},{ty:.2f},{tz:.2f})")
    return bytes(out), moved


def fh1_name(fm4_rel: str, media: str) -> str:
    """FM4 lower-case names -> FH1 conventions (case-insensitive on console, but keep it tidy)."""
    low = fm4_rel.lower()
    ml = media.lower()
    for tex in FH1_TEXTURE_NAMES:
        if low == tex.lower():
            return tex
    m = re.match(rf"{re.escape(ml)}(_lod0|_cockpit)?\.carbin$", low)
    if m:
        return f"{media}{m.group(1) or ''}.carbin"
    m = re.match(rf"{re.escape(ml)}_(caliper|rotor)(lf|lr|rf|rr)_lod0\.carbin$", low)
    if m:
        return f"{media}_{m.group(1)}{m.group(2).upper()}_LOD0.carbin"
    fixed = {"carattribs.xml": "CarAttribs.xml", "shadersettings.xml": "ShaderSettings.xml",
             "buildnumber.txt": "BuildNumber.txt", "physics/maxdata.xml": "Physics/MAXData.xml",
             "liverymasks/masks.xml": "LiveryMasks/Masks.xml"}
    return fixed.get(low, fm4_rel.replace("liverymasks/", "LiveryMasks/"))


def import_car(fm4_path: Path, media: str | None, fh1_game: Path, out_dir: Path, *, content_dir: Path | None = None,
               extra_packages: list[Path] = (), offer_start: int = 3000, use_fh1_name: bool = True,
               reference_car: str | None = None, fm4_base_db: Path | None = None,
               fh6_cars_dir: Path | None = None, drag_to_race: bool = True,
               flame_pitch: float | None = None, fh6_geometry: bool = False,
               base=None, used: dict | None = None, make_stfs: bool = True) -> dict:
    """fm4_path: an FM4 car package (zip/STFS/folder) or an fm4_game.FM4GameSource.
    base / used: an already opened FH1 game and the shared used-id sets (batch imports pass these so
    every car in the batch gets its own ids; they are updated in place)."""
    LOG.clear()
    out_dir = Path(out_dir)
    pkg = fm4_path if hasattr(fm4_path, "merge") else FM4Package(fm4_path)
    cars = pkg.cars()
    media = media or (cars[0] if cars else None)
    media = next((c for c in cars if media and c.lower() == media.lower()), media)   # names are case-insensitive
    if not media or media not in cars:
        raise ValueError(f"car {media} not found; package has {len(cars)} cars")
    log(f"[fm4] {getattr(pkg, 'name', None) or Path(fm4_path).name}: importing {media}")

    base = base or srcmod.open_fh1_game(fh1_game)
    if used is None:
        pkgs = srcmod.list_packages(content_dir) if content_dir else []
        pkgs += [srcmod.DLCPackage(p) for p in extra_packages]
        used = srcmod.scan_used_ids(base, pkgs, log)
    if media.lower() in used["media"]:
        raise ValueError(f"MediaName {media} is already used by the base game or an installed DLC")

    # FH1 version of the same base car (for physicsdefinition.bin, lights, display name, tuning);
    # otherwise the closest-sized FH1 car, for physicsdefinition.bin and light records only
    ref = reference_car
    same_base = True
    if ref is None:
        cand = re.sub(r"(FE|HZN|FM|RE)(?=_\d\d$)", "", media)
        ref = next((Path(p).stem for p in base.car_media_names() if Path(p).stem.lower() == cand.lower()), None)
    if ref is None:
        ref, same_base = size_matched_fh1_car(base, pkg.merge(media), media), False
    ref_donor = srcmod.Donor(ref, base=base) if ref else None
    if not same_base:
        use_fh1_name = False
    log(f"[ref] FH1 car for FH1-only data: {ref or 'none'}{'' if same_base else ' (size-matched donor: physics file + lights only)'}")

    files: dict[str, bytes] = {}
    fm4_files = pkg.car_files(media)
    lights, nlights = (cv.lights_of(ref_donor.read_car(f"{ref}.carbin")) if ref_donor else (b"", 0))
    exhausts = fh6_exhausts(fh6_cars_dir, media)
    if exhausts:
        log(f"[exhaust] backfire outlets from FH6 locators: {[(tuple(round(v, 3) for v in p), tuple(round(v, 3) for v in d)) for p, d in exhausts]}")
    seed = random.Random(media).randrange(1 << 30)
    for rel, data in sorted(fm4_files.items()):
        dst = fh1_name(rel, media)
        if rel.lower().endswith(".carbin"):
            is_main = rel.lower() == f"{media.lower()}.carbin"     # FH1 keeps lights only in the main file
            fh1 = cv.convert_carbin(data, lights=lights if is_main else b"", nlights=nlights if is_main else 0,
                                    seed=seed, exhausts=exhausts if is_main else None)
            seed += 1
            built = fc.build(fh1)
            assert fc.build(fc.parse(built)) == built, f"re-parse failed for {dst}"
            files[f"media/cars/{media}/{dst}"] = built
            stripped = "stripped_" + dst.lower()
            files[f"media/cars/{media}/{stripped}"] = fc.build(fh1, stripped=True)
            log(f"[carbin] {rel} -> {dst} ({len(fh1.sections)} sections, header {len(fh1.header):#x})")
        elif rel.lower() == "versiondata.xml":
            continue
        else:
            files[f"media/cars/{media}/{dst}"] = data
    popup_open_l0 = add_popup_lights(files, media, base)
    import drl_geometry
    drl_lod0 = files.get(f"media/cars/{media}/{media}_lod0.carbin")
    native_drl = drl_geometry.match_reference(drl_lod0, media, base) if drl_lod0 else None
    for key in [k for k in files if k.lower().endswith(".carbin") and "/stripped_" not in k.lower()]:
        updated, nrings = add_angel_eye_drls(files[key], media)
        updated, nfaces = drl_geometry.apply(updated, native_drl)
        if nrings or nfaces:
            files[key] = updated
            folder, filename = key.rsplit("/", 1)
            files[f"{folder}/stripped_{filename.lower()}"] = fc.build(fc.parse(updated), stripped=True)
            log(f"[lights] {filename}: {nrings} angel-eye rings, {nfaces} matched native DRL triangles")
    for k in [k for k in files if k.rsplit("/", 1)[-1].lower() in LIGHT_TEXTURES]:
        # FH1 glow mask instead of FM4's all-white alpha - except where the lamp glass uses the texture (its alpha
        # is the glass opacity there: the NSX's red tail lenses turned see-through)
        is_lod0 = "_lod0" in k.lower()
        model = files.get(f"media/cars/{media}/{media}{'_lod0' if is_lod0 else ''}.carbin")
        keep = None
        if model:
            from fh1_port_textures import xds_info as _xi
            ti = _xi(files[k])
            keep = glass_blocks(model, is_lod0, ti["w"], ti["h"])
        files[k] = glow_mask_xds(files[k], keep)
    fix_cockpit_look(files, media)
    ca_key = f"media/cars/{media}/CarAttribs.xml"
    if ca_key not in files and ref_donor:          # FM4 shipped none for MAS_GranTurismoMC_10
        try:
            files[ca_key] = ref_donor.read_car("CarAttribs.xml")
            log(f"[car] no CarAttribs.xml in FM4: using {ref}'s")
        except Exception:                          # noqa: BLE001
            log("[car] no CarAttribs.xml in FM4 or the donor")
        if ca_key in files and media.lower() == 'mas_granturismomc_10':
            files[ca_key] = retarget_driver_hands(
                files[ca_key], files[f'media/cars/{media}/{media}_cockpit.carbin'],
                ref_donor.read_car(f'{ref}_cockpit.carbin'))
    main_key = f"media/cars/{media}/{media}.carbin"
    l0_key = f"media/cars/{media}/{media}_lod0.carbin"
    if nlights and main_key in files and l0_key in files:
        try:
            donor_l0 = ref_donor.read_car(f"{ref}_lod0.carbin")
        except Exception:                                  # noqa: BLE001 - lens-centre placement then
            donor_l0 = None
        con = srcmod.open_db(pkg.merge(media))
        yr = (con.execute("select Year from Data_Car where MediaName=? collate nocase", (media,)).fetchone() or [0])[0]
        con.close()
        con = srcmod.open_db(pkg.merge(media))
        pp = {r[0]: r[1:] for r in con.execute(
            "select p.PartId, p.PartPosX, p.PartPosY, p.PartPosZ from CarPartPositions p join Data_Car c on c.Id=p.Ordinal "
            "where c.MediaName=? collate nocase and p.PartId between 0 and 3", (media,))}
        con.close()
        # pop-up lids are stored closed now: place the lights on the open lamps of the original model
        lights2, moved = lights_to_lenses(lights, nlights, popup_open_l0 or files[l0_key], donor_l0,
                                          year=yr or 0, parts=pp)
        if lights2 != lights:
            mc = fc.parse(files[main_key])
            mc.header = mc.header[:0x158] + lights2 + mc.header[0x158 + 32 * nlights:]
            files[main_key] = fc.build(mc)
            files[f"media/cars/{media}/stripped_{media.lower()}.carbin"] = fc.build(mc, stripped=True)
            log(f"[lights] lights moved onto this car's own lenses: {', '.join(moved)}")
    # FH6 geometry straight from the FH6 car zip (the converted carbins stay as structure)
    ck, l0 = f"media/cars/{media}/{media}_cockpit.carbin", f"media/cars/{media}/{media}_lod0.carbin"
    fh6_zip = Path(fh6_cars_dir) / f"{media}.zip" if fh6_cars_dir else None
    used_fh6 = False
    if fh6_geometry:
        if not fh6_zip or not fh6_zip.exists():
            raise ValueError(f"FH6 geometry asked for, but {fh6_zip or 'the FH6 cars folder'} was not found")
        import fh6_geometry as g6
        reader = g6.FH6ContainerReader(fh6_zip)
        partner = {"lod0": [files[ck]] if ck in files else [], "cockpit": [files[l0]] if l0 in files else [], "main": [files[k] for k in (l0, ck) if k in files]}   # main: only for the plain swatches
        for kind, key in (("main", f"media/cars/{media}/{media}.carbin"), ("lod0", l0), ("cockpit", ck)):
            if key not in files:
                continue
            built, rep = g6.replace_geometry(files[key], reader, kind, seed, partner[kind]); seed += 1
            assert fc.build(fc.parse(built)) == built
            files[key] = built
            files[key.rsplit("/", 1)[0] + "/stripped_" + key.rsplit("/", 1)[1].lower()] = fc.build(fc.parse(built), stripped=True)
            log(f"[fh6] {kind}: FH6 geometry in {len(rep['filled']) + len(rep['from_stock'])} sections, "
                f"kept {rep['from_donor']}, {rep['template_surface_match']:.0%} of triangles textured like the template")
        used_fh6 = True
    # engine poking through the hood: also show it from the cockpit camera (FM4 mod left it out)
    if ck in files and l0 in files and not used_fh6:       # FH6 geometry already puts the engine in the hood
        cockpit, lod0 = fc.parse(files[ck]), fc.parse(files[l0])
        engines = cv.engine_through_hood(lod0, cockpit)
        if engines:
            keys = cv.KeyGen(seed); seed += 1
            added = []
            for s in cockpit.sections:
                if s.name.lower().startswith("hood"):
                    for e in engines:
                        n = cv.merge_into(cockpit, s.name, e, keys)
                        if n:
                            added.append(f"{e.name}->{s.name} ({n} sub-meshes)")
            built = fc.build(cockpit)
            assert fc.build(fc.parse(built)) == built
            files[ck] = built
            files[f"media/cars/{media}/stripped_{media.lower()}_cockpit.carbin"] = fc.build(cockpit, stripped=True)
            log(f"[cockpit] engine through the hood added to the in-car view: {', '.join(added)}")
    # FH1-only files
    if ref_donor and ref_donor.has_car("physicsdefinition.bin"):
        files[f"media/cars/{media}/physicsdefinition.bin"] = ref_donor.read_car("physicsdefinition.bin")
        log(f"[fh1-only] physicsdefinition.bin from {ref}")
    tex_names = {k.split("/")[-1].lower() for k in files}
    if "interior_emissive_lod0.xds" not in tex_names:
        tmpl = files.get(f"media/cars/{media}/interior_LOD0.xds")
        if tmpl:
            import fh1_port_textures as tx
            files[f"media/cars/{media}/interior_emissive_LOD0.xds"] = tx.solid_xds(tmpl, "black")
            log("[tex] interior_emissive_LOD0.xds: black (FM4 has no emissive interior map)")

    # wheels
    src_db = pkg.merge(media)
    con = srcmod.open_db(src_db)
    wmedia = con.execute("select w.MediaName from List_Wheels w join Data_Car c on c.StockWheelID=w.ID "
                         "where c.MediaName=? collate nocase", (media,)).fetchone()
    con.close()
    wmedia = wmedia[0] if wmedia else media
    for rel, data in pkg.wheel_files(wmedia).items():
        if rel.lower() == "versiondata.xml":
            continue
        if rel.lower().endswith(".carbin"):
            fh1 = cv.convert_carbin(data, seed=seed); seed += 1
            k = cv.fit_wheel_lod0(fh1)
            # FH1 draws the tyre at the database size around the rim as modelled, and its own wheel models match
            # their tyre data; FM4's don't always (Mosler: tyre 9% bigger than the model), leaving the rim small
            con = srcmod.open_db(src_db)
            row = con.execute("select FrontWheelDiameterIN, FrontTireWidthMM, FrontTireAspect, RearWheelDiameterIN, "
                              "RearTireWidthMM, RearTireAspect from Data_Car where MediaName=? collate nocase",
                              (media,)).fetchone()
            con.close()
            if row and all(row):
                # one model serves both axles and the game draws each axle's tyre at its database size around the
                # rim as modelled: fit to the bigger tyre, so no axle shows a gap between rim and tyre (the other
                # just gets a slightly thinner sidewall). A generic 15" close-up rim, as on FH1's own staggered
                # cars, is NOT rescaled for ours (tested on the Mosler: both rims came out tiny)
                tyre = max(d * 0.0254 / 2 + w * a / 100 / 1000 for d, w, a in (row[:3], row[3:]))
                s = cv.fit_wheel_to_tyre(fh1, tyre)
                if s != 1.0:
                    log(f"[wheel] model scaled x{s:.3f} to the bigger database tyre radius {tyre:.3f} m")
                k0 = cv.shrink_wheel_lod0(fh1, max(row[0], row[3]) * 0.0254 / 2)
                if k0 != 1.0:
                    log(f"[wheel] menu (LOD0) rim shrunk x{k0:.3f}: it was bigger than the race rim and the database rim size")
            files[f"media/wheels/{wmedia}/{wmedia}.carbin"] = fc.build(fh1)
            log(f"[wheel] {rel} -> {wmedia}.carbin ({len(fh1.sections)} section)"
                + (f", LOD0 rim scaled x{k:.2f} to match LOD1" if k != 1.0 else ""))
        else:
            files[f"media/wheels/{wmedia}/{rel.replace('wheel_lod0', 'wheel_LOD0').replace('buildnumber', 'BuildNumber')}"] = data

    # audio
    engine_rename, loose = {}, {}
    for kind, sub in (("_CMT.xml", "CarModelTuning"), ("_ET.xml", "Engines/EngineTuning")):
        con = srcmod.open_db(src_db)
        name = media if kind == "_CMT.xml" else (con.execute(
            "select e.MediaName from Data_Engine e join List_UpgradeEngine u on u.EngineID=e.EngineID "
            "join Data_Car c on c.Id=u.Ordinal where c.MediaName=? collate nocase and u.IsStock=1", (media,)).fetchone() or [media])[0]
        con.close()
        blob = pkg.find(f"{name}{kind}")
        if not blob:
            continue
        if kind == "_ET.xml":
            # FH1's own copy wins over ours; where it is the muted traffic-car version (Focus ST '06, Spark,
            # xD) the car was silent - give our engine its own audio name instead
            base_et = {n.lower(): n for n in base.audio_et.namelist()}.get(f"{name}{kind}".lower())
            if base_et and b"Traffic_" in xlzx.read_member(base.audio_et, base_et):
                engine_rename[name] = f"{name}_FM4"
                log(f"[audio] FH1 ships a muted traffic {name}{kind}: engine audio renamed {name}_FM4")
                name = f"{name}_FM4"
            add_engine_sounds(blob, pkg, base, files, loose)
            # (an electric car has no engine record; on its second load FH1 asks for "Attempt to access invalid
            # field or record_ET.xml". Shipping the car's ET under that name sent it to the grey NaN world instead
            # of the endless load - not done)
        if kind == "_ET.xml" and media in ("TES_RoadsterS_11", "NIS_Leaf_11"):
            # an electric car has no turbo or exhaust: no blow-off valve sound (user: "roadster makes backfire noise")
            blob = re.sub(rb'(blowoffL[123]Level=")\d+(")', rb'\g<1>0\g<2>', blob)
            # The pops are in the EXHAUST harmonic file the ET points at (FH1's NA_Exh_HT.xml has <Burble> with the wave bank
            # SequencePops_2.fsb: burbles="2" backfires="5"; all 1017 FH1 exhaust files have such a block, so it is zeroed, not
            # removed): ship a silent copy "EV_Exh_HT.xml" and point the car's ET at it.
            zht = base.zip("media/audio/cars/Engines/HarmonicTuning.zip")
            nht = {n.lower(): n for n in zht.namelist()}["na_exh_ht.xml"]
            ht = xlzx.read_member(zht, nht)
            burble = re.search(rb"<Burble>.*?</Burble>", ht, re.S).group(0)
            quiet = re.sub(rb'burbles="\d+" backfires="\d+"', b'burbles="0" backfires="0"', burble)
            quiet = re.sub(rb'(<ThreePointCurve x0="[^"]*" y0=")[^"]*(" x1="[^"]*" y1=")[^"]*(" x2="[^"]*" y2=")[^"]*(")',
                           rb'\g<1>0.000000\g<2>0.000000\g<3>0.000000\g<4>', quiet)
            quiet = re.sub(rb'(<Timer MinTime=")[^"]*(" MaxTime=")[^"]*(")', rb'\g<1>99999.000000\g<2>99999.000000\g<3>', quiet)
            files["media/audio/cars/Engines/HarmonicTuning/EV_Exh_HT.xml"] = ht.replace(burble, quiet)
            blob = blob.replace(b"NA_Exh_HT.xml", b"EV_Exh_HT.xml")
        files[f"media/audio/cars/{sub}/{name}{kind}"] = blob
    # database
    offer = offer_start
    while offer in used["offer"]:
        offer += 1
    used["offer"].add(offer); used["media"].add(media.lower())
    offer_id64 = int(f"4D5309C9{offer:04d}FFFF", 16)
    fm4_names = pkg.display_names(media) if hasattr(pkg, "display_names") else None
    if ref_donor and use_fh1_name:
        names = (ref_donor.row["DisplayName"], ref_donor.row["ModelShort"])
    elif fm4_names:     # FM4's own English name as plain text
        names = fm4_names
    else:   # plain text: the "XE" FH1 mod writes plain DisplayName text for 141 cars, so FH1 shows it
        pretty = re.sub(r"_\d\d$", "", media.split("_", 1)[-1])
        pretty = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", pretty)
        names = (pretty, pretty)
    db_blob, info = translate_db(src_db, base.gamedb, media, used, offer, offer_id64, names, fm4_base_db,
                                 ref_row=ref_donor.row if ref_donor and same_base else None, drag_to_race=drag_to_race,
                                 upgrade_slots=fh6_upgrade_slots(fh6_cars_dir, media))
    if flame_pitch is not None:
        k = f"media/cars/{media}/CarAttribs.xml"
        if k in files:
            xml = files[k].decode("utf-8", "replace")
            xml = re.sub(r'OverrideBackireDirection="\d"', 'OverrideBackireDirection="1"', xml)
            xml = re.sub(r'BackirePitch="[^"]*"', f'BackirePitch="{flame_pitch:.6f}"', xml)
            files[k] = xml.encode("utf-8")
            log(f"[exhaust] flame direction override: pitch {flame_pitch}")
    if engine_rename:                  # engine audio is looked up by Data_Engine.MediaName
        t = tempfile.NamedTemporaryFile(suffix=".slt", delete=False); t.write(db_blob); t.close()
        c = sqlite3.connect(t.name)
        for old, new in engine_rename.items():
            c.execute("update Data_Engine set MediaName=? where MediaName=? collate nocase", (new, old))
        c.commit(); c.close()
        db_blob = Path(t.name).read_bytes(); Path(t.name).unlink(missing_ok=True)
    log(f"[db] ids {info['ids']}")
    log(f"[db] rows {info['rows']}")
    # thumbnail
    thumb = pkg.find(f"Thumbnail_{info['ids']['old_car']}.xds")
    if thumb and struct.unpack_from(">I", thumb, 0)[0] & 0xF == 3:
        files[f"media/UI/Textures/Thumbnails/Thumbnail_{info['ids']['car']}.xds"] = thumb
        log("[ui] thumbnail from the FM4 package")
    # make logos FH1 doesn't ship (Renault): FM4's are byte-identical files, loaded from the DLC like the thumbnail
    for logo in make_logos_missing(db_blob, base):
        data = fm4_ui_texture(pkg, logo)
        if data:
            files[f"media/UI/Textures/{logo}"] = data
            log(f"[ui] make logo {logo} from FM4")

    # package (UDLC layout) -> Xenia folder + STFS LIVE file
    pkg_files = {f"Media/{offer}.puboffer": b" \r\n"}
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for name in sorted(files):
            zf.writestr(name, files[name])
    pkg_files[f"Media/DLCZips/{offer}_pri_99.zip"] = zbuf.getvalue()
    pkg_files[f"Media/DLCZips/{offer}_pri_99/Media/db/patch/{offer}00_merge.slt"] = db_blob
    for rel, data in loose.items():                    # sound banks sit loose next to the database (as UDLC/FM4 DLC)
        pkg_files[f"Media/DLCZips/{offer}_pri_99/{rel}"] = data
    pkg_files["Media/DLCZips/stringtables.xml"] = (
        b'<?xml version="1.0" ?> \r\n<stringtables> \r\n   <table Name="ContentOffers" /> \r\n'
        b'   <table Name="Data_Car" /> \r\n</stringtables> \r\n')
    pkg_name = f"4D5309C9{offer:08d}"
    out_dir.mkdir(parents=True, exist_ok=True)
    folder = out_dir / "xenia" / pkg_name
    for name, data in pkg_files.items():
        p = folder / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    stfs_path = None
    if make_stfs:                       # a single-car console file; packs build their own, so batches skip it
        stfs_path = stfs.build_stfs(pkg_files, out_dir / "console" / pkg_name,
                                    display_name=f"FH6 Port: {media}", description=f"{media} imported from FM4")
        r = stfs.STFSReader(stfs_path)
        errs = r.verify()
        same = r.files() == pkg_files
        r.close()
        log(f"[stfs] {stfs_path} verify {errs or 'OK'}, files identical {same}")
    report = {"media": media, "offer": offer, "package": pkg_name, "ids": info["ids"], "rows": info["rows"],
              "stfs": str(stfs_path), "xenia_folder": str(folder), "log": list(LOG)}
    (out_dir / f"import_report_{media}.json").write_text(json.dumps(report, indent=2, default=str))
    return report


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--fm4", required=True, help="FM4 car package: STFS file, extracted folder, or .zip containing one")
    ap.add_argument("--car", help="MediaName inside the package (default: first car)")
    ap.add_argument("--fh1-game", required=True, help="FH1 Games-on-Demand folder (â€¦/4D5309C9)")
    ap.add_argument("--content", help="FH1 content folder with installed DLC (â€¦/0000000000000000/4D5309C9)")
    ap.add_argument("--extra-package", action="append", default=[], help="other installed DLC files (e.g. UDLC) for ID checks")
    ap.add_argument("--out", required=True)
    ap.add_argument("--offer", type=int, default=3000)
    ap.add_argument("--fm4-gamedb", help="FM4 base gamedb.slt (to map FM4-only engine swaps onto FH1 engines)")
    ap.add_argument("--fh6-cars", help="FH6 media/cars folder (exhaust outlet positions for backfire flames)")
    ap.add_argument("--keep-drag-tires", action="store_true", help="keep FM4 stock drag radials")
    ap.add_argument("--flame-pitch", type=float, help="override backfire pitch (radians, like FH1's CarAttribs)")
    ap.add_argument("--fh6-geometry", action="store_true", help="use the car's geometry straight from the FH6 zip (needs --fh6-cars)")
    a = ap.parse_args()
    import_car(Path(a.fm4), a.car, Path(a.fh1_game), Path(a.out), content_dir=Path(a.content) if a.content else None,
               extra_packages=[Path(p) for p in a.extra_package], offer_start=a.offer,
               fm4_base_db=Path(a.fm4_gamedb) if a.fm4_gamedb else None,
               fh6_cars_dir=Path(a.fh6_cars) if a.fh6_cars else None, drag_to_race=not a.keep_drag_tires,
               flame_pitch=a.flame_pitch, fh6_geometry=a.fh6_geometry)


if __name__ == "__main__":
    main()



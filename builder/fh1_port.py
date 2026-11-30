#!/usr/bin/env python3
"""
fh1_port.py - port an FH6 car into Forza Horizon 1 as a uDLC-style DLC package.

    python fh1_port.py --fh6-zip "E:/XboxGames/Forza Horizon 6/Content/media/cars/NIS_370Z_10.zip"
                       --donor-zip "X:/.../00000002/<pkg>/Media/DLCZips/2500_pri_65.zip"
                       --donor-car NIS_370Z_10 --fh1-content "X:/Content/0000000000000000/4D5309C9"
                       --out ./port_out [--offer 3000]

What it produces (mirrors the installed uDLC packages):
    <out>/<PKG>/Media/<offer>.puboffer
    <out>/<PKG>/Media/DLCZips/<offer>_pri_65.zip     (stored entries)
    <out>/<PKG>/Media/DLCZips/stringtables.xml

Geometry comes from FH6 (all LODs, stock parts + upgrade variants, calipers/rotors).
From the FH1 donor car it reuses: carbin headers/section layout, wheels (FH6 has no tire mesh),
physics definition, CarAttribs/Shader XMLs, gauges, livery masks, audio tuning, display-name
strings and all DB physics rows (cloned under fresh IDs). Textures are replaced with neutral
fills of identical size/format so donor-specific details don't land on the new geometry.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import random
import re
import shutil
import sqlite3
import struct
import tempfile
import zipfile
from pathlib import Path

import numpy as np

import fh1_build as fb
import fh1_carbin as fc
import fh6_to_fh1 as f6
import xlzx

LOG: list[str] = []
LOG_HOOK = print          # the GUI replaces this to stream messages into its window


def log(msg):
    LOG_HOOK(msg)
    LOG.append(msg)


# ---------------------------------------------------------------------------
# donor access
# ---------------------------------------------------------------------------

class Donor:
    def __init__(self, zip_path: Path, car: str):
        self.zf = zipfile.ZipFile(zip_path)
        self.car = car
        self.names = self.zf.namelist()
        self.merge = next(n for n in self.names if n.startswith("media/db/patch/") and n.endswith(".slt"))

    def read(self, name):
        return xlzx.read_member(self.zf, name)

    def car_files(self):
        pre = f"media/cars/{self.car}/".lower()
        return [n for n in self.names if n.lower().startswith(pre) and not n.endswith("/")]

    def carbin(self, suffix=""):
        return fc.parse(self.read(f"media/cars/{self.car}/{self.car}{suffix}.carbin"))


# ---------------------------------------------------------------------------
# textures
# ---------------------------------------------------------------------------

def xds_info(data: bytes) -> dict:
    f = struct.unpack_from(">6I", data, 28)
    return {"fmt": f[1] & 0x3F, "endian": (f[1] >> 6) & 3,
            "w": (f[2] & 0x1FFF) + 1, "h": ((f[2] >> 13) & 0x1FFF) + 1}


def neutral_xds(data: bytes, name: str) -> bytes:
    """Same header, payload filled with one repeated block: white, black (emissive) or flat normal."""
    info = xds_info(data)
    low = name.lower()
    kind = "black" if "emissive" in low else "normal" if "_nrm" in low else "white"
    fmt = info["fmt"]
    c565 = {"white": 0xFFFF, "black": 0x0000, "normal": 0x841F}[kind]
    color = struct.pack("<HHI", c565, c565, 0)
    a = {"white": 0xFF, "black": 0xFF, "normal": 0x80}[kind]
    alpha = bytes([a, a]) + b"\x00" * 6
    if fmt in (18, 51):
        block = color
    elif fmt in (20, 53):
        block = alpha + color
    elif fmt in (19, 52):
        block = b"\xFF" * 8 + color
    elif fmt == 49:                                  # DXN: two BC4 halves
        v = 0x80 if kind == "normal" else 0xFF
        block = (bytes([v, v]) + b"\x00" * 6) * 2
    elif fmt in (58, 59):
        v = 0x00 if kind == "black" else 0xFF
        block = bytes([v, v]) + b"\x00" * 6
    elif fmt in (6, 50):
        block = {"white": b"\xFF\xFF\xFF\xFF", "black": b"\xFF\x00\x00\x00", "normal": b"\xFF\x80\x80\xFF"}[kind]
    else:
        log(f"[tex] {name}: unknown format {fmt}, keeping donor texture")
        return data
    if info["endian"] == 1:
        block = bytes(b for i in range(0, len(block), 2) for b in (block[i + 1], block[i]))
    elif info["endian"] == 2:
        block = b"".join(block[i:i + 4][::-1] for i in range(0, len(block), 4))
    n = len(data) - 52
    payload = (block * (n // len(block) + 1))[:n]
    return data[:52] + payload


# ---------------------------------------------------------------------------
# IDs
# ---------------------------------------------------------------------------

def scan_used_ids(content_dir: Path | None) -> dict:
    used = {"car": set(), "engine": set(), "drivetrain": set(), "wheel": set(), "offer": set(), "media": set()}
    if not content_dir:
        return used
    for z in (content_dir / "00000002").glob("*/Media/DLCZips/*_pri_65.zip"):
        used["offer"].add(int(z.name.split("_")[0]))
        try:
            zf = zipfile.ZipFile(z)
            m = next(n for n in zf.namelist() if n.startswith("media/db/patch/") and n.endswith(".slt"))
            with tempfile.NamedTemporaryFile(suffix=".slt", delete=False) as tf:
                tf.write(xlzx.read_member(zf, m))
            db = sqlite3.connect(tf.name)
            for (i, mn) in db.execute("select Id, MediaName from Data_Car"):
                used["car"].add(i); used["media"].add(mn.lower())
            used["engine"] |= {r[0] for r in db.execute("select EngineID from Data_Engine")}
            used["drivetrain"] |= {r[0] for r in db.execute("select DrivetrainID from Data_Drivetrain")}
            used["wheel"] |= {r[0] for r in db.execute("select ID from List_Wheels")}
            db.close(); os.unlink(tf.name)
        except Exception as e:                       # noqa: BLE001
            log(f"[ids] could not scan {z}: {e}")
    return used


def pick(start: int, used: set) -> int:
    v = start
    while v in used:
        v += 1
    return v


# ---------------------------------------------------------------------------
# database
# ---------------------------------------------------------------------------

SKIP_TABLES = {"EventParticipants", "Rewards_DriverLevelv3", "ContentOffers", "ContentOffersMapping"}


def clone_db(template: bytes, donor_car: int, ids: dict, media: str, donor_media: str, offer: int,
             offer_id64: int) -> bytes:
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "t.slt"
        p.write_bytes(template)
        db = sqlite3.connect(p)
        eng = db.execute("select EngineID from List_UpgradeEngine where Ordinal=? and IsStock=1", (donor_car,)).fetchone()[0]
        drv = db.execute("select DrivetrainID from List_UpgradeDrivetrain where Ordinal=? and IsStock=1", (donor_car,)).fetchone()[0]
        whl = db.execute("select StockWheelID from Data_Car where Id=?", (donor_car,)).fetchone()[0]
        new_car, new_eng, new_drv, new_whl = ids["car"], ids["engine"], ids["drivetrain"], ids["wheel"]
        log(f"[db] donor car {donor_car} engine {eng} drivetrain {drv} wheel {whl} -> "
            f"car {new_car} engine {new_eng} drivetrain {new_drv} wheel {new_whl}")

        def remap(table, col, v):
            if not isinstance(v, int):
                return v
            c = col.lower()
            if c in ("ordinal", "carid", "rewardcarid", "modelid") or (c in ("id",) and table in (
                    "Data_Car", "CarExceptions", "CameraOverrides", "CarTrackOffsets")):
                if v == donor_car:
                    return new_car
            if c == "engineid" and v == eng:
                return new_eng
            if c == "drivetrainid" and v == drv:
                return new_drv
            if (c == "stockwheelid" or (table == "List_Wheels" and c == "id")) and v == whl:
                return new_whl
            if "id" in c and v >= 1000:
                hi, lo = divmod(v, 1000)
                if hi == donor_car:
                    return new_car * 1000 + lo
                if hi == eng and (table.startswith("List_UpgradeEngine") and c == "id"
                                  or c.startswith("torquecurve")):
                    return new_eng * 1000 + lo
                if hi == drv and table.startswith("List_UpgradeDrivetrain") and c == "id":
                    return new_drv * 1000 + lo
            return v

        tables = [r[0] for r in db.execute("select name from sqlite_master where type='table'")]
        new_rows = {}
        for t in tables:
            cols = [c[1] for c in db.execute(f'pragma table_info("{t}")')]
            rows = db.execute(f'select * from "{t}"').fetchall()
            keep = []
            if t not in SKIP_TABLES:
                for r in rows:
                    nr = tuple(remap(t, c, v) for c, v in zip(cols, r))
                    if nr != r:
                        keep.append(list(nr))
            new_rows[t] = (cols, keep)
        for t in tables:
            db.execute(f'delete from "{t}"')
        for t, (cols, rows) in new_rows.items():
            for r in rows:
                d = dict(zip(cols, r))
                for k, v in d.items():
                    if isinstance(v, str) and donor_media.lower() in v.lower():
                        d[k] = re.sub(re.escape(donor_media), media, v, flags=re.I)
                    if k == "Thumbnail":
                        d[k] = f"game:\\Media\\UI\\Textures\\Thumbnails\\Thumbnail_{new_car}.xds"
                db.execute(f'insert into "{t}" ({",".join(chr(34) + c + chr(34) for c in d)}) '
                           f'values ({",".join("?" * len(d))})', list(d.values()))
        counts = {t: len(r) for t, (c, r) in new_rows.items() if r}
        log(f"[db] rows: {counts}")
        # content offer for the new package (pattern copied from uDLC)
        tpl = sqlite3.connect(":memory:")
        tdb = Path(td) / "orig.slt"; tdb.write_bytes(template)
        src = sqlite3.connect(tdb)
        oc = [c[1] for c in src.execute("pragma table_info(ContentOffers)")]
        orow = dict(zip(oc, src.execute("select * from ContentOffers").fetchone()))
        orow.update({"ID": f"{offer_id64:016x}", "OfferId": offer_id64, "PubOfferingID": offer})
        db.execute(f'insert into ContentOffers ({",".join(orow)}) values ({",".join("?" * len(orow))})',
                   list(orow.values()))
        db.execute("insert into ContentOffersMapping (Id, OfferId, ContentId, ContentType) values (?,?,?,1)",
                   (offer, offer_id64, new_car))
        src.close(); tpl.close()
        db.commit()
        db.execute("vacuum")
        db.close()
        return p.read_bytes()


# ---------------------------------------------------------------------------
# geometry
# ---------------------------------------------------------------------------

def build_body(fh6: f6.FH6ContainerReader, donor: Donor, keep=("wheel",)):
    main_d, lod0_d, cock_d = donor.carbin(), donor.carbin("_lod0"), donor.carbin("_cockpit")
    sh = fb.SHModel(lod0_d)
    variants = fh6.variant_parts()

    def pieces(bit, lod):
        ps = fb.pieces_from_fh6(fh6.read_car(bit), lod)
        have = {p.section for p in ps}
        extra = [p for p in fb.pieces_from_fh6(fh6.read_members(variants, bit), lod) if p.section not in have]
        return ps + extra

    main_p = []
    for lod, bit in zip(range(1, 6), (4, 8, 16, 32, 64)):
        main_p += pieces(bit, lod)
    lod0_p = pieces(2, 0)
    out = {}
    for name, donor_cb, ps, pool in (("", main_d, main_p, "lod"), ("_lod0", lod0_d, lod0_p, "lod0"),
                                    ("_cockpit", cock_d, [fb.Piece("a_pillar" if p.section == "body" else p.section,
                                                                   p.material, p.lod, p.pos, p.nrm, p.uv0, p.uv1, p.tris)
                                                          for p in lod0_p], "lod0")):
        cb, rep = fb.build_carbin(donor_cb, ps, pool, sh)
        for i, s in enumerate(cb.sections):          # sections we keep from the donor verbatim
            if s.name in keep:
                cb.sections[i] = donor_cb.sections[i]
        log(f"[carbin{name or '_main'}] filled {len(rep['filled'])}, empty {rep['empty']}")
        out[name] = cb
    return out, sh


def build_brakes(fh6: f6.FH6ContainerReader, donor: Donor, sh) -> dict:
    out = {}
    members = fh6.stock_parts(("brakes",))
    for corner in ("LF", "LR", "RF", "RR"):
        for kind in ("caliper", "rotor"):
            suffix = f"_{kind}{corner}_LOD0"
            try:
                donor_cb = donor.carbin(suffix)
            except KeyError:
                continue
            src = next((m for m in members if f"{kind}{corner}".lower() in m.lower()), None)
            if not src:
                continue
            sec = donor_cb.sections[0]
            ps = []
            meshes = fh6.read_meshes(src, 2)
            allp = np.vstack([m.positions for m in meshes])
            center = (allp.min(0) + allp.max(0)) / 2
            for m in meshes:
                pos, nrm, tris = fb.fh6_to_fh1_space(m.positions - center, m.normals, m.indices.astype(np.int64))
                pos = pos + np.array(sec.offset, np.float32)
                mat = m.name.split(":")[1].lower()
                fm = "caliper" if kind == "caliper" else ("hub" if re.search("paint|hub", mat) else "brake")
                ps.append(fb.Piece(sec.name, fm, 0, pos, nrm, m.uvs, m.uvs, tris))
            cb, _ = fb.build_carbin(donor_cb, ps, "lod0", sh)
            out[suffix] = cb
    log(f"[brakes] built {sorted(out)}")
    return out


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def same_length_name(donor: str, used_media: set) -> str:
    """Donor name with its last two characters swapped for a free tag (F6, F7, ... Z9)."""
    stem = donor[: max(len(donor) - 2, 1)]
    for a_ in "FGHJKLMNPQRSTUVWXYZ":
        for b_ in "6789012345":
            cand = (stem + a_ + b_)[: len(donor)]
            if cand.lower() not in used_media and cand.lower() != donor.lower():
                return cand
    raise ValueError("no free MediaName")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--fh6-zip", required=True)
    ap.add_argument("--donor-zip", required=True, help="an FH1 DLC zip containing the donor car (e.g. uDLC 2500_pri_65.zip)")
    ap.add_argument("--donor-car", required=True, help="donor MediaName inside that zip, e.g. NIS_370Z_10")
    ap.add_argument("--fh1-content", help="FH1 content dir (…/4D5309C9) to avoid ID collisions with installed DLC")
    ap.add_argument("--out", required=True)
    ap.add_argument("--offer", type=int, default=3000)
    ap.add_argument("--media-name", help="new MediaName (must be same length as donor's)")
    ap.add_argument("--keep-donor-textures", action="store_true")
    a = ap.parse_args()
    run_port(a.fh6_zip, a.donor_zip, a.donor_car, a.fh1_content, a.out, a.offer, a.media_name,
             a.keep_donor_textures)


def run_port(fh6_zip, donor_zip, donor_car, fh1_content, out_dir, offer_start=3000, media_name=None,
             keep_donor_textures=False, extra_used=None) -> Path:
    """Port one car; returns the package folder. Raises ValueError on bad input."""
    LOG.clear()
    a = argparse.Namespace(fh6_zip=fh6_zip, donor_zip=donor_zip, donor_car=donor_car, offer=offer_start,
                           keep_donor_textures=keep_donor_textures)
    out = Path(out_dir); out.mkdir(parents=True, exist_ok=True)
    fh6 = f6.FH6ContainerReader(Path(a.fh6_zip))
    donor = Donor(Path(a.donor_zip), a.donor_car)
    used = scan_used_ids(Path(fh1_content) if fh1_content else None)
    for k, v in (extra_used or {}).items():          # packages already built this session
        used[k] |= set(v)
    media = media_name or same_length_name(a.donor_car, used["media"])
    if len(media) != len(a.donor_car):
        raise ValueError("MediaName must have the same length as the donor MediaName")
    if media.lower() in used["media"]:
        raise ValueError(f"MediaName {media} already used by an installed DLC")
    offer = pick(a.offer, used["offer"])
    ids = {"car": pick(3000, used["car"]), "engine": pick(3000, used["engine"]),
           "drivetrain": pick(3000, used["drivetrain"]), "wheel": pick(30000, used["wheel"])}
    rng = random.Random(offer)
    offer_id64 = (0x4D5309C9 << 32) | (0x6F72 << 16) | (rng.randrange(0x1000) << 4)
    log(f"[port] {fh6.zip_path.stem} -> media {media}, offer {offer}, ids {ids}")

    files: dict[str, bytes] = {}
    dm = donor.car
    # 1. carbins
    body, sh = build_body(fh6, donor)
    for suffix, cb in body.items():
        files[f"media/cars/{media}/{media}{suffix}.carbin"] = fc.build(cb)
        files[f"media/cars/{media}/stripped_{media.lower()}{suffix}.carbin"] = fc.build(cb, stripped=True)
    for suffix, cb in build_brakes(fh6, donor, sh).items():
        files[f"media/cars/{media}/{media}{suffix}.carbin"] = fc.build(cb)
        files[f"media/cars/{media}/stripped_{media.lower()}{suffix.lower()}.carbin"] = fc.build(cb, stripped=True)
    # 2. everything else in the donor car folder (renamed), textures neutralised
    for n in donor.car_files():
        rel = n.split("/", 3)[3]
        rel_new = re.sub(re.escape(dm), media, rel, flags=re.I)
        dst = f"media/cars/{media}/{rel_new}"
        if dst in files or rel.lower().endswith(".carbin"):
            continue
        data = donor.read(n)
        if rel.lower().endswith(".xds") and "digitalgauge" not in rel.lower() and not a.keep_donor_textures:
            data = neutral_xds(data, rel)
        elif rel.lower().endswith((".xml", ".txt", ".fbf", ".bsg", ".bgf")):
            data = re.sub(re.escape(dm).encode(), media.encode(), data, flags=re.I)
        files[dst] = data
    # 3. wheels (donor; FH6 rims are unit-normalised and have no tire)
    for n in donor.names:
        if n.lower().startswith(f"media/wheels/{dm.lower()}/") and not n.endswith("/"):
            rel = n.split("/", 3)[3]
            files[f"media/wheels/{media}/{re.sub(re.escape(dm), media, rel, flags=re.I)}"] = donor.read(n)
    # 4. audio tuning XMLs named after the donor
    for n in donor.names:
        if n.startswith("media/audio/") and dm.lower() in n.lower():
            files[re.sub(re.escape(dm), media, n, flags=re.I)] = donor.read(n)
    # 5. database
    donor_id = None
    tmpl = donor.read(donor.merge)
    with tempfile.NamedTemporaryFile(suffix=".slt", delete=False) as tf:
        tf.write(tmpl)
    con = sqlite3.connect(tf.name)
    donor_id = con.execute("select Id from Data_Car where MediaName=?", (dm,)).fetchone()[0]
    con.close(); os.unlink(tf.name)
    files[f"media/db/patch/{offer}000_merge.slt"] = clone_db(tmpl, donor_id, ids, media, dm, offer, offer_id64)
    thumb = f"media/UI/Textures/Thumbnails/Thumbnail_{donor_id}.xds"
    if thumb in donor.names:
        files[f"media/UI/Textures/Thumbnails/Thumbnail_{ids['car']}.xds"] = donor.read(thumb)
    # 6. package
    pkg = out / (f"{rng.getrandbits(160):040X}4D")
    dz = pkg / "Media" / "DLCZips"
    dz.mkdir(parents=True, exist_ok=True)
    (pkg / "Media" / f"{offer}.puboffer").write_bytes(b" \r\n")
    st = donor.zf.filename.replace("\\", "/").rsplit("/", 1)[0] + "/stringtables.xml"
    if os.path.exists(st):
        shutil.copy(st, dz / "stringtables.xml")
    with zipfile.ZipFile(dz / f"{offer}_pri_65.zip", "w", zipfile.ZIP_STORED) as zf:
        for name in sorted(files):
            zf.writestr(name, files[name])
    total = sum(len(v) for v in files.values())
    log(f"[pkg] {pkg.name}: {len(files)} files, {total / 1e6:.1f} MB")
    info = {"fh6_car": fh6.zip_path.stem, "donor": dm, "media": media, "offer": offer, "ids": ids,
            "package": pkg.name, "log": list(LOG)}
    (out / f"port_report_{fh6.zip_path.stem}.json").write_text(json.dumps(info, indent=2))
    (pkg / "port_info.json").write_text(json.dumps(info, indent=2))
    return pkg


if __name__ == "__main__":
    main()

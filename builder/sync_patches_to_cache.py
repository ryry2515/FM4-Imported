"""sync_patches_to_cache.py - copy the files that release_patches.py changed in the combined Xenia package back into every car's cached package.

The console (STFS) parts are cut from the per-car cache (fh1_pack --split-console), the Xenia package is patched after the build, so without this
step the console release would not contain the fixes. Members keep their original order (an append-to-the-end rewrite crashed the game); a member the
patch ADDED goes right after the member that precedes it in the patched archive.

    python sync_patches_to_cache.py PATCHED_PACKAGE CAR_CACHE_DIR [--dry-run]

PATCHED_PACKAGE: the folder holding Media/DLCZips (already patched). CAR_CACHE_DIR: out/car_cache (<car>/pkg/Media/DLCZips/*.zip).
Afterwards every member of every cached car archive is checked against the patched package (same CRC).
"""
from __future__ import annotations

import argparse
import re
import shutil
import sys
import zipfile
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


def cache_zip(car_dir: Path) -> Path | None:
    z = sorted((car_dir / "pkg" / "Media" / "DLCZips").glob("*.zip"))
    return z[0] if z else None


def main(package: Path, cache: Path, dry: bool, baseline: Path | None = None):
    import veyron_panels as vp
    # 1. what each cached car archive holds
    cars = {}
    owners = defaultdict(set)             # member name -> cars whose cache archive has it
    for d in sorted(p for p in cache.iterdir() if p.is_dir()):
        z = cache_zip(d)
        if not z:
            continue
        with zipfile.ZipFile(z) as zf:
            infos = {i.filename: i.CRC for i in zf.infolist()}
        cars[d.name] = (z, infos)
        for n in infos:
            owners[n].add(d.name)
    print(f"{len(cars)} cached cars", flush=True)
    # 1b. cars the pack builder renames (fh1_pack.RENAMES, e.g. NIS_Leaf_11 -> NIS_LeafFM_11): their files sit under the new folder name in the patched package.
    #     With the UNPATCHED build as the baseline, only the members the patch tools changed are copied back (the rest differs just by the builder's own renaming).
    import fh1_pack
    base_crc = {}
    if baseline:
        for zp in (baseline / "Media" / "DLCZips").glob("*.zip"):
            with zipfile.ZipFile(zp) as zf:
                base_crc.update({i.filename: i.CRC for i in zf.infolist()})
    alias = {new.lower(): old for old_l, new in fh1_pack.RENAMES.items() for old in cars if old.lower() == old_l}
    # UDLC cars get their own file names too (fh1_pack: fm_name(), e.g. ACU_IntegraR_01 -> ACU_IntegraRFM_01); the cache keeps the original name
    fm_alias = {fh1_pack.fm_name(c).lower(): c for c in cars if fh1_pack.fm_name(c).lower() not in alias and fh1_pack.fm_name(c).lower() not in {x.lower() for x in cars}}
    # Members the PACK itself rewrites from the cache (engine volume x ENGINE_VOLUME_SCALE, thumbnails xds -> tga) must never be copied back:
    # the cache holds the unscaled original and the pack scales it again, which doubled every engine's volume once (16 Nov 2026).
    derived = lambda name: bool(fh1_pack.CMT_XML.search(name) or re.search(r"(?i)/thumbnails/thumbnail_\d+\.(xds|tga)$", name))
    # 2. walk the patched archives
    updates = defaultdict(dict)           # car -> {member: bytes}
    extra = defaultdict(dict)             # car -> {new member: (anchor, bytes)}
    unowned = []
    for zp in sorted((package / "Media" / "DLCZips").glob("*.zip")):
        with zipfile.ZipFile(zp) as zf:
            prev = {}                     # car -> last member of that car seen so far (anchor for added files)
            for zi in zf.infolist():
                n = zi.filename
                if n in owners:
                    for car in owners[n]:
                        if cars[car][1][n] != zi.CRC and not derived(n):
                            updates[car][n] = zf.read(n)
                        prev[car] = n
                    continue
                m = re.match(r"(?i)media/cars/([^/]+)/", n)
                folder = m.group(1).lower() if m else ""
                if folder in alias or folder in fm_alias:                   # a renamed car: map the file back to the cached name
                    old = alias.get(folder) or fm_alias[folder]
                    new_name = fh1_pack.RENAMES.get(old.lower()) or fh1_pack.fm_name(old)          # e.g. NIS_LeafFM_11
                    old_name = re.sub(re.escape(new_name), lambda mm: old.lower() if mm.group(0).islower() else old.upper() if mm.group(0).isupper() else old, n, flags=re.I)
                    if derived(n) or derived(old_name):
                        continue
                    if old_name in cars[old][1]:
                        # with a baseline: only what the patch tools changed; without: every member whose bytes differ from the cache (the pack copies these raw)
                        if (baseline and base_crc.get(n) != zi.CRC) or (not baseline and cars[old][1][old_name] != zi.CRC):
                            updates[old][old_name] = zf.read(n)
                        prev[old] = old_name
                    elif baseline and n not in base_crc:
                        extra[old][old_name] = (prev.get(old, next(iter(cars[old][1]))), zf.read(n))
                    elif not baseline and old_name not in cars[old][1] and prev.get(old):
                        extra[old][old_name] = (prev[old], zf.read(n))
                    continue
                car = next((c for c in cars if m and c.lower() == m.group(1).lower()), None)
                if car and car in prev:
                    extra[car][n] = (prev[car], zf.read(n))          # anchored to the last ORIGINAL member before it (the archive writer only knows those)
                else:
                    unowned.append(n)
    # members that exist in a cache archive but are gone from the patched package would be a patch removing files: report them
    patched_names = set()
    for zp in (package / "Media" / "DLCZips").glob("*.zip"):
        with zipfile.ZipFile(zp) as zf:
            patched_names.update(zf.namelist())
    missing = [(c, n) for c, (_, infos) in cars.items() for n in infos if n not in patched_names]
    print(f"changed members: {sum(len(v) for v in updates.values())} in {len(updates)} cars; added members: {sum(len(v) for v in extra.values())} in {len(extra)} cars", flush=True)
    if len(updates) <= 12 and len(extra) <= 12:
        print("  changed cars:", {c: list(v)[:2] for c, v in updates.items()}, "\n  added cars:", {c: list(v)[:2] for c, v in extra.items()}, flush=True)
    print(f"patched members no cached car owns: {len(unowned)}; cached members missing from the patched package: {len(missing)}", flush=True)
    if unowned[:5]:
        print("  e.g. unowned:", unowned[:5])
    if missing[:5]:
        print("  e.g. missing:", missing[:5])
    if dry:
        return
    tmp = cache.parent / "sync_tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()
    for car in sorted(set(updates) | set(extra)):
        src = cars[car][0]
        dst = tmp / (car + ".zip")
        vp.write_archive(src, dst, updates.get(car, {}), extra.get(car, {}))
        shutil.move(str(dst), str(src))
    shutil.rmtree(tmp, ignore_errors=True)
    # 2b. the one database change the patches make: Combo_Colors.BaseTexture (veyron_swatches points each swatch at its own texture)
    import sqlite3
    pdb = sqlite3.connect(f"{next((package / 'Media' / 'DLCZips').glob('*_pri_99/Media/db/patch/*.slt')).resolve().as_uri()}?mode=ro", uri=True)
    changed_rows = 0
    for d in sorted(p for p in cache.iterdir() if p.is_dir()):
        slt = next((d / "pkg").glob("Media/DLCZips/*_pri_99/Media/db/patch/*.slt"), None)
        if not slt:
            continue
        con = sqlite3.connect(slt)
        row = con.execute("select Id from Data_Car limit 1").fetchone()
        if row:
            for seq, tex in pdb.execute("select Sequence, BaseTexture from Combo_Colors where Ordinal=?", (row[0],)).fetchall():
                changed_rows += con.execute("update Combo_Colors set BaseTexture=? where Ordinal=? and Sequence=? and BaseTexture is not ?", (tex, row[0], seq, tex)).rowcount
            con.commit()
        con.close()
    pdb.close()
    print("Combo_Colors rows updated in the cache:", changed_rows, flush=True)
    # 3. verify: every member of every cached archive equals the patched package's
    crc = {}
    for zp in (package / "Media" / "DLCZips").glob("*.zip"):
        with zipfile.ZipFile(zp) as zf:
            for i in zf.infolist():
                crc[i.filename] = i.CRC
    bad = 0
    for car, (z, _) in cars.items():
        with zipfile.ZipFile(z) as zf:
            for i in zf.infolist():
                if i.filename in crc and crc[i.filename] != i.CRC and not derived(i.filename):
                    bad += 1
    print("verification: cached members that still differ from the patched package:", bad, flush=True)
    if bad:
        raise SystemExit("sync incomplete")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("package", type=Path)
    ap.add_argument("cache", type=Path)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--baseline", type=Path, help="the UNPATCHED package folder of the same build (needed for the renamed cars)")
    a = ap.parse_args()
    main(a.package, a.cache, a.dry_run, a.baseline)

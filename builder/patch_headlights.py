"""Stage selected cars' lighting changes without reconverting the full DLC.

python patch_headlights.py PACKAGE_FOLDER NEW_OUTPUT_FOLDER --cars BMW_M5_09
Only archives containing changed files are copied. Originals remain untouched.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import zipfile
from pathlib import Path

import fh1_carbin as fc
import fm4_import as importer
import fm4_to_fh1 as cv
import drl_geometry
import fh1_sources as sources


def stage(package: Path, destination: Path, cars: list[str] | None):
    if destination.exists():
        raise ValueError("Output folder must be new")
    dz = package / "Media/DLCZips"
    db = sqlite3.connect(f"{next(dz.glob('*_pri_99/Media/db/patch/*.slt')).resolve().as_uri()}?mode=ro", uri=True)
    wanted = {c.lower() for c in cars} if cars else {
        row[0].lower() for row in db.execute("select MediaName from Data_Car")}
    found = set()
    report = {}
    base = sources.open_fh1_game(Path(__file__).resolve().parent.parent / "inputs/4D5309C9")
    destination.mkdir(parents=True)
    for path in sorted(dz.glob("*.zip")):
        with zipfile.ZipFile(path) as archive:
            names = {n.lower(): n for n in archive.namelist()}
            if len(names) != len(archive.namelist()):
                raise ValueError(f"Case-insensitive duplicate paths in {path.name}; repair those first")
            updates = {}
            for car in wanted:
                prefix = f"media/cars/{car}/"
                key = prefix + car + ".carbin"
                if key not in names:
                    continue
                media = names[key].split("/")[2]
                row = db.execute("select Id, Year from Data_Car where MediaName=? collate nocase", (media,)).fetchone()
                if row is None:
                    raise ValueError(f"No database row for {media}")
                parts = {r[0]: r[1:] for r in db.execute(
                    "select PartId, PartPosX, PartPosY, PartPosZ from CarPartPositions where Ordinal=? and PartId between 0 and 3", (row[0],))}
                main = archive.read(names[key])
                lights, count = cv.lights_of(main)
                lod0 = archive.read(names[prefix + car + "_lod0.carbin"])
                native_drl = drl_geometry.match_reference(lod0, media, base)
                lights2, moved = importer.lights_to_lenses(lights, count, lod0, year=row[1], parts=parts)
                model = fc.parse(main)
                model.header = model.header[:0x158] + lights2 + model.header[0x158 + len(lights):]
                main = fc.build(model)
                rings = 0
                drl_faces = 0
                for suffix, data in ((".carbin", main), ("_lod0.carbin", lod0)):
                    data, n = importer.add_angel_eye_drls(data, media)
                    data, faces = drl_geometry.apply(data, native_drl)
                    drl_faces += faces
                    rings += n
                    filename = names[prefix + car + suffix]
                    updates[filename] = data
                    stripped = prefix + "stripped_" + car + suffix
                    updates[names[stripped]] = fc.build(fc.parse(data), stripped=True)
                    check = fc.parse(data)
                    assert fc.build(check) == data
                    _, arrays, _ = cv.draw_lists(check.header)
                    assert all(e >> 16 < len(check.sections) and
                               (e & 65535) < len(check.sections[e >> 16].subs) for a in arrays for e in a)
                bulbs = importer._headlight_bulbs(lod0)
                report[media] = {"archive": path.name, "emitters": moved,
                                 "bulb_sides_found": len(bulbs),
                                 "drl_rings_across_lods": rings,
                                 "native_drl_faces": drl_faces,
                                 "drl_status": ("mapped angel-eye geometry" if rings else
                                                f"matched native {native_drl[0]}" if drl_faces else "not mapped")}
                found.add(car)
            if updates:
                _write_archive(path, destination / path.name, updates)
    db.close()
    if found != wanted:
        raise ValueError(f"Cars not found: {sorted(wanted - found)}")
    (destination / "lighting_report.json").write_text(json.dumps(report, indent=2))
    (destination / "COMPLETE.txt").write_text(f"{len(report)} cars processed; archive CRC checks passed.\n")
    print(f"{len(report)} cars processed. Report: {destination / 'lighting_report.json'}", flush=True)


def _write_archive(source: Path, target: Path, updates: dict[str, bytes]):
    shutil.copy2(source, target)
    with zipfile.ZipFile(target, "a", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        archive.filelist = [e for e in archive.filelist if e.filename not in updates]
        archive.NameToInfo = {e.filename: e for e in archive.filelist}
        archive._didModify = True
        for name, data in updates.items():
            archive.writestr(name, data)
    with zipfile.ZipFile(target) as archive:
        assert len(archive.namelist()) == len({n.lower() for n in archive.namelist()})
        bad = archive.testzip()
        if bad:
            raise ValueError(f"CRC verification failed: {bad}")
    print(f"CRC verified: {target}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("destination", type=Path)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--cars", help="Comma-separated MediaNames")
    group.add_argument("--all", action="store_true", help="Process every car in the DLC database")
    args = parser.parse_args()
    stage(args.package, args.destination, args.cars.split(",") if args.cars else None)

"""Shrink the menu (LOD0) rims that are bigger than the race rim and the database rim size, in a built pack.

python wheel_menu_fix.py PACKAGE_FOLDER NEW_OUTPUT_FOLDER
Only archives with a changed wheel are rewritten (every member kept in its original order); originals untouched.
The same rule runs in the builder (fm4_to_fh1.shrink_wheel_lod0), so a fresh build needs no patch.
"""
from __future__ import annotations

import argparse
import re
import sqlite3
import zipfile
from pathlib import Path

import fh1_carbin as fc
import fm4_to_fh1 as cv
import veyron_panels as vp


def main(package: Path, destination: Path):
    if destination.exists():
        raise SystemExit(f"{destination} exists")
    dz = package / "Media/DLCZips"
    db = sqlite3.connect(f"{next(dz.glob('*_pri_99/Media/db/patch/*.slt')).resolve().as_uri()}?mode=ro", uri=True)
    rim = {}
    for wheel, front, rear in db.execute("select w.MediaName, c.FrontWheelDiameterIN, c.RearWheelDiameterIN from Data_Car c "
                                         "join List_Wheels w on w.ID=c.StockWheelID"):
        if front and rear:
            rim[wheel.lower()] = max(rim.get(wheel.lower(), 0), max(front, rear) * 0.0254 / 2)
    destination.mkdir(parents=True)
    total = 0
    for path in sorted(dz.glob("*.zip")):
        updates, lines = {}, []
        with zipfile.ZipFile(path) as zf:
            for n in zf.namelist():
                m = re.match(r"media/wheels/([^/]+)/\1\.carbin$", n, re.I)
                if not m or m.group(1).lower() not in rim:
                    continue
                car = fc.parse(zf.read(n))
                k = cv.shrink_wheel_lod0(car, rim[m.group(1).lower()])
                if k != 1.0:
                    updates[n] = fc.build(car)
                    lines.append(f"  {m.group(1)}: menu rim x{k:.3f}")
        if updates:
            vp.write_archive(path, destination / path.name, updates, None)
            print(path.name, len(updates), "wheels changed", flush=True)
            print("\n".join(lines), flush=True)
            total += len(updates)
    print("total wheels changed:", total)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("package", type=Path)
    ap.add_argument("destination", type=Path)
    a = ap.parse_args()
    main(a.package, a.destination)

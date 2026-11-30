"""Put each car's driver hands on its steering wheel, in a built pack.

FH1's own cars keep CarAttribs.xml DriverHandsOffset = (steering wheel model centre) + (0, -0.397, +0.424) (std 1-2 cm over
158 cars; the cockpit carbin's steering section gives the centre). About 20 FM4 cars arrive with that offset 0,0,0 (hands
at the car's origin) or on the wrong side (SC430, Mercedes C-Class); this recomputes it from their own wheel.

python hands_fix.py PACKAGE_FOLDER NEW_OUTPUT_FOLDER [--tol 0.08] [--only CAR,CAR]
Only archives with a changed car are rewritten (members kept in order). Originals untouched.
"""
from __future__ import annotations

import argparse
import re
import zipfile
from pathlib import Path

import numpy as np

import fh1_carbin as fc
import fm4_to_fh1 as cv
import veyron_panels as vp

SHIFT = np.array([0.0, -0.397, 0.424])       # FH1 median of (DriverHandsOffset - wheel centre), std 0.004/0.015/0.013
OFFSET_RE = re.compile(r'(DriverHandsOffset value\.x=")([-\d.]+)(" value\.y=")([-\d.]+)(" value\.z=")([-\d.]+)(")')


def wheel_centre(cockpit: bytes):
    car = fc.parse(cockpit)
    for sec in car.sections:
        if re.search("steer", sec.name, re.I) and sec.lod0.count:
            return cv._world(sec, sec.lod0).mean(0)
    return None


def fix_attribs(xml: str, cockpit: bytes, tol: float):
    m = OFFSET_RE.search(xml)
    centre = wheel_centre(cockpit)
    if not m or centre is None:
        return None
    cur = np.array([float(m.group(2)), float(m.group(4)), float(m.group(6))])
    want = centre + SHIFT
    err = float(np.abs(cur - want).max())
    if err <= tol:
        return None
    new = xml[:m.start()] + (f'{m.group(1)}{want[0]:.6f}{m.group(3)}{want[1]:.6f}{m.group(5)}{want[2]:.6f}{m.group(7)}') + xml[m.end():]
    return new, cur, want, err


def main(package: Path, destination: Path, tol: float, only: set[str] | None):
    if destination.exists():
        raise SystemExit(f"{destination} exists")
    destination.mkdir(parents=True)
    total = 0
    for path in sorted((package / "Media/DLCZips").glob("*.zip")):
        updates, lines = {}, []
        with zipfile.ZipFile(path) as zf:
            names = {n.lower(): n for n in zf.namelist()}
            for n in zf.namelist():
                m = re.match(r"media/cars/([^/]+)/CarAttribs\.xml$", n, re.I)
                if not m or (only and m.group(1).lower() not in only):
                    continue
                car = m.group(1)
                ck = names.get(f"media/cars/{car}/{car}_cockpit.carbin".lower())
                if not ck:
                    continue
                res = fix_attribs(zf.read(n).decode("latin-1"), zf.read(ck), tol)
                if res:
                    updates[n] = res[0].encode("latin-1")
                    lines.append(f"  {car:<30} off by {res[3]:.2f} m: {np.round(res[1], 3).tolist()} -> {np.round(res[2], 3).tolist()}")
        if updates:
            vp.write_archive(path, destination / path.name, updates, None)
            print(path.name, len(updates), "cars", flush=True)
            print("\n".join(lines), flush=True)
            total += len(updates)
    print("cars changed:", total)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("package", type=Path)
    ap.add_argument("destination", type=Path)
    ap.add_argument("--tol", type=float, default=0.08)
    ap.add_argument("--only", default="")
    a = ap.parse_args()
    main(a.package, a.destination, a.tol, {c.lower() for c in a.only.split(",") if c} or None)

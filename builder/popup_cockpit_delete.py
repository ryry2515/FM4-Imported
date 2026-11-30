"""Delete a pop-up car's cockpit-file headlight lids (interior cam + photo mode).

FH1 draws the `_cockpit` file's `headlight?down` / `headlight?up` sections BY NAME (draw lists are ignored, like the Focus exhaust), so the
importer's rotated pod copies there show up angled wrong in the interior cam and fight the close-up lid in photo mode. For cars whose body
mesh already covers the lid area (the 944, Pantera '71, Starion '88, Corvette ZR1 '70, M1 Design '81, Esprit Turbo '80; tester 28 Nov 2026
on the 944: "the extra bit is gone"), every sub of those sections is emptied (one degenerate triangle): nothing is drawn, the hood shows.
Do NOT use this for cars whose body has a cut-out under the lid (it would leave a hole): popup_cockpit_from_driving.py handles those.

    python popup_cockpit_delete.py PACKAGE_FOLDER NEW_OUTPUT_FOLDER --cars por_944turbo_89,det_pantera_71
"""
from __future__ import annotations

import argparse
import re
import sys
import zipfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fh1_carbin as fc
import popup_plate as ppl
import veyron_panels as vp


def process(zf, names, car: str):
    key = f"media/cars/{car}/{car}_cockpit.carbin"
    if key not in names:
        return None, "no _cockpit file"
    ck = fc.parse(zf.read(names[key]))
    tris = 0
    for s in ck.sections:
        if re.fullmatch(r"headlight[lr](up|down)", s.name, re.I):
            for sub in s.subs:
                tris += len(vp._triangles(sub))
                ppl.set_triangles(sub, np.zeros(3, dtype=np.int64))
    if not tris:
        return None, "no headlight sections in the cockpit file"
    data = fc.build(ck)
    back = fc.parse(data)
    updates = {names[key]: data}
    st = f"media/cars/{car}/stripped_{car}_cockpit.carbin"
    if st in names:
        updates[names[st]] = fc.build(back, stripped=True)
    return updates, f"{tris} cockpit lid triangles deleted"


def main(package: Path, dest: Path, cars: list[str]):
    dest.mkdir(parents=True, exist_ok=True)
    wanted = {c.lower() for c in cars}
    for path in sorted((package / "Media/DLCZips").glob("*.zip")):
        updates = {}
        with zipfile.ZipFile(path) as zf:
            names = {n.lower(): n for n in zf.namelist()}
            for k in sorted(names):
                mm = re.fullmatch(r"media/cars/([^/]+)/\1\.carbin", k)
                if not mm or mm.group(1) not in wanted:
                    continue
                up, rep = process(zf, names, mm.group(1))
                print(f"{mm.group(1):28} {rep}", flush=True)
                if up:
                    updates.update(up)
        if updates:
            vp.write_archive(path, dest / path.name, updates, None)
            print("written", path.name, flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("package", type=Path)
    ap.add_argument("destination", type=Path)
    ap.add_argument("--cars", required=True)
    a = ap.parse_args()
    main(a.package, a.destination, [c for c in a.cars.split(",") if c])

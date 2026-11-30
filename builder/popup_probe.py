"""TEMPORARY TEST (1 Nov 2026): which drawn copy of a pop-up pod causes the 'thick piece' the user sees on the Corvette Z06 '02?

Every pop-up car's pod exists up to three times: main model 'headlight?up' (static open) + 'headlight?down' (closed copy, hinge-animated),
and the cockpit file's 'headlight?down' lids. This only edits DRAW LISTS (no geometry), on the Z06 '02:
  both sides : cockpit lids are not drawn
  right side : the main model's closed 'down' copy is not drawn either
The user compares the left and right pod in one screenshot (photo mode and driving):
  both good -> the cockpit lids overlapped the open pod      left bad, right good -> the main model's 'down' copy overlaps it
  both bad  -> neither: the open pod itself (LOD0 / LOD1 'up') or something else
Undo: copy Outputs\\probe_backup\\3060_pri_99.zip back over the installed archive (Xenia closed).

python popup_probe.py PACKAGE_FOLDER NEW_OUTPUT_FOLDER
"""
from __future__ import annotations

import argparse
import re
import zipfile
from pathlib import Path

import fh1_carbin as fc
import fm4_to_fh1 as cv
import veyron_panels as vp

CAR = "che_corvettez06_02"


def hide(data: bytes, hide_names: set[str]) -> tuple[bytes, int]:
    car = fc.parse(data)
    idx = {i for i, s in enumerate(car.sections) if s.name.lower() in hide_names}
    _, arrays, _ = cv.draw_lists(car.header)
    removed = sum(1 for a in arrays for e in a if (e >> 16) in idx)
    car.header = cv.set_draw_lists(car.header, [[e for e in a if (e >> 16) not in idx] for a in arrays])
    out = fc.build(car)
    fc.parse(out)
    return out, removed


def main(package: Path, destination: Path):
    if destination.exists():
        raise SystemExit(f"{destination} exists")
    destination.mkdir(parents=True)
    for path in sorted((package / "Media/DLCZips").glob("*.zip")):
        with zipfile.ZipFile(path) as zf:
            names = {n.lower(): n for n in zf.namelist()}
            main_key, ck_key = f"media/cars/{CAR}/{CAR}.carbin", f"media/cars/{CAR}/{CAR}_cockpit.carbin"
            if main_key not in names:
                continue
            updates = {}
            for key, hidden in ((main_key, {"headlightrdown"}), (ck_key, {"headlightldown", "headlightrdown"})):
                new, n = hide(zf.read(names[key]), hidden)
                updates[names[key]] = new
                s = f"media/cars/{CAR}/stripped_{key.rsplit('/', 1)[-1]}"
                if s in names:
                    updates[names[s]] = fc.build(fc.parse(new), stripped=True)
                print(f"{key.rsplit('/', 1)[-1]}: {n} draw-list entries removed ({', '.join(sorted(hidden))})", flush=True)
        vp.write_archive(path, destination / path.name, updates, None)
        print("written", path.name, flush=True)
        return
    raise SystemExit("car not found")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("package", type=Path)
    ap.add_argument("destination", type=Path)
    a = ap.parse_args()
    main(a.package, a.destination)

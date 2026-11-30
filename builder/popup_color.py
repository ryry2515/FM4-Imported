"""TEMPORARY COLOUR PROBE (Z06 '02): paint each drawn copy of the pop-up pod a different light colour so one screenshot names the piece
the user calls 'too thick'. Only sub-mesh material names change (no geometry): lid materials body/black/misc of
  main model  headlight?up    -> slorange    (amber)
  main model  headlight?down  -> taillightst (red)
  cockpit     headlight?down  -> reverse_light (white)
python popup_color.py PACKAGE_FOLDER NEW_OUTPUT_FOLDER
"""
from __future__ import annotations
import re, sys, zipfile
from pathlib import Path
import fh1_carbin as fc
import veyron_panels as vp

CAR = "che_corvettez06_02"
LID = {"body", "black", "misc"}


def paint(data, rules):
    car = fc.parse(data); n = {}
    for s in car.sections:
        for rx, mat in rules:
            if re.fullmatch(rx, s.name, re.I):
                for sub in s.subs:
                    if sub.name in LID:
                        sub.name = mat; n[(s.name, mat)] = n.get((s.name, mat), 0) + 1
    out = fc.build(car); fc.parse(out)
    return out, n


def main(package: Path, dest: Path):
    dest.mkdir(parents=True)
    for path in sorted((package / "Media/DLCZips").glob("*.zip")):
        with zipfile.ZipFile(path) as zf:
            names = {n.lower(): n for n in zf.namelist()}
            mk, ck = f"media/cars/{CAR}/{CAR}.carbin", f"media/cars/{CAR}/{CAR}_cockpit.carbin"
            if mk not in names:
                continue
            up = {}
            for key, rules in ((mk, [(r"headlight[LR]up", "slorange"), (r"headlight[LR]down", "taillightst")]),
                               (ck, [(r"headlight[LR]down", "reverse_light")])):
                new, n = paint(zf.read(names[key]), rules)
                up[names[key]] = new
                st = f"media/cars/{CAR}/stripped_{key.rsplit('/', 1)[-1]}"
                if st in names:
                    up[names[st]] = fc.build(fc.parse(new), stripped=True)
                print(key.rsplit("/", 1)[-1], n, flush=True)
        vp.write_archive(path, dest / path.name, up, None)
        print("written", path.name); return
    raise SystemExit("car not found")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))

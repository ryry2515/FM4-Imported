"""Swap FM4's light materials for the FH1 ones that actually light up (tester arif71bd's notes, 31 Oct 2026).

  headlight bulbs   head_light            -> oldhead (halogen, < 2000) | hidhead (2000-2008) | xenonhead (2009+)
  indicators        detail_glass_amber    -> slorange
  tail lights       tail_light_lod0 / tail_light -> taillight2S (lights at night AND on the brakes)
(taillightst = night only, numplate = licence plate light: not touched.) Material names only: geometry, draw lists and
every other sub stay as they are. Applied to every LOD of the car's carbins, stripped copies rebuilt.

python lights_remap.py PACKAGE_FOLDER NEW_OUTPUT_FOLDER --cars PON_TransAm_02,SAL_S281_06 [--head oldhead|hidhead|xenonhead]
"""
from __future__ import annotations

import argparse
import re
import sqlite3
import zipfile
from pathlib import Path

import fh1_carbin as fc
import veyron_panels as vp

TAIL = {"tail_light_lod0": "taillight2S", "tail_light": "taillight2S"}
INDICATOR = {"detail_glass_amber": "slorange"}


def head_material(year: int | None, forced: str | None) -> str:
    if forced:
        return forced
    return "oldhead" if (year or 2000) < 2008 else "hidhead" if year < 2012 else "xenonhead"


HEADS = ("head_light", "oldhead", "hidhead", "xenonhead")      # any of these is "a headlight" (so a re-run can re-pick the type)


def remap(data: bytes, head: str, rules=(), rehead: bool = True) -> tuple[bytes, dict]:
    """rules: (section regex, from material, to material), tried before the general table - for lamps FM4 modelled
    with the headlight material that are really something else (the Saleen's round indicators in the front bumper).
    rehead=False only converts FM4's head_light (leaves FH1's own oldhead/hidhead/xenonhead alone)."""
    car = fc.parse(data)
    n = {}
    table = {**{h: head for h in (HEADS if rehead else HEADS[:1])}, **TAIL, **INDICATOR}
    for sec in car.sections:
        for sub in sec.subs:
            new = next((to for rx, frm, to in rules if sub.name == frm and re.search(rx, sec.name, re.I)), None) or table.get(sub.name)
            if new and new != sub.name:
                n[f"{sub.name}->{new}"] = n.get(f"{sub.name}->{new}", 0) + 1
                sub.name = new
    return (fc.build(car) if n else data), n


def main(package: Path, destination: Path, cars: list[str], forced_head: str | None, rules: dict | None = None):
    if destination.exists():
        raise SystemExit(f"{destination} exists")
    destination.mkdir(parents=True)
    dz = package / "Media/DLCZips"
    db = sqlite3.connect(f"{next(dz.glob('*_pri_99/Media/db/patch/*.slt')).resolve().as_uri()}?mode=ro", uri=True)
    year = {r[0].lower(): r[1] for r in db.execute("select MediaName, Year from Data_Car")}
    every = cars == ["all"]
    wanted = {c.lower() for c in cars}
    found, skipped = set(), []
    for path in sorted(dz.glob("*.zip")):
        updates = {}
        with zipfile.ZipFile(path) as zf:
            names = {n.lower(): n for n in zf.namelist()}
            if every:       # every FM4-sourced car (has FM4's head_light); FH1's own cars keep their materials
                wanted = set()
                for k, n in names.items():
                    m = re.fullmatch(r"media/cars/([^/]+)/\1_lod0\.carbin", k)
                    if m and any(s.name == "head_light" for sec in fc.parse(zf.read(n)).sections for s in sec.subs):
                        wanted.add(m.group(1))
            for car in sorted(wanted):
                for suffix in (".carbin", "_lod0.carbin", "_cockpit.carbin"):
                    key = f"media/cars/{car}/{car}{suffix}"
                    if key not in names:
                        continue
                    head = head_material(year.get(car), forced_head)
                    raw = zf.read(names[key])
                    if every and fc.build(fc.parse(raw)) != raw:
                        skipped.append(f"{car}{suffix}")
                        continue
                    data, n = remap(raw, head, (rules or {}).get(car, ()), rehead=not every)
                    if not every or n:
                        print(f"{car}{suffix}: {n}", flush=True)
                    if n:
                        updates[names[key]] = data
                        stripped = f"media/cars/{car}/stripped_{car}{suffix}"
                        if stripped in names:
                            updates[names[stripped]] = fc.build(fc.parse(data), stripped=True)
                        found.add(car)
        if updates:
            vp.write_archive(path, destination / path.name, updates, None)
            print("written", path.name, flush=True)
    if skipped:
        print("skipped (rebuild is not byte-identical, left alone):", skipped)
    if not every and wanted - found:
        print("not changed / not found:", sorted(wanted - found))
    print("cars changed:", len(found))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("package", type=Path)
    ap.add_argument("destination", type=Path)
    ap.add_argument("--cars", required=True)
    ap.add_argument("--head", default=None, choices=["oldhead", "hidhead", "xenonhead"])
    ap.add_argument("--rule", action="append", default=[], metavar="CAR:SECTION_REGEX:FROM:TO",
                    help="e.g. SAL_S281_06:^bumperF:hidhead:slorange (repeatable)")
    a = ap.parse_args()
    rules: dict = {}
    for r in a.rule:
        car, rx, frm, to = r.split(":")
        rules.setdefault(car.lower(), []).append((rx, frm, to))
    main(a.package, a.destination, [c for c in a.cars.split(",") if c], a.head, rules)

"""Give cars the light colours FH1 reads from ShaderSettings.xml, so the light materials glow and bloom.

FH1 cars carry one block per light material (hidhead <HidHeadlightColor>, taillight2S <BrakeColor>/<TailLightColor>,
slorange <SideLightsOrangeColor> ...) with HDR values (above 1.0 = bloom). Imported FM4 cars only have the paint/carbon
blocks, so the remapped light materials (lights_remap.py) light up flat. This adds the blocks the car's own carbins use and
that it does not already define (existing blocks are never touched). Values follow the FH1 medians, a little hotter for the
headlights because the FM4 lenses are small.

python lights_shader.py PACKAGE_FOLDER NEW_OUTPUT_FOLDER --cars PON_TransAm_02,SAL_S281_06
"""
from __future__ import annotations

import argparse
import re
import zipfile
from pathlib import Path

import fh1_carbin as fc
import veyron_panels as vp

BLOCKS = {
    "oldhead": '<OldHeadlightColor r="1.400000" g="1.400000" b="0.900000" a="1.000000" />',
    "hidhead": '<HidHeadlightColor r="1.500000" g="1.500000" b="1.250000" a="1.000000" />',
    "xenonhead": '<XenonHeadlightColor r="1.600000" g="1.600000" b="2.600000" a="1.000000" />',
    "slorange": '<SideLightsOrangeColor r="1.500000" g="0.750000" b="0.000000" a="1.000000" />',
    "taillight2S": '<BrakeColor r="2.000000" g="0.000000" b="0.000000" a="1.000000" />\n    '
                   '<TailLightColor r="0.800000" g="0.000000" b="0.000000" a="1.000000" />',
    "taillightst": '<TailLightColor r="1.000000" g="0.000000" b="0.000000" a="1.000000" />',
    "tail_light": '<BrakeColor r="1.500000" g="0.000000" b="0.000000" a="1.000000" />',
    "tail_light_lod0": '<BrakeColor r="1.500000" g="0.000000" b="0.000000" a="1.000000" />',
    "reverse_light": '<ReverseLightColor r="1.500000" g="1.500000" b="1.500000" a="1.000000" />',
    "reverse_light_lod0": '<ReverseLightColor r="1.000000" g="1.000000" b="1.000000" a="1.000000" />',
}


def used_materials(zf: zipfile.ZipFile, car: str) -> set[str]:
    found = set()
    pre = f"media/cars/{car}/".lower()
    for n in zf.namelist():
        low = n.lower()
        if low.startswith(pre) and low.endswith(".carbin") and "/stripped_" not in low:
            for sec in fc.parse(zf.read(n)).sections:
                found.update(s.name for s in sec.subs)
    return found


def add_blocks(xml: str, materials: set[str]) -> tuple[str, list[str]]:
    have = {m.lower() for m in re.findall(r"<(\w+)>", xml)}
    new, added = [], []
    for mat, body in BLOCKS.items():
        if mat in materials and mat.lower() not in have:
            new.append(f"  <{mat}>\n    {body}\n  </{mat}>\n")
            added.append(mat)
    if not new:
        return xml, added
    i = xml.rfind("</ShaderSettings>")
    return xml[:i] + "".join(new) + xml[i:], added


def main(package: Path, destination: Path, cars: list[str]):
    if destination.exists():
        raise SystemExit(f"{destination} exists")
    destination.mkdir(parents=True)
    every = cars == ["all"]
    wanted = {c.lower() for c in cars}
    for path in sorted((package / "Media/DLCZips").glob("*.zip")):
        updates = {}
        with zipfile.ZipFile(path) as zf:
            names = {n.lower(): n for n in zf.namelist()}
            if every:
                wanted = {m.group(1) for k in names if (m := re.fullmatch(r"media/cars/([^/]+)/shadersettings\.xml", k))}
            for car in sorted(wanted):
                key = f"media/cars/{car}/shadersettings.xml"
                if key not in names:
                    continue
                xml, added = add_blocks(zf.read(names[key]).decode("latin-1"), used_materials(zf, car))
                if added or not every:
                    print(f"{car}: added {added}", flush=True)
                if added:
                    updates[names[key]] = xml.encode("latin-1")
        if updates:
            vp.write_archive(path, destination / path.name, updates, None)
            print("written", path.name, flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("package", type=Path)
    ap.add_argument("destination", type=Path)
    ap.add_argument("--cars", required=True)
    a = ap.parse_args()
    main(a.package, a.destination, [c for c in a.cars.split(",") if c])

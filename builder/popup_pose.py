"""RETIRED (31 Oct 2026) - DO NOT RUN: it was the wrong fix. It only translated the LOD0 'up' pods, which the importer had rotated into
the closed, tilted pose, so the lens stayed tilted (still a thin strip in photo mode). popup_open.py restores the real open pose;
this module is only kept because popup_open imports centres() / FOLLOW to undo this tool's lift on packs it was run on.

Original description: raise a pop-up car's LOD0 (photo mode / menus) headlight pods to the pose its LOD1 (driving) model has.

On the Corvette Z06 '02 the LOD0 file's headlight "up" pods are in the SAME place as the closed ("down") ones (lamp centre y 0.387
in both), while the LOD1 file raises the lamp to y 0.486 (and 5 cm forward). In photo mode the pods therefore never rise: a thin lens
strip shows under the closed visor, and the glow points (placed for the driving pose) float away from the lamp.

For each side: per material (body, black, oldhead, detail_glass_clear ...) the LOD1 delta between the "down" and "up" sections is
measured and applied to the same material of the LOD0 "up" section (lamp materials without a LOD1 twin follow the bulb, misc follows
the lid). Pure translation per material (no vertex is shared between materials, which is checked); the section bounds are widened.

python popup_pose.py PACKAGE_FOLDER NEW_OUTPUT_FOLDER --cars CHE_CorvetteZ06_02 [--dry]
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

FOLLOW = {"glass": "oldhead", "detail_glass_clear": "oldhead", "misc": "body"}   # lens glass moves with the bulb, the bezel with the lid


def centres(car: fc.Carbin, name: str, lod: int) -> dict[str, np.ndarray]:
    out = {}
    for sec in car.sections:
        if sec.name.lower() != name.lower():
            continue
        pool = sec.lod0 if lod == 0 else sec.lod
        pos = cv._world(sec, pool)
        for sub in sec.subs:
            if sub.lod != lod:
                continue
            t = vp._triangles(sub)
            t = t[np.all(t < len(pos), axis=1)]
            if len(t):
                out[sub.name] = pos[np.unique(t)].mean(0)
    return out


def raise_pods(main: bytes, lod0: bytes):
    """-> (new lod0, report) ; lod0 unchanged when there is nothing to do"""
    m, l0 = fc.parse(main), fc.parse(lod0)
    report = []
    for side in ("L", "R"):
        up, down = centres(m, f"headlight{side}Up", 1), centres(m, f"headlight{side}Down", 1)
        delta = {n: up[n] - down[n] for n in up if n in down}
        if "oldhead" not in delta or "body" not in delta or delta["oldhead"][1] < 0.03:    # no raise in LOD1: nothing to copy
            continue
        sec = next((s for s in l0.sections if s.name.lower() == f"headlight{side}up".lower()), None)
        if sec is None or not sec.lod0.count:
            continue
        have = centres(l0, sec.name, 0).get("oldhead")
        if have is not None and have[1] - down["oldhead"][1] > 0.5 * delta["oldhead"][1]:    # already raised: running twice is a no-op
            continue
        pos = cv._world(sec, sec.lod0)
        owner = {}
        for sub in sec.subs:
            if sub.lod != 0:
                continue
            d = delta.get(FOLLOW.get(sub.name, sub.name))
            if d is None:
                continue
            t = vp._triangles(sub)
            idx = np.unique(t[np.all(t < len(pos), axis=1)])
            for i in idx:
                if i in owner and not np.allclose(owner[i], d, atol=1e-6):
                    raise ValueError(f"{sec.name}: vertex {i} is shared by materials with different deltas")
                owner[i] = d
        if not owner:
            continue
        for i, d in owner.items():
            pos[i] += d
        o = np.asarray(sec.offset, np.float64)
        bmax = np.maximum(np.abs(pos - o).max(0), 1e-3) * 1.0005
        v = sec.lod0.vertices().copy()
        v[:, :8] = cv._encode_pos(pos, sec.offset, bmax)
        sec.lod0.data = v.tobytes()
        if sec.lod.count:                          # keep a second pool on the same encoding
            lp = cv._world(sec, sec.lod)
            lv = sec.lod.vertices().copy()
            lv[:, :8] = cv._encode_pos(lp, sec.offset, bmax)
            sec.lod.data = lv.tobytes()
        sec.bmin, sec.bmax = list(-bmax), list(bmax)
        if hasattr(sec, "fraw"):
            del sec.fraw
        names = sorted({s.name for s in sec.subs if s.lod == 0})
        report.append(f"{sec.name}: " + ", ".join(
            f"{n} {np.round(delta[FOLLOW.get(n, n)], 3).tolist()}"
            for n in names if FOLLOW.get(n, n) in delta))
    if not report:
        return lod0, []
    out = fc.build(l0)
    fc.parse(out)
    return out, report


def main(package: Path, destination: Path | None, cars: list[str], dry: bool):
    if destination and not dry:
        if destination.exists():
            raise SystemExit(f"{destination} exists")
        destination.mkdir(parents=True)
    wanted = {c.lower() for c in cars}
    every = wanted == {"all"}
    for path in sorted((package / "Media/DLCZips").glob("*.zip")):
        updates = {}
        with zipfile.ZipFile(path) as zf:
            names = {n.lower(): n for n in zf.namelist()}
            if every:
                wanted = {m.group(1) for k in names if (m := re.fullmatch(r"media/cars/([^/]+)/\1_lod0\.carbin", k))}
            for car in sorted(wanted):
                a, b = f"media/cars/{car}/{car}.carbin", f"media/cars/{car}/{car}_lod0.carbin"
                if a not in names or b not in names:
                    continue
                try:
                    new, rep = raise_pods(zf.read(names[a]), zf.read(names[b]))
                except Exception as e:                  # noqa: BLE001 - leave that car alone
                    print(car, "-> skipped:", e, flush=True)
                    continue
                if rep or not every:
                    print(car, "->", rep and f"raised {len(rep)} pods, bulb delta " + rep[0].split("oldhead")[-1][:22] or "nothing to do", flush=True)
                if rep:
                    updates[names[b]] = new
                    s = f"media/cars/{car}/stripped_{car}_lod0.carbin"
                    if s in names:
                        updates[names[s]] = fc.build(fc.parse(new), stripped=True)
        if updates and not dry:
            vp.write_archive(path, destination / path.name, updates, None)
            print("written", path.name, flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("package", type=Path)
    ap.add_argument("destination", type=Path, nargs="?")
    ap.add_argument("--cars", required=True)
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    main(a.package, a.destination, [c for c in a.cars.split(",") if c], a.dry)

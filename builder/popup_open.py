"""Put a pop-up car's LOD0 (photo mode / menus) headlight "up" pods back in their real OPEN pose.

FH1's own pop-up cars (Countach, ...) store the LOD0 "up" parts open and upright. fm4_import.add_popup_lights used to rotate them
back into the closed pose (assuming the hinge animation would swing them open), but the animation only drives the "down" parts,
so in photo mode / menus the lamp sat in its closed, tilted pose: a thin lens strip under the lid (Corvette Z06, 31 Oct 2026).
popup_pose.py then only LIFTED that tilted pod, which did not fix it. This restores the open pose.

How it works, per side:
  * The exact hinge is recovered from the LOD1 file: its "down" section is the "up" section rotated back by the importer, vertex
    for vertex, so fit_rigid_hinge(down, up) gives the angle / axis / pivot (rms is ~0.0 mm).
  * The LOD0 "up" section's state is read from the tilt of its lens plane (principal axis of detail_glass_clear, else the bulb, taken
    modulo 180 degrees): ~0 deg when open, the hinge angle when closed. Open pods are left alone, so running twice is harmless.
  * If popup_pose.py had lifted a closed pod, that per-material translation is undone first; then the section is rotated by the
    hinge angle (positions and tangent frames, popup_hinge.rotate_section).
Checked 31 Oct on 26 FM4 cars against FM4's ORIGINAL open model: restored centres match to 0.0 mm.

python popup_open.py PACKAGE_FOLDER NEW_OUTPUT_FOLDER [--cars all|CAR,CAR] [--dry]
"""
from __future__ import annotations

import argparse
import re
import zipfile
from pathlib import Path

import numpy as np

import fh1_carbin as fc
import fm4_to_fh1 as cv
import popup_hinge
import popup_pose
import veyron_panels as vp

MIN_SEPARATION = 12.0     # degrees between the open and closed lens tilt needed to trust the state test


def section(car: fc.Carbin, name: str):
    return next((s for s in car.sections if s.name.lower() == name.lower()), None)


def hinge_from_lod1(m: fc.Carbin, side: str):
    """fit_rigid_hinge on the LOD1 down (closed copy) -> up (original open) sections; None if they do not correspond."""
    up, down = section(m, f"headlight{side}Up"), section(m, f"headlight{side}Down")
    if up is None or down is None or not up.lod.count or up.lod.count != down.lod.count:
        return None
    a, b = cv._world(down, down.lod), cv._world(up, up.lod)
    keep = np.linalg.norm(a - b, axis=1) > 1e-4                     # vertices that actually moved
    if keep.sum() < 20:
        return None
    try:
        return popup_hinge.fit_rigid_hinge(a[keep], b[keep])
    except ValueError:
        return None


def plane_tilt(car: fc.Carbin, name: str, lod: int, sub_name: str = "detail_glass_clear"):
    """Tilt in degrees (y-z plane, modulo 180) of the thinnest direction of one mesh (the lens by default)."""
    for sec in car.sections:
        if sec.name.lower() != name.lower():
            continue
        pool = sec.lod0 if lod == 0 else sec.lod
        if not pool.count:
            continue
        pos = cv._world(sec, pool)
        for sub in sec.subs:
            if sub.name == sub_name and sub.lod == lod:
                t = vp._triangles(sub)
                t = t[np.all(t < len(pos), axis=1)]
                if len(t) < 4:
                    continue
                p = pos[np.unique(t)]
                _, v = np.linalg.eigh(np.cov((p - p.mean(0)).T))
                return float(np.degrees(np.arctan2(v[1, 0], v[2, 0])) % 180.0)
    return None


def cdist(a: float, b: float) -> float:
    d = abs(a - b) % 180.0
    return min(d, 180.0 - d)


def state(l0: fc.Carbin, m: fc.Carbin, side: str, ck: fc.Carbin | None = None):
    """-> 'open' / 'closed' / None (cannot tell).
    Primary test: the importer made the cockpit's closed lid as a COPY of the LOD0 'up' pod and left it the same buffer key, so
    'same key' = still the importer's closed pod; popup_open gives the lid a new key when it restores the pod. Cars without a cockpit
    lid fall back to the tilt of one mesh (the same mesh in all three files)."""
    up = section(l0, f"headlight{side}Up")
    dn = section(ck, f"headlight{side}Down") if ck is not None else None
    if up is not None and dn is not None and len(up.lod0.bone) > 1 and len(dn.lod0.bone) > 1 and up.lod0.count == dn.lod0.count:
        return "closed" if up.lod0.bone[1] == dn.lod0.bone[1] else "open"
    for sub_name in ("detail_glass_clear", "oldhead"):         # the SAME mesh in all three, never the lens against the bulb
        t0 = plane_tilt(l0, f"headlight{side}Up", 0, sub_name)
        tu, td = plane_tilt(m, f"headlight{side}Up", 1, sub_name), plane_tilt(m, f"headlight{side}Down", 1, sub_name)
        if None in (t0, tu, td) or cdist(tu, td) < MIN_SEPARATION:
            continue
        return "open" if cdist(t0, tu) < cdist(t0, td) else "closed"
    return None


def undo_lift(sec: fc.Section, delta: dict) -> None:
    """Subtract the per-material translation popup_pose.py applied to the LOD0 'up' section."""
    pos = cv._world(sec, sec.lod0)
    owner = {}
    for sub in sec.subs:
        if sub.lod != 0:
            continue
        d = delta.get(popup_pose.FOLLOW.get(sub.name, sub.name))
        if d is None:
            continue
        t = vp._triangles(sub)
        for i in np.unique(t[np.all(t < len(pos), axis=1)]):
            owner[i] = d
    for i, d in owner.items():
        pos[i] -= d
    o = np.asarray(sec.offset, np.float64)
    bmax = np.maximum(np.abs(pos - o).max(0), 1e-3) * 1.0005
    v = sec.lod0.vertices().copy()
    v[:, :8] = cv._encode_pos(pos, sec.offset, bmax)
    sec.lod0.data = v.tobytes()
    sec.bmin, sec.bmax = list(-bmax), list(bmax)
    if hasattr(sec, "fraw"):
        del sec.fraw


def new_key(media: str, side: str, taken: set) -> int:
    import zlib
    k = zlib.crc32(f"{media}|{side}|cockpit-down".encode()) & 0xFFFFFFFF
    while k in taken or k == 0:
        k = (k + 0x9E3779B1) & 0xFFFFFFFF
    return k


def separate_cockpit_keys(media: str, lod0: bytes, cockpit: bytes):
    """The importer made the cockpit's closed lids as COPIES of the LOD0 'up' pods and left them the same GPU buffer key. Now that
    the LOD0 pods are open again the two hold different vertices, so each cockpit lid gets its own key. -> (new cockpit bytes | None, report)"""
    l0, ck = fc.parse(lod0), fc.parse(cockpit)
    taken = {p.bone[1] for car in (l0, ck) for s in car.sections for p in (s.lod, s.lod0) if len(p.bone) > 1}
    done = []
    for side in ("L", "R"):
        up, down = section(l0, f"headlight{side}Up"), section(ck, f"headlight{side}Down")
        if up is None or down is None or len(up.lod0.bone) < 2 or len(down.lod0.bone) < 2:
            continue
        if down.lod0.bone[1] != up.lod0.bone[1]:
            continue
        key = new_key(media, side, taken)
        taken.add(key)
        down.lod0.bone = [down.lod0.bone[0], key]
        done.append(f"{side}: cockpit lid key {up.lod0.bone[1]} -> {key}")
    if not done:
        return None, []
    out = fc.build(ck)
    fc.parse(out)
    return out, done


def restore(main: bytes, lod0: bytes, cockpit: bytes | None = None):
    """-> (new lod0 bytes, or the old ones when nothing changed ; [report lines])"""
    m, l0 = fc.parse(main), fc.parse(lod0)
    ck = fc.parse(cockpit) if cockpit else None
    report, changed = [], False
    for side in ("L", "R"):
        sec = section(l0, f"headlight{side}Up")
        if sec is None or not sec.lod0.count:
            continue
        st = state(l0, m, side, ck)
        if st is None:
            report.append(f"{side}: cannot tell open from closed - left alone")
            continue
        if st == "open":
            report.append(f"{side}: already open")
            continue
        hinge = hinge_from_lod1(m, side)
        if hinge is None:
            report.append(f"{side}: no exact hinge in LOD1 - left alone")
            continue
        up1, dn1 = popup_pose.centres(m, f"headlight{side}Up", 1), popup_pose.centres(m, f"headlight{side}Down", 1)
        y0 = popup_pose.centres(l0, sec.name, 0).get("oldhead")
        lifted = False
        if y0 is not None and "oldhead" in up1 and "oldhead" in dn1:
            delta = {n: up1[n] - dn1[n] for n in up1 if n in dn1}
            if delta["oldhead"][1] > 0.03 and y0[1] - dn1["oldhead"][1] > 0.5 * delta["oldhead"][1]:
                undo_lift(sec, delta)                                      # popup_pose.py had raised this closed pod
                lifted = True
        popup_hinge.rotate_section(sec, hinge["angle_rad"], np.asarray(hinge["pivot"]), np.asarray(hinge["axis"]))
        report.append(f"{side}: hinge {np.degrees(hinge['angle_rad']):.1f} deg (rms {hinge['rms_m'] * 1000:.1f} mm)"
                      f"{' [lift undone]' if lifted else ''}")
        changed = True
    if not changed:
        return lod0, report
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
                main_bytes = zf.read(names[a])
                if every and not re.search(rb"headlight[LR][Uu][Pp]", main_bytes):
                    continue
                old = zf.read(names[b])
                ck_name = f"media/cars/{car}/{car}_cockpit.carbin"
                try:
                    new, rep = restore(main_bytes, old, zf.read(names[ck_name]) if ck_name in names else None)
                except Exception as e:                      # noqa: BLE001 - leave that car alone
                    print(car, "-> skipped:", e, flush=True)
                    continue
                if rep and (not every or any("deg" in r or "cannot" in r or "no exact" in r for r in rep)):
                    print(car, "->", " | ".join(rep), flush=True)
                if new != old:
                    updates[names[b]] = new
                    s = f"media/cars/{car}/stripped_{car}_lod0.carbin"
                    if s in names:
                        updates[names[s]] = fc.build(fc.parse(new), stripped=True)
                ck = f"media/cars/{car}/{car}_cockpit.carbin"
                if ck in names and (new != old or every):
                    new_ck, krep = separate_cockpit_keys(car, new, zf.read(names[ck]))
                    if new_ck is not None:
                        updates[names[ck]] = new_ck
                        s = f"media/cars/{car}/stripped_{car}_cockpit.carbin"
                        if s in names:
                            updates[names[s]] = fc.build(fc.parse(new_ck), stripped=True)
                        print(car, "->", " | ".join(krep), flush=True)
        if updates and not dry:
            vp.write_archive(path, destination / path.name, updates, None)
            print("written", path.name, flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("package", type=Path)
    ap.add_argument("destination", type=Path, nargs="?")
    ap.add_argument("--cars", default="all")
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    main(a.package, a.destination, [c for c in a.cars.split(",") if c], a.dry)

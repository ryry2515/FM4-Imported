"""Shrink FM4 rims that are far bigger than the rim size the database gives (599 GTO: rim 30.7 cm radius in a 36.4 cm tyre = 5.7 cm
sidewall; database rim 25.4 cm). Every wheel whose rim (lip included) is more than LIMIT x the database rim is scaled radially
(around the axle, width kept, TYRE LEFT ALONE) to RIM_LIP x the database rim, in LOD0 and LOD1; header float 15 (LOD1 rim radius) follows.
python wheel_giant_fix.py PACKAGE NEW_OUTPUT [--limit 1.15] [--dry]
"""
from __future__ import annotations
import argparse, re, sqlite3, struct, zipfile
from pathlib import Path
import numpy as np
import fh1_carbin as fc, fm4_to_fh1 as cv, veyron_panels as vp


def tyre_verts(s, pool, lod):
    out = set()
    for sb in s.subs:
        if sb.lod == lod and re.search("tire", sb.name, re.I):
            i = np.asarray(sb.indices, np.int64); out.update(int(v) for v in i[i < pool.count])
    return out


def shrink(c, k):
    s = c.sections[0]; o = np.asarray(s.offset, np.float64)
    pools = [(s.lod, 1), (s.lod0, 0)]
    moved = []
    for pool, lod in pools:
        if not pool.count:
            moved.append(None); continue
        P = cv._world(s, pool); keep = tyre_verts(s, pool, lod)
        mask = np.ones(len(P), bool); mask[list(keep)] = False
        P[mask, 1:] = (P[mask, 1:] - o[1:]) * k + o[1:]
        moved.append(P)
    allp = np.vstack([P for P in moved if P is not None])
    bmax = np.maximum(np.abs(allp - o).max(0), 1e-3) * 1.0005
    for (pool, _), P in zip(pools, moved):
        if P is None: continue
        v = pool.vertices().copy(); v[:, :8] = cv._encode_pos(P, s.offset, bmax); pool.data = v.tobytes()
    s.bmin, s.bmax = list(-bmax), list(bmax)
    if hasattr(s, "fraw"): del s.fraw
    h = bytearray(c.header); struct.pack_into(">f", h, 15 * 4, struct.unpack_from(">f", h, 15 * 4)[0] * k); c.header = bytes(h)


def main(package, dest, limit, dry, target, source):
    dz = package / "Media/DLCZips"
    db = sqlite3.connect(f"{next(dz.glob('*_pri_99/Media/db/patch/*.slt')).resolve().as_uri()}?mode=ro", uri=True)
    rim = {}
    for wheel, f, r in db.execute("select w.MediaName, c.FrontWheelDiameterIN, c.RearWheelDiameterIN from Data_Car c join List_Wheels w on w.ID=c.StockWheelID"):
        if f and r: rim[wheel.lower()] = max(rim.get(wheel.lower(), 0), max(f, r) * 0.0254 / 2)
    if not dry: dest.mkdir(parents=True)
    total = 0
    for path in sorted((source or dz).glob("*.zip")):
        up, lines = {}, []
        with zipfile.ZipFile(path) as zf:
            for n in zf.namelist():
                m = re.match(r"media/wheels/([^/]+)/\1\.carbin$", n, re.I)
                if not m or m.group(1).lower() not in rim: continue
                c = fc.parse(zf.read(n)); db_r = rim[m.group(1).lower()]
                near, far = cv.wheel_rim_radius(c, 0), cv.wheel_rim_radius(c, 1)
                cur = max(near, far)
                if not cur or cur / db_r <= limit: continue
                k = target * db_r / cur
                lines.append(f"  {m.group(1):32} rim {cur*100:5.1f} -> {cur*k*100:5.1f} cm (x{k:.3f}, was {cur/db_r:.2f} x db)")
                if not dry:
                    shrink(c, k); b = fc.build(c); fc.parse(b); up[n] = b
        if lines:
            print(path.name, len(lines), "wheels"); print("\n".join(lines), flush=True); total += len(lines)
        if up and not dry:
            vp.write_archive(path, dest / path.name, up, None); print("  written", path.name, flush=True)
    print("wheels changed:", total)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("package", type=Path); ap.add_argument("destination", type=Path, nargs="?")
    ap.add_argument("--limit", type=float, default=1.15); ap.add_argument("--target", type=float, default=cv.RIM_LIP, help="new rim = target x database rim"); ap.add_argument("--source", type=Path, default=None, help="folder of ORIGINAL zips to read the wheels from (default: the package)"); ap.add_argument("--dry", action="store_true")
    a = ap.parse_args(); main(a.package, a.destination, a.limit, a.dry, a.target, a.source)


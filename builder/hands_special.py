"""Per-car driver-hand fixes found in game (31 Oct 2026), applied on top of hands_fix.py.

  RESET   9 cars whose FM4 per-hand offsets (LeftHandOffset / RightHandOffset in the Driver block) pushed a hand forward into the wheel or up:
          the offsets are set to 0, like most of FH1's own cars.
  908     both Peugeot 908s: offsets 0, main hand offset = the FH1 formula (steering wheel centre + (0,-0.397,+0.424)) lowered 4.5 cm.
          ("good enough" in game 31 Oct)

python hands_special.py PACKAGE_FOLDER NEW_OUTPUT_FOLDER
Only archives with a changed car are rewritten (members kept in order). Running it twice gives the same result.
"""
from __future__ import annotations

import argparse
import re
import zipfile
from pathlib import Path

import hands_fix as hf
import veyron_panels as vp

RESET = {c.lower() for c in "LAM_DiabloGTR_99 MIT_HKS_06 NIS_SkylineMinesR32_93 POR_Panamera_10 CAD_6_LMP_02 CHE_4_CorvetteC6R_06 "
                              "HOL_8_CommodoreVE_11 TOY_6_SC430_08 FOR_TaurusSHOFM_10".split()}
LOWER_908 = {"peu_9_908_09": 0.045, "peu_10_908_11": 0.045}


def zero_hands(x: str) -> str:
    d = re.search(r"<Driver Version[^>]*>", x)
    if not d:
        return x
    tag = re.sub(r'((?:Left|Right)HandOffset\.[xyzw]=")[-\d.]+(")', r'\g<1>0.000000\2', d.group(0))
    return x[:d.start()] + tag + x[d.end():]


def main(package: Path, destination: Path):
    if destination.exists():
        raise SystemExit(f"{destination} exists")
    destination.mkdir(parents=True)
    done = []
    for path in sorted((package / "Media/DLCZips").glob("*.zip")):
        updates = {}
        with zipfile.ZipFile(path) as zf:
            names = {n.lower(): n for n in zf.namelist()}
            for key, n in names.items():
                m = re.fullmatch(r"media/cars/([^/]+)/carattribs\.xml", key)
                if not m or (m.group(1) not in RESET and m.group(1) not in LOWER_908):
                    continue
                car = m.group(1)
                x = zero_hands(zf.read(n).decode("latin-1"))
                if car in LOWER_908:
                    ck = names[f"media/cars/{car}/{car}_cockpit.carbin"]
                    want = hf.wheel_centre(zf.read(ck)) + hf.SHIFT
                    x = re.sub(r'(DriverHandsOffset value\.x=")[-\d.]+(" value\.y=")[-\d.]+(" value\.z=")[-\d.]+(")',
                               lambda mm: f"{mm.group(1)}{want[0]:.6f}{mm.group(2)}{want[1] - LOWER_908[car]:.6f}{mm.group(3)}{want[2]:.6f}{mm.group(4)}", x)
                    x = re.sub(r'(<DriverHandsSteeringWheelOverride value=")[-\d.]+(")', r'\g<1>0.000000\2', x)
                updates[n] = x.encode("latin-1")
                done.append(car)
        if updates:
            vp.write_archive(path, destination / path.name, updates, None)
            print(path.name, len(updates), "cars", flush=True)
    print("cars:", sorted(done))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("package", type=Path)
    ap.add_argument("destination", type=Path)
    a = ap.parse_args()
    main(a.package, a.destination)

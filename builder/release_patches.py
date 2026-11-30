"""Apply every post-build fix found in testing to a freshly built FM4 Imported package, in the right order.

The builder (build_all_fm4.py -> fh1_pack) already does: louder engines, no drag tyre, menu wheel sizes, PI/class calibration, the
Autoshow thumbnail reframing, hidden duplicates. These fixes were found afterwards and live in separate tools; this runs them all:

  1 hands_fix        driver hands for cars whose hand position was 0,0,0 / on the wrong side
  2 hands_special    9 cars with a hand pushed into the wheel/up + both Peugeot 908s
  3 veyron_swatches  every Veyron swatch gets its own side-panel colour
  4 lights_remap     FM4 light materials -> FH1's (halogen/HID/xenon by model year, amber indicators, tail+brake lights)
  5 lights_remap     Saleen S281 + Z06 '02: the round / bumper lamps FM4 modelled with the headlight material -> amber indicators
  6 lights_shader    FH1 light colours (HDR) in every car's ShaderSettings.xml
  7 lights_split     the lit strip between the taillights of the four Corvettes -> unlit red
  8 lights_glow      tail-lamp glow points onto their own lamps (cars with split lamps)
  9 z06 lens         Corvette Z06 '02 / '06: lamp lens opacity 0.5
 10 popup_open       LOD0 (photo mode) pop-up pods back in the OPEN pose + own buffer key for the cockpit lids (fresh builds
                    already get this from fm4_import; the step only fixes packs built before 1 Nov 2026). popup_pose.py is retired.
 10b popup_lod1     LOD1 pop-up housing trimmed back to its LOD0 shape where it hangs >3 cm lower (only the Z06 '02 so far)
 11 (removed)        thumbnails 8% bigger now come from fh1_pack (THUMB_SCALE), console and Xenia packages alike

python release_patches.py PACKAGE_FOLDER [--skip name,name]
PACKAGE_FOLDER (the one holding Media/DLCZips) is changed IN PLACE - pass a copy. Every step replaces only the archives it changed
(members stay in their original order), then every archive is verified. Steps 1-10 can be run twice with the same result.
"""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
CORVETTES = "che_corvettez06_02,che_corvettez06_06,che_3_corvettec5r_04,che_4_corvettec6r_06"

STEPS = [
    ("hands", ["hands_fix.py"]),
    ("handsx", ["hands_special.py"]),
    ("veyron", ["veyron_swatches.py"]),
    ("lights", ["lights_remap.py", "--cars", "all"]),
    ("indicators", ["lights_remap.py", "--cars", "SAL_S281_06,CHE_CorvetteZ06_02", "--head", "oldhead",
                    "--rule", "SAL_S281_06:^bumperF:oldhead:slorange", "--rule", "CHE_CorvetteZ06_02:^bumperF:oldhead:slorange"]),
    ("shader", ["lights_shader.py", "--cars", "all"]),
    ("strips", ["lights_split.py", "--cars", CORVETTES]),
    ("glow", ["lights_glow.py"]),
    ("z06lens", None),
    # popup_open.py (pods OPEN in photo mode) is retired: FH1 shows pop-up cars closed in photo mode (tester screenshot of the stock Countach,
    # 15 Nov 2026). popup1 / thin trim the Z06's open pod first, then "pods" closes, levels and lowers every pod (popup_pods.py).
    ("popup1", ["popup_lod1.py", "--cars", "che_corvettez06_02"]),
    ("thin", ["popup_thin.py", "--cars", "che_corvettez06_02"]),
    ("pods", ["popup_pods.py", "--cars", "all"]),
    # cars whose FM4 model has a flat closed-lid plate (8 of 29: NSX '97, Corvette Grand Sport '96 / Z06 '02, 2000GT, MR2 '89, Supra '92,
    # 914, XJ220): photo mode + cockpit draw FM4's LOD0 plate, the driving model FM4's LOD1-5 plates (needs --fm4-game), not the
    # rotated pod copies (tester-approved on the Z06 in photo mode, 21 Nov 2026)
    ("plate", ["popup_plate.py"]),
    # the 21 pop-up cars WITHOUT a flat FM4 plate (28 Nov 2026): photo-mode lids matched to the _lod0 pods (popup_lidfix), the driving lids
    # replaced by FM4's own closed lids (popup_fm4down, needs --fm4-game; tester: "the others seemed fine"), and for the 944 the close-up lid
    # is FM4's own closed lid lit from the driving lid (popup_lod0down + popup_lod0light; tester: band "same colour now")
    ("lidfix", ["popup_lidfix.py", "--cars", "bmw_850csi_96,bmw_m1design_81,che_corvettezr1fm_70,det_pantera_71,fer_355berlinetta_94,hon_nsxrfm_92,lot_espritfm_02,lot_espritturbo_80,maz_rx7_85,maz_rx7_90,maz_rx7spiritr_02,mit_starion_88,pon_fierogt_88,pon_transam_02,pon_transamgtafm_87,por_944turbo_89,toy_celicasupra_84,toy_mr2gtfm_95"]),
    ("fm4down", ["popup_fm4down.py", "--cars", "bmw_850csi_96,bmw_m1design_81,che_corvettezr1fm_70,det_pantera_71,dod_chargerdaytonafm_69,fer_355berlinetta_94,hon_nsxrfm_92,lot_espritfm_02,lot_espritturbo_80,maz_rx7_85,maz_rx7_90,maz_rx7spiritr_02,mit_starion_88,mrc_cougareliminator_70,pon_fierogt_88,pon_transam_02,pon_transamgtafm_87,por_944turbo_89,toy_celicasupra_84,toy_mr2gtfm_95"]),
    ("lod0down", ["popup_lod0down.py", "--cars", "por_944turbo_89"]),
    # (popup_lod0light removed 29 Nov 2026: copying the driving lid's lighting onto the 944 close-up lid made it wavy; FM4's own lighting stays)
    # FH1 draws the _cockpit headlight sections BY NAME (interior cam + photo mode), so the importer's rotated pod copies there are angled wrong:
    # cars whose body mesh already covers the lid area lose them (tester: 944 "the extra bit is gone"), cars with a cut-out under the lid get the
    # driving model's closed lid in the cockpit file instead (Fiero GT checked in photo mode, 29 Nov 2026)
    ("cockdel", ["popup_cockpit_delete.py", "--cars", "por_944turbo_89,det_pantera_71,mit_starion_88,che_corvettezr1fm_70,bmw_m1design_81,lot_espritturbo_80"]),
    ("cockdrv", ["popup_cockpit_from_driving.py", "--cars", "pon_transam_02,bmw_850csi_96,pon_fierogt_88,dod_chargerdaytonafm_69"]),
    # Clio 200 Cup dash/windows (the car the tester drives; 28 Nov 2026, "fixed")
    ("clio200", ["clio200_dash.py", "--cars", "REN_Clio200Cup_10"]),
    # thumbnails 8% bigger: done by fh1_pack itself since v2 (THUMB_SCALE), so no step here; thumbs_scale.py can still fix an old package by hand
]


def install(out: Path, package: Path) -> int:
    n = 0
    dz = package / "Media/DLCZips"
    for f in sorted(out.glob("*.zip")):
        shutil.move(str(f), str(dz / f.name))
        n += 1
    for f in sorted(out.glob("*.slt")):
        target = next(dz.glob(f"*_pri_99/Media/db/patch/{f.name}"))
        shutil.move(str(f), str(target))
        n += 1
    return n


def z06_lens(package: Path, out: Path):
    import veyron_panels as vp
    out.mkdir(parents=True)
    for path in sorted((package / "Media/DLCZips").glob("*.zip")):
        updates = {}
        with zipfile.ZipFile(path) as zf:
            for n in zf.namelist():
                if not re.fullmatch(r"media/cars/CHE_CorvetteZ06_0[26]/ShaderSettings\.xml", n, re.I):
                    continue
                x = zf.read(n).decode("latin-1")
                new, k = re.subn(r'(<lights_glass>.*?<GlassMaxOpacity value=")[-\d.]+(")', r'\g<1>0.500000\2', x, flags=re.S | re.I)
                if not k:
                    new = x[:x.rfind("</ShaderSettings>")] + '  <lights_glass>\n    <GlassMaxOpacity value="0.500000" />\n  </lights_glass>\n</ShaderSettings>\n'
                if new != x:
                    updates[n] = new.encode("latin-1")
        if updates:
            vp.write_archive(path, out / path.name, updates, None)
            print("  written", path.name, len(updates), "cars", flush=True)


def mirror_db_patth(package: Path) -> int:
    """Every database patch (Media/db/patch/*) is also a file in Media/db/patth/: the custom modsdb.slt xex reads patth, the stock xex patch
    (Warshack4874, 16 Nov 2026), so with both folders each build of the game reads exactly one. Overwrites an older copy."""
    n = 0
    for src in (package / "Media/DLCZips").glob("*_pri_99/Media/db/patch/*"):
        if src.is_file():
            dst = src.parent.parent / "patth" / src.name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            n += 1
    return n


def verify(package: Path) -> bool:
    ok = True
    for path in sorted((package / "Media/DLCZips").glob("*.zip")):
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
            bad = zf.testzip()
            dup = len(names) != len({n.lower() for n in names})
        print(f"  {path.name:24} {len(names):6} members  crc {'ok' if bad is None else bad}  duplicates {'YES' if dup else 'no'}", flush=True)
        ok &= bad is None and not dup
    return ok


def main(package: Path, skip: set[str], fm4_args: list[str] = ()):
    if not (package / "Media/DLCZips").is_dir():
        raise SystemExit(f"{package}/Media/DLCZips not found")
    sys.path.insert(0, str(HERE))
    work = package.parent / (package.name + "_patch_work")
    for name, cmd in STEPS:
        if name in skip:
            print(f"[{name}] skipped", flush=True)
            continue
        out = work / name
        if out.exists():
            shutil.rmtree(out)
        print(f"[{name}]", flush=True)
        if cmd is None:
            z06_lens(package, out)
        else:
            extra = list(fm4_args) if name in ("plate", "fm4down") else []
            r = subprocess.run([sys.executable, str(HERE / cmd[0]), str(package), str(out)] + cmd[1:] + extra, cwd=HERE)
            if r.returncode:
                raise SystemExit(f"step {name} failed (exit {r.returncode}); the package may be half patched: use the copy you made")
        n = install(out, package) if out.exists() else 0
        print(f"[{name}] {n} file(s) replaced", flush=True)
        shutil.rmtree(out, ignore_errors=True)
    shutil.rmtree(work, ignore_errors=True)
    if "patth" not in skip:                 # last, so it copies the databases the steps above changed
        print(f"[patth] {mirror_db_patth(package)} database file(s) copied to Media/db/patth/", flush=True)
    print("verifying archives:", flush=True)
    if not verify(package):
        raise SystemExit("VERIFY FAILED")
    print("all steps done, archives verified")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("package", type=Path)
    ap.add_argument("--skip", default="", help="comma list of step names: " + ",".join(n for n, _ in STEPS))
    ap.add_argument("--fm4-game", default=None, help="FM4 disc folder (step 'plate' takes FM4's driving-model lid plates from it)")
    ap.add_argument("--fm4-content", action="append", default=[], help="FM4 content folder(s), repeatable")
    a = ap.parse_args()
    fm4 = (["--fm4-game", a.fm4_game] if a.fm4_game else []) + [x for c in a.fm4_content for x in ("--fm4-content", c)]
    main(a.package, {s for s in a.skip.split(",") if s}, fm4)

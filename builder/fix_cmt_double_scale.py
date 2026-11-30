"""fix_cmt_double_scale.py - undo a double engine-volume scaling in the car cache.

sync_patches_to_cache.py (first version) copied the patched package's CarModelTuning files, which fh1_pack had already scaled by FH1_ENGINE_VOLUME,
into the car cache; the next pack scaled them again. For every cached car whose CMT file is byte-identical to the patched package's, halve the
EmissionGroupVolumes values (what fh1_pack.scale_engine_volume multiplied by 2.0) and check that scaling the result gives exactly the patched file.

python fix_cmt_double_scale.py PATCHED_PACKAGE CAR_CACHE_DIR
"""
import re
import shutil
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import fh1_pack  # noqa: E402
import veyron_panels as vp  # noqa: E402

CMT = fh1_pack.CMT_XML


def halve(xml: bytes) -> bytes:
    text = xml.decode("latin-1")
    text = re.sub(r"(<EmissionGroupVolumes )((?:\w+=\"[\d.]+\"\s*)+/>)",
                  lambda m: m.group(1) + re.sub(r'(\w+)="([\d.]+)"', lambda g: f'{g.group(1)}="{float(g.group(2)) / 2:.6f}"', m.group(2)), text)
    return text.encode("latin-1")


def main(package: Path, cache: Path):
    patched = {}
    for zp in (package / "Media" / "DLCZips").glob("*.zip"):
        with zipfile.ZipFile(zp) as zf:
            for i in zf.infolist():
                if CMT.search(i.filename):
                    patched[i.filename] = zf.read(i)
    fixed = same = bad = 0
    tmp = cache.parent / "cmt_tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()
    for d in sorted(p for p in cache.iterdir() if p.is_dir()):
        z = next((d / "pkg" / "Media" / "DLCZips").glob("*.zip"), None)
        if not z:
            continue
        with zipfile.ZipFile(z) as zf:
            updates = {}
            for i in zf.infolist():
                if CMT.search(i.filename) and i.filename in patched:
                    cur = zf.read(i)
                    if cur != patched[i.filename]:
                        same += 1                      # not the scaled copy: leave it
                        continue
                    new = halve(cur)
                    if new == cur:
                        same += 1
                        continue
                    if fh1_pack.scale_engine_volume(new) != patched[i.filename]:
                        bad += 1
                        print("  does not scale back exactly:", d.name, i.filename)
                        continue
                    updates[i.filename] = new
        if updates:
            vp.write_archive(z, tmp / (d.name + ".zip"), updates, None)
            shutil.move(str(tmp / (d.name + ".zip")), str(z))
            fixed += 1
    shutil.rmtree(tmp, ignore_errors=True)
    print(f"cars fixed: {fixed}; CMT files left as they were: {same}; could not restore exactly: {bad}")
    if bad:
        raise SystemExit("some files could not be restored exactly")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))

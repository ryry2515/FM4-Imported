"""Reframe the thumbnails of an existing FM4 Imported package (FH1 orientation and size) without a rebuild.

A full rebuild would drop fixes that were patched into the packages (the Lincoln brand, the Trans Am headlights),
so this takes the package as it is and replaces only the Thumbnail_<id>.tga files inside its archives:

  python patch_thumbnails.py --xenia  <package folder 4D5309C900003060>  --out <new folder>
  python patch_thumbnails.py --console <folder holding the two console parts> --out <new folder>

Nothing is written to the sources. Xenia: unchanged files are hard-linked. Console: each STFS package is rebuilt
and verified (hash blocks, every payload read back, only the archives differ from the original).
"""
from __future__ import annotations

import argparse
import hashlib
import io
import os
import re
import shutil
import zipfile
from pathlib import Path

import fh1_pack
import fh1_thumb
import stfs

THUMB = re.compile(r"/thumbnails/thumbnail_\d+\.tga$", re.I)


def patch_zip(data: bytes) -> tuple[bytes, int]:
    """The archive with every thumbnail reframed; everything else copied compressed, byte for byte."""
    zr = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    changed = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zw:
        for zi in zr.infolist():
            if THUMB.search(zi.filename):
                new = fh1_thumb.reframe_tga(zr.read(zi), force=True)
                changed += new != zr.read(zi)
                zw.writestr(zi.filename, new)
            else:
                fh1_pack._copy_raw(zr, zi, zw)
    return out.getvalue(), changed


def sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(8 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def do_xenia(src: Path, out: Path) -> int:
    if out.exists():
        raise SystemExit(f"{out} exists - refusing to overwrite")
    total = 0
    for f in sorted(src.rglob("*")):
        rel = f.relative_to(src)
        dst = out / rel
        if f.is_dir():
            dst.mkdir(parents=True, exist_ok=True)
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        if f.suffix.lower() == ".zip" and f.parent.name == "DLCZips":
            data, n = patch_zip(f.read_bytes())
            dst.write_bytes(data)
            total += n
            print(f"  {rel}: {n} thumbnails reframed", flush=True)
        else:
            try:
                os.link(f, dst)
            except OSError:
                shutil.copy2(f, dst)
    return total


def do_console(src: Path, out: Path) -> int:
    if out.exists():
        raise SystemExit(f"{out} exists - refusing to overwrite")
    out.mkdir(parents=True)
    total = 0
    for part in sorted(src.glob("4D5309C9*")):
        before = sha(part)
        reader = stfs.STFSReader(part)
        files = {n: reader.read(n) for n in reader.entries()}
        header = reader.head
        icon_len = int.from_bytes(header[0x1712:0x1716], "big")
        icon = header[0x171A:0x171A + icon_len] if icon_len else None
        description = header[0xD11:0xD11 + 0x80].decode("utf-16-be", "replace").rstrip("\0")
        old = {n: hashlib.sha256(v).hexdigest() for n, v in files.items()}
        changed = []
        n_thumbs = 0
        for n in list(files):
            if n.lower().endswith(".zip") and "/DLCZips/" in n and "/" not in n.split("/DLCZips/")[1]:
                files[n], k = patch_zip(files[n])
                n_thumbs += k
                changed.append(n)
                print(f"  {part.name}: {n.rsplit('/', 1)[-1]}: {k} thumbnails reframed", flush=True)
        dst = out / part.name
        stfs.build_stfs(files, dst, display_name=reader.display, description=description, thumbnail_png=icon)
        assert dst.stat().st_size < 4 * 1024 ** 3, f"{dst.name} is 4 GiB or more"
        check = stfs.STFSReader(dst)
        try:
            errors = check.verify()
            assert not errors, errors
            assert set(check.entries()) == set(files)
            for n, data in files.items():
                assert check.read(n) == data, n
        finally:
            check.close()
        unchanged = [n for n in old if n not in changed and hashlib.sha256(files[n]).hexdigest() != old[n]]
        assert not unchanged, unchanged[:3]
        reader.close()
        assert sha(part) == before, "the source package changed"
        print(f"{dst.name}: {n_thumbs} thumbnails, {dst.stat().st_size / 2**30:.2f} GiB, STFS verified, "
              f"only {len(changed)} archives differ", flush=True)
        total += n_thumbs
        del files
    return total


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--xenia", type=Path)
    ap.add_argument("--console", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    if a.xenia:
        print("Xenia package:", do_xenia(a.xenia, a.out / "xenia" / a.xenia.name), "thumbnails reframed")
    if a.console:
        print("Console parts:", do_console(a.console, a.out / "console" / "Content" / "0000000000000000" / "4D5309C9" / "00000002"),
              "thumbnails reframed")


if __name__ == "__main__":
    main()

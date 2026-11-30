"""Prepare a copy of an archive affected by the old pop-up filename case bug.

Keeps each car's original lower-case FM4 animation/skeleton rather than the
accidentally added Countach donor. Compressed payloads are preserved verbatim.
Usage: python repair_popup_archive.py INPUT.zip OUTPUT.zip
"""
from __future__ import annotations

import argparse
import shutil
import zipfile
from collections import defaultdict
from pathlib import Path


def repair(source: Path, destination: Path) -> list[str]:
    if source.resolve() == destination.resolve() or destination.exists():
        raise ValueError("Choose a new output path; the original archive is preserved")
    removed = []
    with zipfile.ZipFile(source) as archive:
        groups = defaultdict(list)
        for entry in archive.infolist():
            groups[entry.filename.lower()].append(entry)
        for key, entries in groups.items():
            if len(entries) == 1:
                continue
            basename = key.rsplit("/", 1)[-1]
            originals = [e for e in entries if e.filename.rsplit("/", 1)[-1] == basename]
            if (len(entries) != 2 or len(originals) != 1 or basename not in
                    ("car_animations_lod05.gr2", "car_skeleton_lod05.gr2")):
                raise ValueError(f"Unrecognised duplicate: {key}")
            removed.extend(e.filename for e in entries if e is not originals[0])
    if not removed:
        raise ValueError("No pop-up case duplicates found")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    # Append mode rewrites the directory at its original offset. Unindexed local
    # records are harmless; retaining them avoids recompressing a gigabyte of cars.
    with zipfile.ZipFile(destination, "a") as archive:
        archive.filelist = [e for e in archive.filelist if e.filename not in removed]
        archive.NameToInfo = {e.filename: e for e in archive.filelist}
        archive._didModify = True
    with zipfile.ZipFile(destination) as archive:
        names = [e.filename.lower() for e in archive.infolist()]
        if len(names) != len(set(names)):
            raise ValueError("Duplicate archive paths remain")
        bad = archive.testzip()
        if bad:
            raise ValueError(f"CRC verification failed: {bad}")
    return removed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    for name in repair(args.source, args.destination):
        print(f"Removed duplicate donor: {name}")
    print(f"CRC verified: {args.destination}")

"""Rally part names for the FM4 Imported cars: merge the title update's Upgrades.str into the pack's own copy.

Why: FH1's title update 7 renames the rally tyre ("Rally Tire Compound", key 22063; the base game calls compound 9 "Drag Tire Compound") and adds the
rally part names (4783 "Rally Spring and Dampers", 4911 "Rally Transmission", 8739, 9123 their descriptions). Our pack ships its own
StringTables_pri_99306x/<LANG>/Upgrades.str (the FH1 base text + our Plaid swap keys 65519/65520) and, mounted at game:\\Media\\StringTables\\
with a high priority, it overrides the title update's file: the rally tyre showed "Drag Tire Compound" and the rally springs had no name.
Fix: per language, take the title update's entries (authoritative for every FH1 key) and keep the pack's own extra keys.

    python rally_strings.py STRINGTABLES_DIR TU_media.zip [--dry]       (STRINGTABLES_DIR = .../StringTables_pri_993063)
"""
from __future__ import annotations

import os
import re
import sys
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lsb2
import xlzx


def tu_zip(path: str):
    """The title update's media.zip as a ZipFile: `path` is the extracted media.zip, a folder holding it, or the official STFS package."""
    import io
    p = path if os.path.isfile(path) else os.path.join(path, "media.zip")
    head = open(p, "rb").read(4)
    if head == b"LIVE":
        import stfs
        return zipfile.ZipFile(io.BytesIO(stfs.STFSReader(p).read("media.zip")))
    return zipfile.ZipFile(p)


def merge_files(files: dict, tu_path: str) -> int:
    """files: {"Media/DLCZips/StringTables_pri_99<offer>/<LANG>/Upgrades.str": bytes} (the pack's own Upgrades.str) -> merged in place; -> languages changed."""
    tz = tu_zip(tu_path)
    tnames = {n.lower(): n for n in tz.namelist()}
    n = 0
    for key in list(files):
        m = re.fullmatch(r"(?i)media/dlczips/stringtables_pri_99\d+/([^/]+)/upgrades\.str", key)
        tn = m and tnames.get(f"stringtables/{m.group(1).lower()}/upgrades.str")
        if not tn:
            continue
        pack = {e.key: e for e in lsb2.read(files[key])}
        merged = {e.key: e for e in lsb2.read(xlzx.read_member(tz, tn))}
        for k, e in pack.items():
            merged.setdefault(k, e)                     # our own keys (Plaid swap) survive
        files[key] = lsb2.write(list(merged.values()))
        n += 1
    return n


def merge_dir(st_dir: str, tu_media_zip: str, dry: bool = False) -> list[str]:
    tz = zipfile.ZipFile(tu_media_zip)
    tnames = {n.lower(): n for n in tz.namelist()}
    out = []
    for lang in sorted(os.listdir(st_dir)):
        p = os.path.join(st_dir, lang, "Upgrades.str")
        tn = tnames.get(f"stringtables/{lang.lower()}/upgrades.str")
        if not os.path.exists(p) or not tn:
            continue
        pack = {e.key: e for e in lsb2.read(open(p, "rb").read())}
        tu = {e.key: e for e in lsb2.read(xlzx.read_member(tz, tn))}
        merged = dict(tu)
        extra = [k for k in pack if k not in tu]          # our own keys (Plaid swap)
        for k in extra:
            merged[k] = pack[k]
        changed = sum(1 for k, e in merged.items() if k not in pack or (pack[k].text or "") != (e.text or ""))
        if not dry and changed:
            open(p, "wb").write(lsb2.write(list(merged.values())))
        out.append(f"{lang}: {len(pack)} -> {len(merged)} entries ({changed} changed/added, {len(extra)} pack-only kept)")
    return out


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    for line in merge_dir(args[0], args[1], "--dry" in sys.argv):
        print(line)

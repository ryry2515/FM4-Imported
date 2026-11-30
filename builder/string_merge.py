"""
string_merge.py - read the string tables DLC packages mount, and merge them without losing a car name.

FH1 uses ONE copy of each string table (Data_Car, List_CarMake, Upgrades, ...): the copy in the DLC volume with the
highest priority, and the other copies are not merged into it (static analysis of the game's volume list and string table
manager, see the fh1-reverse-engineering notes; not seen in a running game). A package that ships its own Data_Car.str
therefore hides all the others, and a car whose name key only a hidden copy has shows a blank name.

FM4 Imported mounts its tables at priority 99<offer> (993060, ...). That is above the official DLC's (1151 to 2850, measured
in the 21 official packages) and above UDLC's (99729), so its copies have to hold every key those hold. This module reads
the tables of any package, in both layouts that exist:
  - plain files   Media/DLCZips/StringTables_pri_<N>/<LANG>/<Table>.str      (UDLC, FM4 Imported)
  - a zip         Media/DLCZips/StringTables_pri_<N>.zip, members <LANG>/<Table>.str   (the official DLC)
and fills gaps in a table from the others.
"""

from __future__ import annotations

import io
import re
import zipfile
from typing import NamedTuple

import lsb2
import xlzx

TABLES = ("data_car", "list_carmake", "upgrades")        # the tables FM4 Imported ships
_PRI = re.compile(r"_pri_(\d+)", re.I)


class Table(NamedTuple):
    lang: str            # lower case, e.g. "en"
    name: str            # lower case, e.g. "data_car"
    priority: int        # the N of StringTables_pri_<N> (0 if the name has none)
    path: str            # where it was read, for reports
    entries: list        # lsb2.Entry


def priority_of(path: str) -> int:
    """The N of a StringTables_pri_<N> folder or zip name, 0 if there is none."""
    m = _PRI.search(path.replace("\\", "/"))
    return int(m.group(1)) if m else 0


def package_tables(pk, wanted=TABLES, problems: list | None = None) -> list[Table]:
    """Every table in `wanted` that a DLC package (fh1_sources.DLCPackage) mounts. Copies under <LANG>/unmodified/ are not
    tables the game mounts by name and are left out. A table that cannot be read is skipped; its path and the error are
    appended to `problems` when that list is given."""
    wanted = {w.lower() for w in wanted}
    out: list[Table] = []

    def add(lang, name, priority, path, data_fn):
        try:
            out.append(Table(lang.lower(), name, priority, path, lsb2.read(data_fn())))
        except Exception as e:                               # noqa: BLE001 - one broken table must not stop a build
            if problems is not None:
                problems.append(f"{path}: {type(e).__name__}: {e}")

    for n in pk.names():
        norm = n.replace("\\", "/")
        parts = norm.split("/")
        last = parts[-1].lower()
        if "unmodified" in (p.lower() for p in parts):
            continue
        if (len(parts) >= 3 and last.endswith(".str") and parts[-3].lower().startswith("stringtables")
                and last[:-4] in wanted):
            add(parts[-2], last[:-4], priority_of(parts[-3]), norm, lambda n=n: pk.read(n))
        elif last.endswith(".zip") and last.startswith("stringtables"):
            try:
                zf = zipfile.ZipFile(io.BytesIO(pk.read(n)))
            except (zipfile.BadZipFile, OSError) as e:
                if problems is not None:
                    problems.append(f"{norm}: {type(e).__name__}: {e}")
                continue
            for m in zf.namelist():
                mp = m.replace("\\", "/").split("/")
                if len(mp) == 2 and mp[1].lower().endswith(".str") and mp[1][:-4].lower() in wanted:
                    add(mp[0], mp[1][:-4].lower(), priority_of(parts[-1]), f"{norm}!{m}",
                        lambda zf=zf, m=m: xlzx.read_member(zf, m))
    return out


def fill_missing(dest: dict, entries) -> int:
    """Add to `dest` ({key: Entry}) the entries it has no text for. Where dest has text it wins. Returns how many were added."""
    n = 0
    for e in entries:
        if e.text and not (e.key in dest and dest[e.key].text):
            dest[e.key] = e
            n += 1
    return n


def differences(dest: dict, entries) -> dict:
    """{key: (text in dest, text in entries)} for the keys both have text for with different text."""
    return {e.key: (dest[e.key].text, e.text) for e in entries
            if e.text and e.key in dest and dest[e.key].text and dest[e.key].text != e.text}


def unique_ordinals(entries: list) -> list:
    """The same entries with every ordinal used once: the first entry to use an ordinal keeps it, a later one gets the next
    free number. (The ordinals list the identifiers in source order; two entries on one ordinal make that order ambiguous.)"""
    out, used = [], set()
    nxt = max((e.ordinal for e in entries), default=0) + 1
    for e in sorted(entries, key=lambda e: (e.ordinal, e.key)):
        if e.ordinal in used:
            e = lsb2.Entry(e.key, e.text, e.name, nxt)
            nxt += 1
        used.add(e.ordinal)
        out.append(e)
    return out

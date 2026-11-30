"""Reading the string tables of DLC packages and filling the gaps in ours (builder/string_merge.py).

Nothing here needs game files. Run:  python -m pytest tests
"""
import io
import zipfile

import fh1_pack
import fh1_sources
import lsb2
import string_merge


def ent(key, text, ordinal=None):
    return lsb2.Entry(key, text, f"IDS_{key}", ordinal if ordinal is not None else key)


def folder_package(root, plain=None, zipped=None, unmodified=None):
    """An extracted DLC package. plain: {(LANG, Table, N): [Entry]} -> Media/DLCZips/StringTables_pri_N/LANG/Table.str
    (UDLC's layout). zipped: {N: {(LANG, Table): [Entry]}} -> Media/DLCZips/StringTables_pri_N.zip (the official DLC's)."""
    dz = root / "Media" / "DLCZips"
    dz.mkdir(parents=True)
    for (lang, table, n), entries in (plain or {}).items():
        f = dz / f"StringTables_pri_{n}" / lang / f"{table}.str"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(lsb2.write(entries))
    for n, tables in (zipped or {}).items():
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for (lang, table), entries in tables.items():
                z.writestr(f"{lang}/{table}.str", lsb2.write(entries))
        (dz / f"StringTables_pri_{n}.zip").write_bytes(buf.getvalue())
    for (lang, table, n), entries in (unmodified or {}).items():
        f = dz / f"StringTables_pri_{n}" / lang / "unmodified" / f"{table}.str"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(lsb2.write(entries))
    return root


def texts(table):
    return {e.key: e.text for e in table.entries}


def test_priority_of():
    assert string_merge.priority_of("Media/DLCZips/StringTables_pri_1750.zip") == 1750
    assert string_merge.priority_of(r"Media\DLCZips\StringTables_pri_993060\EN\Data_Car.str") == 993060
    assert string_merge.priority_of("Media/DLCZips/cameras.zip") == 0


def test_reads_plain_files_and_zip_members(tmp_path):
    pkg = folder_package(
        tmp_path / "pkg",
        plain={("EN", "Data_Car", 99729): [ent(1, "UDLC car")], ("DE", "Data_Car", 99729): [ent(1, "UDLC Auto")]},
        zipped={1750: {("en", "data_car"): [ent(2, "Official car")], ("en", "events"): [ent(3, "not wanted")]}},
        unmodified={("EN", "Data_Car", 99729): [ent(9, "an unmodified copy is not a mounted table")]})
    tables = string_merge.package_tables(fh1_sources.DLCPackage(pkg))
    got = {(t.lang, t.name, t.priority): texts(t) for t in tables}
    assert got == {("en", "data_car", 99729): {1: "UDLC car"},
                   ("de", "data_car", 99729): {1: "UDLC Auto"},
                   ("en", "data_car", 1750): {2: "Official car"}}      # events: not asked for; unmodified/: left out


def test_a_broken_table_is_skipped_and_reported(tmp_path):
    pkg = folder_package(tmp_path / "pkg", plain={("EN", "List_CarMake", 5): [ent(1, "Make")]})
    bad = pkg / "Media" / "DLCZips" / "StringTables_pri_5" / "EN" / "Data_Car.str"
    bad.write_bytes(b"this is not a string table")
    problems = []
    tables = string_merge.package_tables(fh1_sources.DLCPackage(pkg), problems=problems)
    assert [t.name for t in tables] == ["list_carmake"]
    assert len(problems) == 1 and "Data_Car.str" in problems[0]


def test_fill_missing_never_replaces_text():
    dest = {1: ent(1, "kept"), 2: ent(2, "")}
    added = string_merge.fill_missing(dest, [ent(1, "other text"), ent(2, "filled"), ent(3, "new"), ent(4, "")])
    assert added == 2
    assert {k: e.text for k, e in dest.items()} == {1: "kept", 2: "filled", 3: "new"}


def test_differences():
    dest = {1: ent(1, "same"), 2: ent(2, "mine"), 3: ent(3, "")}
    assert string_merge.differences(dest, [ent(1, "same"), ent(2, "theirs"), ent(3, "x"), ent(4, "y")]) == {2: ("mine", "theirs")}


def test_unique_ordinals():
    out = string_merge.unique_ordinals([ent(1, "a", 5), ent(2, "b", 5), ent(3, "c", 7)])
    assert sorted(e.ordinal for e in out) == [5, 7, 8]
    assert {e.key: e.ordinal for e in out}[1] == 5          # the first one keeps its ordinal
    assert len({e.ordinal for e in out}) == 3


def test_other_packages_come_first_then_the_official_dlc_highest_priority_first(tmp_path, monkeypatch):
    udlc = folder_package(tmp_path / "udlc", plain={("EN", "Data_Car", 99729): [ent(1, "UDLC name")]})
    low = folder_package(tmp_path / "off1750", zipped={1750: {("EN", "Data_Car"): [ent(1, "low"), ent(2, "two low")]}})
    high = folder_package(tmp_path / "off2550", zipped={2550: {("EN", "Data_Car"): [ent(1, "high"), ent(3, "three")]}})
    monkeypatch.setattr(fh1_pack, "OFFICIAL_PACKAGES", [str(low), str(high)])
    monkeypatch.setattr(fh1_pack, "_PACKAGE_TABLES", {})
    got = list(fh1_pack._other_tables([str(udlc)], "data_car"))
    assert [g[0] for g in got] == ["other", "official", "official"]
    assert [e.text for e in got[1][2]] == ["high", "three"] and [e.text for e in got[2][2]] == ["low", "two low"]
    # what the builders do with it: the text a name already has stays, so UDLC's wins over the official DLC's
    dest = {}
    for _label, _lang, entries in fh1_pack._other_tables([str(udlc)], "data_car"):
        string_merge.fill_missing(dest, entries)
    assert {k: e.text for k, e in dest.items()} == {1: "UDLC name", 2: "two low", 3: "three"}


def test_official_names_are_kept_when_there_is_no_udlc(tmp_path, monkeypatch):
    """The case that was broken: a build without UDLC left every name only the official DLC has out of our table."""
    off = folder_package(tmp_path / "off", zipped={1750: {("EN", "Data_Car"): [ent(10, "Rally car")],
                                                            ("EN", "List_CarMake"): [ent(20, "Rally make")]}})
    monkeypatch.setattr(fh1_pack, "OFFICIAL_PACKAGES", [str(off)])
    monkeypatch.setattr(fh1_pack, "_PACKAGE_TABLES", {})
    for table, key, text in (("data_car", 10, "Rally car"), ("list_carmake", 20, "Rally make")):
        dest = {}
        for _label, _lang, entries in fh1_pack._other_tables([], table):
            string_merge.fill_missing(dest, entries)
        assert dest[key].text == text


def test_a_package_given_twice_is_read_once(tmp_path, monkeypatch):
    pkg = folder_package(tmp_path / "pkg", plain={("EN", "Data_Car", 99729): [ent(1, "x")]})
    monkeypatch.setattr(fh1_pack, "OFFICIAL_PACKAGES", [str(pkg)])
    monkeypatch.setattr(fh1_pack, "_PACKAGE_TABLES", {})
    assert [g[0] for g in fh1_pack._other_tables([str(pkg)], "data_car")] == ["other"]     # not again as "official"

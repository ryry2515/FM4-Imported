"""Cars that FM4 Imported and UDLC both define (same MediaName): own file names for FM4's copy, hidden when UDLC's is shown.

With both packs installed, 58 cars showed twice in the Autoshow (the Alfa Romeo 33 Stradale ...), and both entries read the
same files: FM4's and UDLC's packs ship identical paths media/cars/<MediaName>/..., so one copy of the files served both.
No game files needed.
"""
import re
import sqlite3

import fh1_pack
import fh1_sources
from fh1_pack import fm_name, hide_duplicates_sql, other_package_media


def test_fm_name_follows_fh1s_convention():
    assert fm_name("VW_Beetle_04") == "VW_BeetleFM_04"
    assert fm_name("ALF_33Stradale_68") == "ALF_33StradaleFM_68"
    assert fm_name("AUD_2_R15_11") == "AUD_2_R15FM_11"
    assert fm_name("NoYear") == "NoYearFM"
    assert all(fm_name(old) == new for old, new in (("TOY_Prius_11", "TOY_PriusFM_11"), ("CHR_PTCruiser_04", "CHR_PTCruiserFM_04"),
                                                   ("NIS_Leaf_11", "NIS_LeafFM_11")))          # the five that were renamed before


def test_paths_and_database_names_move_together():
    ren = ("ALF_33Stradale_68", fm_name("ALF_33Stradale_68"))
    assert fh1_pack._rn("media/cars/ALF_33Stradale_68/ALF_33Stradale_68.carbin", ren) == \
        "media/cars/ALF_33StradaleFM_68/ALF_33StradaleFM_68.carbin"
    assert fh1_pack._rn("media/audio/cars/engines/enginetuning/alf_33stradale_68_et.xml", ren) == \
        "media/audio/cars/engines/enginetuning/alf_33stradalefm_68_et.xml"
    db = sqlite3.connect(":memory:")
    db.execute("create table Data_Car (Id integer, MediaName text)")
    db.execute("create table List_Wheels (ID integer, MediaName text, IconPath text)")
    db.execute("insert into Data_Car values (21549, 'ALF_33Stradale_68')")
    db.execute("insert into List_Wheels values (1, 'ALF_33Stradale_68', 'ALF_33Stradale_68')")
    fh1_pack._apply_db_rename(db, *ren)
    assert db.execute("select MediaName from Data_Car").fetchone() == ("ALF_33StradaleFM_68",)
    assert db.execute("select MediaName, IconPath from List_Wheels").fetchone() == ("ALF_33StradaleFM_68",) * 2


def run_sql(rows, hide):
    """rows: (Id, MediaName, IsUnicorn, IsSelectable)"""
    db = sqlite3.connect(":memory:")
    db.execute("create table Data_Car (Id integer primary key, MediaName text, IsUnicorn integer, IsSelectable integer)")
    db.executemany("insert into Data_Car values (?,?,?,?)", rows)
    db.executescript(hide_duplicates_sql(hide))
    return dict(db.execute("select Id, IsUnicorn from Data_Car").fetchall())


def test_the_copy_is_hidden_only_when_another_copy_is_shown():
    rows = [(20001, "ALF_33StradaleFM_68", 0, 1), (51549, "ALF_33Stradale_68", 0, 1),   # UDLC shows its copy
            (20002, "FER_575FM_02", 0, 1), (257, "FER_575_02", 1, 1),                    # UDLC's copy is hidden (IsUnicorn)
            (20003, "AUD_S4FM_04", 0, 1),                                                # no other copy at all
            (20004, "DOD_DartFM_68", 0, 1), (1332, "dod_dart_68", 0, 1)]                 # other case
    after = run_sql(rows, [(20001, "ALF_33Stradale_68"), (20002, "FER_575_02"), (20003, "AUD_S4_04"), (20004, "DOD_Dart_68")])
    assert after[20001] == 1 and after[20004] == 1             # hidden: UDLC's copy is shown
    assert after[20002] == 0 and after[20003] == 0             # stay: the other copy is hidden / there is none
    assert after[51549] == 0 and after[1332] == 0 and after[257] == 1      # the other package's rows are never touched


def test_a_traffic_only_row_does_not_count_as_shown():
    """FH1's own traffic cars have IsUnicorn=0 but IsSelectable=0: the Autoshow does not list them, so FM4's copy (the Prius,
    PT Cruiser ...) must stay. UDLC's Traffic Car Unlocker sets IsSelectable=1: then it is hidden."""
    hide = [(21340, "TOY_Prius_11")]
    assert run_sql([(21340, "TOY_PriusFM_11", 0, 1), (1340, "TOY_Prius_11", 0, 0)], hide)[21340] == 0
    assert run_sql([(21340, "TOY_PriusFM_11", 0, 1), (1340, "TOY_Prius_11", 0, 1)], hide)[21340] == 1


def test_without_the_other_package_nothing_changes():
    rows = [(20001, "ALF_33StradaleFM_68", 0, 1), (20002, "FER_575FM_02", 0, 1)]
    assert run_sql(rows, [(20001, "ALF_33Stradale_68"), (20002, "FER_575_02")]) == {20001: 0, 20002: 0}


def test_the_script_is_plain_sql():
    sql = hide_duplicates_sql([(21549, "ALF_33Stradale_68"), (20001, "O'Brien_01")])
    assert sql.isascii() and sql.count(";") == 2 and "--" not in sql and "'O''Brien_01'" in sql
    assert sql.index("Id=20001") < sql.index("Id=21549")          # sorted: the same bytes on every build


def parse_patch_name(name):
    """The game's reading of a database patch file name (research/native-map/db_patch_loader.md): the text before the first
    underscore is the priority, the first keyword found in the whole name (overwrite, merge, execute, insertignore) the mode."""
    prio = int(name.split("_", 1)[0])
    mode = next(k for k in ("overwrite", "merge", "execute", "insertignore") if k in name)
    return prio, mode


def test_the_patch_name_gives_the_right_priority_and_mode():
    for offer in (3060, 3061, 3062, 3063):
        merge, execute = parse_patch_name(f"{offer}00_merge.slt"), parse_patch_name(f"{offer}50_execute.sql")
        assert execute[1] == "execute" and merge[1] == "merge"
        assert execute[0] == offer * 100 + 50 and merge[0] < execute[0] < (offer + 1) * 100       # after its own rows, unique
    assert parse_patch_name("3063" + "50_execute.sql")[0] > 72900 and parse_patch_name("306350_execute.sql")[0] > 73200   # after UDLC 729 / 732


def make_package(tmp_path, patches):
    """An extracted DLC package whose database patches are {file name: [MediaName, ...] or None for no Data_Car}."""
    root = tmp_path / "pkg"
    for name, cars in patches.items():
        f = root / "Media" / "DLCZips" / "729_pri_99" / "Media" / "db" / "patch" / name
        f.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(f)
        if cars is None:
            db.execute("create table Tracks (Id integer)")
        else:
            db.execute("create table Data_Car (Id integer, MediaName text)")
            db.executemany("insert into Data_Car values (?, ?)", list(enumerate(cars, 1)))
        db.commit()
        db.close()
    return root


def test_other_package_media_reads_the_car_names_in_lower_case(tmp_path, monkeypatch):
    monkeypatch.setattr(fh1_pack, "_OTHER_MEDIA", {})
    pkg = make_package(tmp_path, {"72900_merge.slt": ["ALF_33Stradale_68", "Fer_575_02"], "72901_merge.slt": None})
    assert other_package_media([str(pkg)]) == {"alf_33stradale_68", "fer_575_02"}
    assert other_package_media([]) == set()


def test_a_package_that_is_not_there_gives_no_cars(tmp_path, monkeypatch):
    monkeypatch.setattr(fh1_pack, "_OTHER_MEDIA", {})
    empty = tmp_path / "empty"
    (empty / "Media").mkdir(parents=True)
    assert other_package_media([str(empty)]) == set()
    assert fh1_sources.DLCPackage(empty).names() == []

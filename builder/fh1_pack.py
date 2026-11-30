"""
fh1_pack.py - merge several single-car FH1 DLC packages (Xenia folders written by import_car) into ONE package:
one zip with every car's files, one merge database with every car's rows, one ContentOffers row and one
ContentOffersMapping row per car. Ids are already unique across a batch (fm4_batch shares the used-id sets).

  python fh1_pack.py --out ..\\output_fm4 --offer 3099 --name "FM4 Cars Pack 1" FOLDER [FOLDER ...]
"""

from __future__ import annotations

import argparse
import io
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
import zipfile
from pathlib import Path

import stfs

# Cars the user's official FH1 DLC already ships (same MediaName as one of ours). Both zips would write the same
# media/cars/<car>/ paths and the pack's would shadow the official one (our Saleen-style copies hid the Rally
# parts), so for those cars the pack keeps its database row - hidden from the Autoshow, IsUnicorn=1 - and drops
# every file the official DLC supplies, letting the official car serve the model, wheels and sound tuning.
OFFICIAL_MEDIA: set[str] = set()      # lower-case Data_Car.MediaName of the official DLC's cars
OFFICIAL_FILES: set[str] = set()      # lower-case path of every file in the official DLC's zips
OFFICIAL_CASE: dict[str, str] = {}    # lower-case MediaName -> the official DLC's spelling
OFFICIAL_PACKAGES: list[str] = []     # the official DLC packages themselves: their string tables are merged into ours
# Same car, different MediaName: the official DLC names its Horizon builds <car>_HZN_<yy>, FM4's are <car>_<yy>
OFFICIAL_ALIASES = {"fer_512tr_91": "fer_512tr_hzn_91", "fer_360challenge_03": "fer_360challenge_hzn_03",
                    "nis_r390_98": "nis_r390_hzn_98", "bmw_m3gtr_05": "bmw_m3gtr_hzn_05",
                    "mer_clkgtr_98": "mer_clkgtr_hzn_98"}
# FM4 cars that are the same car as one the base game already has under another name: kept (a saved garage may
# own it) but hidden, with their files dropped
# FM4 cars whose MediaName is also a car FH1 ships as traffic (the NPC Prius, PT Cruiser, ...): the game mixes the base
# game's files with ours (the Prius showed as loose brake parts) - they get their own internal name, FH1's own
# convention for variants: FM before the year (the importer strips it to find the matching FH1 car).
RENAMES = {"toy_prius_11": "TOY_PriusFM_11", "chr_ptcruiser_04": "CHR_PTCruiserFM_04",
           "for_taurussho_10": "FOR_TaurusSHOFM_10", "vw_beetle_04": "VW_BeetleFM_04", "nis_leaf_11": "NIS_LeafFM_11"}


_OTHER_MEDIA: dict[str, set[str]] = {}


def other_package_media(other_packages) -> set[str]:
    """Lower-case MediaName of every car that the other packages (UDLC ...) define in a database patch file (the plain
    *_merge.slt files; patches inside zips are not read). FM4's copy of such a car would use the same file paths
    media/cars/<MediaName>/ as theirs, so one copy of the files serves both entries (UDLC's car then shows FM4's model), and
    both entries show up in the Autoshow."""
    import fh1_sources as srcmod
    out: set[str] = set()
    for p in other_packages:
        key = str(p)
        if key not in _OTHER_MEDIA:
            names: set[str] = set()
            pk = srcmod.DLCPackage(Path(p))
            for n in pk.names():
                if re.search(r"/db/patch/[^/]+_merge\.slt$", n.replace("\\", "/"), re.I):
                    con = sqlite3.connect(":memory:")
                    try:
                        con.deserialize(pk.read(n))
                        names |= {r[0].lower() for r in con.execute("select MediaName from Data_Car") if r[0]}
                    except sqlite3.DatabaseError:
                        pass                                 # a patch without cars (strings, tracks)
                    finally:
                        con.close()
            _OTHER_MEDIA[key] = names
        out |= _OTHER_MEDIA[key]
    return out


def fm_name(media: str) -> str:
    """FH1's own convention for a variant of a car: FM before the year (VW_Beetle_04 -> VW_BeetleFM_04)."""
    new = re.sub(r"(_\d\d)$", r"FM\1", media)
    return new if new != media else media + "FM"


# "Illegal car" for every LMP / LMP2 / Group C / Le Mans prototype and the Furai (reported 28 Oct 2026; GT3, GT2, DTM and a PI 0.79 S15 are
# fine). The game computes PI 1.0 for exactly those 34 cars (garage rows read from a save: R15 TDI, 333 SP, 7 Speed8, 908, Furai ...), while
# FH1's own fastest car is 0.979 and class R1 (CarClasses Id 9) ends at 0.999999999999, so they sit just above the top class limit. With
# the restrictions table emptied the cars were still refused, so it is a numeric limit, not a restriction row. This lifts R1's limit to
# 1.0. UNTESTED IN GAME: if the cars are still refused, the limit is somewhere else; one statement, no other effect (the display PI
# stays 999, and every car's class is unchanged because the garage already files PI 1.0 under R1).
CLASS_R1_CAP_SQL = "UPDATE CarClasses SET MaxPerformanceIndex=1.0 WHERE Id=9;\n"


# Shared cars where UDLC's model is a much smaller, traffic-quality one (measured 28 Nov 2026: UDLC main carbin 29-69 % of FM4's; a tester
# saw the Ford Ka with "the traffic model"). For these the rule is reversed: FM4's copy stays shown and UDLC's row is hidden instead.
PREFER_FM4 = {"toy_yariss_08", "vw_boravr6_03", "aud_s4_04", "acu_integrar_01", "alf_brerati_09", "sub_legacyb4gt_05", "mer_c32amg_04",
              "mer_a200turbo_09", "vw_fox_11", "for_ka_11", "fia_puntoevosport_10", "for_mustangcobrar_00"}


def hide_duplicates_sql(hide) -> str:
    """The execute.sql of a pack part. hide: [(FM4 car id, the car's original MediaName)]. FM4's copy (renamed, so the files
    do not collide) is hidden from the Autoshow when another row with the original MediaName is shown: UDLC's copy.
    "Shown" is IsSelectable=1 and IsUnicorn=0 (measured in the base game: FH1's own traffic cars have IsUnicorn=0 too, but
    IsSelectable=0, which is why the Autoshow does not list them; UDLC's Traffic Car Unlocker sets 18 of them to 1).
    Database patches run in order of their priority number, lowest first (research/native-map/db_patch_loader.md), and this
    one is numbered after the other packages' patches, so it sees their rows. Without them the EXISTS finds nothing and the
    FM4 copy stays. The hidden row stays in the database: a save that owns the car still loads."""
    out = []
    for cid, old in sorted(hide):
        q = old.replace(chr(39), chr(39) * 2)
        if old.lower() in PREFER_FM4:
            # FM4's model is the better one: hide the other package's row with the original name instead (only shown rows, ours stays)
            out.append(f"UPDATE Data_Car SET IsUnicorn=1 WHERE MediaName='{q}' COLLATE NOCASE AND Id<>{int(cid)} AND IsSelectable=1;\n")
        else:
            out.append(f"UPDATE Data_Car SET IsUnicorn=1 WHERE Id={int(cid)} AND EXISTS "
                       f"(SELECT 1 FROM Data_Car WHERE MediaName='{q}' COLLATE NOCASE AND IsUnicorn=0 AND IsSelectable=1);\n")
    return "".join(out)


def _rn(text: str, ren) -> str:
    """Replace the old MediaName in a path/string, keeping the case style (lower, upper or as written)."""
    if not ren:
        return text
    old, new = ren
    def sub(m):
        t = m.group(0)
        return new.lower() if t.islower() else new.upper() if t.isupper() else new
    return re.sub(re.escape(old), sub, text, flags=re.I)


def _apply_db_rename(out, old: str, new: str) -> None:
    """Every text cell holding the old name (Data_Car, Data_Engine and List_Wheels MediaName, wheel IconPath)."""
    for (t,) in out.execute("select name from sqlite_master where type='table'").fetchall():
        for c in out.execute(f'pragma main.table_info("{t}")').fetchall():
            if (c[2] or "").upper() in ("", "TEXT") or "CHAR" in (c[2] or "").upper():
                out.execute(f'update main."{t}" set "{c[1]}"=replace("{c[1]}", ?, ?) where "{c[1]}" like ?',
                            (old, new, f"%{old}%"))


DRAG_MOTOR_HP = float(os.environ.get("FH1_DRAG_MOTOR_HP", "0"))

# FM4 mixes its engines quieter than FH1: FH1's own cars and ours carry the same numbers in their audio XML, so the
# difference is the mix. Every car's CarModelTuning XML has per-camera <EmissionGroupVolumes> (engine intake / ambient /
# exhaust L / R); they are multiplied by this (FH1 itself uses values up to 5.0). FH1_ENGINE_VOLUME=1 keeps FM4's mix.
ENGINE_VOLUME_SCALE = float(os.environ.get("FH1_ENGINE_VOLUME", "2.0"))
# FM4's PI / Handling / Braking were pushed to FH1's scale with a fitted curve and a straight multiplier (fm4_import:
# fh1_class, apply_fh1_tuning). FH1 recomputes the real values from the car's physics when it is bought, so the Autoshow
# card and the garage disagreed (131 Abarth E 464 vs 433, Spark +53 PI, ratings up to 1.6 points). Measured by logging
# the game's own post-purchase UPDATE for 10 cars (+ 2 read off the screen) on 31 Oct 2026: PI is off by a smooth,
# small-car-heavy amount, Handling/Braking are too low below ~8.5 (FH1's own cars never go under 6.69 / 6.04).
PI_DELTA_FIT = (0.24852, -0.38172, 0.13906)        # PI correction = a*pi^2 + b*pi + c (pi clamped to the measured 0.27..1.0)
CLASS_LIMITS = [(1, 0.459), (2, 0.539), (3, 0.5975), (4, 0.6505), (5, 0.739), (6, 0.81), (7, 0.8665), (8, 0.8991), (9, 0.999999999999)]


def _rating(x: float, a: float, b: float, knee: float) -> float:
    """FH1 Handling/Braking from the old stored value: a straight line up to `knee`, then rising to the 10.0 cap."""
    if x >= 9.995:
        return 10.0
    line = a * x + b
    if x <= knee:
        return min(10.0, line)
    top = a * knee + b
    return min(10.0, top + (x - knee) * (10.0 - top) / (10.0 - knee))


def calibrate_to_fh1(out) -> int:
    """Correct every car's PI, class, Handling and Braking in main.Data_Car towards what FH1 computes at purchase."""
    a, b, c = PI_DELTA_FIT
    measured = _measured_pi()
    n = 0
    for cid, pi, hr, br in out.execute("select Id, PerformanceIndex, HandlingRating, BrakingRating from main.Data_Car").fetchall():
        if pi is None:
            continue
        m = measured.get(str(cid))
        if m:   # the game's own post-purchase numbers for this exact car (read from a save): exact, no curve
            out.execute("update main.Data_Car set PerformanceIndex=?, ClassID=?, SpeedRating=?, HandlingRating=?, AccelerationRating=?, "
                        "LaunchRating=?, BrakingRating=? where Id=?",
                        (m["pi"], m["cls"], m["speed"], m["handling"], m["accel"], m["launch"], m["braking"], cid))
            n += 1
            continue
        x = min(max(pi, 0.27), 1.0)
        new = min(1.0, max(0.01, pi + a * x * x + b * x + c))
        cls = next((i for i, mx in CLASS_LIMITS if new <= mx), CLASS_LIMITS[-1][0])
        out.execute("update main.Data_Car set PerformanceIndex=?, ClassID=?, HandlingRating=?, BrakingRating=? where Id=?",
                    (new, cls, _rating(hr, 0.314, 5.700, 8.5), _rating(br, 0.483, 4.214, 8.3), cid))
        n += 1
    return n


def _measured_pi() -> dict:
    """fh1_measured_pi.json: car id -> PI / class / ratings the game itself computed for the stock car (24 Nov 2026, 85 cars,
    read from the PlayerDatabase of a save with `save_crypt.py`). The fitted curve above still covers every car not listed;
    its error against these 85 cars is rms 0.0195 PI (up to 0.12 for the Tesla), which is why the table exists."""
    p = Path(__file__).with_name("fh1_measured_pi.json")
    return json.loads(p.read_text()) if p.exists() else {}


ENGINE_VOLUME_CAP = 5.0
CMT_XML = re.compile(r"media/audio/cars/CarModelTuning/[^/]+_CMT\.xml$", re.I)


def scale_engine_volume(xml: bytes, scale: float = None) -> bytes:
    k = ENGINE_VOLUME_SCALE if scale is None else scale
    if k == 1.0:
        return xml

    text = xml.decode("latin-1")
    text = re.sub(r"(<EmissionGroupVolumes )((?:\w+=\"[\d.]+\"\s*)+/>)",
                  lambda m: m.group(1) + re.sub(r'(\w+)="([\d.]+)"',
                                                 lambda g: f'{g.group(1)}="{min(float(g.group(2)) * k, ENGINE_VOLUME_CAP):.6f}"',
                                                 m.group(2)), text)
    return text.encode("latin-1")


UI_HP_FACTOR = 1.265      # the game's "+N HP" for a motor part is ~1.265x the peak of torque curve x rpm (CT200h: +12 shown, +9.5 computed)


def _drag_motor_parts(out, extra_hp: float) -> None:
    """Test option: add a NEW motor part (level 4, after stock/street/sport/race) to every motor that adds `extra_hp`
    horsepower: TorqueScale = 1 + extra / base peak. The existing parts keep FM4's own values."""
    import math
    cols = [r[1] for r in out.execute("pragma main.table_info(List_TorqueCurve)")]
    for mid, curve, red in out.execute("select MotorID, TorqueCurveFullThrottleID, RedlineRPM from main.Data_Motor").fetchall():
        row = out.execute("select * from main.List_TorqueCurve where TorqueCurveID=?", (curve,)).fetchone()
        top = out.execute("select ManufacturerID, MassDiff, WeightDistDiff from main.List_UpgradeMotorParts "
                          "where MotorID=? and Level=3", (mid,)).fetchone()
        if not row or not top:
            continue
        r = dict(zip(cols, row)); n = int(r["NumTorqueValues"])
        peak = max(r[f"v{i}"] * r["TorqueScale"] * (red * i / (n - 1)) * 2 * math.pi / 60 / 745.7 for i in range(n))
        scale = 1 + extra_hp / (peak * UI_HP_FACTOR)
        out.execute("insert into main.List_UpgradeMotorParts (Id, MotorID, Level, IsStock, ManufacturerID, MassDiff, "
                    "WeightDistDiff, Price, TorqueScale) values (?, ?, 4, 0, ?, ?, ?, 25000, ?)",
                    (mid * 1000 + 4, mid, top[0], top[1], top[2], scale))
        print(f"  drag motor part {mid}: base {peak * UI_HP_FACTOR:.0f} hp -> new level 4, TorqueScale {scale:.2f} (+{extra_hp:.0f} hp)", flush=True)


BASE_DUPLICATES = {"dod_challenger392_12"}      # base: DOD_ChallengerSRT8392_12


def load_official(paths) -> None:
    import fh1_sources as srcmod
    for path in paths:
        if str(path) not in OFFICIAL_PACKAGES:
            OFFICIAL_PACKAGES.append(str(path))
        pkg = srcmod.DLCPackage(Path(path))
        for blob in pkg.merges():
            with tempfile.NamedTemporaryFile(suffix=".slt", delete=False) as f:
                f.write(blob)
            con = sqlite3.connect(f.name)
            try:
                for (mn,) in con.execute("select MediaName from Data_Car").fetchall():
                    OFFICIAL_MEDIA.add(mn.lower())
                    OFFICIAL_CASE.setdefault(mn.lower(), mn)
            except sqlite3.DatabaseError:
                pass                                     # a merge database without cars (strings, tracks)
            con.close()
            Path(f.name).unlink(missing_ok=True)
        for zf in pkg.zips.values():
            OFFICIAL_FILES.update(n.lower() for n in zf.namelist())
        print(f"official DLC {pkg.display}: {len(OFFICIAL_MEDIA)} cars so far", flush=True)


STRINGTABLES = (b'<?xml version="1.0" ?> \r\n<stringtables> \r\n   <table Name="ContentOffers" /> \r\n'
                b'   <table Name="Data_Car" /> \r\n</stringtables> \r\n')

_PACKAGE_TABLES: dict[str, list] = {}


def _package_tables(path: str) -> list:
    """The string_merge.Table list of one DLC package, read once per run."""
    if path not in _PACKAGE_TABLES:
        import fh1_sources as srcmod
        import string_merge
        problems: list[str] = []
        _PACKAGE_TABLES[path] = string_merge.package_tables(srcmod.DLCPackage(Path(path)), problems=problems)
        for p in problems:
            print(f"warning: string table skipped: {p}", flush=True)
    return _PACKAGE_TABLES[path]


def _other_tables(other_packages, table: str):
    """(label, language, entries) of `table` in the other DLC packages (UDLC ...) in the order given, then in the official
    DLC, the package whose table the game would use first. The callers keep the text a name already has, so UDLC's text wins
    over the official DLC's. A table the other packages and the official DLC ship is hidden by ours (ours has the higher
    priority), so ours has to hold their keys too. label is "official" for the official DLC, "other" for the rest."""
    seen = set()
    for p in other_packages:
        seen.add(str(Path(p).resolve()))
        for t in _package_tables(str(p)):
            if t.name == table:
                yield "other", t.lang, t.entries
    official = [p for p in OFFICIAL_PACKAGES if str(Path(p).resolve()) not in seen]
    official.sort(key=lambda p: -max((t.priority for t in _package_tables(p)), default=0))
    for p in official:
        for t in _package_tables(p):
            if t.name == table:
                yield "official", t.lang, t.entries


def make_string_tables(db_blob: bytes, offer: int, fh1_game, fm4_game, fm4_content=(), other_packages=()) -> dict[str, bytes]:
    """FH1 sorts the Autoshow makes by their List_CarMake strings, so a make named in plain text lands out of
    order. Makes added from FM4 keep FM4's "_&N" references; this writes a List_CarMake.str per language
    (FH1's own strings + the FM4 entries for those references), mounted over the game's like UDLC does.
    Only one mounted List_CarMake table wins, so ours is a superset: every FM4 make (base + DLC packs) and
    every make in other_packages' tables (UDLC), whether or not this pack uses it."""
    import lsb2
    import xlzx
    import fh1_sources as srcmod
    import string_merge
    from fm4_game import FM4GameSource

    con = srcmod.open_db(db_blob)
    refs = set()
    reserved = []                  # makes given a new id (20000 + FM4's): their text lives under reserved keys
    if con.execute("select 1 from sqlite_master where name='List_CarMake'").fetchone():
        for row in con.execute("select DisplayName, Profile from List_CarMake"):
            refs |= {int(v[2:]) & 0xFFFF for v in row if isinstance(v, str) and v.startswith("_&")}
        reserved = con.execute("select ID, DisplayName, Profile from List_CarMake where ID >= 20000").fetchall()
    con.close()
    if not refs:
        return {}

    def tables(game):
        out = {}
        for p in (p for (p, _, _) in game.sv.entries.values()):
            if p.lower().startswith("media/stringtables/") and p.lower().endswith(".zip"):
                z = game.zip(p)
                n = next((n for n in z.namelist() if n.lower() == "list_carmake.str"), None)
                if n:
                    out[Path(p).stem] = lsb2.read(xlzx.read_member(z, n))
        return out
    fh1 = tables(srcmod.open_fh1_game(Path(fh1_game)))
    src4 = FM4GameSource(Path(fm4_game), content=[Path(c) for c in fm4_content if Path(c).exists()])
    fm4 = {k.lower(): v for k, v in tables(src4.game).items()}
    for pkg in src4.packages:          # DLC packs ship their own (fuller) List_CarMake tables, e.g. Porsche
        for zname, zf in pkg.zips.items():
            if "stringtables" not in zname.lower():
                continue
            for n in zf.namelist():
                parts = n.replace("\\", "/").split("/")
                if len(parts) == 2 and parts[1].lower() == "list_carmake.str":
                    # some packs list a key with no text: keep whichever copy has the text
                    cur = {e.key: e for e in fm4.get(parts[0].lower(), [])}
                    for e in lsb2.read(xlzx.read_member(zf, n)):
                        if e.text and not (cur.get(e.key) and cur[e.key].text):
                            cur[e.key] = e
                    fm4[parts[0].lower()] = list(cur.values())
    added_official = 0                 # e.g. UDLC: Media/DLCZips/StringTables_pri_99729/<lang>/List_CarMake.str; the official DLC
    for label, lang, entries in _other_tables(other_packages, "list_carmake"):
        cur = {e.key: e for e in fm4.get(lang, [])}
        n = string_merge.fill_missing(cur, entries)
        fm4[lang] = list(cur.values())
        if label == "official" and lang == "en":
            added_official += n
    if added_official:
        print(f"  List_CarMake: {added_official} makes added from the official DLC's tables", flush=True)
    refs |= {e.key for e in fm4["en"] if e.text}
    alias = {}                     # reserved key -> the FM4 key whose text it carries
    if reserved:
        import sqlite3
        fmdb = sqlite3.connect(src4.db_path() if callable(src4.db_path) else src4.db_path)
        for rid, *new_refs in reserved:
            old_refs = fmdb.execute("select DisplayName, Profile from List_CarMake where ID=?", (rid - 20000,)).fetchone()
            if old_refs:
                for new, old in zip(new_refs, old_refs):
                    alias[int(new[2:]) & 0xFFFF] = int(old[2:]) & 0xFFFF
        fmdb.close()
        clash = [k for k in alias if k in {e.key for e in next(iter(fh1.values()))}]
        if clash:
            raise ValueError(f"reserved make text keys {clash} are already used by FH1")
    files = {}
    for lang, base in fh1.items():
        have = {e.key for e in base}
        src = {e.key: e for e in fm4.get(lang.lower(), fm4["en"])}
        en = {e.key: e for e in fm4["en"]}
        nxt = max(e.ordinal for e in base) + 1
        add = []
        for k in sorted(refs - have):
            e = src.get(alias.get(k, k)) or en.get(alias.get(k, k))
            if e:
                add.append(lsb2.Entry(k, e.text, e.name, nxt)); nxt += 1
        files[f"Media/DLCZips/StringTables_pri_99{offer}/{lang}/List_CarMake.str"] = lsb2.write(base + add)
    zipmount = (f'<?xml version="1.0" ?> \r\n<zipmount> \r\n   <zip Name="StringTables_pri_99{offer}" '
                f'Mount="game:\\Media\\StringTables\\" AltRootPath="game:\\Media\\StringTables\\" ShouldCache="0"  />'
                f'\r\n</zipmount> \r\n').encode()
    files["Media/DLCZips/zipmount.xml"] = zipmount
    files["Media/DLCZips/stringtables.xml"] = STRINGTABLES.replace(
        b"</stringtables>", b'   <table Name="List_CarMake" /> \r\n</stringtables>')
    return files


# Car thumbnails as RLE TGA (~180 KB) like UDLC instead of the official DLCs' uncompressed 864 KB .xds: the
# Autoshow make page lagged on real hardware with our 446 cars but not with UDLC's
# FH1 loads whatever Data_Car.Thumbnail names: its own cars (and the Rally DLC) use .xds, UDLC uses RLE .tga. The
# first TGA test was black only because the database still said .xds. Off by default; FH1_TGA_THUMBS=1 for tests
TGA_THUMBS = os.environ.get("FH1_TGA_THUMBS", "1") == "1"   # default on: slightly smoother make page on hardware (user test)


# v2 used 1.08 (testers saw the reframed car as small). In a car set the FM4 thumbnails sit next to UDLC's, whose
# framing (median car 363 x 162 px, side view 238 px long, ground at y 280) the reframed FM4 renders already match at 1.0
# (measured 7 Nov 2026: 1.08 gave 393 px / 256 px), so 1.0 is the default; FH1_THUMB_SCALE still overrides it.
THUMB_SCALE = float(os.environ.get("FH1_THUMB_SCALE", "1.0"))


def _thumb_tga(xds: bytes) -> bytes:
    """FM4 thumbnail (.xds) -> RLE TGA in FH1's orientation and framing (fh1_thumb.reframe_thumbnail), the car THUMB_SCALE times bigger."""
    import io as _io
    from PIL import Image
    import fh1_thumb
    import thumbs_scale
    a = fh1_thumb.reframe_thumbnail(fh1_thumb.decode_xds_like(xds))
    if THUMB_SCALE != 1.0:
        a = thumbs_scale.scale_array(a, THUMB_SCALE)
    buf = _io.BytesIO()
    Image.fromarray(a, "RGBA").save(buf, "TGA", compression="tga_rle")
    return buf.getvalue()


THUMB_XDS = re.compile(r"/thumbnails/thumbnail_\d+\.xds$", re.I)


# Autoshow brand-page lag (24 Nov 2026): FH1's own thumbnails are 884 KB uncompressed and its biggest brand page holds 16 cars; with FM4
# Imported the biggest pages hold 37-43 cars. Each car also ships a DXT5 .xds (295 KB, gamma-space, see thumbs_to_dxt.py) next to the
# .tga, and Data_Car.Thumbnail names the .xds. The tester said "good enough" and "seems faster on xenia"; a real console and the purchase
# are still untested. FH1_DXT_THUMBS=0 goes back to TGA only.
DXT_THUMBS = TGA_THUMBS and os.environ.get("FH1_DXT_THUMBS", "1") == "1"


def _thumb_pair(xds: bytes) -> tuple[bytes, bytes | None]:
    """(RLE TGA, DXT5 .xds or None) of one thumbnail; the DXT is encoded from the very TGA that ships, so both show the same image."""
    tga = _thumb_tga(xds)
    if not DXT_THUMBS:
        return tga, None
    import io as _io
    import numpy as np
    from PIL import Image
    import thumbs_to_dxt
    rgba = np.asarray(Image.open(_io.BytesIO(tga)).convert("RGBA"))
    return tga, thumbs_to_dxt.encode(rgba)


def _thumb_job(job):
    zp, name = job
    with zipfile.ZipFile(zp) as zr:
        return job, _thumb_pair(zr.read(name))


def _prefetch_thumbs(folders) -> dict:
    """Every car's thumbnail converted to its final TGA in a process pool (decode + reframe + RLE is ~25 ms a car
    and was done one car at a time, once per package written)."""
    from concurrent.futures import ProcessPoolExecutor
    jobs = []
    for folder in folders:
        zp = _parts(Path(folder))[0]
        with zipfile.ZipFile(zp) as zr:
            jobs += [(str(zp), zi.filename) for zi in zr.infolist() if THUMB_XDS.search(zi.filename)]
    if not jobs:
        return {}
    with ProcessPoolExecutor(max_workers=max(1, min((os.cpu_count() or 4) - 2, 12, len(jobs)))) as pool:
        return dict(pool.map(_thumb_job, jobs, chunksize=8))


def _thumb_xds(xds: bytes) -> bytes:
    """Same reframing, written back as the .xds (when TGA thumbnails are switched off)."""
    import fh1_thumb
    return fh1_thumb.encode_xds_like(xds, fh1_thumb.reframe_thumbnail(fh1_thumb.decode_xds_like(xds)))


DATA_CAR_TABLE = 52553       # high 16 bits of every "_&N" reference into Data_Car.str (FH1 and UDLC alike)


def car_name_strings(full_db: bytes, fh1_game, other_packages=()) -> tuple[dict, dict]:
    """FH1 and UDLC store every car's DisplayName / ModelShort as a "_&N" reference into Data_Car.str; ours were
    plain text, and the Autoshow make page (which walks every car's name each frame) lagged on real hardware.
    Give each car of the pack two free Data_Car keys (in car-id order, so every build and every console part
    agrees) -> ({car id: {field: ref}}, {lang: Data_Car.str bytes}). As with List_CarMake only one mounted table
    is used, so it is a superset: FH1's names + other packages' (UDLC) + ours."""
    import lsb2
    import xlzx
    import fh1_sources as srcmod
    import string_merge
    game = srcmod.open_fh1_game(Path(fh1_game))
    tables = {}
    for p in (p for (p, _, _) in game.sv.entries.values()):
        if p.lower().startswith("media/stringtables/") and p.lower().endswith(".zip"):
            z = game.zip(p)
            n = next((n for n in z.namelist() if n.lower() == "data_car.str"), None)
            if n:
                tables[Path(p).stem] = {e.key: e for e in lsb2.read(xlzx.read_member(z, n))}
    added_official = 0                # UDLC: StringTables_pri_99729/<lang>/Data_Car.str (not the unmodified/ copies); the official DLC
    for label, lang_l, entries in _other_tables(other_packages, "data_car"):
        lang = next((l for l in tables if l.lower() == lang_l), None)
        if lang:
            n = string_merge.fill_missing(tables[lang], entries)
            if label == "official" and lang_l == "en":
                added_official += n
    if added_official:
        print(f"  Data_Car: {added_official} names added from the official DLC's tables", flush=True)
    used = set().union(*(t.keys() for t in tables.values()))
    con = srcmod.open_db(full_db)
    rows = con.execute("select Id, DisplayName, ModelShort from Data_Car order by Id").fetchall()
    con.close()
    assign, new, key = {}, [], 0
    for car, disp, short in rows:
        for field, text in (("DisplayName", disp), ("ModelShort", short)):
            if not isinstance(text, str) or text.startswith("_&"):
                continue
            key += 1
            while key in used:
                key += 1
            if key > 0xFFFF:
                raise RuntimeError("Data_Car string table is full")
            used.add(key)
            assign.setdefault(car, {})[field] = f"_&{(DATA_CAR_TABLE << 16) | key}"
            new.append((key, text, f"IDS_{field}_{car}"))
    files = {}
    for lang, t in tables.items():
        entries = sorted(t.values(), key=lambda e: e.ordinal)
        nxt = max((e.ordinal for e in entries), default=0) + 1
        for i, (k, text, name) in enumerate(new):     # car names read the same in every language
            entries.append(lsb2.Entry(k, text, name, nxt + i))
        files[lang] = lsb2.write(entries)
    return assign, files


PLAID_UPGRADE_ID = 306201            # Upgrades.id of the Tesla's extra "Plaid Swap" (FH1's own ids stop at 270)
PLAID_NAME = "Plaid Swap"
PLAID_TEXT = ("Swap in a Plaid tri-motor drive unit and a high-voltage battery pack: a much bigger motor and battery for "
              "ludicrous acceleration.")


EV_AUDIO = re.compile(r"(?i)^media/audio/cars/(Engines/EngineTuning|Engines/HarmonicTuning|CarModelTuning)/"
                      r"((?:TES_RoadsterS_11|NIS_Leaf_11|NIS_LeafFM_11)_(?:ET|CMT)\.xml|EV_Exh_HT\.xml)$")


def ev_audio_mounts(folders, offer, pkg_files) -> dict:
    """Official packs declare their tuning files as MOUNTED folders in zipmount.xml (EngineTuning_pri_1850 -> game:\\Media\\audio\\cars\\
    Engines\\EngineTuning\\ ...) and the game reads car audio tuning only through those mounts (Xenia log: the Tesla's _ET.xml is asked
    for in enginetuning_pri_NNNN only, never in our pack; the shipped EV_Exh_HT.xml was never asked for). This pack's tuning files
    for the electric cars get the same three mounts."""
    mounts = {"Engines/EngineTuning": ("EngineTuning", "Engines\\EngineTuning"),
              "Engines/HarmonicTuning": ("HarmonicTuning", "Engines\\HarmonicTuning"),
              "CarModelTuning": ("CarModelTuning", "CarModelTuning")}
    files, used = {}, {}
    for folder in folders:
        for zp in (Path(folder) / "Media" / "DLCZips").glob("*_pri_99.zip"):
            with zipfile.ZipFile(zp) as zf:
                for n in zf.namelist():
                    m = EV_AUDIO.match(n)
                    if m:
                        kind = next(k for k in mounts if k.lower() == m.group(1).lower())
                        files[f"Media/DLCZips/{mounts[kind][0]}_pri_99{offer}/{m.group(2).replace('NIS_Leaf_11', 'NIS_LeafFM_11')}"] = zf.read(n)
                        used[kind] = True
    xml = pkg_files.get("Media/DLCZips/zipmount.xml", b'<?xml version="1.0" ?> \r\n<zipmount> \r\n</zipmount> \r\n')
    add = "".join(f'   <zip Name="{mounts[k][0]}_pri_99{offer}" Mount="game:\\Media\\audio\\cars\\{mounts[k][1]}\\" '
                  f'AltRootPath="game:\\Media\\audio\\cars\\{mounts[k][1]}\\" ShouldCache="0" /> \r\n' for k in used)
    files["Media/DLCZips/zipmount.xml"] = xml.replace(b"</zipmount>", add.encode() + b"</zipmount>")
    print(f"EV audio mounts: {len(files) - 1} tuning files in {len(used)} mounted folders", flush=True)
    return files


TESLA_AWD_DRIVETRAIN = 40717        # new Data_Drivetrain id of the Tesla's AWD swap (FM4's own RWD one is 20717)
TESLA_LONG_GEAR = 4.85               # overall reduction of the Tesla's gearbox UPGRADE: ~170 mph at the 10,500 rpm limit (stock 6.55 = 126 mph)


def add_tesla_drivetrain(out, base, other_packages=()):
    """Tesla (mid-engine RWD, one gear): (1) PowertrainId 2 = RWD mid (the Leaf donor had left 0 = FWD front); (2) the gearbox UPGRADE
    row gets long gears for the Plaid Swap (stock unchanged); (3) a NEW "AWD swap" drivetrain: Data_Drivetrain + List_UpgradeDrivetrain
    (PowertrainId 5 = AWD mid) + clutch / differential / driveline / transmission rows, copied from the Tesla's own and from an FH1
    AWD swap (differentials); (4) clutch capacity raised so the Plaid's torque is not capped."""
    car = out.execute("select Id from main.Data_Car where MediaName='TES_RoadsterS_11'").fetchone()
    if not car:
        return
    car = car[0]
    old = out.execute("select DrivetrainID from main.List_UpgradeDrivetrain where Ordinal=? and IsStock=1", (car,)).fetchone()[0]
    out.execute("update main.List_UpgradeDrivetrain set PowertrainId=2 where Ordinal=?", (car,))
    out.execute("update main.Data_Car set PowertrainID=2 where Id=?", (car,))
    out.execute("update main.List_UpgradeDrivetrainClutch set ClutchMaxTorque=max(ClutchMaxTorque, 2500) where DrivetrainID=?", (old,))
    new = TESLA_AWD_DRIVETRAIN
    for t in ("Data_Drivetrain", "List_UpgradeDrivetrain", "List_UpgradeDrivetrainClutch", "List_UpgradeDrivetrainDifferential",
              "List_UpgradeDrivetrainDriveline", "List_UpgradeDrivetrainTransmission"):
        out.execute(f"delete from main.{t} where " + ("DrivetrainID" if t != "List_UpgradeDrivetrainDriveline" else "DrivetrainId") + "=?", (new,))
    def clone(t, key, src_db, src_id, ident=True):
        cols = [c[1] for c in src_db.execute(f'pragma table_info("{t}")')]
        for r in src_db.execute(f'select * from "{t}" where "{key}"=?', (src_id,)).fetchall():
            d = dict(zip(cols, r)); d[key] = new
            if ident and "Id" in d:
                d["Id"] = new * 1000 + (d["Id"] % 1000)
            out.execute(f'insert into main.{t} ({",".join(cols)}) values ({",".join("?" * len(cols))})', [d[c] for c in cols])
    # template for the AWD swap: an FM4 car's AWD-mid swap (FH1's own data has none): this pack's own rows, else another package's
    sources = [out, base]
    for p in other_packages:
        for slt in Path(p).glob("Media/DLCZips/*_pri_99/Media/db/patch/*.slt"):
            sources.append(sqlite3.connect(f"{slt.resolve().as_uri()}?mode=ro", uri=True))
    exsrc = ex = None
    for s in sources:
        try:
            ex = s.execute("select * from List_UpgradeDrivetrain where IsStock=0 and PowertrainId=5 limit 1").fetchone()
        except sqlite3.Error:
            ex = None
        if ex:
            exsrc = s
            break
    if not ex:
        raise RuntimeError("no AWD-mid swap row anywhere to copy the Tesla's AWD swap from")
    excols = [c[1] for c in exsrc.execute("pragma table_info(List_UpgradeDrivetrain)")]
    ex = dict(zip(excols, ex))
    row = out.execute("select * from main.Data_Drivetrain where DrivetrainID=?", (old,)).fetchone()
    out.execute("insert into main.Data_Drivetrain (DrivetrainID, DrivetypeID, EngineMountingDirection) values (?, 3, ?)", (new, row[2]))
    ex.update(Id=car * 1000 + 1, Ordinal=car, DrivetrainID=new, PowertrainId=5, Level=1, IsStock=0)
    out.execute(f'insert into main.List_UpgradeDrivetrain ({",".join(excols)}) values ({",".join("?" * len(excols))})', [ex[c] for c in excols])
    for t, key in (("List_UpgradeDrivetrainClutch", "DrivetrainID"), ("List_UpgradeDrivetrainDriveline", "DrivetrainId"),
                   ("List_UpgradeDrivetrainTransmission", "DrivetrainID")):
        clone(t, key, out, old)
    # long gears on the AWD swap (the shop hides a one-gear car's gearbox upgrade; the AWD swap is a part it shows): Plaid + AWD = ~170 mph
    out.execute("update main.List_UpgradeDrivetrainTransmission set GearRatio1=? where DrivetrainID=?", (TESLA_LONG_GEAR / 3.12, new))
    exdt = ex["DrivetrainID"] if "DrivetrainID" in ex and ex["DrivetrainID"] != new else exsrc.execute(
        "select DrivetrainID from List_UpgradeDrivetrain where IsStock=0 and PowertrainId=5 limit 1").fetchone()[0]
    clone("List_UpgradeDrivetrainDifferential", "DrivetrainID", exsrc, exdt)
    if not out.execute("select 1 from main.List_UpgradeDrivetrainDifferential where DrivetrainID=?", (new,)).fetchone():
        # the template AWD swap's differential rows live in ANOTHER part's database (a drivetrain is shared between parts), so nothing was copied:
        # without a differential row the AWD swap crashes the game when bought / selected (found 29 Nov 2026, same null-record class as a stale
        # saved part). Use the Tesla's own stock differential rows.
        clone("List_UpgradeDrivetrainDifferential", "DrivetrainID", out, old)
        print(f"  (no differential rows for the AWD template in this part: used the Tesla's own)", flush=True)
    print(f"Tesla drivetrain: PowertrainId 2, long gear {TESLA_LONG_GEAR}:1 upgrade, AWD swap drivetrain {new} (differential from FH1 {exdt})", flush=True)


def add_plaid_upgrade(out, fh1_game, other_packages, offer) -> dict[str, bytes]:
    """The Tesla's extra Level 4 motor upgrade: one Upgrades row (TypeId 58 = Motor and Battery) whose Name / Description are two
    new entries of a superset Upgrades.str (FH1's own + other packages' + ours), mounted like our Data_Car / List_CarMake tables.
    Returns the package files (Upgrades.str per language); the caller adds "Upgrades" to stringtables.xml."""
    import lsb2
    import xlzx
    import fh1_sources as srcmod
    import string_merge
    game = srcmod.open_fh1_game(Path(fh1_game))
    base = srcmod.open_db(game.gamedb)
    row = base.execute("select * from Upgrades where id=262").fetchone()                  # FH1's Race Motor and Battery Parts
    cols = [c[1] for c in base.execute("pragma table_info(Upgrades)")]
    if not out.execute("select 1 from main.sqlite_master where name='Upgrades'").fetchone():
        out.execute(base.execute("select sql from sqlite_master where name='Upgrades'").fetchone()[0])
    table_id = int(dict(zip(cols, row))["Name"][2:]) >> 16
    tables = {}
    for p in (p for (p, _, _) in game.sv.entries.values()):
        if p.lower().startswith("media/stringtables/") and p.lower().endswith(".zip"):
            z = game.zip(p)
            n = next((n for n in z.namelist() if n.lower() == "upgrades.str"), None)
            if n:
                tables[Path(p).stem] = {e.key: e for e in lsb2.read(xlzx.read_member(z, n))}
    for _label, lang_l, entries in _other_tables(other_packages, "upgrades"):
        lang = next((l for l in tables if l.lower() == lang_l), None)
        if lang:
            string_merge.fill_missing(tables[lang], entries)
    used = set().union(*(t.keys() for t in tables.values()))
    keys = []
    k = 0xFFF0
    while len(keys) < 2:
        if k not in used:
            keys.append(k)
        k -= 1
    name_ref, desc_ref = (f"_&{(table_id << 16) | k}" for k in keys)
    add_tesla_drivetrain(out, base, other_packages)
    d = dict(zip(cols, row))
    d.update(id=PLAID_UPGRADE_ID, Level=4, Name=name_ref, Description=desc_ref)
    out.execute("delete from main.Upgrades where id=?", (PLAID_UPGRADE_ID,))
    out.execute(f'insert into main.Upgrades ({",".join(cols)}) values ({",".join("?" * len(cols))})', [d[c] for c in cols])
    files = {}
    for lang, t in tables.items():
        entries = sorted(t.values(), key=lambda e: e.ordinal)
        nxt = max((e.ordinal for e in entries), default=0) + 1
        entries.append(lsb2.Entry(keys[0], PLAID_NAME, "IDS_Name_PlaidSwap", nxt))
        entries.append(lsb2.Entry(keys[1], PLAID_TEXT, "IDS_Description_PlaidSwap", nxt + 1))
        files[f"Media/DLCZips/StringTables_pri_99{offer}/{lang}/Upgrades.str"] = lsb2.write(entries)
    print(f"Plaid Swap: Upgrades row {PLAID_UPGRADE_ID}, strings {keys} in {len(files)} languages", flush=True)
    return files


def _parts(folder: Path):
    dz = folder / "Media" / "DLCZips"
    zp = next(dz.glob("*_pri_99.zip"))
    db = next(dz.glob("*_pri_99/Media/db/patch/*_merge.slt"))
    return zp, db


ZIP_LIMIT = 900 * 1024 * 1024        # per DLC zip; UDLC's whole package is ~1 GB


def _stamp(path: Path):
    s = path.stat()
    return [str(path.resolve()), s.st_size, s.st_mtime_ns]


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _cache_hit(path, signature):
    try:
        meta = json.loads(path.with_suffix('.json').read_text())
        return meta == {'signature': signature, 'output': _stamp(path)}
    except (OSError, ValueError):
        return False


def _record_cache(path, signature):
    path.with_suffix('.json').write_text(json.dumps({'signature': signature, 'output': _stamp(path)}))


def _cached_string_tables(cache, db_blob, offer, fh1_game, fm4_game, fm4_content, other_packages):
    # Invalidate on source-file changes, the make rows, or any reader implementation
    # change. Never reuse a table merely because the game folder has the same name.
    sources = []
    for value in [fh1_game, fm4_game, *fm4_content, *other_packages, *OFFICIAL_PACKAGES]:
        p = Path(value)
        sources.append(_stamp(p))
        if p.is_dir():
            sources.extend(_stamp(f) for f in sorted(p.rglob('*')) if f.is_file())
    con = sqlite3.connect(':memory:')
    con.deserialize(db_blob)
    rows = con.execute('select DisplayName, Profile from List_CarMake').fetchall()
    con.close()
    code = [(p.name, hashlib.sha256(p.read_bytes()).hexdigest()) for p in sorted(Path(__file__).parent.glob('*.py'))]
    signature = _digest([offer, rows, sources, code])
    path = cache / 'stringtables.zip'
    if _cache_hit(path, signature):
        with zipfile.ZipFile(path) as z:
            return {n: z.read(n) for n in z.namelist()}
    files = make_string_tables(db_blob, offer, fh1_game, fm4_game, fm4_content, other_packages)
    temp = path.with_suffix('.tmp')
    with zipfile.ZipFile(temp, 'w') as z:
        for n, data in files.items():
            z.writestr(n, data)
    os.replace(temp, path)
    _record_cache(path, signature)
    return files


def _copy_raw(zr: zipfile.ZipFile, zi: zipfile.ZipInfo, zw: zipfile.ZipFile, name: str | None = None):
    """Copy one member's compressed bytes into zw as they are. Recompressing 4.8 GB on one core was most of
    the pack time; the cars' own zips are already deflated."""
    zr.fp.seek(zi.header_offset)
    head = zr.fp.read(30)
    if head[:4] != b"PK\x03\x04":
        raise ValueError(f"bad local header for {zi.filename}")
    zr.fp.seek(zi.header_offset + 30 + int.from_bytes(head[26:28], "little") + int.from_bytes(head[28:30], "little"))
    raw = zr.fp.read(zi.compress_size)
    out = zipfile.ZipInfo(name or zi.filename, zi.date_time)
    out.compress_type, out.CRC = zi.compress_type, zi.CRC
    out.compress_size, out.file_size = zi.compress_size, zi.file_size
    out.external_attr, out.create_system = zi.external_attr, zi.create_system
    out.flag_bits = zi.flag_bits & ~0x08          # sizes are known: no data descriptor
    out.header_offset = zw.fp.tell()
    zw.fp.write(out.FileHeader())
    zw.fp.write(raw)
    zw.filelist.append(out)
    zw.NameToInfo[out.filename] = out
    zw.start_dir = zw.fp.tell()
    zw._didModify = True


def _write_archive(job, thumbs, renames=None) -> None:
    """One pack archive, streamed straight to disk: members copied compressed as they are, thumbnails as TGA."""
    cached_zip, signature, plan = job
    temp_zip = cached_zip.with_suffix('.tmp')
    with zipfile.ZipFile(temp_zip, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zw:
        for zp, dbp, members in plan:
            with zipfile.ZipFile(zp) as zr:
                ren = (renames or {}).get(str(zp))
                for zi in members:
                    if THUMB_XDS.search(zi.filename):
                        if TGA_THUMBS:
                            tga, dxt = thumbs.get((str(zp), zi.filename)) or _thumb_pair(zr.read(zi))
                            zw.writestr(zi.filename[:-4] + ".tga", tga)
                            if dxt is not None:
                                zw.writestr(zi.filename, dxt)
                        else:
                            zw.writestr(zi.filename, _thumb_xds(zr.read(zi)))
                    elif CMT_XML.search(zi.filename) and ENGINE_VOLUME_SCALE != 1.0:
                        zw.writestr(_rn(zi.filename, ren) if ren else zi.filename, scale_engine_volume(zr.read(zi)))
                    else:
                        _copy_raw(zr, zi, zw, _rn(zi.filename, ren) if ren else None)
    os.replace(temp_zip, cached_zip)  # fresh inode: installed hard links stay untouched
    _record_cache(cached_zip, signature)


_BASE_KEYS = {}


def fh1_base_keys(fh1_game) -> dict[str, set]:
    """{table: set of primary-key tuples} of FH1's base database (cached per game folder)."""
    key = str(fh1_game)
    if key not in _BASE_KEYS:
        import fh1_sources as srcmod
        con = srcmod.open_db(srcmod.open_fh1_game(Path(fh1_game)).gamedb)
        out = {}
        for (t,) in con.execute("select name from sqlite_master where type='table'"):
            pk = [r[1] for r in con.execute(f'pragma table_info("{t}")') if r[5]]
            if pk:
                out[t] = {tuple(r) for r in con.execute(f'select {",".join(chr(34) + c + chr(34) for c in pk)} from "{t}"')}
        con.close()
        _BASE_KEYS[key] = out
    return _BASE_KEYS[key]


def mirror_db_patches(pkg_files: dict) -> int:
    """Every database patch is also written to Media/db/patth/. A custom xex for modsdb.slt users reads media\\db\\patth\\ instead of
    media\\db\\patch\\ (Warshack4874, 16 Nov 2026); the stock xex only reads patch\\, so with both folders present each build of the game
    reads exactly one of them and nothing is applied twice. -> number of files added."""
    added = 0
    for n in [n for n in pkg_files if "/Media/db/patch/" in n]:
        twin = n.replace("/Media/db/patch/", "/Media/db/patth/")
        if twin not in pkg_files:
            pkg_files[twin] = pkg_files[n]
            added += 1
    return added


def combine(folders: list[Path], out_dir: Path, offer: int, name: str,
            fh1_game=None, fm4_game=None, fm4_content=(), other_packages=(), console=True,
            seen=None, prior_db=None, strings_db=None, icon: bytes | None = None, db_only=False,
            title_icon: bytes | None = None) -> tuple[Path, Path]:
    """icon: 64x64 PNG for the console's storage menu; title_icon: the header's title image (default: the same PNG).
    db_only: return (None, the combined database) without building any archive or package.
    seen / prior_db: files and rows already shipped by an earlier part of a split pack (skipped here);
    strings_db: the whole pack's database, so every part carries the full make string table."""
    offer_hex = f"4D5309C9{offer:04d}FFFF"
    offer_id = int(offer_hex, 16)
    t0 = time.perf_counter()
    thumbs = _prefetch_thumbs(folders) if TGA_THUMBS and not db_only else {}
    t1 = time.perf_counter()
    # FH1 hung at boot mounting a 2.95 GB DLC zip (signed 32-bit offsets, presumably). UDLC ships ~1 GB and
    # mounts several *_pri_*.zip per package, so the cars are split over zips of at most ZIP_LIMIT bytes,
    # each car's files (car, wheels, audio, thumbnail = one source package) kept together in one zip.
    bins, size = [[]], 0
    for folder in folders:
        s = _parts(Path(folder))[0].stat().st_size
        if bins[-1] and size + s > ZIP_LIMIT:
            bins.append([]); size = 0
        bins[-1].append(folder); size += s
    zips = {}
    seen = {} if seen is None else seen
    cache = Path(out_dir) / 'pack_cache' / str(offer)
    cache.mkdir(parents=True, exist_ok=True)
    code_key = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    reused = 0
    jobs = []
    renames = {}                       # per-car archive path -> (old MediaName, new MediaName)
    official_dups: set[str] = set()
    udlc_media = other_package_media(other_packages)       # cars another package (UDLC) already defines
    tmp = tempfile.NamedTemporaryFile(suffix=".slt", delete=False); tmp.close()
    out = sqlite3.connect(tmp.name)
    if prior_db:
        out.execute("attach database ? as prior", (str(prior_db),))
    cars = []
    offer_row = None

    base_keys = fh1_base_keys(fh1_game) if fh1_game else {}
    skipped_base = {}

    def in_base(t, cols, pk, row):
        """FH1's base database already has this key: FM4-era rows FH1 kept for cars it dropped (CameraOverrides,
        CarExceptions, body / upgrade rows keyed car id * 1000 + n). FM4 cars keep FM4's ids (fm4_car_ids.json),
        so these are the same car's rows: FH1's copy is used and ours left out, as UDLC does. Data_Car never."""
        if not pk or t == "Data_Car" or t not in base_keys:
            return False
        if tuple(row[cols.index(k)] for k in pk) in base_keys[t]:
            skipped_base[t] = skipped_base.get(t, 0) + 1
            return True
        return False

    def in_prior(t, cols, pk, row):
        """A shared row an earlier part already ships (FH1 merges both parts: a second copy = duplicate key)."""
        if not prior_db or not pk or not out.execute(
                "select 1 from prior.sqlite_master where type='table' and name=?", (t,)).fetchone():
            return False
        key = [row[cols.index(k)] for k in pk]
        old = out.execute(f'select * from prior."{t}" where {" and ".join(chr(34) + k + chr(34) + "=?" for k in pk)}',
                          key).fetchone()
        if old is not None and tuple(old) != tuple(row):
            raise ValueError(f"{t} key {key} differs between pack parts")
        return old is not None
    for bi, group in enumerate(bins):
      zname = f"{offer}_pri_99.zip" if bi == 0 else f"{offer}part{bi + 1}_pri_99.zip"
      plan = []
      for folder in group:
        zp, dbp = _parts(Path(folder))
        dup = None
        if True:
            c = sqlite3.connect(dbp)
            row = c.execute("select Id, MediaName from Data_Car").fetchone()
            c.close()
            if row and row[1].lower() in RENAMES:
                renames[str(zp)] = (row[1], RENAMES[row[1].lower()])
            if row and (row[1].lower() in OFFICIAL_MEDIA or OFFICIAL_ALIASES.get(row[1].lower()) in OFFICIAL_MEDIA
                        or row[1].lower() in BASE_DUPLICATES):
                dup = (row[0], row[1].lower())
                official_dups.add(dup[1])
            if row and not dup and str(zp) not in renames and row[1].lower() in udlc_media:
                renames[str(zp)] = (row[1], fm_name(row[1]))      # own file paths: UDLC's files serve UDLC's car
        with zipfile.ZipFile(zp) as zr:
            members = []
            for zi in zr.infolist():
                key = zi.filename.lower()
                if dup and (key.startswith(f"media/cars/{dup[1]}/") or key in OFFICIAL_FILES
                            or re.search(rf"/thumbnails/thumbnail_{dup[0]}\.(xds|tga)$", key)):
                    continue                    # the official DLC's copy serves this car
                if key in seen:
                    if seen[key] != zi.CRC and not key.startswith('media/wheels/'):
                        raise ValueError(f'{zi.filename} differs between packages')
                    continue
                seen[key] = zi.CRC
                members.append(zi)
            plan.append((zp, dbp, members))
      signature = _digest([code_key, [[_stamp(zp), [zi.filename for zi in members], renames.get(str(zp))]
                                      for zp, _, members in plan]])
      cached_zip = cache / zname
      hit = False if db_only else _cache_hit(cached_zip, signature)
      reused += int(hit)
      if not (hit or db_only):
          jobs.append((cached_zip, signature, plan))         # the archives are written together, after the rows
      for zp, dbp, members in plan:
            src = sqlite3.connect(dbp)
            for t, sql in src.execute("select name, sql from sqlite_master where type='table'"):
                if not out.execute("select 1 from sqlite_master where name=?", (t,)).fetchone():
                    out.execute(sql)
                if t == "ContentOffers":
                    if offer_row is None:
                        cols = [c[1] for c in src.execute('pragma table_info("ContentOffers")')]
                        offer_row = dict(zip(cols, src.execute("select * from ContentOffers").fetchone()))
                    continue
                if t == "ContentOffersMapping":
                    continue
                rows = src.execute(f'select * from "{t}"').fetchall()
                pk = [c[1] for c in out.execute(f'pragma main.table_info("{t}")') if c[5]]
                tcols = [c[1] for c in out.execute(f'pragma main.table_info("{t}")')]
                for row in rows:
                    if in_prior(t, tcols, pk, row) or in_base(t, tcols, pk, row):
                        continue
                    try:
                        out.execute(f'insert into "{t}" values ({",".join("?" * len(row))})', row)
                    except sqlite3.IntegrityError:
                        # shared rows (e.g. List_AeroPhysics setups used by several cars) arrive once per car
                        cols = tcols
                        key = [row[cols.index(k)] for k in pk]
                        old = out.execute(f'select * from main."{t}" where {" and ".join(chr(34) + k + chr(34) + "=?" for k in pk)}', key).fetchone()
                        if tuple(old) != tuple(row):
                            raise ValueError(f"{t} key {key} differs between cars")
            cars += [r[0] for r in src.execute("select Id from Data_Car")]
            src.close()
      if not db_only:
          zips[f"Media/DLCZips/{zname}"] = cached_zip
    if jobs:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(len(jobs), 6)) as pool:
            list(pool.map(lambda j: _write_archive(j, thumbs, renames), jobs))      # file I/O: threads overlap the reads/writes
    t2 = time.perf_counter()
    if skipped_base:
        print("rows FH1 already has (its copy is used): " + ", ".join(f"{t} {n}" for t, n in sorted(skipped_base.items())),
              flush=True)
    print(f'pack: {reused}/{len(bins)} archives reused, {len(bins) - reused} rebuilt '
          f'(thumbnails {t1 - t0:.1f}s, archives+rows {t2 - t1:.1f}s)', flush=True)
    # one offer for the whole pack, one mapping row per car (same shape as import_car writes)
    old_offer_num = offer_row["ID"][8:12] if "ID" in offer_row else None
    for k, v in list(offer_row.items()):
        if k.lower() == "id":
            offer_row[k] = offer_hex
        elif k.lower() == "offerid":
            offer_row[k] = offer_id
        elif isinstance(v, int) and old_offer_num and v == int(old_offer_num):
            offer_row[k] = offer
    out.execute(f'insert into ContentOffers ({",".join(offer_row)}) values ({",".join("?" * len(offer_row))})',
                list(offer_row.values()))
    for i, car in enumerate(cars):
        out.execute("insert into ContentOffersMapping values (?, ?, ?, 1)", (offer * 1000 + i, offer_id, car))
    if official_dups:                  # the official DLC's car is the one in the Autoshow
        out.execute(f"update main.Data_Car set IsUnicorn=1 where lower(MediaName) in ({','.join('?' * len(official_dups))})",
                    sorted(official_dups))
        print(f"official DLC ships {len(official_dups)} of these cars: kept hidden: {', '.join(sorted(official_dups))}", flush=True)
        # A save from an older version may OWN the hidden FM4 copy. Where the official / base car has another MediaName (FER_512TR_91 ->
        # FER_512TR_HZN_91, ...), point the hidden row at it: otherwise the owned car has no model, wheels or sound (the files were dropped).
        targets = dict(OFFICIAL_ALIASES)
        targets["dod_challenger392_12"] = "dod_challengersrt8392_12"      # the base game's own Challenger SRT8 392
        for fm_name_l in sorted(official_dups):
            tgt = targets.get(fm_name_l)
            if tgt:
                spelled = OFFICIAL_CASE.get(tgt) or {"dod_challengersrt8392_12": "DOD_ChallengerSRT8392_12"}.get(tgt)
                if spelled:
                    out.execute("update main.Data_Car set MediaName=? where lower(MediaName)=?", (spelled, fm_name_l))
                    print(f"  hidden owned-save copy {fm_name_l} -> media {spelled}", flush=True)
    for old, new in renames.values():
        _apply_db_rename(out, old, new)
    hide = []                          # [(car id, original MediaName)]: hidden when another package shows the same car
    for old, new in renames.values():
        row = out.execute("select Id from main.Data_Car where MediaName=?", (new,)).fetchone()
        if row:
            hide.append((row[0], old))
    if hide:
        shared = sorted(o for _, o in hide if o.lower() in udlc_media)
        print(f"{len(hide)} cars have their own file names ({len(shared)} of them are also in another package, e.g. UDLC) "
              f"and are hidden when that package shows the same car", flush=True)
    # A hybrid's engine config must agree with its motor's: FM4 has Prius/CT200h/Volt at 9 in both Data_Car and Data_Motor
    # (the CR-Z at 8 in both). A leftover 9 -> 8 mapping of Data_Car alone left the car at 8 and the motor at 9, and cars
    # with that mismatch crashed when the garage rebuilt them from a save. All motor cars now use 9 in both (config 9
    # is also the one that shows the "Motor and Battery" upgrades).
    # The two PURELY ELECTRIC cars (Tesla Roadster, Leaf) are not hybrids: List_EngineConfig 6 = "E" (electric), 9 = "SPH" (series-
    # parallel hybrid). They get config 6 in Data_Car AND Data_Motor, 0 cylinders (List_Cylinders 10) and aspiration "None"
    # (List_Aspiration 8); they keep the one stock engine row the game needs for its engine-tuning lookup.
    EV = "('TES_RoadsterS_11','NIS_Leaf_11','NIS_LeafFM_11')"
    # FH1_EV_CONFIG=9 is the CONFIG THE WORKING HYBRIDS USE: with config 6 the game stores "no engine" for the car, so a reloaded
    # garage car looks up engine -1, gets the error text as the engine name and asks for "Attempt to access invalid field or
    # record_ET.xml" (endless load, then a grey world on relaunch; seen again 1 Nov 2026 with config 6 + an engine row).
    evcfg = int(__import__("os").environ.get("FH1_EV_CONFIG", "9"))      # 9 = the config the working hybrids use; 6 broke reloads (proven 1 Nov 2026)
    out.execute(f"update main.Data_Car set EngineConfigID={evcfg}, CylinderID=10, AspirationTypeId=8 where MediaName in {EV}")
    out.execute(f"update main.Data_Motor set ConfigID={evcfg} where MediaName in {EV}")
    # PLAIN-TEXT names: the EV pack's own name keys (_&3444113409, ...) collide with the main pack's (the Tesla showed as "Tesla
    # 2000GT" = the Toyota 2000GT's key), and FH1 shows plain text in DisplayName / ModelShort as it is.
    # an electric car has no displacement: the stock displacement part row carried the Leaf's 1.2 L ("DISPL 1.2 L" on the stats screen)
    out.execute(f"update main.List_UpgradeEngineDisplacement set Disp=0 where EngineID in "
                f"(select e.EngineID from main.Data_Engine e where e.MediaName in {EV})")
    # The Tesla's own three motor tiers stay FM4's (user: "I don't want the normal in-game motor changes modded"); on top of them an
    # EXTRA upgrade "Plaid Swap" (Level 4: Upgrades row + two Upgrades.str strings, see plaid_strings) with a bigger motor AND battery.
    plaid_pending = False
    plaid = bool(out.execute("select 1 from main.Data_Car where MediaName='TES_RoadsterS_11'").fetchone())
    if plaid:
        mid = out.execute("select MotorID from main.Data_Motor where MediaName='TES_RoadsterS_11'").fetchone()[0]
        top = out.execute("select ManufacturerID, MassDiff, WeightDistDiff from main.List_UpgradeMotorParts where MotorID=? "
                          "order by Level desc limit 1", (mid,)).fetchone()
        out.execute("delete from main.List_UpgradeMotorParts where MotorID=? and Level=4", (mid,))
        out.execute("insert into main.List_UpgradeMotorParts (Id, MotorID, Level, IsStock, ManufacturerID, MassDiff, WeightDistDiff, "
                    "Price, TorqueScale) values (?, ?, 4, 0, ?, ?, ?, 30000, 3.54)",
                    (mid * 1000 + 4, mid, top[0], (top[1] or 0) + 45.0, top[2]))      # ~1020 hp (288 x 3.54); +45 kg: the bigger battery
        plaid_pending = True
    for media, disp, short in (("TES_RoadsterS_11", "2011 Tesla Roadster Sport", "Roadster Sport"),
                               ("NIS_LeafFM_11", "2011 Nissan Leaf", "Leaf")):
        out.execute("update main.Data_Car set DisplayName=?, ModelShort=? where MediaName=?", (disp, short, media))
    out.execute(f"update main.Data_Car set EngineConfigID=9 where EngineConfigID<>9 and MediaName not in {EV} and Id in "
                "(select Ordinal from main.List_UpgradeMotor)")
    out.execute(f"update main.Data_Motor set ConfigID=9 where ConfigID<>9 and MediaName not in {EV}")
    # FM4 puts every hybrid in model family 38, and FH1's only car in family 38 is its NPC Prius (unselectable traffic
    # car). The garage resolves a car's family siblings, so a hybrid reloaded from a save pulled in that NPC Prius and
    # crashed in the garage (log: the NPC Prius loads next to the CT200h every time). The four hybrids are the only cars
    # of ours whose FH1 family siblings are all non-buyable; cars with no sibling at all (Porsche family 39) work. Family 40
    # is used by no car in FH1, its DLC or UDLC.
    out.execute("update main.Data_Car set FamilyModelID=40 where Id in (select Ordinal from main.List_UpgradeMotor)")
    # FM4's Level 4 tyre is the drag tyre; a separate drag-tyre mod is being made for the game, and FH1 itself never goes
    # past Level 3 in a category, so it is not shipped.
    out.execute("delete from main.List_UpgradeTireCompound where Level>3")
    print(f"PI / class / Handling / Braking calibrated to FH1's own calculation for {calibrate_to_fh1(out)} cars", flush=True)
    if DRAG_MOTOR_HP > 0:              # test option: FH1_DRAG_MOTOR_HP=700 makes each hybrid's top motor part add that much power
        _drag_motor_parts(out, DRAG_MOTOR_HP)
    # safety net for cached cars built before fm4_game.merge dropped it: a motor row of a car that has a stock engine
    # (a hybrid run as a plain engine car) points at a Data_Motor row that is not shipped
    out.execute("delete from main.List_UpgradeMotor where Ordinal in "
                "(select Ordinal from main.List_UpgradeEngine where IsStock=1) "
                "and MotorID not in (select MotorID from main.Data_Motor)")
    if TGA_THUMBS and not DXT_THUMBS:  # the thumbnails were written as .tga only: point the database at them
        out.execute("update main.Data_Car set Thumbnail = replace(Thumbnail, '.xds', '.tga')")
    car_strings, plaid_files = {}, {}
    if fh1_game and plaid_pending:
        plaid_files = add_plaid_upgrade(out, fh1_game, other_packages, offer)
    if fh1_game:                       # car names as Data_Car.str references (see car_name_strings)
        out.commit()
        full = strings_db or Path(tmp.name).read_bytes()
        assign, car_strings = car_name_strings(full, fh1_game, other_packages)
        for car, fields in assign.items():
            for field, ref in fields.items():
                out.execute(f'update main.Data_Car set "{field}"=? where Id=?', (ref, car))
    out.commit()
    if prior_db:
        out.execute("detach database prior")
    out.close()
    if os.environ.get("FM4_RALLY_PARTS", "1") == "1":      # rally tyre / suspension / gearbox rows the title update gives base cars (rally_parts.py)
        import rally_parts
        print("  rally parts:", rally_parts.apply(tmp.name), flush=True)
    db_blob = Path(tmp.name).read_bytes()
    Path(tmp.name).unlink(missing_ok=True)
    t3 = time.perf_counter()
    if db_only:
        print(f'  database only: {t3 - t0:.1f}s', flush=True)
        return None, db_blob

    pkg_files = {f"Media/{offer}.puboffer": b" \r\n", **zips,
                 f"Media/DLCZips/{offer}_pri_99/Media/db/patch/{offer}00_merge.slt": db_blob,
                 "Media/DLCZips/stringtables.xml": STRINGTABLES}
    # numbered after the part's own patch (offer * 100) and every other package's
    pkg_files[f"Media/DLCZips/{offer}_pri_99/Media/db/patch/{offer}50_execute.sql"] = (
        hide_duplicates_sql(hide) + CLASS_R1_CAP_SQL).encode("ascii")
    for folder in folders:             # loose files next to each car's database (engine sound banks)
        for pri in (Path(folder) / "Media" / "DLCZips").glob("*_pri_99"):
            for f in pri.rglob("*"):
                rel = f.relative_to(pri).as_posix()
                if f.is_file() and not rel.lower().startswith("media/db/"):
                    pkg_files.setdefault(f"Media/DLCZips/{offer}_pri_99/{rel}", f.read_bytes())
    if fh1_game and fm4_game:
        pkg_files.update(_cached_string_tables(cache, strings_db or db_blob, offer, fh1_game, fm4_game, fm4_content,
                                               other_packages))
    for lang, data in car_strings.items():
        pkg_files[f"Media/DLCZips/StringTables_pri_99{offer}/{lang}/Data_Car.str"] = data
    if plaid_pending:
        pkg_files.update(ev_audio_mounts(folders, offer, pkg_files))
    if plaid_files:                    # the Tesla's "Plaid Swap" strings: mount the Upgrades table too
        if os.environ.get("FM4_TU7"):  # our Upgrades.str overrides the title update's: merge its rally names ("Rally Tire Compound", ...) in
            import rally_strings
            print("  rally strings merged in", rally_strings.merge_files(plaid_files, os.environ["FM4_TU7"]), "languages", flush=True)
        else:
            print("  WARNING: FM4_TU7 not set - the rally tyre will be called 'Drag Tire Compound' and the rally springs have no name", flush=True)
        pkg_files.update(plaid_files)
        xml = pkg_files["Media/DLCZips/stringtables.xml"]
        if b'Name="Upgrades"' not in xml:
            pkg_files["Media/DLCZips/stringtables.xml"] = xml.replace(b"</stringtables>", b'   <table Name="Upgrades" /> \r\n</stringtables>')
    if car_strings and "Media/DLCZips/zipmount.xml" not in pkg_files:
        pkg_files["Media/DLCZips/zipmount.xml"] = (
            f'<?xml version="1.0" ?> \r\n<zipmount> \r\n   <zip Name="StringTables_pri_99{offer}" '
            f'Mount="game:\\Media\\StringTables\\" AltRootPath="game:\\Media\\StringTables\\" ShouldCache="0"  />'
            f'\r\n</zipmount> \r\n').encode()
    mirror_db_patches(pkg_files)
    pkg_name = f"4D5309C9{offer:08d}"
    folder = Path(out_dir) / "xenia" / pkg_name
    # fresh files every build: the Xenia install hard-links them, so writing into the old ones would change
    # an installed copy (maybe while the game is running)
    shutil.rmtree(folder, ignore_errors=True)
    for n, data in pkg_files.items():
        p = folder / n
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, Path):
            try:
                os.link(data, p)
            except OSError:
                shutil.copy2(data, p)
        else:
            p.write_bytes(data)
    t4 = time.perf_counter()
    print(f'  strings+database {t3 - t2:.1f}s, package files {t4 - t3:.1f}s', flush=True)
    if not console:                    # quick test builds: Xenia only
        return folder, None
    pkg_files = {n: data.read_bytes() if isinstance(data, Path) else data for n, data in pkg_files.items()}
    stfs_path = stfs.build_stfs(pkg_files, Path(out_dir) / "console" / pkg_name, display_name=name,
                                description=f"{len(cars)} cars", thumbnail_png=icon,   # 64x64 storage-menu icon
                                title_thumbnail_png=title_icon)
    t5 = time.perf_counter()
    r = stfs.STFSReader(stfs_path)
    errs = r.verify()
    t6 = time.perf_counter()
    same = set(r.entries()) == set(pkg_files) and all(r.read(n) == data for n, data in pkg_files.items())
    r.close()
    print(f'  stfs build {t5 - t4:.1f}s, verify {t6 - t5:.1f}s, read-back {time.perf_counter() - t6:.1f}s', flush=True)
    if errs or not same:
        raise RuntimeError(f"package check failed: {errs}, identical={same}")
    if icon:                            # read the header back: the icon given is the icon in the file
        bad = stfs.check_icons(stfs_path, icon, title_icon)
        if bad:
            raise RuntimeError("package icon check failed: " + "; ".join(bad))
    return folder, stfs_path


PACKAGE_MAX = 2 * 1024 ** 3            # release packages are at most 2 GB each (project rule, 7 Nov 2026)
CONSOLE_LIMIT = int(1.9 * 1024 ** 3)   # split target, leaving room under PACKAGE_MAX (the 360's FATX itself stops at 4 GB)


def combine_split(folders: list[Path], out_dir: Path, offer: int, name: str, fh1_game=None, fm4_game=None,
                  fm4_content=(), other_packages=(), limit: int = CONSOLE_LIMIT, icon: bytes | None = None,
                  title_icon: bytes | None = None) -> list[Path]:
    """Console packages for a pack too big for one file: consecutive offers (3060, 3061, ...), each under
    `limit`. Every car's files and rows go into exactly one part; files and rows several cars share go into the
    first part only (FH1 merges all parts at boot, a second copy is a duplicate key). Car ids are unchanged, so
    saves work with the single Xenia package and the split console one alike."""
    # as few parts as fit under the limit, split evenly by size (headroom: database, sound banks, STFS tables)
    sizes = [_parts(Path(f))[0].stat().st_size for f in folders]
    room = limit - 64 * 1024 ** 2
    n = max(1, -(-sum(sizes) // room))
    target = sum(sizes) / n
    groups, size, done = [[]], 0, 0
    for folder, s in zip(folders, sizes):
        # start the next part once this one has reached its even share (or would pass the limit)
        if groups[-1] and len(groups) < n and (done + s / 2 > target * len(groups) or size + s > room):
            groups.append([]); size = 0
        groups[-1].append(folder); size += s; done += s
    # the whole pack's database (for the make string table every part carries)
    strings_db = combine(folders, out_dir / "_full", offer, name, console=False, db_only=True)[1]
    seen, prior, paths = {}, None, []
    work = Path(tempfile.mkdtemp(prefix="split_db_"))
    for k, group in enumerate(groups):
        part_name = f"{name} (Part {k + 1} of {len(groups)})" if len(groups) > 1 else name
        folder, path = combine(group, out_dir, offer + k, part_name, fh1_game, fm4_game, fm4_content,
                               other_packages, console=True, seen=seen, prior_db=prior, strings_db=strings_db,
                               icon=icon, title_icon=title_icon)
        if path.stat().st_size > PACKAGE_MAX:
            raise RuntimeError(f"{path.name} is {path.stat().st_size / 1024 ** 3:.2f} GB - over the 2 GB package limit")
        # rows of every part so far, for the next part to skip
        merged = work / f"prior{k}.slt"
        db = next(folder.glob("Media/DLCZips/*_pri_99/Media/db/patch/*.slt"))
        if prior is None:
            shutil.copy(db, merged)
        else:
            shutil.copy(prior, merged)
            con = sqlite3.connect(merged)
            con.execute("attach database ? as part", (str(db),))
            for (t,) in con.execute("select name from part.sqlite_master where type='table'").fetchall():
                if not con.execute("select 1 from main.sqlite_master where name=?", (t,)).fetchone():
                    sql = con.execute("select sql from part.sqlite_master where name=?", (t,)).fetchone()[0]
                    con.execute(sql)
                con.execute(f'insert or ignore into main."{t}" select * from part."{t}"')
            con.commit(); con.execute("detach database part"); con.close()
        prior = merged
        paths.append(path)
        print(f"console part {k + 1}: {path.name} {path.stat().st_size / 1024 ** 3:.2f} GB, {len(group)} cars", flush=True)
    shutil.rmtree(out_dir / "_full", ignore_errors=True)
    return paths


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folders", nargs="*")
    ap.add_argument("--folders-file", help="text file with one package folder per line (Windows caps a command "
                                           "line at 32k characters - 446 folder paths don't fit)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--offer", type=int, required=True)
    ap.add_argument("--name", default="FH1 car pack")
    ap.add_argument("--fh1-game", help="with --fm4-game: write make string tables for makes added from FM4")
    ap.add_argument("--fm4-game")
    ap.add_argument("--fm4-content", action="append", default=[], help="FM4 content / DLC folders (their make strings)")
    ap.add_argument("--other-package", action="append", default=[], help="other FH1 DLC (UDLC) whose make strings to keep")
    ap.add_argument("--official-dlc", action="append", default=[], metavar="PKG",
                    help="an official FH1 DLC package: cars it already ships are hidden here and use its files")
    ap.add_argument("--no-console", action="store_true", help="skip the console (STFS) package: Xenia test builds")
    ap.add_argument("--icon", help="64x64 PNG shown for the package in the 360's storage menu")
    ap.add_argument("--title-icon", help="PNG for the header's title image slot (default: the same PNG as --icon)")
    ap.add_argument("--split-console", metavar="DIR", help="write console packages of at most 2 GB each (offers OFFER, "
                                                          "OFFER+1, ...) into DIR instead of one package")
    a = ap.parse_args()
    folders = list(a.folders) + ([l.strip() for l in Path(a.folders_file).read_text().splitlines() if l.strip()]
                                 if a.folders_file else [])
    icon = Path(a.icon).read_bytes() if a.icon else None
    title_icon = Path(a.title_icon).read_bytes() if a.title_icon else None
    if icon is None and not a.no_console:
        print("WARNING: no --icon: the console package will show a blank icon in the 360's storage menu",
              file=sys.stderr, flush=True)
    if a.official_dlc:
        load_official(a.official_dlc)
    if a.split_console:
        paths = combine_split([Path(f) for f in folders], Path(a.split_console), a.offer, a.name, a.fh1_game,
                              a.fm4_game, a.fm4_content, a.other_package, icon=icon, title_icon=title_icon)
        print("console files: " + ", ".join(str(p) for p in paths))
        return
    folder, path = combine([Path(f) for f in folders], Path(a.out), a.offer, a.name, a.fh1_game, a.fm4_game,
                           a.fm4_content, a.other_package, console=not a.no_console, icon=icon, title_icon=title_icon)
    print(f"xenia folder: {folder}\nconsole file: {path}")


if __name__ == "__main__":
    main()



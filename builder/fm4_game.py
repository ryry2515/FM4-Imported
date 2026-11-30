"""
fm4_game.py - read cars straight from the Forza Motorsport 4 game files (Games on Demand folder, ISO or
extracted folder), with the same interface as fm4_import.FM4Package so import_car can use either.

  car files   media/cars/<CAR>.zip     (flat member names, Xbox LZX)
  wheels      media/wheels/<WHEEL>.zip
  audio       media/audio/cars/CarModelTuning.zip, Engines/EngineTuning.zip
  thumbnails  media/ui/Textures.zip
  database    media/db/gamedb.slt -> per car, the rows a car DLC merge database carries (same tables and
              keys as the FM4 Miata FE mod's merge): car rows by car id (Ordinal/CarId) or car body id
              (car*1000), engine and drivetrain upgrades by their own ids, the stock wheel by StockWheelID.
              Engine swaps keep pointing at other FM4 engines; translate_db maps those onto FH1 engines.
"""

from __future__ import annotations

import io
import re
import sqlite3
import struct
import zipfile
import tempfile
from functools import cached_property
from pathlib import Path

import fh1_sources as srcmod
import xlzx

SKIP_TABLES = {"ContentOffers", "ContentOffersMapping"}


def open_disc(path: Path):
    """A raw reader (entries/read) for an FM4 disc that need not hold a game database."""
    if path.is_file() and path.suffix.lower() == ".iso":
        return srcmod.ISOReader(path)
    if path.is_dir():
        if any(path.glob("**/media/cars/*.zip")) or any(path.glob("**/Media/cars/*.zip")):
            hit = next(iter(path.glob("**/media/cars"))) if any(path.glob("**/media/cars")) else next(iter(path.glob("**/Media/cars")))
            return srcmod.FolderReader(hit.parents[1])
        for c in path.glob("**/*"):
            if c.is_file() and (c.parent / (c.name + ".data")).is_dir():
                try:
                    return srcmod.SVOD(c)
                except Exception:                    # noqa: BLE001 - not an SVOD container
                    continue
        iso = next(iter(path.glob("**/*.iso")), None)
        if iso:
            return srcmod.ISOReader(iso)
    if path.is_file():
        return srcmod.SVOD(path)
    raise ValueError(f"no FM4 disc content found in {path}")


def read_str_table(data: bytes) -> dict[int, str]:
    """Key -> text for one .str (LSB2) table (format from the FH1 reverse-engineering notes; FM4 shares it)."""
    assert data[:4] == b"LSB2"
    chunk = struct.unpack_from(">I", data, 12)[0]
    count = struct.unpack_from(">I", data, chunk + 4)[0]
    entries = [struct.unpack_from(">HI", data, chunk + 8 + 6 * i) for i in range(count + 1)]
    pool = chunk + 8 + 6 * (count + 1)
    out = {}
    for key, offset in entries[:-1]:                  # the last entry is the 0xFFFF sentinel
        start = end = pool + 2 * offset
        while data[end:end + 2] != b"\0\0":
            end += 2
        out[key] = data[start:end].decode("utf-16-be")
    return out


class FM4GameSource:
    def __init__(self, path: Path, extra_discs: list[Path] = (), content: list[Path] = ()):
        """extra_discs: FM4's second (content) disc - ISO, Games on Demand folder or extracted folder.
        content: FM4 content packages (files or a .../4D530910 or .../00000002 folder) - the installed
        content disc / car packs, laid out media/cars/<CAR>/... inside Media/DLCZips/*_pri_*.zip.
        Both only have to provide car and wheel files (+ names); the database comes from disc 1."""
        self.path = Path(path)
        self.game = srcmod.open_fh1_game(path)          # same container formats as FH1
        self.readers = [self.game.sv] + [open_disc(Path(d)) for d in extra_discs]
        self.packages = []
        for c in content:
            c = Path(c)
            if c.is_dir():
                d = c / "00000002" if (c / "00000002").is_dir() else c
                self.packages += srcmod.list_packages(d.parent if d.name.lower() == "00000002" else d)
            else:
                self.packages.append(srcmod.DLCPackage(c))
        extra = len(extra_discs) + len(self.packages)
        self.name = f"FM4 game ({self.path.name}{f' + {extra} more' if extra else ''})"

    @cached_property
    def _pkg_index(self) -> dict[str, tuple]:
        """lower-case 'cars/<name>' or 'wheels/<name>' -> (zipfile, member prefix) in content packages."""
        out = {}
        for pkg in self.packages:
            for zname, zf in pkg.zips.items():
                if "stringtables" in zname.lower():
                    continue
                for n in zf.namelist():
                    m = re.match(r"(media/(cars|wheels)/([^/]+)/)", n, re.I)
                    if m:
                        out.setdefault(f"{m.group(2).lower()}/{m.group(3).lower()}", (zf, m.group(1)))
        return out

    # ------------------------------------------------------------------ files
    @cached_property
    def db_path(self) -> Path:
        f = tempfile.NamedTemporaryFile(suffix="_fm4gamedb.slt", delete=False)
        f.write(self.game.gamedb); f.close()
        # DLC car packs carry their cars' rows (and new makes, e.g. Porsche) in media/db/patch/*_merge.slt,
        # which FM4 merges at boot - do the same so their cars can be imported like disc cars
        con = sqlite3.connect(f.name)
        for pkg in self.packages:
            for zf in pkg.zips.values():
                for n in zf.namelist():
                    if re.match(r"media/db/patch/[^/]+_merge\.slt$", n, re.I):
                        p = tempfile.NamedTemporaryFile(suffix=".slt", delete=False)
                        p.write(xlzx.read_member(zf, n)); p.close()
                        con.execute("attach ? as dlc", (p.name,))
                        for (t,) in con.execute("select name from dlc.sqlite_master where type='table'").fetchall():
                            if not con.execute("select 1 from main.sqlite_master where name=?", (t,)).fetchone():
                                continue
                            main_cols = {c[1] for c in con.execute(f'pragma main.table_info("{t}")')}
                            cols = [c[1] for c in con.execute(f'pragma dlc.table_info("{t}")') if c[1] in main_cols]
                            cl = ",".join(f'"{c}"' for c in cols)
                            con.execute(f'insert or ignore into main."{t}" ({cl}) select {cl} from dlc."{t}"')
                        con.commit()
                        con.execute("detach dlc")
                        Path(p.name).unlink(missing_ok=True)
        con.close()
        return Path(f.name)

    @cached_property
    def db(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path)

    def cars(self) -> list[str]:
        """Cars that have both a model zip and a Data_Car row."""
        have = {r[0].lower(): r[0] for r in self.db.execute("select MediaName from Data_Car")}
        out = set()
        for rd in self.readers:
            for (p, _, _) in rd.entries.values():
                if re.match(r"media/cars/[^/]+\.zip$", p, re.I) and Path(p).stem.lower() in have:
                    out.add(have[Path(p).stem.lower()])
        for key in self._pkg_index:
            kind, name = key.split("/", 1)
            if kind == "cars" and name in have:
                out.add(have[name])
        return sorted(out)

    def _pkg_files(self, key: str) -> dict[str, bytes]:
        hit = self._pkg_index.get(key.lower())
        if not hit:
            return {}
        zf, pre = hit
        return {n[len(pre):]: xlzx.read_member(zf, n) for n in zf.namelist()
                if n.startswith(pre) and not n.endswith("/")}

    def _zip_files(self, path: str) -> dict[str, bytes]:
        for rd in self.readers:
            hit = next((p for (p, _, _) in rd.entries.values() if p.lower() == path.lower()), None)
            if hit:
                zf = zipfile.ZipFile(io.BytesIO(rd.read(hit)))
                return {n: xlzx.read_member(zf, n) for n in zf.namelist() if not n.endswith("/")}
        return {}

    def car_files(self, media: str) -> dict[str, bytes]:
        return self._zip_files(f"media/cars/{media}.zip") or self._pkg_files(f"cars/{media}")

    def wheel_files(self, wmedia: str) -> dict[str, bytes]:
        return self._zip_files(f"media/wheels/{wmedia}.zip") or self._pkg_files(f"wheels/{wmedia}")

    @cached_property
    def _side_zips(self):
        out = []
        for z in ("audio_cmt", "audio_et", "ui_textures"):
            try:
                out.append(getattr(self.game, z))
            except Exception:                            # noqa: BLE001 - a missing zip just means no match
                pass
        return out

    def find(self, suffix: str) -> bytes | None:
        s = suffix.lower()
        for zf in self._side_zips:
            for n in zf.namelist():
                if n.lower().endswith(s):
                    return xlzx.read_member(zf, n)
        for pkg in self.packages:                      # DLC packs: thumbnails, audio tuning
            for zname, zf in pkg.zips.items():
                if "stringtables" in zname.lower():
                    continue
                for n in zf.namelist():
                    if n.lower().endswith(s) and (len(n) == len(s) or n[-len(s) - 1] in "/\\_"):
                        return xlzx.read_member(zf, n)
        return None

    def find_loose(self, filename: str) -> tuple[str, bytes] | None:
        """A file DLC packs keep loose next to their database (engine sound banks):
        -> (path from 'media/', data)."""
        f = filename.lower()
        for pkg in self.packages:
            for n in pkg.names():
                if n.lower().endswith("/" + f):
                    i = n.lower().find("/media/", n.lower().find("_pri_"))
                    return (n[i + 1:] if i >= 0 else f"media/audio/cars/Engines/Soundbanks/LOD1/{filename}"), pkg.read(n)
        return None

    # ------------------------------------------------------------------ names
    @cached_property
    def _car_strings(self) -> dict[int, str]:
        try:
            zf = self.game.zip(next(p for (p, _, _) in self.game.sv.entries.values()
                                    if p.lower() == "media/stringtables/en.zip"))
            name = next(n for n in zf.namelist() if n.lower() == "data_car.str")
            out = read_str_table(xlzx.read_member(zf, name))
        except (StopIteration, KeyError, AssertionError, struct.error):
            out = {}
        for pkg in self.packages:                       # content packages bring their cars' names
            for zname, zf in pkg.zips.items():
                if "stringtables" in zname.lower():
                    n = next((x for x in zf.namelist() if x.lower() == "en/data_car.str"), None)
                    if n:
                        try:
                            out.update(read_str_table(xlzx.read_member(zf, n)))
                        except (AssertionError, struct.error):
                            pass
        return out

    def display_names(self, media: str) -> tuple[str, str] | None:
        """(DisplayName, ModelShort) as plain text from FM4's English Data_Car string table."""
        row = self.db.execute("select DisplayName, ModelShort from Data_Car where MediaName=? collate nocase",
                              (media,)).fetchone()
        if not row:
            return None
        out = []
        for ref in row:
            if isinstance(ref, str) and ref.startswith("_&"):
                ref = self._car_strings.get(int(ref[2:]) & 0xFFFF)
            out.append(ref)
        return tuple(out) if all(out) else None

    # --------------------------------------------------------------- database
    def merge(self, media: str) -> bytes:
        """A merge database holding only this car's rows (FM4 schema)."""
        src = self.db
        row = src.execute("select Id, StockWheelID from Data_Car where MediaName=? collate nocase", (media,)).fetchone()
        if not row:
            raise KeyError(f"{media} has no Data_Car row in the FM4 database")
        car, wheel = row
        q = lambda sql, *a: [r[0] for r in src.execute(sql, a)]
        bodies = set(q("select CarBodyID from List_UpgradeCarBody where Ordinal=?", car)) or {car * 1000}
        engines = set(q("select EngineID from List_UpgradeEngine where Ordinal=? and IsStock=1", car))
        drivetrains = set(q("select DrivetrainID from List_UpgradeDrivetrain where Ordinal=?", car))
        curves = set()
        cam_cols = [c[1] for c in src.execute("pragma table_info(List_UpgradeEngineCamshaft)") if "torquecurve" in c[1].lower() and c[1].lower().endswith("id")]   # not TorqueCurveMaxRPM
        for e in engines:
            for c in cam_cols:
                curves |= set(q(f'select "{c}" from List_UpgradeEngineCamshaft where EngineID=?', e))

        import fm4_import as fi
        f = tempfile.NamedTemporaryFile(suffix="_fm4car.slt", delete=False); f.close()
        out = sqlite3.connect(f.name)
        tables = {r[0]: r[1] for r in src.execute("select name, sql from sqlite_master where type='table'")}
        for t in fi.UDLC_TABLES:
            if t not in tables or t in SKIP_TABLES:
                continue
            out.execute(tables[t])
            cols = {c[1].lower(): c[1] for c in src.execute(f'pragma table_info("{t}")')}
            where, args = self._where(t, cols, car, wheel, bodies, engines, drivetrains, curves)
            if where is None:
                continue
            rows = src.execute(f'select * from "{t}" where {where}', args).fetchall()
            if rows:
                out.executemany(f'insert into "{t}" values ({",".join("?" * len(rows[0]))})', rows)
        # car-specific aero setups (car*1000+4xx) are only reachable through the body-kit / wing upgrades;
        # without them FH1's upgrade shop dereferences a missing row and crashes
        aero = set()
        for (t,) in out.execute("select name from sqlite_master where type='table'").fetchall():
            if t != "List_AeroPhysics" and "AeroPhysicsID" in [c[1] for c in out.execute(f'pragma table_info("{t}")')]:
                aero |= {r[0] for r in out.execute(f'select distinct AeroPhysicsID from "{t}"') if r[0] is not None}
        if aero and "List_AeroPhysics" in tables:
            if not out.execute("select 1 from sqlite_master where name='List_AeroPhysics'").fetchone():
                out.execute(tables["List_AeroPhysics"])
            rows = src.execute(f'select * from List_AeroPhysics where AeroPhysicsID in ({",".join("?" * len(aero))}) '
                               'and AeroPhysicsID >= 1000', sorted(aero)).fetchall()
            if rows:
                out.executemany(f'insert or ignore into List_AeroPhysics values ({",".join("?" * len(rows[0]))})', rows)
        # a car with an electric motor keeps its motor rows: Data_Motor, List_UpgradeMotor(Parts) and the motor's torque
        # curve. That covers the electric Tesla (no engine rows) and the hybrids (Prius, CT200h, Volt, CR-Z), which
        # have an engine too: FH1 keeps these tables (empty - it dropped its electric cars) and shows the "Motor
        # and Battery" upgrades, drives them and survives switching cars and back (tested on the CT200h). A motor
        # row WITHOUT its Data_Motor row froze the game when buying the car.
        if all(t in tables for t in ("Data_Motor", "List_UpgradeMotor", "List_UpgradeMotorParts")):
            motors = [r[0] for r in src.execute("select MotorID from List_UpgradeMotor where Ordinal=?", (car,))]
            if motors:
                mk = ",".join("?" * len(motors))
                curves_m = [r[0] for r in src.execute(f"select TorqueCurveFullThrottleID from Data_Motor where MotorID in ({mk})", motors)]
                for t, sql, args in (("List_UpgradeMotor", "Ordinal=?", [car]),
                                     ("Data_Motor", f"MotorID in ({mk})", motors),
                                     ("List_UpgradeMotorParts", f"MotorID in ({mk})", motors),
                                     ("List_TorqueCurve", f"TorqueCurveID in ({','.join('?' * len(curves_m))})", curves_m)):
                    if not out.execute("select 1 from sqlite_master where name=?", (t,)).fetchone():
                        out.execute(tables[t])
                    rows = src.execute(f'select * from "{t}" where {sql}', args).fetchall()
                    if rows:
                        out.executemany(f'insert or ignore into "{t}" values ({",".join("?" * len(rows[0]))})', rows)
        out.commit(); out.close()
        blob = Path(f.name).read_bytes()
        Path(f.name).unlink(missing_ok=True)
        return blob

    @staticmethod
    def _where(t, cols, car, wheel, bodies, engines, drivetrains, curves):
        inn = lambda col, vals: (f'"{col}" in ({",".join("?" * len(vals))})', list(vals)) if vals else ("0", [])
        if t == "Data_Car":
            return '"Id"=?', [car]
        if t in ("CameraOverrides", "CarExceptions"):
            return f'"{cols["carid"]}"=?', [car]
        if t == "Data_CarBody":
            return inn("Id", bodies)
        if t == "Data_Engine":
            return inn("EngineID", engines)
        if t == "Data_Drivetrain":
            return inn("DrivetrainID", drivetrains)
        if t == "List_TorqueCurve":
            return inn("TorqueCurveID", curves)
        if t == "List_Wheels":
            return '"ID"=?', [wheel]
        if "ordinal" in cols:
            return f'"{cols["ordinal"]}"=?', [car]
        if "carbodyid" in cols:
            return inn(cols["carbodyid"], bodies)
        if t.startswith("List_UpgradeEngine") and "engineid" in cols:
            return inn(cols["engineid"], engines)
        if t.startswith("List_UpgradeDrivetrain") and "drivetrainid" in cols:
            return inn(cols["drivetrainid"], drivetrains)
        return None, []

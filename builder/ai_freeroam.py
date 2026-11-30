"""Let FM4 Imported cars show up as free-roam AI traffic: a database-only change (STAGED, not tested in game).

FH1 free roam spawns the drivers in FreeRoamDrivers (91 rows: AIPlayerId, CarId; the player rows are AIPlayers with IsFreeRoam=1,
colours in AIPlayerColors). No official DLC touches these tables. This copies the pack's merge database and adds, for a sample of the
pack's own cars, a cloned free-roam driver (new AIPlayers row + its colour rows) and a FreeRoamDrivers row for that car.

Sample: visible road cars only (IsUnicorn=0, CarTypeID 1/2, no hybrid/EV motor, not the test car id 1999, PI 0.40-0.98), spread over the
classes in the same proportions as FH1's own 91 free-roam cars (scaled to --count). New ids start at 300001 (FH1's own end at 253).

python ai_freeroam.py MERGE_DB OUT_DB [--count 70] [--seed 20261031]
Revert = put the previous merge database back. Nothing else changes.
"""
from __future__ import annotations

import argparse
import collections
import random
import shutil
import sqlite3
from pathlib import Path

REF = Path(__file__).resolve().parents[2] / "Assets and refrences/reference/fh1/media/db/gamedb.slt"
NEW_ID = 300001


def main(merge_db: Path, out_db: Path, count: int, seed: int):
    if out_db.exists():
        raise SystemExit(f"{out_db} exists")
    out_db.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(merge_db, out_db)
    ref = sqlite3.connect(f"{REF.as_uri()}?mode=ro", uri=True)
    con = sqlite3.connect(out_db)
    for t in ("AIPlayers", "FreeRoamDrivers", "AIPlayerColors"):
        if con.execute("select 1 from sqlite_master where name=?", (t,)).fetchone():
            raise SystemExit(f"{t} already in the merge database")
        con.execute(ref.execute("select sql from sqlite_master where name=?", (t,)).fetchone()[0])
    native = collections.Counter(r[0] for r in ref.execute(
        "select c.ClassID from FreeRoamDrivers f join Data_Car c on c.Id=f.CarId"))
    total = sum(native.values())
    motors = {r[0] for r in con.execute("select distinct Ordinal from List_UpgradeMotor")}
    cars = collections.defaultdict(list)
    for cid, name, klass, ctype, pi, unicorn in con.execute(
            "select Id, MediaName, ClassID, CarTypeID, PerformanceIndex, IsUnicorn from Data_Car"):
        if unicorn or ctype not in (1, 2) or cid in motors or cid == 1999 or not 0.40 <= pi <= 0.98:
            continue
        cars[klass].append((cid, name))
    rng = random.Random(seed)
    chosen = []
    for klass, n in sorted(native.items()):
        k = min(len(cars[klass]), max(1, round(n * count / total)))
        chosen += rng.sample(sorted(cars[klass]), k)
    base_players = ref.execute("select * from AIPlayers where IsFreeRoam=1 order by Id").fetchall()
    colours = collections.defaultdict(list)
    for r in ref.execute("select * from AIPlayerColors"):
        colours[r[0]].append(r)
    for i, (cid, name) in enumerate(chosen):
        pid = NEW_ID + i
        src = base_players[i % len(base_players)]
        con.execute("insert into AIPlayers values (" + ",".join("?" * len(src)) + ")", (pid,) + tuple(src[1:]))
        for c in colours.get(src[0], []):
            con.execute("insert into AIPlayerColors values (?,?,?,?,?)", (pid,) + tuple(c[1:]))
        con.execute("insert into FreeRoamDrivers values (?,?,?,?,?)", (NEW_ID + i, pid, cid, 0, 0))
    con.commit()
    n_players = con.execute("select count(*) from AIPlayers").fetchone()[0]
    bad = con.execute("select count(*) from FreeRoamDrivers f left join Data_Car c on c.Id=f.CarId where c.Id is null").fetchone()[0]
    print(f"added {len(chosen)} free-roam drivers ({n_players} AIPlayers rows, {bad} dangling car ids)",
          "classes:", sorted(collections.Counter(k for k, v in cars.items() for _ in [0]).items()) and
          sorted(collections.Counter(con.execute('select ClassID from Data_Car where Id=?', (c,)).fetchone()[0] for c, _ in chosen).items()),
          "integrity:", con.execute("pragma integrity_check").fetchone())
    print("cars:", ", ".join(n for _, n in chosen))
    con.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("merge_db", type=Path)
    ap.add_argument("out_db", type=Path)
    ap.add_argument("--count", type=int, default=70)
    ap.add_argument("--seed", type=int, default=20261031)
    a = ap.parse_args()
    main(a.merge_db, a.out_db, a.count, a.seed)

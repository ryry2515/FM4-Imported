"""Rally parts for the FM4 Imported cars: the rally tyre (upgrade level 5), the rally suspension (level 4) and the rally gearbox (level 4).

How the game does it (read from Forza Horizon's title update 7 database, `media.zip/db/gamedb.slt`, vs the original `gamedb.slt`):
FH1's rally events (restriction value 0x84) need a car that has the rally parts (game symbols: CCarParts::IsRequiredRallyPart, hasRallyUpgrades,
eRallyUpgraded, c_RallyTireLevel). The title update adds exactly four rows to 190 of the 191 base cars (checked for car 316; same for the rest):
    List_UpgradeTireCompound   Id car*1000+5  Level 5, IsStock 0, TireCompoundID 9, price 10000, other columns 0 / 1.0     (rally tyre)
    List_UpgradeSpringDamper   Id car*1000+4  Level 4: the level-3 row with MassDiff x0.3, physics ids car*1000+4 / +104   (rally suspension)
    List_SpringDamperPhysics   car*1000+4 (front) and car*1000+104 (rear): the level-3 rows with
        DefSpringRate  = 50.3 * weight fraction on that axle (front CMBackFront, rear 1 - CMBackFront; holds for 184 of 190 cars)
        DefDampenBumpRate = 0.14887 * DefSpringRate, DefDampenReboundRate = 0.5717 * bump (sd 0.0002 / 0.0001 over all cars)
        BumpstopStiffness 80, DefRideHeight = MaxRideHeight = 0.895 * front level-3 MaxRideHeight + 0.0504 m (fit, sd 3.8 mm), front = rear
Rally gearbox: List_UpgradeDrivetrainTransmission, one row per drivetrain (Id drivetrain*1000+4, Level 4): the level-3 row (price, mass, inertia, manufacturer,
reverse ratio kept) with forward ratios 3.3 / 2.05 / 1.5 / 1.17 / 0.97 / 0.825, NumGears 7, FinalDriveRatio 4.4 (178 of 190 base drivetrains; the other
values have no rule I could find), GearShiftTime 0.05. Checked against all 190 of the title update's own rows.
The FM4 cars had none of these parts (tyres stop at level 3, suspension at level 3), which is why rally events could not use them.
Works on a pack's database patch (merge .slt):   python rally_parts.py PATH_TO_merge.slt [--dry]
"""
from __future__ import annotations

import sqlite3
import sys

SPRING_TOTAL = 50.3
SPRING_MIN, SPRING_MAX = 19.114, 32.695         # the title update's own rally springs span exactly this range (29 distinct values over 190 cars)
BUMP_PER_K = 0.14887
REBOUND_PER_BUMP = 0.5717
RIDE_SLOPE, RIDE_OFFSET = 0.895, 0.0504      # fitted on 102 base cars: level-4 ride height = 0.895 * front level-3 MaxRideHeight + 0.0504 (residual sd 3.8 mm)
MASS_FACTOR = 0.3


def _clamp(k):
    return min(SPRING_MAX, max(SPRING_MIN, k))


def _row(c, table, where, args):
    cur = c.execute(f'select * from "{table}" where {where}', args)
    r = cur.fetchone()
    return (dict(zip([d[0] for d in cur.description], r)) if r else None)


def _insert(c, table, d):
    c.execute(f'insert into "{table}" ({",".join(chr(34) + k + chr(34) for k in d)}) values ({",".join("?" * len(d))})', list(d.values()))


def apply(path: str, dry: bool = False) -> dict:
    c = sqlite3.connect(path)
    rep = {"cars": 0, "tyre": 0, "susp": 0, "skipped": 0}
    for (car,) in c.execute("select Id from Data_Car order by Id").fetchall():
        rep["cars"] += 1
        s3 = _row(c, "List_UpgradeSpringDamper", "Ordinal=? and Level=3", (car,))
        w = _row(c, "List_UpgradeCarBodyWeight", "CarBodyId=? and IsStock=1", (car * 1000,))
        f3 = s3 and _row(c, "List_SpringDamperPhysics", "SpringDamperPhysicsID=?", (s3["FrontSpringDamperPhysicsID"],))
        r3 = s3 and _row(c, "List_SpringDamperPhysics", "SpringDamperPhysicsID=?", (s3["RearSpringDamperPhysicsID"],))
        if not (s3 and w and f3 and r3):
            rep["skipped"] += 1
            continue
        if not c.execute("select 1 from List_UpgradeTireCompound where Id=?", (car * 1000 + 5,)).fetchone():
            if not dry:
                _insert(c, "List_UpgradeTireCompound", {"Id": car * 1000 + 5, "Ordinal": car, "Level": 5, "IsStock": 0, "TireCompoundID": 9,
                                                         "ManufacturerID": 0, "Price": 10000, "MassDiff": 0.0, "DragScale": 1.0,
                                                         "WindInstabilityScale": 1.0})
            rep["tyre"] += 1
        if c.execute("select 1 from List_UpgradeSpringDamper where Id=?", (car * 1000 + 4,)).fetchone():
            continue
        frac = float(w["CMBackFront"])
        lift = RIDE_SLOPE * f3["MaxRideHeight"] + RIDE_OFFSET
        phys = []
        for src, k, pid in ((f3, _clamp(SPRING_TOTAL * frac), car * 1000 + 4), (r3, _clamp(SPRING_TOTAL * (1 - frac)), car * 1000 + 104)):
            d = dict(src)
            bump = BUMP_PER_K * k
            d.update(SpringDamperPhysicsID=pid, DefSpringRate=round(k, 3), DefDampenBumpRate=round(bump, 4),
                     DefDampenReboundRate=round(bump * REBOUND_PER_BUMP, 4), BumpstopStiffness=80.0,
                     DefRideHeight=round(lift, 4), MaxRideHeight=round(lift, 4))
            phys.append(d)
        row = dict(s3)
        row.update(Id=car * 1000 + 4, Level=4, IsStock=0, MassDiff=s3["MassDiff"] * MASS_FACTOR,
                   FrontSpringDamperPhysicsID=car * 1000 + 4, RearSpringDamperPhysicsID=car * 1000 + 104)
        if not dry:
            for d in phys:
                c.execute("delete from List_SpringDamperPhysics where SpringDamperPhysicsID=?", (d["SpringDamperPhysicsID"],))
                _insert(c, "List_SpringDamperPhysics", d)
            _insert(c, "List_UpgradeSpringDamper", row)
        rep["susp"] += 1
    rep["gearbox"] = _gearboxes(c, dry)
    rep["springs_clamped"] = _reclamp(c, dry)
    rep["compat_tyre"] = _compat_tyres(c, dry)
    if not dry:
        c.commit()
    c.close()
    return rep


RALLY_GEARS = [3.3, 2.05, 1.5, 1.17, 0.97, 0.825]


def _reclamp(c, dry):
    """Rows made before the clamp existed: bring their spring / damper rates inside the title update's range."""
    n = 0
    for (car,) in c.execute("select Id from Data_Car").fetchall():
        for pid in (car * 1000 + 4, car * 1000 + 104):
            r = _row(c, "List_SpringDamperPhysics", "SpringDamperPhysicsID=?", (pid,))
            if not r:
                continue
            k = _clamp(r["DefSpringRate"])
            if abs(k - r["DefSpringRate"]) > 1e-6:
                bump = round(BUMP_PER_K * k, 4)
                if not dry:
                    c.execute("update List_SpringDamperPhysics set DefSpringRate=?, DefDampenBumpRate=?, DefDampenReboundRate=? where SpringDamperPhysicsID=?",
                              (round(k, 3), bump, round(bump * REBOUND_PER_BUMP, 4), pid))
                n += 1
    return n


def _compat_tyres(c, dry):
    """Saves from v2 / early v3 can carry FM4's old Level-4 tyre (the drag tyre, removed on purpose): List_UpgradeTireCompound Id car*1000+4.
    With no such row the game gets a null record when the car is opened (the Smart crash, 28 Nov 2026).
    So every FM4 car keeps a row with that id: a copy of its Level-3 (race) tyre, filed as Level 4 under the car itself.
    Why this is the right shape (read from the game's own code and SQL, 29 Nov 2026, and proven the hard way):
      - the loader (CreateCarPartUpgradeRecord) runs SELECT * FROM <part table> WHERE Id=<garage part id>, then compares the row's Ordinal with the car's;
        a mismatch logs "Ordinal doesn't match part's" and throws the record away -> null record -> the same crash. So Ordinal MUST be the car
        (a version that filed the row under a fake car number crashed the Smart again on 29 Nov 2026);
      - the shop is built FROM Upgrades (the cards) JOIN the car's parts ON the card's Level, so a part whose Level has no card is never listed;
        the title update has no Level-4 tyre card (card 268 became Level 5 = rally), so this row is invisible there.
    Level 3 would be listed as a second Race card; Level 4 is not."""
    n = 0
    for (car,) in c.execute("select Id from Data_Car order by Id").fetchall():
        rid = car * 1000 + 4
        have = _row(c, "List_UpgradeTireCompound", "Id=?", (rid,))
        if have:
            if have["Ordinal"] != car or have["Level"] != 4:             # the fake-car-number version: put it back under the car, Level 4
                if not dry:
                    c.execute("update List_UpgradeTireCompound set Ordinal=?, Level=4, IsStock=0 where Id=?", (car, rid))
                n += 1
            continue
        l3 = _row(c, "List_UpgradeTireCompound", "Ordinal=? and Level=3", (car,))
        if not l3:
            continue
        d = dict(l3)
        d.update(Id=rid, Ordinal=car, Level=4, IsStock=0)
        if not dry:
            _insert(c, "List_UpgradeTireCompound", d)
        n += 1
    return n


def _gearboxes(c, dry):
    n = 0
    for (dt,) in c.execute("select distinct DrivetrainID from List_UpgradeDrivetrainTransmission").fetchall():
        if c.execute("select 1 from List_UpgradeDrivetrainTransmission where Id=?", (dt * 1000 + 4,)).fetchone():
            continue
        base = _row(c, "List_UpgradeDrivetrainTransmission", "DrivetrainID=? and Level<=3 order by Level desc", (dt,))
        if not base:
            continue
        d = dict(base)
        d.update(Id=dt * 1000 + 4, Level=4, IsStock=0, NumGears=7, FinalDriveRatio=4.4, GearShiftTime=0.05, CVTShiftTime=-1.0)
        for i, g in enumerate(RALLY_GEARS, 1):
            d[f"GearRatio{i}"] = g
        d["GearRatio7"] = -1.0
        if not dry:
            _insert(c, "List_UpgradeDrivetrainTransmission", d)
        n += 1
    return n


if __name__ == "__main__":
    dry = "--dry" in sys.argv
    for p in [a for a in sys.argv[1:] if not a.startswith("--")]:
        print(p, apply(p, dry), "(dry run)" if dry else "")

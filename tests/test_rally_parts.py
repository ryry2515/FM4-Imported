"""Rally parts for FM4 cars (rally_parts.py) and the title update's rally names (rally_strings.py)."""
import sqlite3
import unittest

import lsb2
import rally_parts as rp
import rally_strings as rs


def tiny_db(path, weight_fraction=0.5, levels=(1, 2, 3)):
    c = sqlite3.connect(path)
    c.executescript("""
    create table Data_Car (Id integer primary key, MediaName text);
    create table List_UpgradeCarBodyWeight (Id integer primary key, CarBodyId int, IsStock int, CMBackFront real);
    create table List_UpgradeSpringDamper (Id integer primary key, Ordinal int, Level int, ManufacturerID int, MassDiff real, DragScale real,
        WindInstabilityScale real, Price int, IsStock int, SuspensionDamageModDefID int, TiresDamageModDefID int,
        FrontSpringDamperPhysicsID int, RearSpringDamperPhysicsID int);
    create table List_SpringDamperPhysics (SpringDamperPhysicsID integer primary key, Ordinal int, DefRideHeight real, MinRideHeight real,
        MaxRideHeight real, MaxCompressHeight real, DefSpringRate real, MinSpringRate real, MaxSpringRate real, DefDampenBumpRate real,
        MinDampenBumpRate real, MaxDampenBumpRate real, DefDampenReboundRate real, MinDampenReboundRate real, MaxDampenReboundRate real,
        BumpstopStiffness real);
    create table List_UpgradeTireCompound (Id integer primary key, Ordinal int, Level int, IsStock int, TireCompoundID int,
        ManufacturerID int, Price int, MassDiff real, DragScale real, WindInstabilityScale real);
    create table List_UpgradeDrivetrainTransmission (Id integer primary key, DrivetrainID int, Level int, IsStock int, ManufacturerID int,
        MassDiff real, Price int, MomentInertia real, GearShiftTime real, FinalDriveRatio real, NumGears int, GearRatio0 real, GearRatio1 real,
        GearRatio2 real, GearRatio3 real, GearRatio4 real, GearRatio5 real, GearRatio6 real, GearRatio7 real, GearRatio8 real, CVTShiftTime real);
    """)
    car = 20001
    c.execute("insert into Data_Car values (?, 'TST_Car_99')", (car,))
    c.execute("insert into List_UpgradeCarBodyWeight values (?, ?, 1, ?)", (car * 1000, car * 1000, weight_fraction))
    for lv in levels:
        c.execute("insert into List_UpgradeSpringDamper values (?,?,?,0,-1.0,1.0,1.0,5000,0,9,8,?,?)", (car * 1000 + lv, car, lv, car * 1000 + lv, car * 1000 + 100 + lv))
        for pid in (car * 1000 + lv, car * 1000 + 100 + lv):
            c.execute("insert into List_SpringDamperPhysics values (?,?,0.1,0.09,0.12,0.05,90,20,150,6,1,12,8,1,12,200)", (pid, car))
        c.execute("insert into List_UpgradeTireCompound values (?,?,?,0,?,0,2000,0,1,1)", (car * 1000 + lv, car, lv, 5 + lv))
    c.execute("insert into List_UpgradeDrivetrainTransmission values (?,?,3,0,0,-1.0,5000,0.01,0.1,3.9,7,-3.0,3.6,2.1,1.4,1.0,0.8,0.7,-1,-1,-1)", (20500 * 1000 + 3, 20500))
    c.commit()
    return c


class RallyParts(unittest.TestCase):
    def setUp(self):
        import os
        import tempfile
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "t.slt")

    def test_adds_the_rally_tyre_suspension_gearbox_and_old_tyre_slot(self):
        tiny_db(self.path).close()
        rep = rp.apply(self.path)
        self.assertEqual((rep["tyre"], rep["susp"], rep["gearbox"], rep["compat_tyre"]), (1, 1, 1, 1))
        c = sqlite3.connect(self.path)
        self.assertEqual(c.execute("select Level, TireCompoundID from List_UpgradeTireCompound where Id=20001005").fetchone(), (5, 9))
        old = c.execute("select Ordinal, Level, TireCompoundID from List_UpgradeTireCompound where Id=20001004").fetchone()   # kept for old saves ...
        self.assertEqual(old, (20001, 4, 8))                  # ... under the car itself (the game rejects a part whose Ordinal is not the car's), a copy of the race tyre
        # the game's shop query is cards JOIN the car's parts ON the card's Level; the title update has no Level-4 tyre card, so the old tyre is never listed
        c.execute("create table Upgrades (id integer primary key, TypeId text, Level int)")
        c.executemany("insert into Upgrades (TypeId, Level) values ('21', ?)", [(0,), (1,), (2,), (3,), (5,)])
        listed = [r[0] for r in c.execute(
            "select PartTable.Level from Upgrades join List_UpgradeTireCompound as PartTable on PartTable.Ordinal=20001 and "
            "(PartTable.IsStock=1 and Upgrades.Level=0 or PartTable.IsStock=0 and (Upgrades.Level=PartTable.Level or Upgrades.Level=-1)) order by 1")]
        self.assertEqual(listed, [1, 2, 3, 5])                # no Level 4, and no second Race card
        s = c.execute("select Level, FrontSpringDamperPhysicsID, RearSpringDamperPhysicsID from List_UpgradeSpringDamper where Id=20001004").fetchone()
        self.assertEqual(s, (4, 20001004, 20001104))
        g = c.execute("select Level, NumGears, GearRatio1, FinalDriveRatio from List_UpgradeDrivetrainTransmission where Id=20500004").fetchone()
        self.assertEqual(g, (4, 7, 3.3, 4.4))

    def test_spring_rate_follows_weight_split_and_stays_in_the_games_range(self):
        tiny_db(self.path, weight_fraction=0.5).close()
        rp.apply(self.path)
        c = sqlite3.connect(self.path)
        front = c.execute("select DefSpringRate from List_SpringDamperPhysics where SpringDamperPhysicsID=20001004").fetchone()[0]
        self.assertAlmostEqual(front, 25.15, places=2)                      # 50.3 * 0.5
        c.close()
        tiny_db(self.path.replace("t.slt", "u.slt"), weight_fraction=0.30).close()
        rp.apply(self.path.replace("t.slt", "u.slt"))
        c = sqlite3.connect(self.path.replace("t.slt", "u.slt"))
        low = c.execute("select DefSpringRate from List_SpringDamperPhysics where SpringDamperPhysicsID=20001004").fetchone()[0]
        self.assertGreaterEqual(low, rp.SPRING_MIN)                         # 50.3 * 0.30 = 15.1 would be below anything the game ships

    def test_running_twice_changes_nothing(self):
        tiny_db(self.path).close()
        rp.apply(self.path)
        again = rp.apply(self.path)
        self.assertEqual((again["tyre"], again["susp"], again["gearbox"], again["compat_tyre"]), (0, 0, 0, 0))

    def test_the_fake_car_number_version_of_the_old_tyre_row_is_put_back(self):
        # Xenia installs made on 29 Nov 2026 with the version that filed the old tyre under a car that does not exist (Ordinal 90000000 + car, Level 3):
        # the game throws such a part away ("Ordinal doesn't match part's") and crashes, so it must be converted back to Ordinal = car, Level 4
        c = tiny_db(self.path)
        c.execute("insert into List_UpgradeTireCompound values (20001004, 90020001, 3, 0, 8, 0, 2000, 0, 1, 1)")
        c.commit()
        c.close()
        rep = rp.apply(self.path)
        self.assertEqual(rep["compat_tyre"], 1)
        c = sqlite3.connect(self.path)
        self.assertEqual(c.execute("select Ordinal, Level from List_UpgradeTireCompound where Id=20001004").fetchone(), (20001, 4))
        self.assertEqual(c.execute("select count(*) from List_UpgradeTireCompound where Id=20001004").fetchone()[0], 1)
        self.assertEqual(rp.apply(self.path)["compat_tyre"], 0)

    def test_a_car_without_a_level_3_suspension_is_left_alone(self):
        tiny_db(self.path, levels=(1, 2)).close()
        rep = rp.apply(self.path)
        self.assertEqual(rep["skipped"], 1)


class RallyStrings(unittest.TestCase):
    def test_title_update_names_win_and_our_own_keys_survive(self):
        import io
        import zipfile
        from unittest import mock
        pack = lsb2.write([lsb2.Entry(22063, "Drag Tire Compound", "IDS_a", 1), lsb2.Entry(65519, "Plaid Swap", "IDS_b", 2)])
        tu = lsb2.write([lsb2.Entry(22063, "Rally Tire Compound", "IDS_a", 1), lsb2.Entry(4783, "Rally Spring and Dampers", "IDS_c", 2)])
        files = {"Media/DLCZips/StringTables_pri_993063/EN/Upgrades.str": pack}
        bio = io.BytesIO()
        with zipfile.ZipFile(bio, "w") as zw:
            zw.writestr("stringtables/en/upgrades.str", tu)
        z = zipfile.ZipFile(bio)
        self.addCleanup(z.close)
        with mock.patch.object(rs, "tu_zip", return_value=z), mock.patch.object(rs.xlzx, "read_member", side_effect=lambda zf, n: zf.read(n)):
            self.assertEqual(rs.merge_files(files, "ignored"), 1)
        out = {e.key: e.text for e in lsb2.read(files["Media/DLCZips/StringTables_pri_993063/EN/Upgrades.str"])}
        self.assertEqual(out[22063], "Rally Tire Compound")
        self.assertEqual(out[4783], "Rally Spring and Dampers")
        self.assertEqual(out[65519], "Plaid Swap")


if __name__ == "__main__":
    unittest.main()

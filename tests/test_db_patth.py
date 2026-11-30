"""Database patches go in both Media/db/patch/ (stock xex) and Media/db/patth/ (custom modsdb.slt xex)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "builder"))
import fh1_pack  # noqa: E402


class MirrorDbPatches(unittest.TestCase):
    def test_every_patch_file_is_in_both_folders(self):
        files = {
            "Media/3060.puboffer": b" \r\n",
            "Media/DLCZips/3060_pri_99/Media/db/patch/306000_merge.slt": b"DB",
            "Media/DLCZips/3060_pri_99/Media/db/patch/306050_execute.sql": b"SQL",
            "Media/DLCZips/3060_pri_99/Media/cars/ABC_Car_99/ABC_Car_99.carbin": b"CAR",
        }
        added = fh1_pack.mirror_db_patches(files)
        self.assertEqual(added, 2)
        for name in ("306000_merge.slt", "306050_execute.sql"):
            a = files[f"Media/DLCZips/3060_pri_99/Media/db/patch/{name}"]
            b = files[f"Media/DLCZips/3060_pri_99/Media/db/patth/{name}"]
            self.assertEqual(a, b)
        self.assertEqual(len(files), 6)                       # nothing else was duplicated

    def test_second_run_adds_nothing_and_keeps_names_unique(self):
        files = {"Media/DLCZips/3060_pri_99/Media/db/patch/306000_merge.slt": b"DB"}
        fh1_pack.mirror_db_patches(files)
        self.assertEqual(fh1_pack.mirror_db_patches(files), 0)
        self.assertEqual(sorted(files), ["Media/DLCZips/3060_pri_99/Media/db/patch/306000_merge.slt",
                                         "Media/DLCZips/3060_pri_99/Media/db/patth/306000_merge.slt"])

    def test_patch_file_names_keep_the_priority_grammar(self):
        # the game reads <priority>_<mode>.<ext>; the builder's names are <offer>00_merge.slt etc. in both folders
        files = {"Media/DLCZips/3061_pri_99/Media/db/patch/306100_merge.slt": b"DB"}
        fh1_pack.mirror_db_patches(files)
        for n in files:
            self.assertRegex(Path(n).name, r"^\d+_(merge|execute|overwrite|insertignore)\.(slt|sql)$")


if __name__ == "__main__":
    unittest.main()

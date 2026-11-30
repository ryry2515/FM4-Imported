"""--legacy-ids: car ids of FM4 Imported v1.x / v2 (FM4 id + 20000) instead of builder/fm4_car_ids.json. No game files needed.

The repository's id map (FM4's own ids) changed the id of every car against the packs of v1.x / v2, so a save that holds
one of those cars lost it when the new pack was installed.
"""
import argparse
import json

import build_all_fm4
import fm4_batch
import fm4_import as fi


def test_the_id_map_is_used_by_default_and_ignored_with_legacy_ids():
    ids = fm4_batch.car_id_map()
    assert ids and all(isinstance(k, int) and isinstance(v, int) for k, v in ids.items())
    assert fm4_batch.car_id_map(legacy=True) is None


def test_the_map_matches_the_json_file():
    raw = json.loads((fm4_batch.Path(fm4_batch.__file__).with_name("fm4_car_ids.json")).read_text(encoding="utf-8"))
    ids = fm4_batch.car_id_map()
    assert len(ids) == len(raw) and ids[247] == raw["247"]["id"]


def test_without_the_map_every_car_is_fm4_id_plus_20000():
    """What fm4_import.free() gives with the stable bases and no CAR_IDS (the v1.x / v2 scheme)."""
    bases = fi.STABLE_BASES
    assert bases[3000] == 20000 and bases[30000] == 60000       # car / engine / drivetrain 20000+, wheel 60000+


def test_run_sets_car_ids_only_when_not_legacy(monkeypatch):
    monkeypatch.setattr(fi, "CAR_IDS", None)
    monkeypatch.setattr(fi, "STABLE_IDS", None)
    a = argparse.Namespace(id_offset=None, stable_ids=True, legacy_ids=True)
    # run() needs game files after the id setup: stop right there
    monkeypatch.setattr(fm4_batch, "FM4GameSource", lambda *x, **k: (_ for _ in ()).throw(RuntimeError("stop")))
    a.fm4_game, a.fm4_disc, a.fm4_content = "x", [], []
    try:
        fm4_batch.run(a)
    except RuntimeError:
        pass
    assert fi.STABLE_IDS == fi.STABLE_BASES and fi.CAR_IDS is None
    a.legacy_ids = False
    try:
        fm4_batch.run(a)
    except RuntimeError:
        pass
    assert fi.CAR_IDS and fi.CAR_IDS == fm4_batch.car_id_map()


def test_the_cars_are_built_again_when_the_id_scheme_changes():
    def key(legacy):
        return build_all_fm4.build_key(argparse.Namespace(fm4_game="g", fm4_content=[], fh1_game="h", fh6_cars="",
                                                          udlc=[], extra_package=[], legacy_ids=legacy))
    assert key(False) != key(True)
    assert key(False) == key(False)


def test_the_option_is_known_to_both_command_lines(capsys):
    import subprocess
    import sys
    for script in ("build_all_fm4.py", "fm4_batch.py"):
        out = subprocess.run([sys.executable, "-W", "ignore", str(build_all_fm4.HERE / script), "--help"],
                             capture_output=True, text=True).stdout
        assert "--legacy-ids" in out, script

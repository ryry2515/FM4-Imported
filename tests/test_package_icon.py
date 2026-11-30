"""The package icon: the PNG in the STFS header that the console's storage menu shows.

Nothing here needs game files. Run:  python -m pytest tests
"""
import random
import struct
import zlib
from pathlib import Path

import pytest

import build_all_fm4
import stfs


def make_png(width=64, height=64, colour=(200, 30, 30), noisy=False):
    """A real PNG. noisy=True fills it with random pixels, which do not compress (to get a file over 16 KB)."""
    if noisy:
        raw = b"".join(b"\x00" + random.Random(row).randbytes(width * 3) for row in range(height))
    else:
        raw = b"".join(b"\x00" + bytes(colour) * width for _ in range(height))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return (stfs.PNG_MAGIC + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def build(tmp_path, name="4D5309C900003060", **kw):
    return stfs.build_stfs({"Media/x.txt": b"hello"}, tmp_path / name, display_name="FM4 Imported", **kw)


# ---- the header ------------------------------------------------------------------------------------------------

def test_icon_goes_into_both_header_slots(tmp_path):
    icon = make_png()
    path = build(tmp_path, thumbnail_png=icon)
    raw = path.read_bytes()[:stfs.DATA_START_V1]
    assert raw[0x1712:0x171A] == struct.pack(">II", len(icon), len(icon))
    assert raw[0x171A:0x171A + len(icon)] == icon
    assert raw[0x571A:0x571A + len(icon)] == icon
    assert stfs.header_icons(path) == (icon, icon)
    assert stfs.check_icons(path, icon) == []
    r = stfs.STFSReader(path)
    try:
        assert r.verify() == []                     # the header hash still covers the icon bytes
    finally:
        r.close()


def test_title_image_can_differ_from_the_icon(tmp_path):
    icon, title = make_png(colour=(1, 2, 3)), make_png(colour=(9, 8, 7))
    path = build(tmp_path, thumbnail_png=icon, title_thumbnail_png=title)
    assert stfs.header_icons(path) == (icon, title)
    assert stfs.check_icons(path, icon, title) == []
    # with no title image given, the title slot is expected to hold the icon: this package does not
    assert any("title image" in p for p in stfs.check_icons(path, icon))


def test_missing_icon_is_reported(tmp_path):
    path = build(tmp_path)
    assert stfs.header_icons(path) == (None, None)
    problems = stfs.check_icons(path)
    assert len(problems) == 2
    assert "no storage-menu icon" in problems[0] and "no title image" in problems[1]


def test_wrong_icon_is_reported(tmp_path):
    path = build(tmp_path, thumbnail_png=make_png(colour=(1, 1, 1)))
    problems = stfs.check_icons(path, make_png(colour=(2, 2, 2)))
    assert any("not the PNG that was given" in p for p in problems)


def test_garbage_in_the_slot_is_reported(tmp_path):
    path = build(tmp_path, thumbnail_png=make_png())
    data = bytearray(path.read_bytes())
    data[0x171A:0x171A + 8] = b"NOTAPNG!"               # the size field still says there is an image
    path.write_bytes(bytes(data))
    assert any("not a PNG" in p for p in stfs.check_icons(path))


def test_oversized_png_is_refused_not_cut_off(tmp_path):
    big = make_png(100, 100, noisy=True)
    assert len(big) > stfs.ICON_MAX
    with pytest.raises(ValueError, match="at most"):
        build(tmp_path, thumbnail_png=big)
    assert not (tmp_path / "4D5309C900003060").exists()        # refused before any work was done


def test_something_that_is_not_a_png_is_refused(tmp_path):
    with pytest.raises(ValueError, match="not a PNG"):
        build(tmp_path, thumbnail_png=b"this is not an image")
    with pytest.raises(ValueError, match="title icon"):
        build(tmp_path, thumbnail_png=make_png(), title_thumbnail_png=b"nor is this")


def test_not_a_package(tmp_path):
    junk = tmp_path / "junk"
    junk.write_bytes(b"\0" * 0xA000)
    assert "cannot read the header" in stfs.check_icons(junk)[0]


def test_command_line_tool(tmp_path, capsys):
    good = build(tmp_path, "4D5309C900003060", thumbnail_png=make_png())
    blank = build(tmp_path, "4D5309C900003061")
    assert stfs._main([str(good)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("ok") and "storage icon 64x64" in out and "title image 64x64" in out
    assert stfs._main([str(blank)]) == 1
    assert "MISSING" in capsys.readouterr().out
    assert stfs._main([str(good), str(blank)]) == 1


# ---- the standalone builder: where the icon comes from and what happens when there is none --------------------

def test_the_icon_that_ships_with_the_builder_is_usable():
    shipped = build_all_fm4.ICON_CANDIDATES[0]
    assert shipped.is_file(), f"{shipped} is missing: a source build would have no icon"
    assert stfs.check_png(shipped.read_bytes(), "shipped icon") == (64, 64)


def test_default_search_finds_the_shipped_icon():
    icon, title = build_all_fm4.resolve_icons()
    assert icon == build_all_fm4.ICON_CANDIDATES[0] and title is None


def test_no_icon_found_stops_the_build(tmp_path):
    with pytest.raises(SystemExit) as e:
        build_all_fm4.resolve_icons(candidates=(tmp_path / "a.png", tmp_path / "b.png"))
    assert "--no-icon" in str(e.value) and "a.png" in str(e.value)


def test_search_falls_through_to_the_next_candidate(tmp_path):
    second = tmp_path / "generic.png"
    second.write_bytes(make_png())
    icon, _ = build_all_fm4.resolve_icons(candidates=(tmp_path / "missing.png", second))
    assert icon == second


def test_no_icon_flag_is_an_explicit_choice(tmp_path, capsys):
    assert build_all_fm4.resolve_icons(no_icon=True) == (None, None)
    assert "blank icon" in capsys.readouterr().out
    given = tmp_path / "x.png"
    given.write_bytes(make_png())
    with pytest.raises(SystemExit, match="cannot be combined"):
        build_all_fm4.resolve_icons(icon=str(given), no_icon=True)


def test_explicit_icon_must_exist_and_be_a_png(tmp_path):
    with pytest.raises(SystemExit, match="file not found"):
        build_all_fm4.resolve_icons(icon=str(tmp_path / "nope.png"))
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"GIF89a....")
    with pytest.raises(SystemExit, match="not a PNG"):
        build_all_fm4.resolve_icons(icon=str(bad))
    with pytest.raises(SystemExit, match="--title-icon: file not found"):
        build_all_fm4.resolve_icons(icon=str(build_all_fm4.ICON_CANDIDATES[0]), title_icon=str(tmp_path / "nope.png"))


def test_wrong_size_is_a_warning_not_an_error(tmp_path, capsys):
    big = tmp_path / "128.png"
    big.write_bytes(make_png(128, 128))
    assert build_all_fm4.resolve_icons(icon=str(big))[0] == big
    assert "128x128" in capsys.readouterr().out


def test_release_check_reads_every_shipped_part(tmp_path, capsys):
    icon = make_png()
    console = tmp_path / "console"
    build(console, "4D5309C900003060", thumbnail_png=icon)
    build(console, "4D5309C900003061", thumbnail_png=icon)
    icon_file = tmp_path / "icon.png"
    icon_file.write_bytes(icon)
    build_all_fm4.check_release_icons(console, icon_file)
    assert "2 console package(s)" in capsys.readouterr().out
    build(console, "4D5309C900003062")                          # a part without the icon
    with pytest.raises(SystemExit) as e:
        build_all_fm4.check_release_icons(console, icon_file)
    assert "4D5309C900003062" in str(e.value) and "4D5309C900003060" not in str(e.value)


def test_release_check_needs_packages(tmp_path):
    (tmp_path / "console").mkdir()
    icon_file = tmp_path / "icon.png"
    icon_file.write_bytes(make_png())
    with pytest.raises(SystemExit, match="no console packages"):
        build_all_fm4.check_release_icons(tmp_path / "console", icon_file)

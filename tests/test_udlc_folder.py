"""--udlc: which UDLC packages the builder finds (build_all_fm4.expand_udlc). No game files needed.

A folder holding UDLC's STFS package files gave no package at all, so the build ran without UDLC and left UDLC's
car names out of the string tables.
"""
import pytest

import build_all_fm4
import stfs


def stfs_package(folder, name):
    return stfs.build_stfs({"Media/x.txt": b"hello"}, folder / name, display_name=name)


def extracted_package(folder, name):
    (folder / name / "Media" / "DLCZips").mkdir(parents=True)
    return folder / name


def test_folder_of_stfs_files(tmp_path):
    a, b = stfs_package(tmp_path, "4D5309C900000729"), stfs_package(tmp_path, "4D5309C900000732")
    (tmp_path / "README.txt").write_text("not a package")
    (tmp_path / "4D5309C900000999.txt").write_text("looks like one by name, is not an STFS file")
    assert build_all_fm4.expand_udlc([str(tmp_path)]) == [str(a), str(b)]


def test_folder_of_extracted_packages(tmp_path):
    a = extracted_package(tmp_path, "4D5309C900000729")
    b = extracted_package(tmp_path, "4D5309C900000732")
    assert build_all_fm4.expand_udlc([str(tmp_path)]) == [str(a), str(b)]


def test_mixed_folder(tmp_path):
    a = stfs_package(tmp_path, "4D5309C900000729")
    b = extracted_package(tmp_path, "4D5309C900000732")
    assert build_all_fm4.expand_udlc([str(tmp_path)]) == [str(a), str(b)]


def test_a_package_is_taken_as_it_is(tmp_path):
    file_pkg = stfs_package(tmp_path, "4D5309C900000729")
    folder_pkg = extracted_package(tmp_path, "4D5309C900000732")
    assert build_all_fm4.expand_udlc([str(file_pkg), str(folder_pkg)]) == [str(file_pkg), str(folder_pkg)]


def test_none_and_empty_skip_the_entry(tmp_path):
    assert build_all_fm4.expand_udlc(["none", "NONE", ""]) == []


def test_a_folder_with_no_package_stops_the_build_when_it_was_asked_for(tmp_path):
    (tmp_path / "README.txt").write_text("nothing here")
    with pytest.raises(SystemExit) as e:
        build_all_fm4.expand_udlc([str(tmp_path)])
    assert "no UDLC package" in str(e.value) and "--udlc none" in str(e.value)


def test_a_missing_path_stops_the_build_when_it_was_asked_for(tmp_path):
    with pytest.raises(SystemExit) as e:
        build_all_fm4.expand_udlc([str(tmp_path / "gone")])
    assert "not found" in str(e.value) and "--udlc none" in str(e.value)


def test_remembered_or_default_paths_are_skipped_with_a_note(tmp_path, capsys):
    assert build_all_fm4.expand_udlc([str(tmp_path / "gone")], explicit=False) == []
    (tmp_path / "empty").mkdir()
    assert build_all_fm4.expand_udlc([str(tmp_path / "empty")], explicit=False) == []
    assert capsys.readouterr().out.count("no UDLC package at") == 2

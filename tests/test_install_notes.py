"""The install notes that go into output/release name the parts that were really built (build_all_fm4.make_release).

The notes used to say "both package files ... 3060 and 3061" and "delete the Tesla test pack 3062", while a build of
the whole FM4 list is 4 parts (3060 to 3063): the notes told people to delete a part of the pack itself.
"""
import build_all_fm4


def fake_build(tmp_path, names):
    split = tmp_path / "console_split"
    (split / "console").mkdir(parents=True)
    for n in names:
        (split / "console" / n).write_bytes(b"LIVE")
    return tmp_path, split


def test_notes_list_every_built_part(tmp_path):
    out, split = fake_build(tmp_path, ["4D5309C900003061", "4D5309C900003060", "4D5309C900003063", "4D5309C900003062"])
    build_all_fm4.make_release(out, split)
    text = (out / "release" / "README - INSTALL.txt").read_text(encoding="utf-8")
    assert "All 4 package files must be installed" in text
    parts = [l.strip() for l in text.splitlines() if l.strip().startswith("Content\\0000000000000000\\4D5309C9\\00000002\\")]
    assert [p.rsplit("\\", 1)[1] for p in parts] == ["4D5309C900003060", "4D5309C900003061", "4D5309C900003062",
                                                      "4D5309C900003063"]
    assert "@PARTS@" not in text and "@COUNT@" not in text
    assert "delete it: the Tesla and Leaf are now inside this pack" not in text      # 3062 is a part of the pack now
    assert "Both package files" not in text


def test_two_part_build(tmp_path):
    out, split = fake_build(tmp_path, ["4D5309C900003060", "4D5309C900003061"])
    build_all_fm4.make_release(out, split)
    text = (out / "release" / "README - INSTALL.txt").read_text(encoding="utf-8")
    assert "All 2 package files" in text and "4D5309C900003062\n" not in text.split("XBOX 360")[1]


def test_the_release_folder_holds_the_parts_and_the_notes(tmp_path):
    out, split = fake_build(tmp_path, ["4D5309C900003060", "4D5309C900003061"])
    build_all_fm4.make_release(out, split)
    root = out / "release"
    assert sorted(p.name for p in (root / "Content" / "0000000000000000" / "4D5309C9" / "00000002").iterdir()) == [
        "4D5309C900003060", "4D5309C900003061"]
    assert (root / "README - INSTALL.txt").is_file()


def test_notes_are_written_with_windows_line_endings(tmp_path):
    out, split = fake_build(tmp_path, ["4D5309C900003060"])
    build_all_fm4.make_release(out, split)
    raw = (out / "release" / "README - INSTALL.txt").read_bytes()
    assert b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b"")

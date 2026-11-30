<p align="center"><img src="docs/banner.svg" alt="FM4 Imported: Forza Motorsport 4 cars in Forza Horizon 1" width="100%"></p>

<p align="center"><a href="https://github.com/ryry2515/FM4-Imported/actions/workflows/tests.yml"><img alt="Tests" src="https://github.com/ryry2515/FM4-Imported/actions/workflows/tests.yml/badge.svg"></a> <a href="https://www.moddb.com/mods/fm4-imported"><img alt="Download on ModDB" src="https://img.shields.io/badge/download-ModDB-c0392b"></a> <img alt="License" src="https://img.shields.io/badge/license-MIT-green"></p>

Forza Motorsport 4 cars in the original **Forza Horizon** (Xbox 360 and Xenia), built from your own game files.

FM4 Imported adds the FM4 disc and content-disc cars, the FM4 DLC car packs and the race cars to Forza Horizon 1 as DLC: 551 cars in the
database, 519 of them shown in the Autoshow (the other 32 are already in the official Horizon DLC and are hidden), plus 36 brands Horizon
does not have (Porsche, SEAT, Saab, Acura, AMC, Holden, Mercury, Lincoln and more). The cars keep their FM4 models, liveries, engine sounds and
upgrades, with Horizon classes and PI. It works alongside UDLC and the official FH1 DLC (including the Rally pack).

**Ready-made packages** (built from this code) are on ModDB: <https://www.moddb.com/mods/fm4-imported>.
This repository is the **builder**: the source, the tests and the notes. It contains no game files and never will.

## Build it yourself

You need your own copies of the games:

- Windows with Python 3.11 or newer, and `pip install numpy pillow scipy`
- Forza Motorsport 4 (Games on Demand folder `4D530910`, or the disc `.iso`) and, optionally, its installed content and DLC car packs
- Forza Horizon (Games on Demand folder `4D5309C9`, or the `.iso`)
- Optional: the official Horizon DLC packages and UDLC, so their cars and names stay intact
- About 30 GB of free disk space (the first build converts every car, 15 to 30 minutes)

Easiest: run `builder/run_build.bat` and drag the folders in when asked. The same thing on the command line:

```
cd builder
python build_all_fm4.py --fm4-game <4D530910> --fm4-content <FM4 content folder> --fh1-game <4D5309C9> --udlc <UDLC folder> --legacy-ids --out <output folder>
```

`--legacy-ids` gives the cars the ids of FM4 Imported v1.x and v2 (FM4 id + 20000), so saves from those versions keep their cars; it is what the
published v3 packages use. `python build_all_fm4.py --help` lists every option. More detail is in [`builder/BUILD_README.txt`](builder/BUILD_README.txt).

**Rally names.** The official Horizon title update 7 renames the rally tyre and adds the rally part names. Set `FM4_TU7` to the update's package
file (`tu00000007_00000000`) before building and the pack's own text gets those names too; without it the build prints a warning and the rally tyre
is called "Drag Tire Compound". `FM4_RALLY_PARTS=0` leaves the rally rows out.

**After the build**, `builder/release_patches.py PACKAGE_FOLDER` applies the fixes found in testing (driver hands, lights, pop-up headlight lids,
cockpit lids, the Clio 200 Cup dash and more) in the right order. It changes the folder in place, so pass a copy. The finished packages go into
`Content\0000000000000000\4D5309C9\00000002` (Xbox 360) or are installed with *File > Install Content* (Xenia).

## What is in here

| Folder | What |
|---|---|
| `builder/` | the importer, the package writer and the post-build fixes |
| `builder/rally_parts.py`, `rally_strings.py` | rally tyre, springs and gearbox for the FM4 cars, and their names |
| `builder/fh1_measured_pi.json` | PI, class and ratings the game itself computed for 97 stock cars |
| `tests/` | 63 tests; they build their data in memory and need no game files |
| `docs/` | notes on how the game decides things (labelled measured / guess / unknown) |

Run the tests with `pip install pytest` and `python -m pytest tests`.

## Status (v3)

- Rally parts for the FM4 cars work in Xenia: a converted car ran a rally event. They need the official Forza Horizon title update.
- PI in the Autoshow is exact for the 97 measured cars and a close estimate for the rest. The garage shows the game's own number after you buy a car.
- Known issues are listed in [CHANGELOG.md](CHANGELOG.md).

## Credits

- FM4 Imported: ryry2515.
- UDLC and lots of useful information: Warshack4874. Car strings in UDLC v1.2: sonictheultra.
- RAZEX: the logo. arif71bd: information about the lights.
- `builder/gr2.py` includes an Oodle1 decoder ported from opengr2 / libopengrn (MPL-2.0); see `builder/THIRD_PARTY_NOTICES.txt` and `builder/LICENSE-MPL-2.0.txt`.

## Legal

Fan-made. Not affiliated with or endorsed by Microsoft, Turn 10 Studios or Playground Games. Forza and the related names belong to their owners.
You need your own legitimate copies of Forza Motorsport 4 and Forza Horizon. This repository holds code and notes only; do not commit game files
or anything made from them in bulk.

The code is under the MIT license (see [LICENSE](LICENSE)), except where a file says otherwise.

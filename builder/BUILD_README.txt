FM4 Importer - build the "FM4 Imported" DLC for Forza Horizon (Xbox 360 / Xenia)
==================================================================================

This builds the FM4 Imported DLC (446 Forza Motorsport 4 cars: road cars, DLC-pack cars and race cars) from
YOUR OWN game files. Car ids are fixed, so your build matches everyone else's car for car (saves carry over).

You need
  - Windows with Python 3.11 or newer (python.org - tick "Add python.exe to PATH" when installing).
    run_build.bat installs the three Python packages it needs (numpy, pillow, scipy).
  - Forza Motorsport 4: the game (Games on Demand folder 4D530910, or the disc .iso)
  - FM4's installed content (the content/install disc), usually ...\Content\0000000000000000\4D530910
    (it contains 00000002\4d53091000000001 ...). Without it about 120 cars are skipped.
  - FM4's DLC car packs (optional, about 100 more cars incl. Porsche): the 4D530910 folder holding 00000002
  - Forza Horizon: Games on Demand folder 4D5309C9, or the disc .iso
  - If you play with UDLC: its folder (so the build keeps UDLC's car and brand names working)
  - About 30 GB of free disk space for outputs and caches.

Build
  1. Unzip this folder anywhere.
  2. Double-click run_build.bat.
  3. Drag the folders into the window when asked, pressing Enter after each (Enter alone skips an optional one).
  4. Answer N to the "fast" question for a full build (console + Xenia). The first build converts every car
     (roughly 15-30 minutes depending on the PC); later builds reuse caches and take a minute or two.

Result: output\release   (copy-ready, with "README - INSTALL.txt" inside)
  Xbox 360 (RGH-JTAG)\Content\...   the DLC in parts of at most 2 GB each (for console and Xenia)
  Xenia\content\...                 the Xenia DLC as one package

Install (also in output\release\README - INSTALL.txt)
  - Back up your save first. Close Xenia before installing into it.
  - Xbox 360 (RGH/JTAG, or a BadUpdate softmod with its unsigned-content patches running): copy the "Content"
    folder from "Xbox 360 (RGH-JTAG)" to the root of the hard drive (Hdd1:\). Both parts are required.
  - Xenia: copy the "content" folder from "Xenia" into your Xenia folder (next to xenia_canary.exe).
  - Don't install it next to an older copy of this DLC (the same cars twice = endless loading).

Fast rebuilds (from this folder; give the same game/content options as your first build)
  python build_all_fm4.py --out output --only NONE        repack the cached cars (console + Xenia)
  python build_all_fm4.py --out output --only NONE --quick   Xenia folder only
  Keep the output\car_cache, output\pack_cache and output\pkg_cache folders for fast repeat builds.

Package icon (the picture the Xbox 360 storage menu shows for each part)
  build_all_fm4.py puts branding\FM4_Imported_icon_64.png (64x64 PNG, keep this folder next to the scripts) into
  the header of every console package and reads it back from the finished files ("icon check: ... carry ..."). If the
  icon is missing the build stops at the start; --icon FILE uses another PNG, --no-icon builds with a blank icon.
  To look at an existing package:  python stfs.py PACKAGE...   (prints the size of both header images)
  The tool checks the bytes in the file; how a real console draws them has to be looked at on the console.

Extras
  FH1_Lights_Tool.bat   set the in-game time (night / day) in Xenia to check lights. Have only one Xenia open.
  DRL_amber.bat / DRL_white.bat   rebuild the 12 angel-eye DRL cars with amber or white rings.

Note
  Builds match the shared DLC car for car. The only possible difference is exhaust backfire positions: the shared
  DLC placed some from FH6 car data (optional --fh6-cars folder); without it FM4's own exhaust positions are used.

Known issues
  - The Tesla Roadster is not included yet.
  - AI drivers don't use the new cars in races.
  - The Autoshow brand page can be slow on real hardware because of the number of cars.
  - A couple of minor visual bugs on certain cars.

Third-party code
  gr2.py includes an Oodle1 decoder ported from opengr2/libopengrn (MPL-2.0).
  See THIRD_PARTY_NOTICES.txt and LICENSE-MPL-2.0.txt, and keep these notices when sharing the builder.

Fan-made. Not affiliated with Microsoft, Turn 10 or Playground Games. Requires your own copies of the games.


Official FH1 DLC (v1.1)
-----------------------
If you own Forza Horizon's official DLC (Rally Expansion Pack and the car packs), put its packages in
    <your FH1 folder>\4D5309C9\00000002
or pass the folder with  --official-dlc "<folder>\00000002".  Any FM4 car in this pack that the official DLC
already ships (same MediaName) is kept in the database but hidden from the Autoshow, and the official DLC's own
model, wheels and sound tuning are used instead of ours. That fixes the invisible Rally parts and the duplicate
cars. Without those packages nothing changes.

# Changelog

## v3 (changes since v2)

### New
- Rally parts for the FM4 cars: rally tyres, rally springs and dampers and a rally gearbox, with their proper names. Needs the official
  Forza Horizon title update, like the Rally DLC itself.
- Tesla Roadster and Nissan Leaf (pure electric), with a "Plaid Swap" and an AWD swap for the Tesla.
- Smaller Autoshow thumbnails, and the strip view now uses Horizon's 3/4 angle instead of a flat side view.
- PI, class and ratings measured in game for 97 cars (exact); a close estimate for the rest.
- Cars that UDLC also has show up once, as UDLC's version. This pack's copy only shows when UDLC isn't installed.
- New icon for the packages.

### Fixed
- "Illegal car" in R1 events for the prototype cars (tested on Xenia).
- Pop-up headlights redone: in free roam the closed lids are FM4's own (right shape and shading), in photo mode they line up with the hood,
  8 cars (Z06 '02, NSX, Supra, MR2, 2000GT, Corvette GS, 914, XJ220) use FM4's flat lid plates, and the wrongly angled lids in the
  interior camera are gone on the 944, Pantera, Starion, Corvette ZR1 '70, M1 Design, Esprit Turbo, Trans Am '02, 850CSi, Fiero GT and Charger Daytona.
- Porsche 944 Turbo '89: the dark band next to the headlight lids in photo mode.
- Renault Clio 200 Cup '10: grey/black vent pattern on the dash and dark windows in free roam.
- Car names missing for FH1 / DLC / UDLC cars (the name tables now include them).
- Saves from older versions: a car with FM4's old drag tyre (removed on purpose) used to crash the game when you opened it. The old tyre
  is now kept as a hidden copy of the race tyre: the car opens and drives normally, and the shop does not list it (no duplicate tyre card).
- Tesla Roadster: the AWD swap had no differential and crashed the game when bought or selected.
- A garage car that was one of the hidden duplicate FM4 cars (Ferrari 512 TR '91, BMW M3 GTR '05, Nissan R390, Mercedes CLK GTR,
  Ferrari 360 Challenge, Challenger 392) now loads the official Horizon model instead of having no model.

### Packaging
- Four packages instead of two (about 1.4 GB each, under the 2 GB package limit). Install all four, and delete the old
  `4D5309C900003060` and `4D5309C900003061` first.
- Car ids are unchanged from v2 and v1.x (build with `--legacy-ids`), so saves should keep their cars. Not tested with a real v1.x save.

### Known issues
- A few pop-up headlight cars can still look a little off in photo mode or free roam, and an opened pod on some cars looks like a dark plate.
- The Autoshow brand page can lag on a real 360: quite a bit on a 5400 rpm hard drive, hardly at all on an SSD.
- The Autoshow PI of cars that were not measured can differ from the garage PI by a few points (typically within 0.02 PI, a few cars up to 0.04).
- Rally events with FM4 cars were tested in Xenia only. Some aero kits are missing.

# How the game decides things (notes)

Labels: **measured** = read from the game's own data or code, or seen in a save; **guess** = my reading, not proven; **not known** = open.
All of it is for Forza Horizon 1 with title update 7 (0.0.4.7).

## Rally parts

- **Measured.** Rally events only take cars that have three rows: a Level 4 row in `List_UpgradeSpringDamper`, a Level 5 row in
  `List_UpgradeTireCompound` and a Level 4 row in `List_UpgradeDrivetrainTransmission` (reached through `List_UpgradeDrivetrain`). The game's SQL
  for this sits in the executable (`... WHERE Level = 4 ... WHERE Level = 5 ... WHERE t.Level = 4`). A car without them is offered a
  "rally conversion" only if it has the rows; otherwise the game says it is not eligible.
- **Measured.** Title update 7 gives 190 of the 191 base cars those rows, found by comparing the update's `gamedb.slt` with the original.
  `builder/rally_parts.py` writes the same kind of rows for the FM4 cars (spring rate 50.3 x axle weight share, clamped to the update's own range
  19.114 to 32.695; gearbox ratios 3.3 / 2.05 / 1.5 / 1.17 / 0.97 / 0.825, final drive 4.4). The fit is described in the file's docstring.
- **Measured.** The update renames the tyre (string 22063, "Rally Tire Compound") and adds the part names. A pack that ships its own
  `Upgrades.str` overrides them, so `builder/rally_strings.py` merges the update's entries into the pack's table (set `FM4_TU7`).

## Installed parts of a saved car

- **Measured.** When a garage car is opened the game runs `SELECT * FROM <part table> WHERE Id = <the garage's part id>` and then compares the
  row's `Ordinal` with the car's. A part whose `Ordinal` is not the car's is thrown away and the game crashes a moment later (a null record).
  So a row kept for old saves must stay under the same car.
- **Measured.** The shop lists parts with the `Upgrades` cards joined to the car's parts on `Level`; a part whose level has no card is not
  listed. Title update 7 has no Level 4 tyre card (the old card moved to Level 5 = rally). FM4's old drag tyre (Level 4) is therefore kept as a
  hidden copy of the race tyre: old saves open, and the shop shows no duplicate.

## PI, class and ratings

- **Measured.** FH1 works out PI, class and the five ratings from the car's physics when the car is bought, and writes them to the garage row.
  The Autoshow card shows the numbers stored in the pack. For cars the game has computed, `builder/fh1_measured_pi.json` holds its numbers
  (97 stock cars, read from a save) and the build uses them exactly.
- **Measured.** For every other car the build uses a fitted curve from FM4's PI (root-mean-square error about 0.02 PI against the measured cars,
  a few cars up to 0.04).
- **Measured.** PI is not a function of the five displayed ratings (they stop at 10; a fit over 228 garage rows leaves about 15 points of error)
  and FM4's own columns predict it only slightly better than the curve.
- **Not known.** The exact formula. It runs in the game's physics code. The only exact way is to buy the car in game and read the garage row.

## Official DLC and the Xenia licence mask

- **Measured.** The game marks a DLC offer as bought with `IsPurchased = (LicenseMask & <console licence mask>) = LicenseMask`. Xenia answers with
  its `license_mask` setting (default 0). Offers differ: the Ferrari 512 TR '91 needs licence bit 1 or 32, the BMW M3 GTR '05 has a free offer
  (mask 0), the Rally Expansion Pack's offer needs bit 1.
- **Seen.** With `license_mask = 0` the 512 TR was missing from the Autoshow and the M3 GTR was there. Setting `license_mask = 255` is the
  setting we then used when rally ran.
- **Not known.** Whether Horizon Rally itself needs that setting.

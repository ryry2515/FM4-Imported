# Contributing

Bug reports and pull requests are welcome.

## Run from source

```
pip install numpy pillow scipy pytest
python -m pytest tests
```

## Pull requests

- Keep one change per pull request and say how you checked it. Say separately what you only built and what you saw working in Xenia or on a console.
- Add or update a test with every fix or feature that can be tested without game files. The tests build their data in memory.
- Car ids and DLC ids are fixed on purpose so every build matches car for car and saves carry over. Do not change an id without saying so.
- Keep third-party licence headers (`builder/gr2.py` is MPL-2.0).
- In notes, label what was **measured**, what is a **guess** and what is **not known**.
- Never commit game files or anything made from them in bulk (`.iso`, `.xex`, `.xds`, `.carbin`, GoD/STFS containers, built packages, saves).
- No machine-specific paths, passwords, tokens or personal data.

## Reporting problems

Use *Issues*. Say the car, what you did, and for Xenia attach `xenia.log`.

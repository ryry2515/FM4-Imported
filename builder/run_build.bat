@echo off
cd /d "%~dp0"
echo FM4 Importer - builds the "FM4 Imported" DLC (446 FM4 cars for Forza Horizon)
echo.
python -m pip install --quiet numpy pillow scipy
if errorlevel 1 goto failed
echo Drag each folder into this window and press Enter. Enter alone skips an optional one.
echo.
set /p FM4=1) FM4 game folder (4D530910, or the FM4 .iso):
set /p FM4C=2) FM4 content folder (...\Content\0000000000000000\4D530910) - optional:
set /p FM4D=3) FM4 DLC car packs folder (the 4D530910 folder holding 00000002) - optional:
set /p FH1=4) Forza Horizon game folder (4D5309C9, or the FH1 .iso):
set /p UDLC=5) UDLC folder, if you use UDLC (keeps its car and brand names working) - optional:
if not defined FM4C set FM4C=none
if not defined FM4D set FM4D=none
if not defined UDLC set UDLC=none
echo.
echo The first build converts all cars (about 15-30 minutes); later builds reuse caches.
set "FAST="
set "QUICK="
set /p FAST=Fast Xenia-only build, skipping the console packages? [y/N]:
if /i "%FAST%"=="y" set "QUICK=--quick"
python build_all_fm4.py --fm4-game %FM4% --fm4-content %FM4C% --fm4-content %FM4D% --fh1-game %FH1% --udlc %UDLC% --out "%~dp0output" %QUICK%
if errorlevel 1 goto failed
echo.
if defined QUICK (echo Finished. Xenia folder: output\xenia\4D5309C900003060) else (echo Finished. Ready to copy: output\release  - see "README - INSTALL.txt" in there)
pause
exit /b 0
:failed
echo Build failed. Read the error above; do not install an older output as if it were this build.
pause
exit /b 1

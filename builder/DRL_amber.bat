@echo off
cd /d "%~dp0"
echo Switching angel-eye / LED DRLs to amber - rebuilds only the DRL cars, a few minutes...
set /p CARS=<drl_cars.txt
python build_all_fm4.py --out "%~dp0output" --only %CARS% --drl-color amber %*
echo Done. Copy-ready files: output\release (see README - INSTALL.txt there).
pause

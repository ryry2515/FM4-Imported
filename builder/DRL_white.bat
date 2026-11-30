@echo off
cd /d "%~dp0"
echo Switching angel-eye / LED DRLs to white - rebuilds only the DRL cars, a few minutes...
set /p CARS=<drl_cars.txt
python build_all_fm4.py --out "%~dp0output" --only %CARS% --drl-color white %*
echo Done. Copy-ready files: output\release (see README - INSTALL.txt there).
pause

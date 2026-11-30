@echo off
cd /d "%~dp0"
python -m pip install --quiet numpy pillow scipy
python fh1_gui.py
if errorlevel 1 pause

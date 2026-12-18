@echo off
rem Lance Pseudospacedesk avec une console qui affiche le journal (utile en cas de probleme).
cd /d "%~dp0"
py -3 "%~dp0app\main.py"
pause

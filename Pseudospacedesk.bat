@echo off
rem Lance Pseudospacedesk sans fenetre de console.
cd /d "%~dp0"
where pyw >nul 2>nul && (start "" pyw -3 "%~dp0app\main.py" & exit /b 0)
where pythonw >nul 2>nul && (start "" pythonw "%~dp0app\main.py" & exit /b 0)
echo Python 3 est introuvable. Installe-le depuis le Microsoft Store (Python 3.12 ou plus recent).
pause

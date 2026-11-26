@echo off
rem AutoGit launcher - starts the GUI without a console window.
cd /d "%~dp0"
where pythonw >nul 2>nul && (start "" pythonw "%~dp0autogit.pyw" & exit /b 0)
where pyw >nul 2>nul && (start "" pyw "%~dp0autogit.pyw" & exit /b 0)
echo Python 3 (with tkinter) is required. Install it from https://www.python.org/downloads/
pause

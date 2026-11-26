@echo off
rem Builds a single-file dist\AutoGit.exe (runs without Python installed; still needs Edge or Chrome for the window).
rem Needs internet once for "pip install pyinstaller". Not run automatically, and not verified in this repo.
cd /d "%~dp0"
python -m pip install --upgrade pyinstaller || goto :fail
python -m PyInstaller --noconsole --onefile --name AutoGit --add-data "%~dp0web;web" --distpath dist --workpath build --specpath build autogit.pyw || goto :fail
echo.
echo Done: dist\AutoGit.exe
exit /b 0
:fail
echo.
echo Build failed.
pause
exit /b 1

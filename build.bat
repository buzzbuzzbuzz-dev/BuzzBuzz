@echo off
rem Builds dist\BuzzBuzz.exe in a clean virtual environment (smaller exe, fewer false alarms)
python -m venv .buildenv || goto :err
call .buildenv\Scripts\activate.bat
python -m pip install --upgrade pip pyinstaller || goto :err
pyinstaller --onefile --noconsole --noupx --clean --icon BuzzBuzz.ico --name BuzzBuzz BuzzBuzz.py || goto :err
echo.
echo Done: dist\BuzzBuzz.exe
echo SHA-256 (paste this in your GitHub release notes):
certutil -hashfile dist\BuzzBuzz.exe SHA256
goto :eof
:err
echo Build failed.
exit /b 1

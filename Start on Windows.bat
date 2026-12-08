@echo off
cd /d "%~dp0"
where pyw >nul 2>nul && (start "" pyw app.py & exit /b 0)
where pythonw >nul 2>nul && (start "" pythonw app.py & exit /b 0)
where py >nul 2>nul && (py app.py & exit /b 0)
where python >nul 2>nul && (python app.py & exit /b 0)
echo.
echo Python is not installed. Get it from https://www.python.org/downloads/ ^(tick "Add Python to PATH"^), then run this again.
pause

@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo ========================================================================
echo   BETIFY MULTI-SPORT ODDS SCRAPER (ALL SPORTS SNAPSHOT -> JSON)
echo ========================================================================
echo.

where python >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python is not installed or not in PATH.
    pause
    exit /b 1
)

python -c "import playwright" >nul 2>&1
if errorlevel 1 (
    echo [*] Installing playwright...
    pip install -r requirements.txt
    if errorlevel 1 (
        echo [ERROR] Failed to install dependencies.
        pause
        exit /b 1
    )
)

echo [*] Launching Chrome CDP + scraping ALL sports and odds to all_matches.json...
echo.
python main.py --out all_matches.json --mode fast %*

echo.
pause

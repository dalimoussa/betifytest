@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo ========================================================================
echo   BETIFY MULTI-SPORT ODDS SCRAPER (FULL PER-EVENT MARKETS -> JSON)
echo ========================================================================
echo   Note: Betby enforces burst rate limits on per-event v4 endpoints.
echo   This launcher uses polite pacing (--concurrency 2 --delay-ms 400)
echo   and an automatic circuit breaker. You can pass --sports "Football"
echo   or --limit 10 to target specific sports cleanly.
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

echo [*] Launching Chrome CDP + fetching full markets politely...
echo.
python main.py --out all_matches.json --mode full --concurrency 2 --delay-ms 400 %*

echo.
pause

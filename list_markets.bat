@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo ========================================================================
echo   BETIFY AVAILABLE MARKETS EXPORTER (-> available_markets.json)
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

echo [*] Exporting all sports and available markets to available_markets.json...
echo.
python main.py --list-markets --all-sports --limit 2 --out available_markets.json %*

echo.
pause

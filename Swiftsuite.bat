@echo off
rem ---------------------------------------------------------------------
rem  Swiftsuite starten (Windows)
rem
rem  Doppelklick auf diese Datei genuegt. Sie bringt die Datenbank auf den
rem  neuesten Stand, erzeugt die Sprachdateien, startet den Server und
rem  oeffnet den Browser.
rem
rem  Zum Beenden dieses Fenster zumachen.
rem
rem  Hinweis: Hier wird bewusst .venv\Scripts\python.exe direkt aufgerufen
rem  statt die Umgebung zu aktivieren. Dadurch spielt es keine Rolle, wie
rem  die Ausfuehrungsregeln von PowerShell eingestellt sind.
rem ---------------------------------------------------------------------

setlocal
chcp 65001 >nul
set PYTHONIOENCODING=utf-8

rem In den Ordner wechseln, in dem diese Datei liegt.
cd /d "%~dp0"

set PYTHON=.venv\Scripts\python.exe

if not exist "%PYTHON%" (
    echo.
    echo   Die virtuelle Umgebung .venv wurde nicht gefunden.
    echo   Erwartet wurde: %CD%\%PYTHON%
    echo.
    echo   Bitte zuerst README.md befolgen.
    echo.
    pause
    exit /b 1
)

if not exist "manage.py" (
    echo.
    echo   manage.py wurde nicht gefunden.
    echo   Diese Datei muss im Projektordner liegen.
    echo.
    pause
    exit /b 1
)

echo.
echo   Swiftsuite wird gestartet.
echo.
echo   Datenbank wird aktualisiert ...
"%PYTHON%" manage.py migrate --noinput
if errorlevel 1 (
    echo.
    echo   Die Datenbank konnte nicht aktualisiert werden. Siehe Meldung oben.
    echo.
    pause
    exit /b 1
)

echo   Sprachdateien werden erzeugt ...
"%PYTHON%" manage.py uebersetzungen >nul 2>&1

rem Der Browser wird in einem eigenen Fenster mit kurzer Verzoegerung
rem geoeffnet, damit der Server vorher bereit ist.
start "" /min "%PYTHON%" -c "import time, webbrowser; time.sleep(3); webbrowser.open('http://127.0.0.1:8000/')"

echo.
echo   Adresse: http://127.0.0.1:8000
echo   Der Browser startet in wenigen Sekunden.
echo   Zum Beenden dieses Fenster zumachen.
echo.

"%PYTHON%" manage.py runserver 127.0.0.1:8000 --noreload

echo.
echo   Der Server wurde beendet.
pause

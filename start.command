#!/bin/bash
# ---------------------------------------------------------------------
#  Swiftsuite starten (macOS)
#
#  Doppelklick auf diese Datei genügt. Sie bringt die Datenbank auf den
#  neuesten Stand, erzeugt die Sprachdateien, startet den Server und
#  öffnet den Browser.
#
#  Zum Beenden das Terminalfenster schließen oder Strg+C drücken.
#
#  Einmalig nötig, damit macOS die Datei als Programm behandelt:
#      chmod +x start.command
# ---------------------------------------------------------------------

set -u
cd "$(dirname "$0")" || exit 1

PYTHON=".venv/bin/python"

if [ ! -x "$PYTHON" ]; then
    echo
    echo "  Die virtuelle Umgebung .venv wurde nicht gefunden."
    echo "  Erwartet wurde: $(pwd)/$PYTHON"
    echo
    echo "  Bitte zuerst README.md befolgen:"
    echo "      python3 -m venv .venv"
    echo "      source .venv/bin/activate"
    echo "      python -m pip install -r requirements.txt"
    echo "      python manage.py migrate"
    echo
    read -r -p "  Zum Schließen Eingabetaste drücken."
    exit 1
fi

if [ ! -f "manage.py" ]; then
    echo
    echo "  manage.py wurde nicht gefunden."
    echo "  Diese Datei muss im Projektordner liegen."
    echo
    read -r -p "  Zum Schließen Eingabetaste drücken."
    exit 1
fi

echo
echo "  Swiftsuite wird gestartet."
echo
echo "  Datenbank wird aktualisiert ..."
if ! "$PYTHON" manage.py migrate --noinput; then
    echo
    echo "  Die Datenbank konnte nicht aktualisiert werden. Siehe Meldung oben."
    echo
    read -r -p "  Zum Schließen Eingabetaste drücken."
    exit 1
fi

echo "  Sprachdateien werden erzeugt ..."
"$PYTHON" manage.py uebersetzungen >/dev/null 2>&1 || true

# Der Browser wird mit kurzer Verzögerung geöffnet, damit der Server
# vorher bereit ist.
( sleep 3; open "http://127.0.0.1:8000/" ) &

echo
echo "  Adresse: http://127.0.0.1:8000"
echo "  Der Browser startet in wenigen Sekunden."
echo "  Zum Beenden Strg+C drücken oder das Fenster schließen."
echo

"$PYTHON" manage.py runserver 127.0.0.1:8000 --noreload

"""Uebersetzt die .po-Dateien in die .mo-Dateien, die Django liest.

Aufruf:  python manage.py uebersetzungen
Pruefen: python manage.py uebersetzungen --pruefen

Normalerweise macht das Djangos Befehl "compilemessages". Der braucht
aber das Programm msgfmt aus dem GNU-gettext-Paket, das unter Windows
nicht mitgeliefert wird. Dieser Befehl erledigt dasselbe in reinem
Python, damit nichts zusaetzlich installiert werden muss.

Ablauf: Jede Datei locale/<sprache>/LC_MESSAGES/django.po wird gelesen
und daneben als django.mo geschrieben. Django liest ausschliesslich die
.mo-Dateien. Nach jeder Aenderung an einer .po-Datei muss dieser Befehl
also erneut laufen und der Entwicklungsserver neu starten.
"""

import array
import struct
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

MAGIE = 0x950412DE

ESCAPES = {
    "n": "\n",
    "t": "\t",
    "r": "\r",
    '"': '"',
    "\\": "\\",
    "a": "\a",
    "b": "\b",
    "f": "\f",
    "v": "\v",
}


def text_entschluesseln(roh):
    """Wandelt den Inhalt zwischen zwei Anfuehrungszeichen in echten Text.

    In einer .po-Datei stehen Zeilenumbrueche als \\n und Anfuehrungs-
    zeichen als \\". Das wird hier zurueckverwandelt.
    """
    ergebnis = []
    i = 0
    while i < len(roh):
        zeichen = roh[i]
        if zeichen == "\\" and i + 1 < len(roh):
            folge = roh[i + 1]
            ergebnis.append(ESCAPES.get(folge, folge))
            i += 2
            continue
        ergebnis.append(zeichen)
        i += 1
    return "".join(ergebnis)


def po_lesen(pfad):
    """Liest eine .po-Datei und gibt {msgid: msgstr} zurueck.

    Eintraege ohne Uebersetzung und als "fuzzy" markierte Eintraege werden
    uebersprungen, genau wie msgfmt es tut. Mehrzahlformen werden nicht
    unterstuetzt; sie kommen in diesem Projekt nicht vor.
    """
    eintraege = {}
    msgid = None
    msgstr = None
    zustand = None
    fuzzy = False
    plural = False
    uebersprungen = 0

    def abschliessen():
        nonlocal msgid, msgstr, fuzzy, plural, uebersprungen
        if msgid is not None and msgstr is not None:
            if plural or fuzzy:
                uebersprungen += 1
            elif msgstr != "" or msgid == "":
                eintraege[msgid] = msgstr
        msgid = None
        msgstr = None
        fuzzy = False
        plural = False

    for nummer, zeile in enumerate(
        pfad.read_text(encoding="utf-8").splitlines(), start=1
    ):
        gestrippt = zeile.strip()

        if not gestrippt:
            abschliessen()
            zustand = None
            continue

        if gestrippt.startswith("#"):
            if gestrippt.startswith("#,") and "fuzzy" in gestrippt:
                fuzzy = True
            continue

        if gestrippt.startswith("msgid_plural"):
            plural = True
            zustand = None
            continue

        if gestrippt.startswith("msgstr["):
            plural = True
            zustand = None
            continue

        if gestrippt.startswith("msgid"):
            abschliessen()
            msgid = text_entschluesseln(gestrippt[len("msgid"):].strip().strip('"'))
            zustand = "msgid"
            continue

        if gestrippt.startswith("msgstr"):
            msgstr = text_entschluesseln(gestrippt[len("msgstr"):].strip().strip('"'))
            zustand = "msgstr"
            continue

        if gestrippt.startswith('"'):
            weiter = text_entschluesseln(gestrippt.strip('"'))
            if zustand == "msgid" and msgid is not None:
                msgid += weiter
            elif zustand == "msgstr" and msgstr is not None:
                msgstr += weiter
            else:
                raise CommandError(
                    f"{pfad}, Zeile {nummer}: Textzeile ohne msgid oder msgstr."
                )
            continue

        raise CommandError(f"{pfad}, Zeile {nummer}: unverständliche Zeile: {gestrippt}")

    abschliessen()
    return eintraege, uebersprungen


def mo_erzeugen(eintraege):
    """Baut den Inhalt einer .mo-Datei nach dem GNU-gettext-Format."""
    schluessel = sorted(eintraege)
    bezeichner = b""
    texte = b""
    abstaende = []

    for eintrag in schluessel:
        id_bytes = eintrag.encode("utf-8")
        text_bytes = eintraege[eintrag].encode("utf-8")
        abstaende.append((len(bezeichner), len(id_bytes), len(texte), len(text_bytes)))
        bezeichner += id_bytes + b"\x00"
        texte += text_bytes + b"\x00"

    anzahl = len(schluessel)
    # Nach dem Kopf folgen zwei Tabellen mit je 8 Byte pro Eintrag.
    tabellen_ende = 7 * 4 + 16 * anzahl
    textbeginn = tabellen_ende + len(bezeichner)

    tabelle = []
    for anfang_id, laenge_id, _anfang_text, _laenge_text in abstaende:
        tabelle += [laenge_id, anfang_id + tabellen_ende]
    for _anfang_id, _laenge_id, anfang_text, laenge_text in abstaende:
        tabelle += [laenge_text, anfang_text + textbeginn]

    kopf = struct.pack(
        "Iiiiiii",
        MAGIE,              # Kennung
        0,                  # Version
        anzahl,             # Anzahl der Einträge
        7 * 4,              # Beginn der Bezeichnertabelle
        7 * 4 + anzahl * 8, # Beginn der Texttabelle
        0,                  # Größe der Streutabelle (nicht genutzt)
        0,                  # Beginn der Streutabelle
    )
    return kopf + array.array("i", tabelle).tobytes() + bezeichner + texte


class Command(BaseCommand):
    help = "Erzeugt aus den .po-Dateien die .mo-Dateien (Ersatz für compilemessages)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--pruefen", action="store_true",
            help="Liest die .po-Dateien nur und schreibt nichts.",
        )

    def handle(self, *args, **optionen):
        ordner = [Path(p) for p in getattr(settings, "LOCALE_PATHS", [])]
        if not ordner:
            raise CommandError(
                "LOCALE_PATHS ist nicht gesetzt. Bitte zuerst python patch_config.py "
                "ausführen."
            )

        gefunden = 0
        for wurzel in ordner:
            if not wurzel.exists():
                self.stdout.write(self.style.WARNING(f"Ordner fehlt: {wurzel}"))
                continue
            for po in sorted(wurzel.glob("*/LC_MESSAGES/*.po")):
                gefunden += 1
                eintraege, uebersprungen = po_lesen(po)
                anzahl = len([k for k in eintraege if k])
                hinweis = (
                    f", {uebersprungen} übersprungen" if uebersprungen else ""
                )
                if optionen["pruefen"]:
                    self.stdout.write(f"{po}: {anzahl} Übersetzungen{hinweis}")
                    continue
                mo = po.with_suffix(".mo")
                mo.write_bytes(mo_erzeugen(eintraege))
                self.stdout.write(
                    f"{mo.relative_to(wurzel.parent)}: {anzahl} Übersetzungen{hinweis}"
                )

        if not gefunden:
            raise CommandError(
                "Keine .po-Dateien gefunden. Erwartet werden Dateien unter "
                "locale/<sprache>/LC_MESSAGES/django.po"
            )

        if not optionen["pruefen"]:
            self.stdout.write(
                self.style.SUCCESS(
                    "Fertig. Den Entwicklungsserver neu starten, damit die "
                    "Übersetzungen greifen."
                )
            )

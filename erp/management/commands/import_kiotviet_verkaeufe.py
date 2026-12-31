"""Importiert die Verkaufshistorie aus KiotViet (Roadmap E5a).

Aufruf:
    python manage.py import_kiotviet_verkaeufe "docs/OrderDetailsList_….xlsx" --summary "docs/OrderList_….xlsx" --probe
    python manage.py import_kiotviet_verkaeufe "docs/OrderDetailsList_….xlsx" --summary "docs/OrderList_….xlsx"

Die Positionsdatei (OrderDetailsList) ist Pflicht. Die Kopfdatei (OrderList)
ergaenzt die Bestellungen ohne Positionen (2020-2022) fuer Kunden- und
Umsatzberichte ueber alle Jahre. --probe zeigt nur, was passieren wuerde.
Vor dem echten Import wird die Datenbank nach backups/ kopiert.
Die Regeln stehen in erp/verkaeufe.py.
"""

import shutil
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from erp.verkaeufe import kiotviet_importieren


def tausender(zahl):
    return f"{zahl:,.0f}".replace(",", ".")


class Command(BaseCommand):
    help = "Importiert die KiotViet-Verkaufshistorie (Bestellpositionen und -köpfe)."

    def add_arguments(self, parser):
        parser.add_argument("detail", help="Positionsdatei (OrderDetailsList_….xlsx)")
        parser.add_argument("--summary", help="Kopfdatei aller Jahre (OrderList_….xlsx)")
        parser.add_argument("--probe", action="store_true", help="Nichts speichern, nur prüfen.")
        parser.add_argument(
            "--alle-warnungen", action="store_true", help="Alle Warnungen statt der ersten 30 zeigen."
        )

    def handle(self, *args, detail, summary=None, probe=False, **optionen):
        for pfad in [detail, summary]:
            if pfad and not Path(pfad).is_file():
                raise CommandError(f"Datei nicht gefunden: {pfad}")

        if not probe:
            self._sichern()

        try:
            e = kiotviet_importieren(detail, summary, probe=probe)
        except ValueError as fehler:
            raise CommandError(str(fehler)) from fehler

        titel = "PROBELAUF – nichts gespeichert" if probe else "Import abgeschlossen"
        self.stdout.write(self.style.MIGRATE_HEADING(titel))
        self.stdout.write(
            f"Belege: {e.belege_neu} neu, {e.belege_geaendert} ersetzt "
            f"(davon ohne Positionen: {e.belege_nur_kopf})"
        )
        self.stdout.write(
            f"Positionen: {e.positionen} (Versandkosten: {e.versandpositionen}, "
            f"ohne Swiftsuite-Produkt: {e.positionen_ohne_produkt} "
            f"mit {len(e.codes_ohne_produkt)} Codes)"
        )
        self.stdout.write(f"Neue Kunden: {len(e.kunden_neu)}")
        if e.nicht_mehr_im_export:
            self.stdout.write(self.style.WARNING(
                f"{e.nicht_mehr_im_export} früher importierte Belege fehlen in diesem "
                "Export (z. B. in KiotViet storniert). Sie bleiben erhalten."
            ))
        self.stdout.write("\nJahr   Belege   Umsatz (Mio. VND)")
        for jahr in sorted(e.belege_je_jahr):
            self.stdout.write(
                f"{jahr}   {e.belege_je_jahr[jahr]:>6}   {tausender(e.umsatz_je_jahr[jahr] / 1_000_000):>10}"
            )
        if e.warnungen:
            self.stdout.write(self.style.WARNING(f"\n{len(e.warnungen)} Warnungen:"))
            liste = e.warnungen if optionen.get("alle_warnungen") else e.warnungen[:30]
            for w in liste:
                self.stdout.write(f"  {w}")
            if len(liste) < len(e.warnungen):
                self.stdout.write("  … (alle mit --alle-warnungen)")

    def _sichern(self):
        db = Path(settings.DATABASES["default"]["NAME"])
        if not db.is_file():
            return
        ziel = Path(settings.BASE_DIR) / "backups"
        ziel.mkdir(exist_ok=True)
        stempel = timezone.localtime().strftime("%Y%m%d_%H%M")
        kopie = ziel / f"db_vor_verkaufsimport_{stempel}.sqlite3"
        shutil.copy2(db, kopie)
        self.stdout.write(f"Sicherung: {kopie}")

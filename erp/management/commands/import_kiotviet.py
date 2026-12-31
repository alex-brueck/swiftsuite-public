"""Erstimport der bereinigten Produktliste aus KiotViet (Roadmap E1).

Aufruf:
    python manage.py import_kiotviet --probe     (zeigt nur, was passieren wuerde)
    python manage.py import_kiotviet
    python manage.py import_kiotviet --datei "docs/andere Datei.xlsx"

Gelesen werden zwei Blaetter der Datei
"docs/Mini ERP Produkte Erstimport v2 (mit Tierbedarf).xlsx":

* "Produkte": ein Produkt je Zeile mit Namen in VI, DE und EN, Haupt- und
  Unterkategorie und Verkaufspreis.
* "Code-Zuordnung": alle alten KiotViet-Codes und was aus ihnen geworden
  ist (fuehrend, zusammengefuehrt, geloescht).

Regeln fuer den Parallelbetrieb mit KiotViet:

* Abgleich ueber den KiotViet-Code. Der Import ist beliebig oft
  wiederholbar und legt nichts doppelt an.
* Neue Produkte bekommen den KiotViet-Code als Produkt-ID und SKU.
* KiotViet ist fuehrend fuer den vietnamesischen Namen und den
  Verkaufspreis. Diese Werte werden bei jedem Import uebernommen.
* Deutsche und englische Namen werden nur ueberschrieben, solange ihr
  Status "maschinell" ist. Manuell gepflegte oder gepruefte Texte bleiben.
  Steht in der Spalte "Übersetzung unklar" der Wert "Korrekt", werden
  beide Texte als "geprueft" uebernommen.
* Die Kategorie wird nur gesetzt, solange das Produkt noch keine hat.
* Bestaende werden nicht importiert. Sie entstehen in Swiftsuite aus
  Inventur und Wareneingang.
* Optionale Spalte "Aktiv": Steht dort "nein", wird ein NEUES Produkt
  inaktiv angelegt (z. B. Altartikel, die nur fuer die Berichte gebraucht
  werden). Bei vorhandenen Produkten bleibt der Aktiv-Status unveraendert.

Nachtrag E5 (25.12.2026): Die Datei
"docs/KiotViet Nachtrag verkaufte Artikel 2023-2026.xlsx" enthaelt die
Artikel, die ab 2023 verkauft wurden, beim Erstimport aber als
"vor 2023" galten. Sie werden inaktiv angelegt:
    python manage.py import_kiotviet --datei "docs/KiotViet Nachtrag verkaufte Artikel 2023-2026.xlsx"
"""

from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from erp.models import Kategorie, KiotVietCode, Produkt

STANDARDDATEI = Path("docs") / "Mini ERP Produkte Erstimport v2 (mit Tierbedarf).xlsx"

STATUS_AUS_TEXT = {
    "führend": KiotVietCode.Status.FUEHREND,
    "zusammengeführt": KiotVietCode.Status.ZUSAMMENGEFUEHRT,
    "gelöscht (vor 2023)": KiotVietCode.Status.GELOESCHT,
    "gelöscht": KiotVietCode.Status.GELOESCHT,
}


def text(wert):
    if wert is None:
        return ""
    if isinstance(wert, float) and wert.is_integer():
        return str(int(wert))
    return str(wert).strip()


def betrag(wert):
    if wert is None or text(wert) == "":
        return None
    return Decimal(str(wert))


def zeitpunkt(wert):
    """Excel-Datum in einen Zeitpunkt mit Zeitzone umwandeln."""
    if isinstance(wert, datetime):
        return timezone.make_aware(wert) if timezone.is_naive(wert) else wert
    if isinstance(wert, date):
        return timezone.make_aware(datetime(wert.year, wert.month, wert.day))
    return None


class Command(BaseCommand):
    help = "Importiert die bereinigte KiotViet-Produktliste mit Übersetzungen und Kategorien."

    def add_arguments(self, parser):
        parser.add_argument(
            "--datei", default=str(STANDARDDATEI),
            help=f"Pfad zur Excel-Datei. Standard: {STANDARDDATEI}",
        )
        parser.add_argument(
            "--probe", action="store_true",
            help="Zeigt nur, was passieren würde, und speichert nichts.",
        )

    def handle(self, *args, **optionen):
        try:
            import openpyxl
        except ImportError as fehler:
            raise CommandError(
                "openpyxl fehlt. Bitte ausführen: python -m pip install openpyxl"
            ) from fehler

        pfad = Path(optionen["datei"])
        if not pfad.exists():
            raise CommandError(f"Datei nicht gefunden: {pfad}")
        probe = optionen["probe"]

        mappe = openpyxl.load_workbook(pfad, read_only=True, data_only=True)
        for blatt in ("Produkte", "Code-Zuordnung"):
            if blatt not in mappe.sheetnames:
                raise CommandError(f"Blatt „{blatt}“ fehlt in {pfad}.")
        self.stdout.write(f"Datei gelesen: {pfad}")

        with transaction.atomic():
            self._produkte(mappe["Produkte"])
            self._zuordnung(mappe["Code-Zuordnung"])
            if probe:
                transaction.set_rollback(True)
                self.stdout.write(self.style.WARNING("Probelauf: Es wurde nichts gespeichert."))
            else:
                self.stdout.write(self.style.SUCCESS("Import abgeschlossen."))

    # ------------------------------------------------------------------

    def _zeilen(self, blatt):
        zeilen = blatt.iter_rows(values_only=True)
        kopf = [text(z) for z in next(zeilen)]
        for werte in zeilen:
            zeile = dict(zip(kopf, werte))
            if any(v not in (None, "") for v in zeile.values()):
                yield zeile

    def _kategorien(self):
        """Nachschlagetabelle (Hauptkategorie, Unterkategorie) -> Kategorie,
        jeweils mit den deutschen Namen."""
        tabelle = {}
        for kategorie in Kategorie.objects.select_related("oberkategorie"):
            if kategorie.oberkategorie_id:
                tabelle[(kategorie.oberkategorie.name_de, kategorie.name_de)] = kategorie
            else:
                # Hauptkategorie ohne Unterkategorien, z. B. Lebensmittel.
                tabelle[(kategorie.name_de, kategorie.name_de)] = kategorie
                tabelle[(kategorie.name_de, "")] = kategorie
        return tabelle

    def _produkte(self, blatt):
        kategorien = self._kategorien()
        sonstiges = Kategorie.objects.filter(code="sonstiges").first()
        vorhandene = {
            p.kiotviet_code: p for p in Produkt.objects.filter(kiotviet_code__isnull=False)
        }
        belegt = set(Produkt.objects.values_list("produkt_id", flat=True)) | set(
            Produkt.objects.values_list("sku_intern", flat=True)
        )
        neu = aktualisiert = unveraendert = 0
        konflikte, unbekannte_kategorien = [], set()

        for zeile in self._zeilen(blatt):
            code = text(zeile.get("Artikelcode (KiotViet)"))
            if not code:
                continue
            geprueft = text(zeile.get("Übersetzung unklar")).casefold() == "korrekt"
            werte = {
                "name_vi": text(zeile.get("Produktname VI")),
                "name_de": text(zeile.get("Produktname DE")),
                "name_en": text(zeile.get("Produktname EN")),
                "verkaufspreis_vnd": betrag(zeile.get("Verkaufspreis VND")) or Decimal("0"),
                "kiotviet_angelegt_am": zeitpunkt(zeile.get("Angelegt am (KiotViet)")),
            }
            schluessel = (text(zeile.get("Hauptkategorie")), text(zeile.get("Unterkategorie")))
            kategorie = kategorien.get(schluessel)
            if kategorie is None:
                unbekannte_kategorien.add(" | ".join(schluessel))
                kategorie = sonstiges
            textstatus = "geprueft" if geprueft else "maschinell"
            aktiv = text(zeile.get("Aktiv")).casefold() not in ("nein", "no", "0", "false")

            produkt = vorhandene.get(code)
            if produkt is None:
                if code in belegt:
                    konflikte.append(code)
                    continue
                Produkt.objects.create(
                    produkt_id=code,
                    sku_intern=code,
                    kiotviet_code=code,
                    herkunft="kiotviet",
                    kategorie=kategorie,
                    name_de=werte["name_de"] or werte["name_vi"] or code,
                    name_en=werte["name_en"],
                    name_vi=werte["name_vi"],
                    uebersetzung_de=textstatus,
                    uebersetzung_en=textstatus,
                    uebersetzung_vi="manuell",
                    verkaufspreis_vnd=werte["verkaufspreis_vnd"],
                    kiotviet_angelegt_am=werte["kiotviet_angelegt_am"],
                    aktiv=aktiv,
                )
                belegt.add(code)
                neu += 1
                continue

            geaendert = []
            # KiotViet ist fuehrend fuer VI-Name, Verkaufspreis und Anlagedatum.
            for feld in ("name_vi", "verkaufspreis_vnd", "kiotviet_angelegt_am"):
                if werte[feld] not in (None, "") and getattr(produkt, feld) != werte[feld]:
                    setattr(produkt, feld, werte[feld])
                    geaendert.append(feld)
            # DE/EN nur, solange sie maschinell sind.
            for sprache in ("de", "en"):
                statusfeld = f"uebersetzung_{sprache}"
                if getattr(produkt, statusfeld) != "maschinell":
                    continue
                neuer_text = werte[f"name_{sprache}"]
                if neuer_text and getattr(produkt, f"name_{sprache}") != neuer_text:
                    setattr(produkt, f"name_{sprache}", neuer_text)
                    geaendert.append(f"name_{sprache}")
                if geprueft:
                    setattr(produkt, statusfeld, "geprueft")
                    geaendert.append(statusfeld)
            if produkt.kategorie_id is None and kategorie is not None:
                produkt.kategorie = kategorie
                geaendert.append("kategorie")

            if geaendert:
                produkt.save(update_fields=geaendert)
                aktualisiert += 1
            else:
                unveraendert += 1

        self.stdout.write(
            f"Produkte: {neu} neu, {aktualisiert} aktualisiert, {unveraendert} unverändert."
        )
        if konflikte:
            self.stdout.write(self.style.WARNING(
                f"{len(konflikte)} Codes übersprungen, weil die Produkt-ID oder SKU schon "
                f"von einem anderen Produkt belegt ist: {', '.join(konflikte[:20])}"
            ))
        if unbekannte_kategorien:
            self.stdout.write(self.style.WARNING(
                "Unbekannte Kategorien (als Sonstiges importiert): "
                + "; ".join(sorted(unbekannte_kategorien))
            ))

    def _zuordnung(self, blatt):
        vorhandene = {z.code: z for z in KiotVietCode.objects.all()}
        neue, geaenderte, unbekannter_status = [], [], set()
        felder = ["fuehrender_code", "status", "name_vi", "verkaufspreis_vnd", "angelegt_am"]

        for zeile in self._zeilen(blatt):
            code = text(zeile.get("Artikelcode (KiotViet)"))
            if not code:
                continue
            status_text = text(zeile.get("Status"))
            status = STATUS_AUS_TEXT.get(status_text)
            if status is None:
                unbekannter_status.add(status_text)
                continue
            werte = {
                "fuehrender_code": text(zeile.get("Führender Code")) or code,
                "status": status,
                "name_vi": text(zeile.get("Produktname (VI)"))[:300],
                "verkaufspreis_vnd": betrag(zeile.get("Verkaufspreis VND")),
                "angelegt_am": zeitpunkt(zeile.get("Angelegt am")),
            }
            eintrag = vorhandene.get(code)
            if eintrag is None:
                neue.append(KiotVietCode(code=code, **werte))
            elif any(getattr(eintrag, f) != werte[f] for f in felder):
                for f in felder:
                    setattr(eintrag, f, werte[f])
                geaenderte.append(eintrag)

        KiotVietCode.objects.bulk_create(neue, batch_size=500)
        KiotVietCode.objects.bulk_update(geaenderte, felder, batch_size=500)
        self.stdout.write(
            f"Code-Zuordnung: {len(neue)} neu, {len(geaenderte)} aktualisiert, "
            f"{len(vorhandene) - len(geaenderte)} unverändert."
        )
        if unbekannter_status:
            self.stdout.write(self.style.WARNING(
                "Zeilen mit unbekanntem Status übersprungen: " + ", ".join(sorted(unbekannter_status))
            ))

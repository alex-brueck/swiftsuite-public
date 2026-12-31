"""Liest die Excel-Vorlage mit den Stammdaten ein.

Aufruf:
    python manage.py import_stammdaten
    python manage.py import_stammdaten --datei "docs/Mini ERP 1.0 Stammdaten Deutsch.xlsx"
    python manage.py import_stammdaten --mit-beispieldaten
    python manage.py import_stammdaten --mit-bewegungen

Die Spalten Name_EN und Beschreibung_EN sind optional. Fehlen sie in der
Vorlage, bleiben die englischen Felder leer und die Belege fallen auf
Deutsch zurueck.

Der Import ist wiederholbar: Datensaetze werden anhand ihrer ID
aktualisiert, nicht doppelt angelegt. Zeilen ohne ID werden uebersprungen,
ebenso Zeilen, deren Notiz das Wort "Beispiel" enthaelt (das kennzeichnet
die Mustersaetze der Vorlage). Mit --mit-beispieldaten werden sie
mitgenommen.
"""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from erp.constants import (
    EINHEITEN,
    KUNDENTYPEN,
    KURSQUELLEN,
    LAGERSTATUS,
    SPRACHEN,
    WAEHRUNGEN,
    code_fuer,
    ja_nein_zu_bool,
)
from erp.models import (
    Firma,
    Kategorie,
    Kunde,
    Lagerbewegung,
    Lagerort,
    Produkt,
    Wechselkurs,
)

STANDARDDATEI = Path("docs") / "Mini ERP 1.0 Stammdaten Deutsch.xlsx"


def text(wert, standard=""):
    if wert is None:
        return standard
    if isinstance(wert, float) and wert.is_integer():
        return str(int(wert))
    return str(wert).strip()


def zahl(wert, standard=None):
    """Wandelt eine Zelle in ein Decimal um. Leere Zellen ergeben den Standard."""
    if wert is None or (isinstance(wert, str) and not wert.strip()):
        return standard
    if isinstance(wert, (int, float, Decimal)):
        return Decimal(str(wert))
    bereinigt = str(wert).strip().replace(" ", "").replace(" ", "")
    # Deutsche Schreibweise 1.234,56 in 1234.56 umwandeln.
    if "," in bereinigt and "." in bereinigt:
        bereinigt = bereinigt.replace(".", "").replace(",", ".")
    elif "," in bereinigt:
        bereinigt = bereinigt.replace(",", ".")
    try:
        return Decimal(bereinigt)
    except InvalidOperation:
        return standard


def ganzzahl(wert, standard=0):
    gewandelt = zahl(wert, None)
    if gewandelt is None:
        return standard
    return int(gewandelt)


def datum(wert, standard=None):
    if isinstance(wert, datetime):
        return wert.date()
    if isinstance(wert, date):
        return wert
    if wert is None or not str(wert).strip():
        return standard
    for muster in ("%Y-%m-%d", "%d.%m.%Y", "%d.%m.%y"):
        try:
            return datetime.strptime(str(wert).strip(), muster).date()
        except ValueError:
            continue
    return standard


def kategorie_fuer(wert, standard_code="sonstiges"):
    """Sucht eine Kategorie ueber Code oder Namen (DE, EN oder VI).

    Unbekannte oder leere Werte ergeben die Kategorie mit standard_code.
    Bei gleichem Namen gewinnt die Hauptkategorie.
    """
    gesucht = text(wert).casefold()
    if gesucht:
        for kategorie in Kategorie.objects.order_by("oberkategorie_id", "reihenfolge"):
            kandidaten = [kategorie.code, kategorie.name_de, kategorie.name_en, kategorie.name_vi]
            if gesucht in {k.casefold() for k in kandidaten if k}:
                return kategorie
    return Kategorie.objects.filter(code=standard_code).first()


def ist_beispiel(*zellen):
    for zelle in zellen:
        if zelle and "beispiel" in str(zelle).casefold():
            return True
    return False


class Command(BaseCommand):
    help = "Importiert Produkte, Kunden, Lager, Wechselkurse und Firmendaten aus der Excel-Vorlage."

    def add_arguments(self, parser):
        parser.add_argument(
            "--datei", default=str(STANDARDDATEI),
            help="Pfad zur Excel-Datei. Standard: docs/Mini ERP 1.0 Stammdaten Deutsch.xlsx",
        )
        parser.add_argument(
            "--mit-beispieldaten", action="store_true",
            help="Übernimmt auch die als Beispiel gekennzeichneten Zeilen.",
        )
        parser.add_argument(
            "--mit-bewegungen", action="store_true",
            help="Importiert zusätzlich das Blatt Lagerbewegungen.",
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

        self.beispiele_mitnehmen = optionen["mit_beispieldaten"]
        self.probe = optionen["probe"]

        arbeitsmappe = openpyxl.load_workbook(pfad, data_only=True)
        self.stdout.write(f"Datei gelesen: {pfad}")

        try:
            with transaction.atomic():
                self._firma(arbeitsmappe)
                self._lagerorte(arbeitsmappe)
                self._produkte(arbeitsmappe)
                self._kunden(arbeitsmappe)
                self._wechselkurse(arbeitsmappe)
                if optionen["mit_bewegungen"]:
                    self._bewegungen(arbeitsmappe)
                if self.probe:
                    raise _Probelauf()
        except _Probelauf:
            self.stdout.write(self.style.WARNING("Probelauf: nichts gespeichert."))
            return

        self.stdout.write(self.style.SUCCESS("Import abgeschlossen."))

    # -- Hilfsfunktionen ---------------------------------------------------

    def _zeilen(self, arbeitsmappe, blattname):
        """Liefert die Datenzeilen eines Blattes als Woerterbuch je Zeile.

        Die Spalten werden ueber die Kopfzeile zugeordnet, nicht ueber ihre
        Position. Umbenennen oder Verschieben von Spalten macht den Import
        also nicht kaputt.
        """
        if blattname not in arbeitsmappe.sheetnames:
            self.stdout.write(self.style.WARNING(f"Blatt fehlt: {blattname}"))
            return
        blatt = arbeitsmappe[blattname]
        kopf = None
        for zeile in blatt.iter_rows(values_only=True):
            if kopf is None:
                kopf = [text(z) for z in zeile]
                continue
            if all(z is None or str(z).strip() == "" for z in zeile):
                continue
            yield {
                spalte: wert
                for spalte, wert in zip(kopf, zeile)
                if spalte
            }

    def _ueberspringen(self, zeile, *notizfelder):
        if self.beispiele_mitnehmen:
            return False
        return ist_beispiel(*[zeile.get(feld) for feld in notizfelder])

    # -- Blaetter ----------------------------------------------------------

    def _firma(self, arbeitsmappe):
        if "Firma" not in arbeitsmappe.sheetnames:
            return
        werte = {}
        blatt = arbeitsmappe["Firma"]
        for zeile in blatt.iter_rows(min_row=2, values_only=True):
            if not zeile or not zeile[0]:
                continue
            werte[text(zeile[0])] = zeile[1] if len(zeile) > 1 else None

        if not werte:
            return

        firma = Firma.laden()
        zuordnung = {
            "Firmenname": "name",
            "Adresszeile_1": "adresszeile_1",
            "Adresszeile_2": "adresszeile_2",
            "PLZ": "plz",
            "Stadt": "stadt",
            "Bundesland_Provinz": "bundesland",
            "Land": "land",
            "USt_ID": "ust_id",
            "E-Mail": "email",
            "Telefon": "telefon",
        }
        geaendert = []
        for schluessel, feld in zuordnung.items():
            wert = text(werte.get(schluessel))
            if wert:
                setattr(firma, feld, wert)
                geaendert.append(feld)

        sprache = code_fuer(werte.get("Standard_Dokumentsprache"), SPRACHEN, "")
        if sprache:
            firma.standard_dokumentsprache = sprache
        waehrung = code_fuer(werte.get("Standard_Währung_Rechnung"), WAEHRUNGEN, "")
        if waehrung:
            firma.standard_waehrung = waehrung
        ziel = ganzzahl(werte.get("Standard_Zahlungsziel_Tage"), 0)
        if ziel:
            firma.standard_zahlungsziel_tage = ziel

        firma.save()
        self.stdout.write(f"Firmendaten aktualisiert ({len(geaendert)} Felder).")

    def _lagerorte(self, arbeitsmappe):
        angelegt = aktualisiert = 0
        vorhanden = Lagerort.objects.exists()
        for zeile in self._zeilen(arbeitsmappe, "Lagerorte"):
            lager_id = text(zeile.get("Lager_ID"))
            if not lager_id:
                continue
            _, neu = Lagerort.objects.update_or_create(
                lager_id=lager_id,
                defaults={
                    "name": text(zeile.get("Lagername"), lager_id),
                    "land": text(zeile.get("Land")),
                    "adresse": text(zeile.get("Adresse")),
                    "status": code_fuer(zeile.get("Lagerstatus"), LAGERSTATUS, "aktiv"),
                    "notizen": text(zeile.get("Notizen")),
                },
            )
            angelegt += 1 if neu else 0
            aktualisiert += 0 if neu else 1
        if not vorhanden:
            # Das deutsche Lager ist laut Spezifikation der Ausgangspunkt
            # der Lieferungen.
            deutsch = Lagerort.objects.filter(land__icontains="deutsch").first()
            if deutsch:
                deutsch.ist_standard_ausgang = True
                deutsch.save(update_fields=["ist_standard_ausgang"])
        self.stdout.write(f"Lagerorte: {angelegt} neu, {aktualisiert} aktualisiert.")

    def _produkte(self, arbeitsmappe):
        angelegt = aktualisiert = uebersprungen = 0
        for zeile in self._zeilen(arbeitsmappe, "Produkte"):
            produkt_id = text(zeile.get("Produkt_ID"))
            if not produkt_id:
                continue
            if self._ueberspringen(zeile, "Notizen"):
                uebersprungen += 1
                continue
            _, neu = Produkt.objects.update_or_create(
                produkt_id=produkt_id,
                defaults={
                    "sku_intern": text(zeile.get("SKU_intern"), produkt_id),
                    "sku_lieferant": text(zeile.get("SKU_Lieferant")),
                    "name_de": text(zeile.get("Name_DE"), produkt_id),
                    "name_en": text(zeile.get("Name_EN")),
                    "name_vi": text(zeile.get("Name_VI")),
                    "beschreibung_de": text(zeile.get("Beschreibung_DE")),
                    "beschreibung_en": text(zeile.get("Beschreibung_EN")),
                    "beschreibung_vi": text(zeile.get("Beschreibung_VI")),
                    "kategorie": kategorie_fuer(zeile.get("Kategorie")),
                    "lieferant_name": text(zeile.get("Lieferant_Name")),
                    "einheit": code_fuer(zeile.get("Einheit"), EINHEITEN, "stueck"),
                    "einkaufspreis_eur": zahl(zeile.get("Einkaufspreis_EUR"), Decimal("0")),
                    "verkaufspreis_vnd": zahl(zeile.get("Verkaufspreis_VND"), Decimal("0")),
                    "referenzpreis_eur": zahl(zeile.get("Referenzpreis_EUR_optional")),
                    "wechselkurs_referenz": zahl(zeile.get("Wechselkurs_Referenz_EUR_zu_VND")),
                    "mindestbestand": ganzzahl(zeile.get("Mindestbestand"), 0),
                    "nettogewicht_kg": zahl(zeile.get("Nettogewicht_kg")),
                    "bruttogewicht_kg": zahl(zeile.get("Bruttogewicht_kg")),
                    "verpackungsinfo": text(zeile.get("Verpackungsinfo")),
                    "ursprungsland": text(zeile.get("Ursprungsland_optional")),
                    "aktiv": ja_nein_zu_bool(zeile.get("Aktiv"), True),
                    "notizen": text(zeile.get("Notizen")),
                },
            )
            angelegt += 1 if neu else 0
            aktualisiert += 0 if neu else 1
        self.stdout.write(
            f"Produkte: {angelegt} neu, {aktualisiert} aktualisiert, "
            f"{uebersprungen} Beispielzeilen übersprungen."
        )

    def _kunden(self, arbeitsmappe):
        angelegt = aktualisiert = uebersprungen = 0
        for zeile in self._zeilen(arbeitsmappe, "Kunden"):
            kunden_id = text(zeile.get("Kunden_ID"))
            if not kunden_id:
                continue
            if self._ueberspringen(zeile, "Interne_Notizen"):
                uebersprungen += 1
                continue
            _, neu = Kunde.objects.update_or_create(
                kunden_id=kunden_id,
                defaults={
                    "kundennummer": text(zeile.get("Kundennummer"), kunden_id),
                    "kundentyp": code_fuer(zeile.get("Kundentyp"), KUNDENTYPEN, "unternehmen"),
                    "name_firma": text(zeile.get("Name_Firma"), kunden_id),
                    "kontaktperson": text(zeile.get("Kontaktperson")),
                    "steuer_id": text(zeile.get("Steuer_ID_optional")),
                    "rechnung_strasse": text(zeile.get("Rechnung_Strasse")),
                    "rechnung_plz": text(zeile.get("Rechnung_PLZ")),
                    "rechnung_stadt": text(zeile.get("Rechnung_Stadt")),
                    "rechnung_provinz": text(zeile.get("Rechnung_Provinz")),
                    "rechnung_land": text(zeile.get("Rechnung_Land"), "Vietnam"),
                    "liefer_strasse": text(zeile.get("Liefer_Strasse")),
                    "liefer_plz": text(zeile.get("Liefer_PLZ")),
                    "liefer_stadt": text(zeile.get("Liefer_Stadt")),
                    "liefer_provinz": text(zeile.get("Liefer_Provinz")),
                    "liefer_land": text(zeile.get("Liefer_Land"), "Vietnam"),
                    "email": text(zeile.get("E-Mail")),
                    "telefon": text(zeile.get("Telefon")),
                    "zahlungswaehrung": code_fuer(zeile.get("Zahlungswaehrung"), WAEHRUNGEN, "VND"),
                    "zahlungsziel_tage": ganzzahl(zeile.get("Zahlungsziel_Tage"), 14),
                    "dokumentensprache": code_fuer(zeile.get("Dokumentensprache"), SPRACHEN, "vi"),
                    "aktiv": ja_nein_zu_bool(zeile.get("Aktiv"), True),
                    "interne_notizen": text(zeile.get("Interne_Notizen")),
                },
            )
            angelegt += 1 if neu else 0
            aktualisiert += 0 if neu else 1
        self.stdout.write(
            f"Kunden: {angelegt} neu, {aktualisiert} aktualisiert, "
            f"{uebersprungen} Beispielzeilen übersprungen."
        )

    def _wechselkurse(self, arbeitsmappe):
        angelegt = uebersprungen = 0
        for zeile in self._zeilen(arbeitsmappe, "Wechselkurse"):
            kurs_id = text(zeile.get("Kurs_ID"))
            kurswert = zahl(zeile.get("Kurs_Basis_zu_Ziel"))
            if not kurs_id or kurswert is None:
                continue
            if self._ueberspringen(zeile, "Notiz"):
                uebersprungen += 1
                continue
            _, neu = Wechselkurs.objects.update_or_create(
                kurs_id=kurs_id,
                defaults={
                    "kursdatum": datum(zeile.get("Kursdatum"), timezone.localdate()),
                    "basiswaehrung": code_fuer(zeile.get("Basiswaehrung"), WAEHRUNGEN, "EUR"),
                    "zielwaehrung": code_fuer(zeile.get("Zielwaehrung"), WAEHRUNGEN, "VND"),
                    "kurs": kurswert,
                    "quelle": code_fuer(zeile.get("Quelle"), KURSQUELLEN, "manuell"),
                    "manuell_gesetzt": ja_nein_zu_bool(zeile.get("Manuell_gesetzt"), True),
                    "notiz": text(zeile.get("Notiz")),
                },
            )
            angelegt += 1 if neu else 0
        self.stdout.write(
            f"Wechselkurse: {angelegt} verarbeitet, {uebersprungen} Beispielzeilen übersprungen."
        )

    def _bewegungen(self, arbeitsmappe):
        angelegt = uebersprungen = fehlend = 0
        for zeile in self._zeilen(arbeitsmappe, "Lagerbewegungen"):
            bewegung_id = text(zeile.get("Bewegung_ID"))
            if not bewegung_id:
                continue
            if self._ueberspringen(zeile, "Notiz"):
                uebersprungen += 1
                continue
            produkt = Produkt.objects.filter(produkt_id=text(zeile.get("Produkt_ID"))).first()
            lager = Lagerort.objects.filter(lager_id=text(zeile.get("Lager_ID"))).first()
            if produkt is None or lager is None:
                fehlend += 1
                continue
            _, neu = Lagerbewegung.objects.update_or_create(
                bewegung_id=bewegung_id,
                defaults={
                    "datum": datum(zeile.get("Datum"), timezone.localdate()),
                    "produkt": produkt,
                    "lager": lager,
                    "bewegungstyp": code_fuer(
                        zeile.get("Bewegungstyp"),
                        [("wareneingang", "Wareneingang"), ("bestandskorrektur", "Bestandskorrektur"),
                         ("lieferfreigabe", "Lieferfreigabe"), ("transfer_eingang", "Transfer Eingang"),
                         ("transfer_ausgang", "Transfer Ausgang"), ("storno", "Storno")],
                        "bestandskorrektur",
                    ),
                    "menge": ganzzahl(zeile.get("Menge_plus_Minus"), 0),
                    "referenztyp": text(zeile.get("Referenztyp")),
                    "referenz_id": text(zeile.get("Referenz_ID")),
                    "erfasst_von": text(zeile.get("Erfasst_von")),
                    "notiz": text(zeile.get("Notiz")),
                },
            )
            angelegt += 1 if neu else 0
        self.stdout.write(
            f"Lagerbewegungen: {angelegt} neu, {uebersprungen} Beispielzeilen übersprungen, "
            f"{fehlend} ohne passendes Produkt oder Lager."
        )


class _Probelauf(Exception):
    """Interner Abbruch, der die Transaktion des Probelaufs zurueckrollt."""

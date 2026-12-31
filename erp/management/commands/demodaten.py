"""Legt Demodaten an, damit die App sofort bedienbar ist.

Aufruf:  python manage.py demodaten
Nochmal: python manage.py demodaten --zuruecksetzen   (loescht Vorgaenge)

Die Daten sind erfunden und als Beispiel gekennzeichnet. Vor dem echten
Betrieb durch eigene Stammdaten ersetzen, zum Beispiel mit
python manage.py import_stammdaten.
"""

from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from erp.models import (
    Kategorie,
    Firma,
    Kunde,
    Lagerbewegung,
    Lagerort,
    LieferPosition,
    Lieferung,
    Produkt,
    Rechnung,
    RechnungPosition,
    Wechselkurs,
    Zahlung,
)

LAGER = [
    ("W-DE-01", "Hauptlager Deutschland", "Deutschland", True, "Ausgangslager"),
    ("W-VN-01", "Zwischenlager Vietnam", "Vietnam", False, "Firmeneigenes Zwischenlager"),
]

PRODUKTE = [
    # produkt_id, sku, name_de, name_en, name_vi, kategorie, einheit, ek_eur,
    # vk_vnd, mindestbestand, netto, brutto, bestand
    ("P0014", "SKU-0014", "Thermoskanne 1,2 l", "Thermos flask 1.2 l", "Bình giữ nhiệt 1,2 l", "trinkflaschen-isolierkannen", "stueck", "12.40", "420000", 40, "0.480", "0.550", 128),
    ("P0027", "SKU-0027", "Handcreme Sheabutter", "Shea butter hand cream", "Kem dưỡng da tay bơ hạt mỡ", "koerperpflege", "packung", "3.10", "110000", 50, "0.120", "0.140", 180),
    ("P0031", "SKU-0031", "Holzbausteine 50 Teile", "Wooden building blocks, 50 pieces", "Khối gỗ xếp hình 50 chi tiết", "spielzeug", "karton", "18.90", "640000", 25, "1.050", "1.100", 64),
    ("P0008", "SKU-0008", "Edelstahl-Pfanne 28 cm", "Stainless steel pan 28 cm", "Chảo thép không gỉ 28 cm", "toepfe-pfannen", "stueck", "24.50", "830000", 15, "1.300", "1.450", 37),
    ("P0045", "SKU-0045", "Reisekoffer-Set", "Travel suitcase set", "Bộ vali du lịch", "taschen-reisegepaeck", "set", "46.00", "1560000", 10, "4.200", "4.800", 31),
    ("P0052", "SKU-0052", "Vitamin-Brausetabletten", "Effervescent vitamin tablets", "Viên sủi vitamin", "nahrungsergaenzung-arznei", "packung", "2.40", "85000", 60, "0.090", "0.110", 240),
]

KUNDEN = [
    {
        "kunden_id": "C0007",
        "kundennummer": "K-0007",
        "kundentyp": "unternehmen",
        "name_firma": "Hoàng Gia Trading Co.",
        "kontaktperson": "Nguyễn Thị Lan",
        "steuer_id": "0312345678",
        "rechnung_strasse": "45 Lê Lợi, Quận 1",
        "rechnung_plz": "700000",
        "rechnung_stadt": "Thành phố Hồ Chí Minh",
        "liefer_strasse": "12 Nguyễn Huệ, Quận 1",
        "liefer_plz": "700000",
        "liefer_stadt": "Thành phố Hồ Chí Minh",
        "email": "lan@example.com",
        "telefon": "+84 28 1234 5678",
        "dokumentensprache": "vi",
    },
    {
        "kunden_id": "C0003",
        "kundennummer": "K-0003",
        "kundentyp": "unternehmen",
        "name_firma": "Minh Phát Store",
        "kontaktperson": "Trần Văn Minh",
        "rechnung_strasse": "88 Trần Phú",
        "rechnung_plz": "550000",
        "rechnung_stadt": "Đà Nẵng",
        "liefer_strasse": "88 Trần Phú",
        "liefer_plz": "550000",
        "liefer_stadt": "Đà Nẵng",
        "telefon": "+84 236 765 4321",
        # Dieser Kunde bekommt englische Belege. So sind in den Demodaten
        # zwei Dokumentensprachen vorhanden.
        "dokumentensprache": "en",
    },
]


class Command(BaseCommand):
    help = "Legt Demodaten für den ersten Test an."

    def add_arguments(self, parser):
        parser.add_argument(
            "--zuruecksetzen",
            action="store_true",
            help="Löscht vorher alle Vorgänge (Lieferungen, Rechnungen, Bewegungen).",
        )

    @transaction.atomic
    def handle(self, *args, **optionen):
        if optionen["zuruecksetzen"]:
            Zahlung.objects.all().delete()
            RechnungPosition.objects.all().delete()
            Rechnung.objects.all().delete()
            LieferPosition.objects.all().delete()
            Lieferung.objects.all().delete()
            Lagerbewegung.objects.all().delete()
            self.stdout.write("Vorgänge gelöscht.")

        firma = Firma.laden()
        if firma.name in ("", "[FIRMENNAME]"):
            firma.name = "[FIRMENNAME]"
            firma.adresszeile_1 = "[Straße und Hausnummer]"
            firma.plz = "[PLZ]"
            firma.stadt = "[Stadt]"
            firma.land = "Deutschland"
            firma.standard_dokumentsprache = "vi"
            firma.standard_waehrung = "VND"
            firma.standard_zahlungsziel_tage = 14
            firma.ust_ausweisen = False
            firma.save()
            self.stdout.write("Firmendaten als Platzhalter angelegt.")

        lager_nach_id = {}
        for lager_id, name, land, standard, notiz in LAGER:
            lager, neu = Lagerort.objects.update_or_create(
                lager_id=lager_id,
                defaults={
                    "name": name,
                    "land": land,
                    "status": "aktiv",
                    "ist_standard_ausgang": standard,
                    "notizen": notiz,
                },
            )
            lager_nach_id[lager_id] = lager
            self.stdout.write(f"Lager {lager_id} {'angelegt' if neu else 'aktualisiert'}.")

        ausgangslager = lager_nach_id["W-DE-01"]

        Wechselkurs.objects.get_or_create(
            kursdatum=timezone.localdate(),
            basiswaehrung="EUR",
            zielwaehrung="VND",
            defaults={
                "kurs": Decimal("28000.0000"),
                "quelle": "manuell",
                "manuell_gesetzt": True,
                "notiz": "Beispielkurs – vor echter Nutzung durch aktuellen Kurs ersetzen",
            },
        )
        self.stdout.write("Wechselkurs 1 EUR = 28.000 VND bereit.")

        for (
            produkt_id, sku, name_de, name_en, name_vi, kategorie, einheit,
            ek, vk, mindest, netto, brutto, bestand,
        ) in PRODUKTE:
            produkt, _ = Produkt.objects.update_or_create(
                produkt_id=produkt_id,
                defaults={
                    "sku_intern": sku,
                    "name_de": name_de,
                    "name_en": name_en,
                    "name_vi": name_vi,
                    "kategorie": Kategorie.objects.get(code=kategorie),
                    "einheit": einheit,
                    "einkaufspreis_eur": Decimal(ek),
                    "verkaufspreis_vnd": Decimal(vk),
                    "mindestbestand": mindest,
                    "nettogewicht_kg": Decimal(netto),
                    "bruttogewicht_kg": Decimal(brutto),
                    "aktiv": True,
                    "notizen": "Beispieldatensatz",
                },
            )
            # Anfangsbestand nur buchen, wenn es zu diesem Produkt noch
            # keine Bewegung gibt. Die Referenz macht den Vorgang eindeutig.
            Lagerbewegung.objects.get_or_create(
                referenztyp="Initialbestand",
                referenz_id=f"INIT-{produkt_id}",
                produkt=produkt,
                lager=ausgangslager,
                defaults={
                    "datum": timezone.localdate(),
                    "bewegungstyp": "wareneingang",
                    "menge": bestand,
                    "erfasst_von": "demodaten",
                    "notiz": "Anfangsbestand der Demodaten",
                },
            )
        self.stdout.write(f"{len(PRODUKTE)} Produkte mit Anfangsbestand bereit.")

        for werte in KUNDEN:
            kunden_id = werte.pop("kunden_id")
            Kunde.objects.update_or_create(kunden_id=kunden_id, defaults=werte)
            werte["kunden_id"] = kunden_id
        self.stdout.write(f"{len(KUNDEN)} Kunden bereit.")

        self.stdout.write(
            self.style.SUCCESS(
                "Demodaten angelegt. Jetzt unter /lieferungen/neu/ eine Lieferung "
                "erfassen und freigeben."
            )
        )

"""Tests fuer die Regeln, auf die es im MVP ankommt.

Aufruf:  python manage.py test erp

Geprueft wird vor allem:
* Der Bestand ist die Summe der Lagerbewegungen.
* Die Freigabe bucht genau einmal ab, auch bei doppeltem Aufruf.
* Ohne ausreichenden Bestand wird gar nichts gebucht.
* Eine fertige Rechnung aendert sich nicht mehr, wenn spaeter Preise oder
  Wechselkurse geaendert werden.
"""

from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import translation
from django.utils import timezone

from erp import konten
from erp.models import (
    Firma,
    Kategorie,
    KiotVietCode,
    Kunde,
    Lagerbewegung,
    Lagerort,
    LieferPosition,
    Lieferung,
    Produkt,
    Rechnung,
    Saldenkorrektur,
    Wechselkurs,
    Zahlung,
)
from erp.services import FreigabeFehler, lieferung_freigeben


class ErpTestBasis(TestCase):
    """Gemeinsame Ausgangsdaten fuer alle Tests."""

    def setUp(self):
        # Alle Seiten verlangen eine Anmeldung.
        self.benutzer = get_user_model().objects.create_superuser(
            "testerin", "testerin@example.com", "geheim-123"
        )
        self.client.force_login(self.benutzer)

        self.firma = Firma.laden()
        self.firma.name = "Testfirma"
        self.firma.standard_zahlungsziel_tage = 14
        self.firma.save()

        self.lager = Lagerort.objects.create(
            lager_id="W-DE-01",
            name="Hauptlager Deutschland",
            land="Deutschland",
            ist_standard_ausgang=True,
        )
        self.lager_vn = Lagerort.objects.create(
            lager_id="W-VN-01", name="Zwischenlager Vietnam", land="Vietnam"
        )

        self.produkt = Produkt.objects.create(
            produkt_id="P0001",
            sku_intern="SKU-0001",
            name_de="Thermoskanne",
            name_en="Thermos flask",
            name_vi="Bình giữ nhiệt",
            kategorie=Kategorie.objects.get(code="trinkflaschen-isolierkannen"),
            einheit="stueck",
            einkaufspreis_eur=Decimal("12.40"),
            verkaufspreis_vnd=Decimal("420000.00"),
            mindestbestand=10,
        )
        self.produkt_zwei = Produkt.objects.create(
            produkt_id="P0002",
            sku_intern="SKU-0002",
            name_de="Handcreme",
            name_vi="Kem dưỡng da tay",
            kategorie=Kategorie.objects.get(code="koerperpflege"),
            einheit="packung",
            verkaufspreis_vnd=Decimal("110000.00"),
            mindestbestand=5,
        )

        self.kunde = Kunde.objects.create(
            kunden_id="C0001",
            kundennummer="K-0001",
            name_firma="Hoang Gia Trading",
            rechnung_strasse="45 Le Loi",
            rechnung_plz="700000",
            rechnung_stadt="Ho-Chi-Minh-Stadt",
            liefer_strasse="12 Nguyen Hue",
            liefer_plz="700000",
            liefer_stadt="Ho-Chi-Minh-Stadt",
            zahlungsziel_tage=14,
            dokumentensprache="vi",
        )

        self.kurs = Wechselkurs.objects.create(
            kursdatum=timezone.localdate(),
            basiswaehrung="EUR",
            zielwaehrung="VND",
            kurs=Decimal("28000.0000"),
            quelle="manuell",
        )

    def bestand_buchen(self, produkt, menge, lager=None, referenz=None):
        return Lagerbewegung.objects.create(
            produkt=produkt,
            lager=lager or self.lager,
            bewegungstyp="wareneingang",
            menge=menge,
            referenztyp="Initialbestand" if referenz else "",
            referenz_id=referenz or "",
        )

    def lieferung_mit_position(self, menge=10, produkt=None):
        lieferung = Lieferung.objects.create(
            kunde=self.kunde,
            lager=self.lager,
            lieferdatum=timezone.localdate(),
            waehrung="VND",
            dokumentensprache="vi",
        )
        LieferPosition.objects.create(
            lieferung=lieferung, produkt=produkt or self.produkt, menge=menge
        )
        return lieferung


class BestandTests(ErpTestBasis):
    def test_bestand_ist_summe_der_bewegungen(self):
        self.assertEqual(self.produkt.bestand(self.lager), 0)
        self.bestand_buchen(self.produkt, 100)
        self.bestand_buchen(self.produkt, -30)
        self.bestand_buchen(self.produkt, 5)
        self.assertEqual(self.produkt.bestand(self.lager), 75)

    def test_bestand_wird_je_lager_getrennt_gezaehlt(self):
        self.bestand_buchen(self.produkt, 100, lager=self.lager)
        self.bestand_buchen(self.produkt, 40, lager=self.lager_vn)
        self.assertEqual(self.produkt.bestand(self.lager), 100)
        self.assertEqual(self.produkt.bestand(self.lager_vn), 40)
        self.assertEqual(self.produkt.bestand(), 140)

    def test_mindestbestand_wird_erkannt(self):
        self.bestand_buchen(self.produkt, 5)
        self.assertTrue(self.produkt.unter_mindestbestand(self.lager))
        self.bestand_buchen(self.produkt, 10)
        self.assertFalse(self.produkt.unter_mindestbestand(self.lager))

    def test_liste_liefert_bestand_als_spalte(self):
        self.bestand_buchen(self.produkt, 60)
        aus_liste = Produkt.objects.mit_bestand(self.lager).get(pk=self.produkt.pk)
        self.assertEqual(aus_liste.bestand_summe, 60)
        self.assertEqual(aus_liste.bestand_gesamt, 60)


class PositionTests(ErpTestBasis):
    def test_preis_und_bezeichnung_kommen_aus_dem_produkt(self):
        lieferung = self.lieferung_mit_position(menge=3)
        position = lieferung.positionen.get()
        self.assertEqual(position.einzelpreis, Decimal("420000.00"))
        self.assertEqual(position.sku, "SKU-0001")
        self.assertEqual(position.bezeichnung_de, "Thermoskanne")
        self.assertEqual(position.bezeichnung_vi, "Bình giữ nhiệt")
        self.assertEqual(position.einheit, "stueck")
        self.assertEqual(position.position_nr, 1)

    def test_eigener_preis_wird_nicht_ueberschrieben(self):
        lieferung = self.lieferung_mit_position(menge=1)
        position = LieferPosition.objects.create(
            lieferung=lieferung,
            produkt=self.produkt,
            menge=2,
            einzelpreis=Decimal("399000.00"),
        )
        self.assertEqual(position.einzelpreis, Decimal("399000.00"))
        self.assertEqual(position.position_nr, 2)

    def test_summe_beruecksichtigt_rabatt(self):
        lieferung = self.lieferung_mit_position(menge=10)
        position = lieferung.positionen.get()
        self.assertEqual(position.summe, Decimal("4200000.00"))
        position.rabatt_prozent = Decimal("10.00")
        position.save()
        self.assertEqual(position.summe, Decimal("3780000.00"))

    def test_lieferadresse_wird_vom_kunden_uebernommen(self):
        lieferung = self.lieferung_mit_position()
        self.assertEqual(lieferung.liefer_strasse, "12 Nguyen Hue")
        self.assertEqual(lieferung.liefer_stadt, "Ho-Chi-Minh-Stadt")


class FreigabeTests(ErpTestBasis):
    def test_freigabe_bucht_ab_und_erzeugt_rechnung(self):
        self.bestand_buchen(self.produkt, 100)
        lieferung = self.lieferung_mit_position(menge=24)

        rechnung, neu = lieferung_freigeben(lieferung, benutzer="test")

        self.assertTrue(neu)
        lieferung.refresh_from_db()
        self.assertTrue(lieferung.ist_freigegeben)
        self.assertIsNotNone(lieferung.freigegeben_am)
        self.assertEqual(self.produkt.bestand(self.lager), 76)

        self.assertIsNotNone(rechnung)
        self.assertEqual(rechnung.lieferung, lieferung)
        self.assertEqual(rechnung.positionen.count(), 1)
        self.assertEqual(rechnung.zwischensumme, Decimal("10080000.00"))
        self.assertEqual(rechnung.gesamtbetrag, Decimal("10080000.00"))
        self.assertEqual(rechnung.waehrung, "VND")
        self.assertEqual(rechnung.empfaenger_name, "Hoang Gia Trading")

    def test_zweite_freigabe_bucht_nicht_erneut(self):
        """Der wichtigste Test: eine Freigabe darf nur einmal wirken."""
        self.bestand_buchen(self.produkt, 100)
        lieferung = self.lieferung_mit_position(menge=24)

        erste_rechnung, erstes_mal = lieferung_freigeben(lieferung)
        bestand_nach_erster = self.produkt.bestand(self.lager)
        bewegungen_nach_erster = Lagerbewegung.objects.count()

        zweite_rechnung, zweites_mal = lieferung_freigeben(lieferung)

        self.assertTrue(erstes_mal)
        self.assertFalse(zweites_mal)
        self.assertEqual(erste_rechnung.pk, zweite_rechnung.pk)
        self.assertEqual(self.produkt.bestand(self.lager), bestand_nach_erster)
        self.assertEqual(Lagerbewegung.objects.count(), bewegungen_nach_erster)
        self.assertEqual(Rechnung.objects.count(), 1)

    def test_datenbank_verhindert_doppelte_buchung_zum_gleichen_beleg(self):
        """Auch ohne den Statuscheck greift die Regel in der Datenbank."""
        self.bestand_buchen(self.produkt, 100)
        lieferung = self.lieferung_mit_position(menge=10)
        lieferung_freigeben(lieferung)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Lagerbewegung.objects.create(
                    produkt=self.produkt,
                    lager=self.lager,
                    bewegungstyp="lieferfreigabe",
                    menge=-10,
                    referenztyp="Lieferung",
                    referenz_id=lieferung.lieferung_nr,
                )

    def test_freigabe_ohne_genug_bestand_bucht_nichts(self):
        self.bestand_buchen(self.produkt, 5)
        lieferung = self.lieferung_mit_position(menge=24)
        bewegungen_vorher = Lagerbewegung.objects.count()

        with self.assertRaises(FreigabeFehler):
            lieferung_freigeben(lieferung)

        lieferung.refresh_from_db()
        self.assertTrue(lieferung.ist_entwurf)
        self.assertEqual(Lagerbewegung.objects.count(), bewegungen_vorher)
        self.assertEqual(self.produkt.bestand(self.lager), 5)
        self.assertEqual(Rechnung.objects.count(), 0)

    def test_freigabe_ohne_positionen_scheitert(self):
        lieferung = Lieferung.objects.create(
            kunde=self.kunde, lager=self.lager, lieferdatum=timezone.localdate()
        )
        with self.assertRaises(FreigabeFehler):
            lieferung_freigeben(lieferung)
        self.assertEqual(Rechnung.objects.count(), 0)

    def test_mehrere_positionen_werden_einzeln_gebucht(self):
        self.bestand_buchen(self.produkt, 100)
        self.bestand_buchen(self.produkt_zwei, 200)
        lieferung = self.lieferung_mit_position(menge=10)
        LieferPosition.objects.create(
            lieferung=lieferung, produkt=self.produkt_zwei, menge=60
        )

        rechnung, _ = lieferung_freigeben(lieferung)

        self.assertEqual(self.produkt.bestand(self.lager), 90)
        self.assertEqual(self.produkt_zwei.bestand(self.lager), 140)
        self.assertEqual(rechnung.positionen.count(), 2)
        # 10 * 420.000 + 60 * 110.000
        self.assertEqual(rechnung.gesamtbetrag, Decimal("10800000.00"))


class RechnungTests(ErpTestBasis):
    def freigegebene_rechnung(self, menge=24):
        self.bestand_buchen(self.produkt, 100)
        lieferung = self.lieferung_mit_position(menge=menge)
        rechnung, _ = lieferung_freigeben(lieferung)
        return rechnung

    def test_kurs_wird_festgeschrieben(self):
        rechnung = self.freigegebene_rechnung()
        self.assertEqual(rechnung.kurs_wert, Decimal("28000.0000"))
        self.assertEqual(rechnung.kurs_basiswaehrung, "EUR")
        self.assertEqual(rechnung.kurs_zielwaehrung, "VND")
        self.assertEqual(rechnung.kurs_datum, self.kurs.kursdatum)
        # 10.080.000 VND / 28.000 = 360,00 EUR
        self.assertEqual(rechnung.betrag_in_basiswaehrung, Decimal("360.00"))

    def test_spaetere_aenderungen_veraendern_den_beleg_nicht(self):
        rechnung = self.freigegebene_rechnung()
        gesamt_vorher = rechnung.gesamtbetrag
        preis_vorher = rechnung.positionen.first().einzelpreis

        # Produktpreis erhoehen und neuen Kurs erfassen.
        self.produkt.verkaufspreis_vnd = Decimal("500000.00")
        self.produkt.name_de = "Thermoskanne neu"
        self.produkt.save()
        Wechselkurs.objects.create(
            kursdatum=timezone.localdate() + timedelta(days=1),
            basiswaehrung="EUR",
            zielwaehrung="VND",
            kurs=Decimal("30000.0000"),
            quelle="manuell",
        )

        rechnung.refresh_from_db()
        position = rechnung.positionen.first()
        self.assertEqual(rechnung.gesamtbetrag, gesamt_vorher)
        self.assertEqual(position.einzelpreis, preis_vorher)
        self.assertEqual(position.bezeichnung_de, "Thermoskanne")
        self.assertEqual(rechnung.kurs_wert, Decimal("28000.0000"))

    def test_adresse_bleibt_erhalten_wenn_der_kunde_umzieht(self):
        rechnung = self.freigegebene_rechnung()
        self.kunde.rechnung_strasse = "999 Neue Straße"
        self.kunde.save()
        rechnung.refresh_from_db()
        self.assertEqual(rechnung.rechnung_strasse, "45 Le Loi")

    def test_faelligkeitsdatum_folgt_dem_zahlungsziel(self):
        rechnung = self.freigegebene_rechnung()
        self.assertEqual(rechnung.zahlungsziel_tage, 14)
        self.assertEqual(
            rechnung.faelligkeitsdatum, rechnung.rechnungsdatum + timedelta(days=14)
        )

    def test_zahlungsstatus_wechselt_mit_teilzahlungen(self):
        rechnung = self.freigegebene_rechnung()
        self.assertEqual(rechnung.zahlungsstatus, Rechnung.Zahlungsstatus.OFFEN)
        self.assertEqual(rechnung.offener_betrag, Decimal("10080000.00"))

        Zahlung.objects.create(rechnung=rechnung, betrag=Decimal("5000000.00"))
        self.assertEqual(rechnung.zahlungsstatus, Rechnung.Zahlungsstatus.TEILWEISE)
        self.assertEqual(rechnung.offener_betrag, Decimal("5080000.00"))

        Zahlung.objects.create(rechnung=rechnung, betrag=Decimal("5080000.00"))
        self.assertEqual(rechnung.zahlungsstatus, Rechnung.Zahlungsstatus.BEZAHLT)
        self.assertEqual(rechnung.offener_betrag, Decimal("0.00"))

    def test_umsatzsteuer_wird_nur_auf_wunsch_berechnet(self):
        self.firma.ust_ausweisen = True
        self.firma.ust_satz_prozent = Decimal("10.00")
        self.firma.save()

        rechnung = self.freigegebene_rechnung()
        self.assertTrue(rechnung.ust_ausgewiesen)
        self.assertEqual(rechnung.ust_betrag, Decimal("1008000.00"))
        self.assertEqual(rechnung.gesamtbetrag, Decimal("11088000.00"))

    def test_ohne_ust_option_bleibt_der_steuerbetrag_null(self):
        rechnung = self.freigegebene_rechnung()
        self.assertFalse(rechnung.ust_ausgewiesen)
        self.assertEqual(rechnung.ust_betrag, Decimal("0.00"))


class BelegnummerTests(ErpTestBasis):
    def test_lieferscheinnummern_sind_fortlaufend(self):
        erste = self.lieferung_mit_position()
        zweite = self.lieferung_mit_position()
        jahr = timezone.localdate().year
        self.assertEqual(erste.lieferung_nr, f"LS-{jahr}-0001")
        self.assertEqual(zweite.lieferung_nr, f"LS-{jahr}-0002")

    def test_rechnungsnummern_sind_fortlaufend(self):
        self.bestand_buchen(self.produkt, 100)
        jahr = timezone.localdate().year
        erste, _ = lieferung_freigeben(self.lieferung_mit_position(menge=1))
        zweite, _ = lieferung_freigeben(self.lieferung_mit_position(menge=1))
        self.assertEqual(erste.rechnung_nr, f"RE-{jahr}-0001")
        self.assertEqual(zweite.rechnung_nr, f"RE-{jahr}-0002")


class SeitenTests(ErpTestBasis):
    """Prueft, dass die Seiten ohne Fehler ausgeliefert werden."""

    def test_produktliste_wird_angezeigt(self):
        self.bestand_buchen(self.produkt, 100)
        antwort = self.client.get(reverse("erp:produkte"))
        self.assertEqual(antwort.status_code, 200)
        self.assertContains(antwort, "Thermoskanne")

    def test_lieferung_anlegen_und_freigeben_ueber_die_seite(self):
        self.bestand_buchen(self.produkt, 100)
        lieferung = self.lieferung_mit_position(menge=5)

        antwort = self.client.post(
            reverse("erp:lieferung_freigeben", args=[lieferung.pk]), follow=True
        )
        self.assertEqual(antwort.status_code, 200)
        lieferung.refresh_from_db()
        self.assertTrue(lieferung.ist_freigegeben)
        self.assertEqual(self.produkt.bestand(self.lager), 95)

    def test_lieferschein_und_rechnung_sind_abrufbar(self):
        self.bestand_buchen(self.produkt, 100)
        lieferung = self.lieferung_mit_position(menge=5)
        rechnung, _ = lieferung_freigeben(lieferung)

        lieferschein = self.client.get(reverse("erp:lieferschein", args=[lieferung.pk]))
        self.assertEqual(lieferschein.status_code, 200)
        self.assertContains(lieferschein, lieferung.lieferung_nr)
        # Dokumentensprache des Kunden ist Vietnamesisch.
        self.assertContains(lieferschein, "Phiếu giao hàng")

        beleg = self.client.get(reverse("erp:rechnung_beleg", args=[rechnung.pk]))
        self.assertEqual(beleg.status_code, 200)
        self.assertContains(beleg, rechnung.rechnung_nr)
        self.assertContains(beleg, "Hóa đơn")

        # Auf Wunsch derselbe Beleg auf Deutsch.
        deutsch = self.client.get(
            reverse("erp:rechnung_beleg", args=[rechnung.pk]) + "?sprache=de"
        )
        self.assertEqual(deutsch.status_code, 200)
        self.assertContains(deutsch, "Rechnungsempfänger")

    def test_formular_speichert_positionen(self):
        self.bestand_buchen(self.produkt, 100)
        daten = {
            "kunde": self.kunde.pk,
            "lager": self.lager.pk,
            "lieferdatum": timezone.localdate().isoformat(),
            "waehrung": "VND",
            "dokumentensprache": "vi",
            "liefer_strasse": "",
            "liefer_plz": "",
            "liefer_stadt": "",
            "liefer_provinz": "",
            "liefer_land": "",
            "spediteur": "",
            "sendungsreferenz": "",
            "notiz": "",
            "positionen-TOTAL_FORMS": "2",
            "positionen-INITIAL_FORMS": "0",
            "positionen-MIN_NUM_FORMS": "0",
            "positionen-MAX_NUM_FORMS": "1000",
            "positionen-0-produkt": self.produkt.pk,
            "positionen-0-menge": "7",
            "positionen-0-einzelpreis": "",
            "positionen-0-rabatt_prozent": "",
            "positionen-0-notiz": "",
            "positionen-1-produkt": "",
            "positionen-1-menge": "",
            "positionen-1-einzelpreis": "",
            "positionen-1-rabatt_prozent": "",
            "positionen-1-notiz": "",
        }
        antwort = self.client.post(reverse("erp:lieferung_neu"), daten, follow=True)
        self.assertEqual(antwort.status_code, 200)

        # Wurde nichts gespeichert, hat das Formular die Eingabe abgelehnt und
        # die Seite neu angezeigt. Dann sollen die Feldfehler in der
        # Testmeldung stehen und nicht erst beim Nachsehen auffallen.
        if not Lieferung.objects.exists():
            form = antwort.context.get("form") if antwort.context else None
            formset = antwort.context.get("formset") if antwort.context else None
            meldungen = []
            if form is not None:
                meldungen.append(f"Kopfformular: {form.errors.as_json()}")
            if formset is not None:
                meldungen.append(f"Positionen: {formset.errors}")
                meldungen.append(f"Formset gesamt: {formset.non_form_errors()}")
            self.fail(
                "Die Lieferung wurde nicht gespeichert. "
                + " | ".join(meldungen or ["Keine Formulare im Seitenkontext."])
            )

        lieferung = Lieferung.objects.latest("pk")
        self.assertEqual(lieferung.positionen.count(), 1)
        position = lieferung.positionen.get()
        self.assertEqual(position.menge, 7)
        self.assertEqual(position.einzelpreis, Decimal("420000.00"))

    def test_angefasste_leerzeile_wird_ignoriert(self):
        """Eine leere Vorratszeile darf das Speichern nicht verhindern.

        Hier wurde in der zweiten Zeile nur das Rabattfeld angefasst, ohne
        Produkt und Menge. Diese Zeile soll stillschweigend entfallen statt
        eine Fehlermeldung auszulösen.
        """
        self.bestand_buchen(self.produkt, 100)
        daten = {
            "kunde": self.kunde.pk,
            "lager": self.lager.pk,
            "lieferdatum": timezone.localdate().isoformat(),
            "waehrung": "VND",
            "dokumentensprache": "vi",
            "liefer_strasse": "",
            "liefer_plz": "",
            "liefer_stadt": "",
            "liefer_provinz": "",
            "liefer_land": "",
            "spediteur": "",
            "sendungsreferenz": "",
            "notiz": "",
            "positionen-TOTAL_FORMS": "2",
            "positionen-INITIAL_FORMS": "0",
            "positionen-MIN_NUM_FORMS": "0",
            "positionen-MAX_NUM_FORMS": "1000",
            "positionen-0-produkt": self.produkt.pk,
            "positionen-0-menge": "4",
            "positionen-0-einzelpreis": "",
            "positionen-0-rabatt_prozent": "0.00",
            "positionen-0-notiz": "",
            "positionen-1-produkt": "",
            "positionen-1-menge": "",
            "positionen-1-einzelpreis": "",
            "positionen-1-rabatt_prozent": "5",
            "positionen-1-notiz": "",
        }
        antwort = self.client.post(reverse("erp:lieferung_neu"), daten, follow=True)
        self.assertEqual(antwort.status_code, 200)
        self.assertTrue(
            Lieferung.objects.exists(),
            "Die angefasste Leerzeile hat das Speichern verhindert.",
        )
        lieferung = Lieferung.objects.latest("pk")
        self.assertEqual(lieferung.positionen.count(), 1)
        self.assertEqual(lieferung.positionen.get().menge, 4)


class SprachTests(ErpTestBasis):
    """Deutsch, Englisch und Vietnamesisch in Oberfläche und Belegen."""

    def test_produktname_in_allen_drei_sprachen(self):
        self.assertEqual(self.produkt.name("de"), "Thermoskanne")
        self.assertEqual(self.produkt.name("en"), "Thermos flask")
        self.assertEqual(self.produkt.name("vi"), "Bình giữ nhiệt")

    def test_fehlende_uebersetzung_faellt_auf_deutsch_zurueck(self):
        # produkt_zwei hat keinen englischen Namen.
        self.assertEqual(self.produkt_zwei.name_en, "")
        self.assertEqual(self.produkt_zwei.name("en"), "Handcreme")
        self.assertEqual(self.produkt_zwei.name("vi"), "Kem dưỡng da tay")

    def test_unbekannte_sprache_ergibt_deutsch(self):
        self.assertEqual(self.produkt.name("fr"), "Thermoskanne")

    def test_position_merkt_sich_alle_drei_bezeichnungen(self):
        lieferung = self.lieferung_mit_position(menge=2)
        position = lieferung.positionen.get()
        self.assertEqual(position.bezeichnung_de, "Thermoskanne")
        self.assertEqual(position.bezeichnung_en, "Thermos flask")
        self.assertEqual(position.bezeichnung_vi, "Bình giữ nhiệt")
        self.assertEqual(position.bezeichnung("en"), "Thermos flask")

    def test_rechnung_uebernimmt_alle_drei_bezeichnungen(self):
        self.bestand_buchen(self.produkt, 50)
        rechnung, _ = lieferung_freigeben(self.lieferung_mit_position(menge=2))
        position = rechnung.positionen.get()
        self.assertEqual(position.bezeichnung_en, "Thermos flask")
        self.assertEqual(position.bezeichnung("vi"), "Bình giữ nhiệt")

    def test_uebersetzungskataloge_sind_kompiliert(self):
        """Prüft, dass die .mo-Dateien vorhanden und geladen sind.

        Schlägt dieser Test fehl, fehlt der Aufruf
        python manage.py uebersetzungen.
        """
        with translation.override("en"):
            self.assertEqual(translation.gettext("Produkte und Bestand"), "Products and stock")
            self.assertEqual(translation.gettext("Verbindlich freigeben"), "Release bindingly")
        with translation.override("vi"):
            self.assertEqual(translation.gettext("Produkte und Bestand"), "Sản phẩm và tồn kho")
            self.assertEqual(translation.gettext("Verbindlich freigeben"), "Phát hành chính thức")
        with translation.override("de"):
            self.assertEqual(translation.gettext("Produkte und Bestand"), "Produkte und Bestand")

    def test_kategorienamen_folgen_der_sprache(self):
        kategorie = self.produkt.kategorie
        with translation.override("en"):
            self.assertEqual(kategorie.name(), "Bottles & vacuum flasks")
            self.assertEqual(str(kategorie), "Household › Bottles & vacuum flasks")
        with translation.override("vi"):
            self.assertEqual(kategorie.name(), "Bình nước & bình giữ nhiệt")
            self.assertEqual(kategorie.hauptkategorie.name(), "Đồ gia dụng")
        self.assertEqual(kategorie.name("de"), "Trinkflaschen & Isolierkannen")

    def test_oberflaeche_wechselt_die_sprache(self):
        self.bestand_buchen(self.produkt, 100)
        ziel = reverse("erp:produkte")

        deutsch = self.client.get(ziel)
        self.assertContains(deutsch, "Produkte und Bestand")

        antwort = self.client.post(
            reverse("set_language"), {"language": "en", "next": ziel}
        )
        self.assertEqual(antwort.status_code, 302)
        englisch = self.client.get(ziel)
        self.assertContains(englisch, "Products and stock")
        self.assertContains(englisch, "Outstanding receivables")

        self.client.post(reverse("set_language"), {"language": "vi", "next": ziel})
        vietnamesisch = self.client.get(ziel)
        self.assertContains(vietnamesisch, "Sản phẩm và tồn kho")

    def test_oberflaechensprache_aendert_die_belegsprache_nicht(self):
        """Der Kern von Abschnitt 5 der Spezifikation.

        Die App wird auf Englisch bedient, der Beleg bleibt vietnamesisch,
        weil der Kunde das so hinterlegt hat.
        """
        self.bestand_buchen(self.produkt, 100)
        lieferung = self.lieferung_mit_position(menge=3)
        rechnung, _ = lieferung_freigeben(lieferung)
        self.assertEqual(rechnung.dokumentensprache, "vi")

        self.client.post(
            reverse("set_language"),
            {"language": "en", "next": reverse("erp:produkte")},
        )
        beleg = self.client.get(reverse("erp:rechnung_beleg", args=[rechnung.pk]))
        self.assertEqual(beleg.status_code, 200)
        # Belegtexte vietnamesisch ...
        self.assertContains(beleg, "Hóa đơn")
        self.assertContains(beleg, "Tổng cộng")
        # ... Werkzeugleiste in der Oberflächensprache.
        self.assertContains(beleg, "Print / save as PDF")

    def test_belege_in_allen_drei_sprachen_abrufbar(self):
        self.bestand_buchen(self.produkt, 100)
        lieferung = self.lieferung_mit_position(menge=3)
        rechnung, _ = lieferung_freigeben(lieferung)

        erwartet = {
            "de": ("Lieferschein", "Rechnung"),
            "en": ("Delivery note", "Invoice"),
            "vi": ("Phiếu giao hàng", "Hóa đơn"),
        }
        for sprache, (lieferscheintitel, rechnungstitel) in erwartet.items():
            lieferschein = self.client.get(
                reverse("erp:lieferschein", args=[lieferung.pk]) + f"?sprache={sprache}"
            )
            self.assertEqual(lieferschein.status_code, 200, sprache)
            self.assertContains(lieferschein, lieferscheintitel)

            beleg = self.client.get(
                reverse("erp:rechnung_beleg", args=[rechnung.pk]) + f"?sprache={sprache}"
            )
            self.assertEqual(beleg.status_code, 200, sprache)
            self.assertContains(beleg, rechnungstitel)

    def test_unbekannte_belegsprache_wird_abgewiesen(self):
        self.bestand_buchen(self.produkt, 100)
        lieferung = self.lieferung_mit_position(menge=1)
        antwort = self.client.get(
            reverse("erp:lieferschein", args=[lieferung.pk]) + "?sprache=xx"
        )
        self.assertEqual(antwort.status_code, 200)
        self.assertContains(antwort, "Lieferschein")

    def test_englischer_beleg_nennt_englische_produktnamen(self):
        self.bestand_buchen(self.produkt, 100)
        lieferung = self.lieferung_mit_position(menge=3)
        lieferung.dokumentensprache = "en"
        lieferung.save(update_fields=["dokumentensprache"])
        antwort = self.client.get(reverse("erp:lieferschein", args=[lieferung.pk]))
        self.assertContains(antwort, "Thermos flask")
        self.assertContains(antwort, "Delivery note")

    def test_dokumentensprache_kennt_drei_sprachen(self):
        codes = [code for code, _name in Kunde._meta.get_field("dokumentensprache").choices]
        self.assertEqual(codes, ["de", "en", "vi"])


class KategorieTests(ErpTestBasis):
    """Kategorien mit zwei Ebenen (Roadmap E1)."""

    def test_grunddaten_sind_angelegt(self):
        haupt = Kategorie.objects.filter(oberkategorie__isnull=True)
        self.assertEqual(haupt.count(), 9)
        self.assertEqual(Kategorie.objects.filter(oberkategorie__isnull=False).count(), 28)
        for kategorie in Kategorie.objects.all():
            self.assertTrue(kategorie.name_en, kategorie.code)
            self.assertTrue(kategorie.name_vi, kategorie.code)
        tier = Kategorie.objects.get(code="tierpflege-zubehoer")
        self.assertEqual(tier.hauptkategorie.code, "tierbedarf")

    def test_filter_auf_hauptkategorie_zeigt_unterkategorien(self):
        antwort = self.client.get(reverse("erp:produkte"), {"kategorie": "haushalt"})
        self.assertContains(antwort, "Thermoskanne")
        self.assertNotContains(antwort, "Handcreme")
        antwort = self.client.get(reverse("erp:produkte"), {"kategorie": "koerperpflege"})
        self.assertContains(antwort, "Handcreme")
        self.assertNotContains(antwort, "Thermoskanne")

    def test_kategorie_mit_produkten_laesst_sich_nicht_loeschen(self):
        from django.db.models import ProtectedError

        with self.assertRaises(ProtectedError):
            self.produkt.kategorie.delete()


class ProduktErweiterungTests(ErpTestBasis):
    """Eigene Produktnummern, EK in VND, Liste mit Seiten (Roadmap E1)."""

    def test_eigene_produktnummer_wird_vergeben(self):
        erstes = Produkt.objects.create(name_de="Neu eins")
        zweites = Produkt.objects.create(name_de="Neu zwei")
        self.assertRegex(erstes.produkt_id, r"^P\d{5}$")
        self.assertNotEqual(erstes.produkt_id, zweites.produkt_id)
        self.assertEqual(erstes.sku_intern, erstes.produkt_id)

    def test_produktnummer_ueberspringt_vergebene_nummer(self):
        Produkt.objects.create(produkt_id="P00001", sku_intern="X-1", name_de="Belegt")
        neu = Produkt.objects.create(name_de="Neu")
        self.assertEqual(neu.produkt_id, "P00002")

    def test_kiotviet_code_bleibt_produkt_id(self):
        produkt = Produkt.objects.create(
            produkt_id="SP010361", kiotviet_code="SP010361", herkunft="kiotviet",
            name_de="Backset",
        )
        self.assertEqual(produkt.produkt_id, "SP010361")
        self.assertEqual(produkt.sku_intern, "SP010361")

    def test_einkaufspreis_in_vnd_folgt_dem_kurs(self):
        kurs = Wechselkurs.objects.create(kurs=Decimal("28000"))
        self.assertEqual(self.produkt.einkaufspreis_in_vnd(kurs), Decimal("347200"))
        self.assertIsNone(self.produkt.einkaufspreis_in_vnd(None))
        self.assertIsNone(self.produkt_zwei.einkaufspreis_in_vnd(kurs))  # kein EK

    def test_produktliste_zeigt_ek_vnd_und_seiten(self):
        Wechselkurs.objects.create(kurs=Decimal("28000"))
        antwort = self.client.get(reverse("erp:produkte"))
        self.assertContains(antwort, "347.200")
        Produkt.objects.bulk_create(
            [Produkt(produkt_id=f"T{i:04d}", sku_intern=f"T{i:04d}", name_de=f"Test {i:04d}")
             for i in range(150)]
        )
        antwort = self.client.get(reverse("erp:produkte"))
        self.assertEqual(len(antwort.context["produkte"]), 100)
        antwort = self.client.get(reverse("erp:produkte"), {"seite": 2})
        self.assertEqual(len(antwort.context["produkte"]), 52)

    def test_suche_findet_marke_und_englischen_namen(self):
        self.produkt.marke = "Emsa"
        self.produkt.save()
        self.assertContains(self.client.get(reverse("erp:produkte"), {"q": "emsa"}), "Thermoskanne")
        self.assertContains(self.client.get(reverse("erp:produkte"), {"q": "flask"}), "Thermoskanne")

    def test_kiotviet_code_zuordnung(self):
        KiotVietCode.objects.create(code="SP1", fuehrender_code="SP1", status="fuehrend")
        KiotVietCode.objects.create(code="SP0", fuehrender_code="SP1", status="zusammengefuehrt")
        self.assertEqual(KiotVietCode.ziel_fuer("SP0"), ("zusammengefuehrt", "SP1"))
        self.assertEqual(KiotVietCode.ziel_fuer("SP9"), (None, "SP9"))


class KiotVietImportTests(ErpTestBasis):
    """Erstimport aus der bereinigten KiotViet-Liste (Roadmap E1)."""

    KOPF = [
        "Artikelcode (KiotViet)", "Produktname VI", "Produktname DE", "Produktname EN",
        "Hauptkategorie", "Unterkategorie", "Verkaufspreis VND", "Angelegt am (KiotViet)",
        "Anzahl Einträge", "Zusammengeführte Codes", "Abweichende Preise bisher (VND)",
        "Übersetzung unklar",
    ]

    def datei(self, produkte, zuordnung=()):
        import tempfile
        from datetime import datetime

        import openpyxl

        mappe = openpyxl.Workbook()
        blatt = mappe.active
        blatt.title = "Produkte"
        blatt.append(self.KOPF)
        for zeile in produkte:
            blatt.append(list(zeile) + [None] * (len(self.KOPF) - len(zeile)))
        codes = mappe.create_sheet("Code-Zuordnung")
        codes.append(["Artikelcode (KiotViet)", "Produktname (VI)", "Verkaufspreis VND",
                      "Angelegt am", "Führender Code", "Status"])
        for zeile in zuordnung:
            codes.append(list(zeile))
        datei = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
        datei.close()
        mappe.save(datei.name)
        self.addCleanup(lambda: __import__("os").remove(datei.name))
        self.zeit = datetime(2026, 11, 5, 15, 1)
        return datei.name

    def importieren(self, pfad, *zusatz):
        from io import StringIO

        from django.core.management import call_command

        ausgabe = StringIO()
        call_command("import_kiotviet", "--datei", pfad, *zusatz, stdout=ausgabe)
        return ausgabe.getvalue()

    def zeile(self, preis=320000, de="Backset Kinder", en="Kids baking set", korrekt=None):
        return [
            "SP010361", "Set dụng cụ làm bánh", de, en, "Spielwaren", "Spielzeug",
            preis, None, 1, None, None, korrekt,
        ]

    def test_neues_produkt_mit_kategorie_und_status(self):
        self.importieren(self.datei([self.zeile(), [
            "SP000001", "Hạt nêm", "Würzpulver", "Seasoning", "Lebensmittel", "Lebensmittel", 50000,
        ]]))
        produkt = Produkt.objects.get(kiotviet_code="SP010361")
        self.assertEqual(produkt.produkt_id, "SP010361")
        self.assertEqual(produkt.herkunft, "kiotviet")
        self.assertEqual(produkt.kategorie.code, "spielzeug")
        self.assertEqual(produkt.uebersetzung_de, "maschinell")
        self.assertEqual(produkt.verkaufspreis_vnd, Decimal("320000"))
        self.assertEqual(Produkt.objects.get(kiotviet_code="SP000001").kategorie.code, "lebensmittel")

    def test_import_ist_wiederholbar(self):
        pfad = self.datei([self.zeile()])
        self.importieren(pfad)
        ausgabe = self.importieren(pfad)
        self.assertIn("0 neu, 0 aktualisiert, 1 unverändert", ausgabe)
        self.assertEqual(Produkt.objects.filter(kiotviet_code="SP010361").count(), 1)

    def test_probelauf_speichert_nichts(self):
        self.importieren(self.datei([self.zeile()]), "--probe")
        self.assertFalse(Produkt.objects.filter(kiotviet_code="SP010361").exists())

    def test_kiotviet_preis_gewinnt_gepflegte_texte_bleiben(self):
        self.importieren(self.datei([self.zeile()]))
        produkt = Produkt.objects.get(kiotviet_code="SP010361")
        produkt.name_de = "Weihnachts-Backset"
        produkt.uebersetzung_de = "manuell"
        produkt.kategorie = Kategorie.objects.get(code="kuechenhelfer-messer")
        produkt.save()

        self.importieren(self.datei([self.zeile(preis=350000, de="Anderer Name", en="Other name")]))
        produkt.refresh_from_db()
        self.assertEqual(produkt.verkaufspreis_vnd, Decimal("350000"))  # KiotViet fuehrend
        self.assertEqual(produkt.name_de, "Weihnachts-Backset")  # manuell geschuetzt
        self.assertEqual(produkt.name_en, "Other name")  # maschinell, darf ersetzt werden
        self.assertEqual(produkt.kategorie.code, "kuechenhelfer-messer")  # bleibt

    def test_korrekt_markierte_uebersetzung_ist_geprueft(self):
        self.importieren(self.datei([self.zeile(korrekt="Korrekt")]))
        produkt = Produkt.objects.get(kiotviet_code="SP010361")
        self.assertEqual(produkt.uebersetzung_de, "geprueft")
        self.assertEqual(produkt.uebersetzung_en, "geprueft")

    def test_belegte_produkt_id_wird_nicht_ueberschrieben(self):
        Produkt.objects.create(produkt_id="SP010361", sku_intern="ALT-1", name_de="Fremdes Produkt")
        ausgabe = self.importieren(self.datei([self.zeile()]))
        self.assertIn("übersprungen", ausgabe)
        self.assertEqual(Produkt.objects.get(produkt_id="SP010361").name_de, "Fremdes Produkt")

    def test_code_zuordnung_wird_uebernommen(self):
        self.importieren(self.datei([self.zeile()], [
            ["SP010361", "Set", 320000, None, "SP010361", "führend"],
            ["SP007831", "Set alt", 300000, None, "SP010361", "zusammengeführt"],
            ["SP000002", "Uralt", 100000, None, "SP000002", "gelöscht (vor 2023)"],
        ]))
        self.assertEqual(KiotVietCode.ziel_fuer("SP007831"), ("zusammengefuehrt", "SP010361"))
        self.assertEqual(KiotVietCode.ziel_fuer("SP000002"), ("geloescht", "SP000002"))

    def test_spalte_aktiv_nein_legt_inaktiv_an_aendert_vorhandene_nicht(self):
        self.KOPF = KiotVietImportTests.KOPF + ["Aktiv"]
        self.importieren(self.datei([self.zeile() + ["nein"]]))
        produkt = Produkt.objects.get(kiotviet_code="SP010361")
        self.assertFalse(produkt.aktiv)
        # Die Anwenderin aktiviert das Produkt; ein erneuter Import laesst das so.
        produkt.aktiv = True
        produkt.save()
        self.importieren(self.datei([self.zeile() + ["nein"]]))
        produkt.refresh_from_db()
        self.assertTrue(produkt.aktiv)


class ProduktsucheTests(ErpTestBasis):
    """Durchsuchbares Produktfeld im Lieferformular."""

    def suche(self, q):
        antwort = self.client.get(reverse("erp:produkt_suche"), {"q": q})
        self.assertEqual(antwort.status_code, 200)
        return antwort.json()["treffer"]

    def test_suche_findet_ueber_namen_sku_und_mehrere_woerter(self):
        self.assertEqual([t["id"] for t in self.suche("thermos")], [self.produkt.pk])
        self.assertEqual([t["id"] for t in self.suche("SKU-0002")], [self.produkt_zwei.pk])
        self.assertEqual([t["id"] for t in self.suche("bình nhiệt")], [self.produkt.pk])
        self.assertEqual(self.suche("t"), [])  # zu kurz

    def test_suche_zeigt_nur_aktive_und_hoechstens_20(self):
        self.produkt_zwei.aktiv = False
        self.produkt_zwei.save()
        self.assertEqual(self.suche("handcreme"), [])
        Produkt.objects.bulk_create(
            [Produkt(produkt_id=f"T{i:03d}", sku_intern=f"T{i:03d}", name_de=f"Tasse {i}")
             for i in range(30)]
        )
        self.assertEqual(len(self.suche("tasse")), 20)

    def test_suche_liefert_name_in_oberflaechensprache(self):
        self.client.post(reverse("set_language"), {"language": "en", "next": "/"})
        self.assertTrue(self.suche("thermo")[0]["text"].startswith("Thermos flask"))

    def test_formular_enthaelt_keine_lange_produktliste(self):
        Produkt.objects.bulk_create(
            [Produkt(produkt_id=f"T{i:04d}", sku_intern=f"T{i:04d}", name_de=f"Artikel {i}")
             for i in range(500)]
        )
        antwort = self.client.get(reverse("erp:lieferung_neu"))
        self.assertNotContains(antwort, "Artikel 499")
        self.assertContains(antwort, "data-produktsuche")

    def test_gewaehltes_produkt_erscheint_beim_bearbeiten(self):
        lieferung = self.lieferung_mit_position(menge=2)
        antwort = self.client.get(reverse("erp:lieferung_bearbeiten", args=[lieferung.pk]))
        self.assertContains(antwort, "Thermoskanne · SKU-0001")


class AnmeldungTests(ErpTestBasis):
    """Startseite mit Anmeldung, Sprachwahl und Hauptmenü."""

    def test_ohne_anmeldung_fuehrt_jede_seite_zur_startseite(self):
        self.client.logout()
        for name in ["erp:produkte", "erp:lieferungen", "erp:rechnungen", "erp:zahlungen"]:
            antwort = self.client.get(reverse(name))
            self.assertEqual(antwort.status_code, 302, name)
            self.assertTrue(antwort["Location"].startswith(reverse("erp:start")), name)

    def test_startseite_zeigt_ohne_anmeldung_das_anmeldeformular(self):
        self.client.logout()
        antwort = self.client.get(reverse("erp:start"))
        self.assertEqual(antwort.status_code, 200)
        self.assertContains(antwort, "swiftsuite-logo.png")
        self.assertContains(antwort, 'name="password"')
        self.assertNotContains(antwort, "Neuer Zahlungseingang")

    def test_anmeldung_mit_passwort_und_rueckkehr_zur_seite(self):
        self.client.logout()
        antwort = self.client.post(
            reverse("erp:start"),
            {"username": "testerin", "password": "geheim-123", "next": reverse("erp:rechnungen")},
        )
        self.assertRedirects(antwort, reverse("erp:rechnungen"))

    def test_falsches_passwort_wird_abgewiesen(self):
        self.client.logout()
        antwort = self.client.post(
            reverse("erp:start"), {"username": "testerin", "password": "falsch"}
        )
        self.assertEqual(antwort.status_code, 200)
        self.assertContains(antwort, "Benutzername oder Passwort ist falsch.")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_fremde_weiterleitung_wird_ignoriert(self):
        self.client.logout()
        antwort = self.client.post(
            reverse("erp:start"),
            {"username": "testerin", "password": "geheim-123", "next": "https://example.com/"},
        )
        self.assertRedirects(antwort, reverse("erp:start"))

    def test_sprache_laesst_sich_vor_der_anmeldung_waehlen(self):
        self.client.logout()
        self.client.post(reverse("set_language"), {"language": "en", "next": "/"})
        antwort = self.client.get(reverse("erp:start"))
        self.assertContains(antwort, "Sign in")

    def test_hauptmenue_zeigt_die_fuenf_vorgaenge(self):
        antwort = self.client.get(reverse("erp:start"))
        self.assertEqual(antwort.status_code, 200)
        for text in [
            "Neue Bestellung", "Lagerware", "Kundenbezogene Beschaffung",
            "Neuer Zahlungseingang", "Neues Produkt", "Neuer Umrechnungskurs",
        ]:
            self.assertContains(antwort, text)
        self.assertContains(antwort, reverse("erp:zahlung_neu"))
        self.assertContains(antwort, reverse("admin:erp_wechselkurs_add"))

    def test_abmelden(self):
        antwort = self.client.post(reverse("abmelden"))
        self.assertRedirects(antwort, reverse("erp:start"))
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_unterseiten_tragen_das_logo(self):
        antwort = self.client.get(reverse("erp:produkte"))
        self.assertContains(antwort, "swiftsuite-logo.png")
        self.assertContains(antwort, reverse("erp:zahlungen"))


class KundenbezogeneBeschaffungTests(ErpTestBasis):
    """Bestellung, für die die Ware eigens eingekauft wird (Streckengeschäft)."""

    def kundenbezogene_lieferung(self, menge=10, produkt=None):
        lieferung = self.lieferung_mit_position(menge=menge, produkt=produkt)
        lieferung.art = Lieferung.Art.KUNDENBEZOGEN
        lieferung.save()
        return lieferung

    def test_freigabe_ohne_bestand_bucht_eingang_und_abgang(self):
        lieferung = self.kundenbezogene_lieferung(menge=7)
        self.assertEqual(self.produkt.bestand(self.lager), 0)

        rechnung, neu = lieferung_freigeben(lieferung)

        self.assertTrue(neu)
        self.assertIsNotNone(rechnung)
        self.assertEqual(self.produkt.bestand(self.lager), 0)
        bewegungen = Lagerbewegung.objects.filter(referenz_id=lieferung.lieferung_nr)
        self.assertEqual(
            sorted(bewegungen.values_list("bewegungstyp", "menge")),
            [("lieferfreigabe", -7), ("wareneingang", 7)],
        )

    def test_vorhandener_bestand_bleibt_unangetastet(self):
        self.bestand_buchen(self.produkt, 3)
        lieferung = self.kundenbezogene_lieferung(menge=20)
        lieferung_freigeben(lieferung)
        self.assertEqual(self.produkt.bestand(self.lager), 3)

    def test_zweite_freigabe_bucht_nicht_erneut(self):
        lieferung = self.kundenbezogene_lieferung(menge=4)
        lieferung_freigeben(lieferung)
        _, neu = lieferung_freigeben(lieferung)
        self.assertFalse(neu)
        self.assertEqual(
            Lagerbewegung.objects.filter(referenz_id=lieferung.lieferung_nr).count(), 2
        )

    def test_lagerware_wird_weiterhin_geprueft(self):
        lieferung = self.lieferung_mit_position(menge=5)
        with self.assertRaises(FreigabeFehler):
            lieferung_freigeben(lieferung)

    def test_gleiches_produkt_in_zwei_zeilen_wird_zusammengefasst(self):
        lieferung = self.kundenbezogene_lieferung(menge=2)
        LieferPosition.objects.create(lieferung=lieferung, produkt=self.produkt, menge=3)
        lieferung_freigeben(lieferung)
        abgang = Lagerbewegung.objects.get(
            referenz_id=lieferung.lieferung_nr, bewegungstyp="lieferfreigabe"
        )
        self.assertEqual(abgang.menge, -5)

    def test_formular_legt_kundenbezogene_bestellung_an(self):
        seite = self.client.get(reverse("erp:lieferung_neu") + "?art=kundenbezogen")
        self.assertContains(seite, '<option value="kundenbezogen" selected>')

        daten = {
            "art": "kundenbezogen",
            "kunde": self.kunde.pk,
            "lager": self.lager.pk,
            "lieferdatum": timezone.localdate().isoformat(),
            "waehrung": "VND",
            "dokumentensprache": "vi",
            "positionen-TOTAL_FORMS": "1",
            "positionen-INITIAL_FORMS": "0",
            "positionen-MIN_NUM_FORMS": "0",
            "positionen-MAX_NUM_FORMS": "1000",
            "positionen-0-produkt": self.produkt.pk,
            "positionen-0-menge": "12",
        }
        self.client.post(reverse("erp:lieferung_neu"), daten)
        lieferung = Lieferung.objects.get()
        self.assertTrue(lieferung.ist_kundenbezogen)

        detail = self.client.get(reverse("erp:lieferung_detail", args=[lieferung.pk]))
        self.assertNotContains(detail, "Der Bestand reicht nicht")
        antwort = self.client.post(
            reverse("erp:lieferung_freigeben", args=[lieferung.pk]), follow=True
        )
        self.assertEqual(antwort.status_code, 200)
        lieferung.refresh_from_db()
        self.assertTrue(lieferung.ist_freigegeben)


class ZahlungseingangTests(ErpTestBasis):
    """Zahlungen im Hauptmenü."""

    def setUp(self):
        super().setUp()
        self.bestand_buchen(self.produkt, 100)
        self.rechnung, _ = lieferung_freigeben(self.lieferung_mit_position(menge=2))

    def test_zahlungsseite_zeigt_offene_rechnung(self):
        antwort = self.client.get(reverse("erp:zahlungen"))
        self.assertEqual(antwort.status_code, 200)
        self.assertContains(antwort, self.rechnung.rechnung_nr)

    def test_neuer_zahlungseingang(self):
        seite = self.client.get(reverse("erp:zahlung_neu") + f"?rechnung={self.rechnung.pk}")
        self.assertContains(seite, self.rechnung.rechnung_nr)

        antwort = self.client.post(
            reverse("erp:zahlung_neu"),
            {
                "rechnung": self.rechnung.pk,
                "datum": timezone.localdate().isoformat(),
                "betrag": "300000",
                "notiz": "Überweisung",
            },
        )
        self.assertRedirects(antwort, reverse("erp:zahlungen"))
        self.assertEqual(self.rechnung.bezahlt_betrag, Decimal("300000.00"))
        self.assertEqual(self.rechnung.zahlungsstatus, "teilweise")

    def test_bezahlte_rechnung_steht_nicht_mehr_zur_auswahl(self):
        Zahlung.objects.create(rechnung=self.rechnung, betrag=self.rechnung.gesamtbetrag)
        antwort = self.client.post(
            reverse("erp:zahlung_neu"),
            {"rechnung": self.rechnung.pk, "datum": timezone.localdate().isoformat(), "betrag": "1"},
        )
        self.assertEqual(antwort.status_code, 200)
        self.assertEqual(self.rechnung.zahlungen.count(), 1)


class VerwaltungTests(ErpTestBasis):
    """Die Verwaltung trägt Logo und Knopf zurück zum Hauptmenü."""

    def test_verwaltung_hat_logo_und_rueckweg(self):
        antwort = self.client.get(reverse("admin:index"))
        self.assertEqual(antwort.status_code, 200)
        self.assertContains(antwort, "swiftsuite-logo.png")
        self.assertContains(antwort, "Zurück zum Hauptmenü")
        self.assertContains(antwort, f'href="{reverse("erp:start")}"')


class NachtragTests(ErpTestBasis):
    """Kursanzeige, Standard-Bestellart je Kunde und Datumsfelder (Nachtrag S1)."""

    def test_kurs_ohne_exponentenschreibweise(self):
        from erp.templatetags.erp_format import kurs

        self.assertEqual(kurs(Decimal("28550")), "28.550")
        self.assertEqual(kurs(Decimal("28550.0000")), "28.550")
        self.assertEqual(kurs(Decimal("28000")), "28.000")
        self.assertEqual(kurs(Decimal("27500.5")), "27.500,5")

    def test_kopfzeile_zeigt_kurs_lesbar(self):
        Wechselkurs.objects.create(kurs=Decimal("28550"))
        seite = self.client.get(reverse("erp:lieferungen"))
        self.assertContains(seite, "1 EUR = 28.550 VND")
        self.assertNotContains(seite, "E+")

    def test_standard_bestellart_ist_lagerware(self):
        self.assertEqual(self.kunde.standard_bestellart, Lieferung.Art.LAGER)

    def test_neue_bestellung_kennt_standard_bestellart_der_kunden(self):
        self.kunde.standard_bestellart = Lieferung.Art.KUNDENBEZOGEN
        self.kunde.save()
        seite = self.client.get(reverse("erp:lieferung_neu"))
        self.assertContains(seite, 'id="kunden-bestellart"')
        self.assertContains(seite, f'"{self.kunde.pk}": "kundenbezogen"')

    def test_bearbeiten_waehlt_bestellart_nicht_neu(self):
        lieferung = self.lieferung_mit_position(menge=1)
        seite = self.client.get(
            reverse("erp:lieferung_bearbeiten", args=[lieferung.pk])
        )
        self.assertNotContains(seite, 'id="kunden-bestellart"')

    def test_datumsfeld_ist_in_deutscher_oberflaeche_gefuellt(self):
        lieferung = self.lieferung_mit_position(menge=1)
        with translation.override("de"):
            seite = self.client.get(
                reverse("erp:lieferung_bearbeiten", args=[lieferung.pk]),
                HTTP_ACCEPT_LANGUAGE="de",
            )
        # Ein Feld mit type="date" akzeptiert nur JJJJ-MM-TT; "25.12.2026"
        # bliebe im Browser leer.
        self.assertContains(
            seite,
            f'type="date" name="lieferdatum" value="{lieferung.lieferdatum.isoformat()}"',
        )


class VerkaufshistorieTests(ErpTestBasis):
    """Import der KiotViet-Verkaufshistorie und Rechnungen als Verkauf (Roadmap E5a)."""

    DETAIL_KOPF = [
        "Order number", "Time", "Customer number", "Customer name", "Status",
        "Total", "Discount", "Sub-total", "Product number", "Product name",
        "Quantity", "Price", "Sale price", "Total",
    ]
    SUMMARY_KOPF = ["Order number", "Time", "Customer number", "Customer name",
                    "Total", "Paid", "Status"]

    def datei(self, kopf, zeilen):
        import os
        import tempfile

        import openpyxl

        mappe = openpyxl.Workbook()
        blatt = mappe.active
        blatt.append(kopf)
        for zeile in zeilen:
            blatt.append(list(zeile))
        datei = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
        datei.close()
        mappe.save(datei.name)
        self.addCleanup(lambda: os.remove(datei.name))
        return datei.name

    def setUp(self):
        super().setUp()
        self.produkt.kiotviet_code = "SP000100"
        self.produkt.save()
        # SP000099 wurde beim Bereinigen mit SP000100 zusammengefuehrt.
        KiotVietCode.objects.create(
            code="SP000099", fuehrender_code="SP000100",
            status=KiotVietCode.Status.ZUSAMMENGEFUEHRT,
        )
        # DH0001: zwei Produkte, Versand, 30.000 Kopfrabatt; Kunde neu.
        # DH0002: geloeschter Kunde, unbekannter Code, Ausreisser mit Preis 0.
        self.detail = self.datei(self.DETAIL_KOPF, [
            ["DH0001", "05/03/2024 10:15:00", "KH900010", "Muster A", "Draft",
             970000, 30000, 1000000, "SP000100", "Bình giữ nhiệt", 2, 420000, 400000, 800000],
            ["DH0001", "05/03/2024 10:15:00", "KH900010", "Muster A", "Draft",
             970000, 30000, 1000000, "SP000099", "Bình cũ", 1, 150000, 150000, 150000],
            ["DH0001", "05/03/2024 10:15:00", "KH900010", "Muster A", "Draft",
             970000, 30000, 1000000, "SP001200", "PHÍ SHIP", 50000, 1, 1, 50000],
            ["DH0002", "20/11/2025 08:00:00", "KH900077", "Muster B {DEL}", "Completed",
             90000, 0, 90000, "SP999999", "Kem lạ", 3, 30000, 30000, 90000],
            ["DH0002", "20/11/2025 08:00:00", "KH900077", "Muster B {DEL}", "Completed",
             90000, 0, 90000, "SP000100", "Quà tặng", 1350000, 0, 0, 0],
        ])
        self.summary = self.datei(self.SUMMARY_KOPF, [
            ["DH0001", "05/03/2024 10:15:00", "KH900010", "Muster A", 970000, 0, "Draft"],
            ["DH0002", "20/11/2025 08:00:00", "KH900077", "Muster B {DEL}", 90000, 0, "Completed"],
            ["DH0003", "02/02/2021 09:00:00", "K-0001", "Hoang Gia", 2500000, 0, "Completed"],
        ])

    def importieren(self, probe=False):
        from erp.verkaeufe import kiotviet_importieren

        return kiotviet_importieren(self.detail, self.summary, probe=probe)

    def test_probelauf_speichert_nichts(self):
        from erp.models import Verkaufsbeleg

        ergebnis = self.importieren(probe=True)
        self.assertEqual(ergebnis.belege_neu, 3)
        self.assertEqual(ergebnis.kunden_neu, ["KH900010", "KH900077"])
        self.assertFalse(Verkaufsbeleg.objects.exists())
        self.assertFalse(Kunde.objects.filter(kundennummer="KH900010").exists())

    def test_kopfrabatt_anteilig_und_versand_getrennt(self):
        from erp.models import Verkaufsbeleg

        self.importieren()
        beleg = Verkaufsbeleg.objects.get(belegnummer="DH0001")
        self.assertEqual(beleg.datum.isoformat(), "2024-03-05")
        self.assertEqual(beleg.gesamtbetrag, Decimal("970000"))
        positionen = list(beleg.positionen.order_by("position_nr"))
        # 30.000 Rabatt auf 1.000.000: 24.000 / 4.500 / 1.500
        self.assertEqual([p.rabatt_anteil for p in positionen],
                         [Decimal("24000"), Decimal("4500"), Decimal("1500")])
        self.assertEqual(sum(p.nettoumsatz for p in positionen), Decimal("970000"))
        versand = positionen[2]
        self.assertTrue(versand.ist_versandkosten)
        self.assertIsNone(versand.produkt)
        self.assertEqual(beleg.versandkosten, Decimal("48500"))
        self.assertEqual(beleg.nettoumsatz, Decimal("921500"))
        self.assertEqual(versand.warnung, "")

    def test_zusammengefuehrter_code_landet_beim_fuehrenden_produkt(self):
        from erp.models import Verkaufsposition

        self.importieren()
        alt = Verkaufsposition.objects.get(beleg__belegnummer="DH0001", position_nr=2)
        self.assertEqual(alt.produkt, self.produkt)
        self.assertEqual(alt.kiotviet_code, "SP000099")
        unbekannt = Verkaufsposition.objects.get(kiotviet_code="SP999999")
        self.assertIsNone(unbekannt.produkt)
        self.assertEqual(unbekannt.produktname, "Kem lạ")

    def test_geloeschter_kunde_und_ausreisser(self):
        from erp.models import Verkaufsbeleg, Verkaufsposition

        ergebnis = self.importieren()
        beleg = Verkaufsbeleg.objects.get(belegnummer="DH0002")
        self.assertTrue(beleg.kunde_geloescht)
        self.assertEqual(beleg.kundenname, "Muster B")
        self.assertFalse(beleg.kunde.aktiv)
        ausreisser = Verkaufsposition.objects.get(beleg=beleg, position_nr=2)
        self.assertEqual(ausreisser.warnung, "Menge > 10.000")
        self.assertEqual(ausreisser.nettoumsatz, Decimal("0"))
        self.assertTrue(any("DH0002" in w for w in ergebnis.warnungen))

    def test_vorhandener_kunde_wird_verknuepft_belege_ohne_positionen(self):
        from erp.models import Verkaufsbeleg

        self.importieren()
        alt = Verkaufsbeleg.objects.get(belegnummer="DH0003")
        self.assertFalse(alt.hat_positionen)
        self.assertEqual(alt.kunde, self.kunde)
        self.assertEqual(alt.gesamtbetrag, Decimal("2500000"))
        neu = Kunde.objects.get(kundennummer="KH900010")
        self.assertEqual(neu.name_firma, "Muster A")
        self.assertEqual(neu.telefon, "")

    def test_wiederholter_import_legt_nichts_doppelt_an(self):
        from erp.models import Verkaufsbeleg, Verkaufsposition

        self.importieren()
        zweites = self.importieren()
        self.assertEqual(zweites.belege_neu, 0)
        self.assertEqual(zweites.belege_geaendert, 3)
        self.assertEqual(Verkaufsbeleg.objects.count(), 3)
        self.assertEqual(Verkaufsposition.objects.count(), 5)
        self.assertEqual(Kunde.objects.filter(kundennummer="KH900010").count(), 1)

    def test_fehlende_spalten_werden_gemeldet(self):
        from erp.verkaeufe import kiotviet_importieren

        falsch = self.datei(["Order number", "Time"], [["DH1", "01/01/2024"]])
        with self.assertRaisesMessage(ValueError, "Spalten fehlen"):
            kiotviet_importieren(falsch)

    def test_befehl_mit_probe(self):
        from io import StringIO

        from django.core.management import call_command

        ausgabe = StringIO()
        call_command("import_kiotviet_verkaeufe", self.detail, summary=self.summary,
                     probe=True, stdout=ausgabe)
        self.assertIn("PROBELAUF", ausgabe.getvalue())
        self.assertIn("3 neu", ausgabe.getvalue())

    def test_rechnung_wird_bei_freigabe_zum_verkauf(self):
        from erp.models import Verkaufsbeleg

        self.bestand_buchen(self.produkt, 10)
        rechnung, _ = lieferung_freigeben(self.lieferung_mit_position(menge=3))
        beleg = Verkaufsbeleg.objects.get(quelle="swiftsuite", belegnummer=rechnung.rechnung_nr)
        self.assertEqual(beleg.kunde, self.kunde)
        self.assertEqual(beleg.gesamtbetrag, Decimal("1260000.00"))
        position = beleg.positionen.get()
        self.assertEqual(position.menge, Decimal("3"))
        # EK 12,40 EUR × festgeschriebener Kurs 28.000
        self.assertEqual(position.ek_vnd, Decimal("347200.00"))
        # Spaetere Preisaenderung veraendert den Verkauf nicht.
        self.produkt.einkaufspreis_eur = Decimal("99.00")
        self.produkt.save()
        position.refresh_from_db()
        self.assertEqual(position.ek_vnd, Decimal("347200.00"))

    def test_rabatt_verteilen_summiert_exakt(self):
        from erp.verkaeufe import rabatt_verteilen

        anteile = rabatt_verteilen([Decimal("1"), Decimal("1"), Decimal("1")], Decimal("100"))
        self.assertEqual(sum(anteile), Decimal("100"))


class BerichteGrundgeruestTests(ErpTestBasis):
    """Gemeinsame Filter, Kennzahlen und Excel-Export der Berichte (Roadmap E5b)."""

    def beleg(self, nr, datum, betrag, kunde="KH1", quelle="kiotviet", positionen=()):
        from datetime import date as d

        from erp.models import Verkaufsbeleg, Verkaufsposition

        beleg = Verkaufsbeleg.objects.create(
            quelle=quelle, belegnummer=nr, datum=d.fromisoformat(datum),
            kundennummer=kunde, kundenname=f"Kunde {kunde}",
            zwischensumme=Decimal(betrag), gesamtbetrag=Decimal(betrag),
            hat_positionen=bool(positionen),
        )
        for i, (menge, umsatz, extra) in enumerate(positionen, start=1):
            Verkaufsposition.objects.create(
                beleg=beleg, position_nr=i, produkt=extra.get("produkt", self.produkt),
                kiotviet_code="SP1", produktname="Testprodukt", menge=Decimal(menge),
                verkaufspreis=Decimal(umsatz) / Decimal(menge) if menge else 0,
                positionsumsatz=Decimal(umsatz), nettoumsatz=Decimal(umsatz),
                ist_versandkosten=extra.get("versand", False), warnung=extra.get("warnung", ""),
            )
            if extra.get("versand"):
                beleg.versandkosten += Decimal(umsatz)
                beleg.save()
        return beleg

    def filter(self, **get):
        from datetime import date as d

        from erp.berichte import BerichtFilter

        return BerichtFilter.aus_anfrage(get, heute=d(2026, 12, 30))

    def test_schnellwahl_und_vergleichszeitraum(self):
        from datetime import date as d

        f = self.filter(zeitraum="12m", vergleich="vorjahr")
        self.assertEqual((f.von, f.bis), (d(2026, 1, 1), d(2026, 12, 30)))
        self.assertEqual(f.vergleichszeitraum(), (d(2025, 1, 1), d(2025, 12, 30)))
        f = self.filter(von="2026-11-01", bis="2026-11-30", vergleich="vorperiode")
        self.assertEqual(f.schnellwahl, "")
        self.assertEqual(f.vergleichszeitraum(), (d(2026, 10, 2), d(2026, 10, 31)))

    def test_filter_stehen_in_der_url(self):
        f = self.filter(zeitraum="jahr", ohne="KH900010 – Muster A", kategorie="kosmetik", versand="1")
        self.assertEqual(f.ohne_kunden, ["KH900010"])
        self.assertEqual(
            self.filter(**f.als_parameter()).als_parameter(), f.als_parameter()
        )

    def test_datenbasis_beide_zaehlt_nichts_doppelt(self):
        from erp import berichte

        self.beleg("DH1", "2026-10-05", 100)
        self.beleg("DH2", "2026-11-20", 200)  # nach dem Stichtag: in Swiftsuite erfasst
        self.beleg("R-1", "2026-11-20", 200, quelle="swiftsuite")
        f = self.filter(zeitraum="alles")
        self.assertEqual(berichte.kennzahlen(f)["umsatz"], Decimal("300"))
        self.assertEqual(berichte.stichtag().isoformat(), "2026-11-20")
        self.assertEqual(berichte.kennzahlen(self.filter(zeitraum="alles", basis="kiotviet"))["umsatz"], Decimal("300"))
        from datetime import date as d

        self.firma.berichte_stichtag = d(2026, 12, 1)
        self.firma.save()
        self.assertEqual(berichte.kennzahlen(f)["umsatz"], Decimal("300"))  # DH1 + DH2, R-1 vor Stichtag

    def test_kunden_ausschliessen_und_vergleich(self):
        from erp import berichte

        self.beleg("DH1", "2026-03-01", 1000, kunde="KH900010")
        self.beleg("DH2", "2026-03-02", 300, kunde="KH2")
        self.beleg("DH3", "2025-03-02", 200, kunde="KH2")
        f = self.filter(zeitraum="jahr", ohne="KH900010", vergleich="vorjahr")
        werte = berichte.kennzahlen(f)
        self.assertEqual((werte["umsatz"], werte["bestellungen"], werte["kunden"]), (Decimal("300"), 1, 1))
        alt = berichte.kennzahlen(f, f.vergleichszeitraum())
        self.assertEqual(berichte.veraenderung(werte["umsatz"], alt["umsatz"]), Decimal("50"))

    def test_versand_und_auffaellige_positionen_standardmaessig_aus(self):
        from erp import berichte

        self.beleg("DH1", "2026-05-01", 1150, positionen=[
            (2, 1000, {}), (50000, 50, {"versand": True, "produkt": None}),
            (1350000, 0, {"warnung": "Menge > 10.000"}),
        ])
        f = self.filter(zeitraum="jahr")
        self.assertEqual(berichte.positionen(f).count(), 1)
        self.assertEqual(berichte.kennzahlen(f)["umsatz"], Decimal("1100"))
        mit = self.filter(zeitraum="jahr", versand="1", auffaellige="1")
        self.assertEqual(berichte.positionen(mit).count(), 3)
        self.assertEqual(berichte.kennzahlen(mit)["umsatz"], Decimal("1150"))

    def test_produktfilter_rechnet_auf_positionen(self):
        from erp import berichte

        self.beleg("DH1", "2026-05-01", 1000, positionen=[(2, 1000, {})])
        self.beleg("DH2", "2026-05-02", 500)  # nur Kopf, keine Positionen
        kategorie = self.produkt.kategorie.code
        werte = berichte.kennzahlen(self.filter(zeitraum="jahr", kategorie=kategorie))
        self.assertEqual((werte["umsatz"], werte["bestellungen"]), (Decimal("1000"), 1))
        self.assertEqual(berichte.kennzahlen(self.filter(zeitraum="jahr", kategorie="tierbedarf"))["umsatz"], 0)

    def test_seiten_und_kachel(self):
        self.beleg("DH1", "2026-05-01", 1000, positionen=[(2, 1000, {})])
        start = self.client.get(reverse("erp:start"))
        self.assertContains(start, reverse("erp:berichte"))
        seite = self.client.get(reverse("erp:berichte"), {"zeitraum": "alles", "vergleich": "vorjahr"})
        self.assertEqual(seite.status_code, 200)
        self.assertContains(seite, "1.000")
        roh = self.client.get(reverse("erp:bericht_verkaufspositionen"), {"zeitraum": "alles"})
        self.assertContains(roh, "DH1")

    def test_excel_download_mit_filterzeile(self):
        import io

        import openpyxl

        self.beleg("DH1", "2026-05-01", 1000, positionen=[(2, 1000, {})])
        antwort = self.client.get(
            reverse("erp:bericht_verkaufspositionen"), {"zeitraum": "alles", "format": "xlsx", "sprache": "en"}
        )
        self.assertEqual(antwort.status_code, 200)
        self.assertIn("attachment", antwort["Content-Disposition"])
        blatt = openpyxl.load_workbook(io.BytesIO(antwort.content)).active
        self.assertEqual(blatt["A1"].value, "Sales lines (raw data)")
        self.assertIn("Period", blatt["A2"].value)
        self.assertEqual(blatt["A5"].value, "Date")
        self.assertEqual(blatt["B6"].value, "DH1")
        self.assertEqual(blatt["N6"].value, 1000)


class BerichteKundenProdukteTests(ErpTestBasis):
    """Bericht 3 (Umsatz und Gewinn je Kunde) und Bericht 1 (Produkt × Monat)."""

    beleg = BerichteGrundgeruestTests.beleg
    filter = BerichteGrundgeruestTests.filter

    def test_kunden_umsatz_anteil_vergleich_und_verlorene(self):
        from erp import berichte

        self.beleg("DH1", "2026-03-01", 750, kunde="KH1")
        self.beleg("DH2", "2026-04-01", 250, kunde="KH2")
        self.beleg("DH3", "2025-03-01", 500, kunde="KH1")
        self.beleg("DH4", "2025-03-01", 100, kunde="KH3")  # 2026 ohne Kauf
        zeilen, summen = berichte.bericht_kunden(self.filter(zeitraum="jahr", vergleich="vorjahr"))
        self.assertEqual([z["kundennummer"] for z in zeilen], ["KH1", "KH2", "KH3"])
        self.assertEqual(zeilen[0]["anteil"], Decimal("75"))
        self.assertEqual(zeilen[0]["veraenderung"], Decimal("50"))
        self.assertEqual(zeilen[2]["veraenderung"], -100)
        self.assertEqual((summen["neu"], summen["verloren"]), (1, 1))

    def test_rohertrag_fixiert_und_geschaetzt(self):
        from erp import berichte
        from erp.models import Verkaufsposition

        # Swiftsuite: EK fixiert 300 je Stueck; KiotViet: EK geschaetzt 12,40 EUR × 28.000
        swift = self.beleg("R-1", "2026-03-01", 1000, quelle="swiftsuite", positionen=[(2, 1000, {})])
        Verkaufsposition.objects.filter(beleg=swift).update(ek_vnd=300)
        self.beleg("DH1", "2026-02-01", 400000, positionen=[(1, 400000, {})])
        zeilen, summen = berichte.bericht_kunden(self.filter(zeitraum="jahr", basis="swiftsuite"))
        self.assertEqual(zeilen[0]["rohertrag"], Decimal("400"))
        self.assertFalse(zeilen[0]["geschaetzt"])
        zeilen, summen = berichte.bericht_kunden(self.filter(zeitraum="jahr", basis="kiotviet"))
        self.assertEqual(zeilen[0]["rohertrag"], Decimal("52800"))
        self.assertTrue(zeilen[0]["geschaetzt"])
        self.assertEqual(summen["ek_abdeckung"], Decimal("100"))

    def test_ohne_ek_kein_rohertrag(self):
        from erp import berichte

        self.produkt.einkaufspreis_eur = Decimal("0")
        self.produkt.save()
        self.beleg("DH1", "2026-02-01", 400000, positionen=[(1, 400000, {})])
        zeilen, summen = berichte.bericht_kunden(self.filter(zeitraum="jahr"))
        self.assertIsNone(zeilen[0]["rohertrag"])
        self.assertIsNone(summen["rohertrag"])

    def test_produkt_monat_matrix(self):
        from datetime import date as d

        from erp import berichte

        self.beleg("DH1", "2026-01-15", 300, positionen=[(3, 300, {})])
        self.beleg("DH2", "2026-03-02", 200, positionen=[(1, 200, {})])
        monate, zeilen, summen, gesamt = berichte.bericht_produkte_monate(
            self.filter(von="2026-01-01", bis="2026-03-31")
        )
        self.assertEqual(monate, [d(2026, 1, 1), d(2026, 2, 1), d(2026, 3, 1)])
        self.assertEqual(zeilen[0]["werte"], [Decimal("300"), 0, Decimal("200")])
        self.assertEqual(gesamt, Decimal("500"))
        _m, zeilen, _s, gesamt = berichte.bericht_produkte_monate(
            self.filter(von="2026-01-01", bis="2026-03-31"), ebene="hauptkategorie", wert="menge"
        )
        self.assertEqual(gesamt, Decimal("4"))
        self.assertEqual(zeilen[0]["name"], self.produkt.kategorie.hauptkategorie.name("de"))

    def test_seiten_und_excel(self):
        import io

        import openpyxl

        self.beleg("DH1", "2026-01-15", 300, positionen=[(3, 300, {})])
        for name in ("erp:bericht_kunden", "erp:bericht_produkte_monate"):
            seite = self.client.get(reverse(name), {"zeitraum": "jahr", "vergleich": "vorjahr"})
            self.assertEqual(seite.status_code, 200)
            self.assertContains(seite, "diagramm-daten")
            datei = self.client.get(reverse(name), {"zeitraum": "jahr", "format": "xlsx"})
            blatt = openpyxl.load_workbook(io.BytesIO(datei.content)).active
            self.assertEqual(blatt.cell(row=6, column=1).value is not None, True)
        uebersicht = self.client.get(reverse("erp:berichte"))
        self.assertContains(uebersicht, reverse("erp:bericht_kunden"))


class BerichteWeitereTests(ErpTestBasis):
    """Berichte 2 (Top/Flop), 4 (Bestellhaeufigkeit), 5 (Bestellwert), 7 (Kundenbindung)."""

    beleg = BerichteGrundgeruestTests.beleg
    filter = BerichteGrundgeruestTests.filter

    def test_top_flop_rangliste_und_rueckgaenge(self):
        from erp import berichte

        zweites = Produkt.objects.create(
            produkt_id="SP2", sku_intern="SP2", name_de="Zweites Produkt", kategorie=self.produkt.kategorie,
            einkaufspreis_eur=Decimal("1"),
        )
        self.beleg("DH1", "2026-02-01", 900, kunde="KH1", positionen=[(9, 900, {})])
        self.beleg("DH2", "2026-02-02", 100, kunde="KH2", positionen=[(1, 100, {"produkt": zweites})])
        self.beleg("DH3", "2025-02-01", 800, kunde="KH1", positionen=[(4, 800, {"produkt": zweites})])
        top, rueck, zeitraum, summen = berichte.bericht_top_flop(self.filter(zeitraum="jahr", vergleich="vorjahr"))
        self.assertEqual([z["produkt_id"] for z in top], [self.produkt.pk, zweites.pk])
        self.assertEqual(top[0]["anteil"], Decimal("90"))
        self.assertEqual(rueck[0]["produkt_id"], zweites.pk)
        self.assertEqual(rueck[0]["differenz"], Decimal("-700"))
        top, _r, _z, _s = berichte.bericht_top_flop(self.filter(zeitraum="jahr"), nach="kunden")
        self.assertEqual(top[0]["kunden"], 1)

    def test_bestellhaeufigkeit_ueberfaellig_einmalig_inaktiv(self):
        from datetime import date as d

        from erp import berichte

        for i, tag in enumerate(["2026-01-01", "2026-01-11", "2026-01-21", "2026-01-31"]):
            self.beleg(f"A{i}", tag, 100, kunde="KH1")  # alle 10 Tage, dann Pause
        self.beleg("B1", "2026-03-01", 100, kunde="KH2")
        self.beleg("B2", "2026-03-01", 100, kunde="KH2")  # gleicher Tag zaehlt einmal
        self.beleg("C1", "2024-01-01", 100, kunde="KH3")
        zeilen, summen = berichte.bericht_bestellhaeufigkeit(
            self.filter(zeitraum="alles"), stichtag_bezug=d(2026, 3, 1)
        )
        status = {z["kundennummer"]: z for z in zeilen}
        self.assertEqual(status["KH1"]["status"], "ueberfaellig")
        self.assertEqual(status["KH1"]["schnitt_tage"], 10)
        self.assertEqual(status["KH2"]["status"], "einmalig")
        self.assertEqual(status["KH2"]["bestellungen"], 2)
        self.assertEqual(status["KH3"]["status"], "inaktiv")
        self.assertEqual(zeilen[0]["kundennummer"], "KH1")

    def test_bezugstag_ist_letzter_verkauf(self):
        from erp import berichte

        self.beleg("A1", "2026-11-26", 100, kunde="KH1")
        _z, summen = berichte.bericht_bestellhaeufigkeit(self.filter(zeitraum="alles"))
        self.assertEqual(summen["bezug"].isoformat(), "2026-11-26")

    def test_bestellwert_median(self):
        from erp import berichte

        for i, betrag in enumerate([100, 200, 300, 10000]):
            self.beleg(f"A{i}", "2026-02-0%d" % (i + 1), betrag, kunde="KH1")
        monate, kunden, summen = berichte.bericht_bestellwert(self.filter(von="2026-02-01", bis="2026-02-28"))
        self.assertEqual(summen["schnitt"], Decimal("2650"))
        self.assertEqual(summen["median"], Decimal("250"))
        self.assertEqual(monate[0]["max"], Decimal("10000"))

    def test_kundenbindung_neu_wiederkehrend_reaktiviert_verloren(self):
        from erp import berichte

        self.beleg("A1", "2025-01-10", 100, kunde="KH1")   # erster Kauf KH1
        self.beleg("A2", "2025-02-10", 100, kunde="KH1")   # wiederkehrend
        self.beleg("B1", "2024-01-10", 100, kunde="KH2")   # frueher Kunde
        self.beleg("B2", "2025-02-15", 100, kunde="KH2")   # reaktiviert (Fenster 6)
        self.beleg("C1", "2025-08-20", 100, kunde="KH9")   # Datenbestand reicht bis August
        zeilen, kohorten, jahre = berichte.bericht_kundenbindung(
            self.filter(von="2025-01-01", bis="2025-08-31"), fenster=6
        )
        je = {z["monat"].month: z for z in zeilen}
        self.assertEqual(je[1]["neu"], 1)
        self.assertEqual((je[2]["wiederkehrend"], je[2]["reaktiviert"]), (1, 1))
        self.assertEqual(je[8]["verloren"], 2)  # beide zuletzt im Februar, 6 Monate spaeter verloren
        self.assertEqual(jahre, [2025])
        self.assertEqual({k["jahr"]: k["werte"] for k in kohorten}, {2024: [1], 2025: [2]})

    def test_seiten_und_excel(self):
        self.beleg("DH1", "2026-01-15", 300, positionen=[(3, 300, {})])
        for name in ("erp:bericht_top_flop", "erp:bericht_bestellhaeufigkeit",
                     "erp:bericht_bestellwert", "erp:bericht_kundenbindung"):
            seite = self.client.get(reverse(name), {"zeitraum": "jahr", "kategorie": "kosmetik"})
            self.assertEqual(seite.status_code, 200, name)
            datei = self.client.get(reverse(name), {"zeitraum": "jahr", "format": "xlsx"})
            self.assertIn("attachment", datei["Content-Disposition"], name)


class BerichteLetzteTests(ErpTestBasis):
    """Berichte 6 (Warenkorb), 8 (Ladenhueter), 9 (Preise und Margen)."""

    beleg = BerichteGrundgeruestTests.beleg
    filter = BerichteGrundgeruestTests.filter

    def zweites_produkt(self, nr="SP2", **felder):
        werte = {"produkt_id": nr, "sku_intern": nr, "name_de": f"Produkt {nr}",
                 "kategorie": self.produkt.kategorie, "einkaufspreis_eur": Decimal("1")}
        werte.update(felder)
        return Produkt.objects.create(**werte)

    def test_warenkorb_paare_und_lift(self):
        from erp import berichte

        b = self.zweites_produkt("SP2")
        c = self.zweites_produkt("SP3")
        for i in range(3):
            self.beleg(f"A{i}", "2026-02-0%d" % (i + 1), 200, positionen=[(1, 100, {}), (1, 100, {"produkt": b})])
        self.beleg("C1", "2026-02-05", 100, positionen=[(1, 100, {"produkt": c})])
        zeilen, summen = berichte.bericht_warenkorb(self.filter(zeitraum="jahr"), mindestanzahl=3)
        self.assertEqual(len(zeilen), 1)
        self.assertEqual(zeilen[0]["gemeinsam"], 3)
        self.assertEqual(zeilen[0]["a_dann_b"], 100)
        self.assertAlmostEqual(zeilen[0]["lift"], 4 / 3)
        self.assertEqual((summen["bestellungen"], summen["mehrere"]), (4, 3))
        # Produktfilter waehlt Paare aus, liest aber die ganze Bestellung
        zeilen, _s = berichte.bericht_warenkorb(self.filter(zeitraum="jahr", produkt="Produkt SP2"), mindestanzahl=3)
        self.assertEqual(len(zeilen), 1)

    def test_ladenhueter(self):
        from erp import berichte

        alt = self.zweites_produkt("SP2")
        inaktiv = self.zweites_produkt("SP3", aktiv=False)
        self.beleg("A1", "2026-01-10", 100, positionen=[(1, 100, {"produkt": alt})])
        self.beleg("A2", "2026-01-10", 100, positionen=[(1, 100, {"produkt": inaktiv})])
        self.beleg("B1", "2026-11-20", 100, positionen=[(1, 100, {})])  # aktuell verkauft
        zeilen, summen = berichte.bericht_ladenhueter(self.filter(zeitraum="jahr"), monate=6)
        self.assertEqual([z["produkt"] for z in zeilen], [alt])
        self.assertEqual(summen["bezug"].isoformat(), "2026-11-20")
        zeilen, _s = berichte.bericht_ladenhueter(self.filter(zeitraum="jahr"), monate=6, mit_inaktiven=True)
        self.assertEqual({z["produkt"] for z in zeilen}, {alt, inaktiv})
        zeilen, _s = berichte.bericht_ladenhueter(self.filter(zeitraum="jahr"), monate=12)
        self.assertEqual(zeilen, [])

    def test_preise_und_preisverlauf(self):
        from erp import berichte

        self.beleg("A1", "2026-01-10", 400000, kunde="KH1", positionen=[(1, 400000, {})])
        self.beleg("A2", "2026-03-10", 900000, kunde="KH2", positionen=[(2, 900000, {})])
        self.beleg("A3", "2026-03-11", 0, kunde="KH2", positionen=[(5, 0, {})])  # Zugabe, Preis 0
        zeilen, summen = berichte.bericht_preise(self.filter(zeitraum="jahr"))
        z = zeilen[0]
        self.assertEqual(z["menge"], 3)
        self.assertEqual((z["erster"], z["letzter"]), (Decimal("400000"), Decimal("450000")))
        self.assertEqual(z["preis_veraenderung"], Decimal("12.5"))
        self.assertEqual(z["ek"], Decimal("347200"))
        monate, kunden = berichte.preisverlauf_produkt(self.filter(zeitraum="jahr"), self.produkt)
        self.assertEqual(len(monate), 2)
        self.assertEqual([k["beleg__kundennummer"] for k in kunden], ["KH2", "KH1"])

    def test_seiten_und_excel(self):
        self.beleg("DH1", "2026-01-15", 300, positionen=[(3, 300, {})])
        ziele = [("erp:bericht_warenkorb", {}), ("erp:bericht_ladenhueter", {}), ("erp:bericht_preise", {}),
                 ("erp:bericht_preise", {"produkt_id": self.produkt.pk})]
        for name, extra in ziele:
            seite = self.client.get(reverse(name), {"zeitraum": "jahr", **extra})
            self.assertEqual(seite.status_code, 200, name)
            datei = self.client.get(reverse(name), {"zeitraum": "jahr", "format": "xlsx", **extra})
            self.assertIn("attachment", datei["Content-Disposition"], name)
        uebersicht = self.client.get(reverse("erp:berichte"))
        self.assertNotContains(uebersicht, "<span class=\"pille-folgt\">")


class KundenkontoTests(ErpTestBasis):
    """Kundenkonten und Saldenkorrektur (E9e)."""

    def setUp(self):
        super().setUp()
        self.bestand_buchen(self.produkt, 100)
        self.rechnung, _neu = lieferung_freigeben(self.lieferung_mit_position(menge=2))
        self.url = reverse("erp:saldenkorrektur_neu")

    def eingabe(self, **werte):
        return {
            "kunde": self.kunde.pk, "waehrung": "VND", "eingabeart": "ziel",
            "betrag": "1000000", "datum": timezone.localdate().isoformat(),
            "begruendung": "Altforderung", "aktion": "vorschau", **werte,
        }

    def test_saldo_aus_rechnung_zahlung_und_korrektur(self):
        self.assertEqual(konten.saldo(self.kunde, "VND"), Decimal("840000.00"))
        Zahlung.objects.create(rechnung=self.rechnung, betrag=Decimal("300000"))
        Saldenkorrektur.objects.create(
            kunde=self.kunde, betrag=Decimal("50000"), begruendung="Altforderung"
        )
        self.assertEqual(konten.saldo(self.kunde, "VND"), Decimal("590000.00"))
        (auszug,) = konten.auszuege(self.kunde)
        self.assertEqual(auszug.saldo, Decimal("590000.00"))
        self.assertEqual([b.art for b in auszug.bewegungen], ["rechnung", "korrektur", "zahlung"])
        self.assertEqual(auszug.bewegungen[-1].saldo, auszug.saldo)
        zeile = next(k for k in konten.uebersicht() if k.kunde == self.kunde)
        self.assertEqual(zeile.saldo, auszug.saldo)
        self.assertEqual(zeile.naechste_faelligkeit, self.rechnung.faelligkeitsdatum)

    def test_konto_ohne_bewegung_beginnt_bei_null(self):
        neu = Kunde.objects.create(kunden_id="C9", kundennummer="K-9", name_firma="Neu")
        (auszug,) = konten.auszuege(neu)
        self.assertEqual((auszug.saldo, auszug.bewegungen), (Decimal("0.00"), []))
        self.assertNotContains(self.client.get(reverse("erp:konten")), "K-9")
        self.assertContains(self.client.get(reverse("erp:konten") + "?zeige=alle"), "K-9")
        self.assertContains(self.client.get(reverse("erp:konto_detail", args=[neu.pk])), "beginnt bei 0")

    def test_waehrungen_bleiben_getrennt(self):
        Saldenkorrektur.objects.create(
            kunde=self.kunde, waehrung="EUR", betrag=Decimal("12.50"), begruendung="x"
        )
        salden = {k.waehrung: k.saldo for k in konten.auszuege(self.kunde)}
        self.assertEqual(salden, {"VND": Decimal("840000.00"), "EUR": Decimal("12.50")})

    def test_ueberfaellig_ist_nur_der_offene_rest(self):
        Rechnung.objects.filter(pk=self.rechnung.pk).update(
            rechnungsdatum=timezone.localdate() - timedelta(days=30)
        )
        Zahlung.objects.create(rechnung=self.rechnung, betrag=Decimal("800000"))
        (auszug,) = konten.auszuege(self.kunde)
        self.assertEqual(auszug.ueberfaellig, Decimal("40000.00"))
        self.assertIsNone(auszug.naechste_faelligkeit)

    def test_korrektur_bucht_erst_nach_vorschau(self):
        seite = self.client.post(self.url, self.eingabe())
        self.assertContains(seite, "+160.000 VND")
        self.assertFalse(Saldenkorrektur.objects.exists())

        antwort = self.client.post(
            self.url, self.eingabe(aktion="buchen", alter_saldo="840000.00")
        )
        self.assertRedirects(antwort, reverse("erp:konto_detail", args=[self.kunde.pk]))
        korrektur = Saldenkorrektur.objects.get()
        self.assertEqual(korrektur.betrag, Decimal("160000.00"))
        self.assertEqual(korrektur.erfasst_von, "testerin")
        self.assertEqual(konten.saldo(self.kunde, "VND"), Decimal("1000000.00"))
        self.rechnung.refresh_from_db()
        self.assertEqual(self.rechnung.offener_betrag, Decimal("840000.00"))

    def test_doppelklick_und_veralteter_saldo_buchen_nicht(self):
        daten = self.eingabe(
            eingabeart="differenz", betrag="-40000", aktion="buchen", alter_saldo="840000.00"
        )
        self.client.post(self.url, daten)
        seite = self.client.post(self.url, daten)
        self.assertContains(seite, "inzwischen geändert")
        self.assertEqual(Saldenkorrektur.objects.count(), 1)

    def test_ungueltige_korrekturen(self):
        morgen = (timezone.localdate() + timedelta(days=1)).isoformat()
        for fehlerhaft in ({"betrag": "840000"}, {"begruendung": ""}, {"datum": morgen}):
            seite = self.client.post(
                self.url, self.eingabe(aktion="buchen", alter_saldo="840000.00", **fehlerhaft)
            )
            self.assertEqual(seite.status_code, 200)
        self.assertFalse(Saldenkorrektur.objects.exists())

    def test_korrektur_braucht_berechtigung(self):
        self.client.force_login(get_user_model().objects.create_user("helfer", password="x"))
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_verwaltung_fuehrt_zum_formular_und_sperrt_aenderungen(self):
        self.assertRedirects(self.client.get(reverse("admin:erp_saldenkorrektur_add")), self.url)
        k = Saldenkorrektur.objects.create(kunde=self.kunde, betrag=1, begruendung="x")
        antwort = self.client.post(reverse("admin:erp_saldenkorrektur_delete", args=[k.pk]), {"post": "yes"})
        self.assertEqual(antwort.status_code, 403)

    def test_excel_und_sprachen(self):
        from io import BytesIO
        from openpyxl import load_workbook

        url = reverse("erp:konto_detail", args=[self.kunde.pk])
        blatt = load_workbook(BytesIO(self.client.get(url + "?format=xlsx").content)).active
        self.assertEqual(blatt["C6"].value, self.rechnung.rechnung_nr)
        self.assertEqual(blatt["H6"].value, 840000)
        for sprache, text in (("en", "Account statement"), ("vi", "Sao kê tài khoản")):
            self.assertContains(self.client.get(url, HTTP_ACCEPT_LANGUAGE=sprache), text)

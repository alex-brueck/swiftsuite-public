"""Geschaeftslogik, die mehr als ein Modell betrifft.

Hier liegt der Kern des MVP: die verbindliche Freigabe einer Lieferung.
Sie bucht den Bestand ab und erzeugt die Rechnung, und zwar genau einmal.
Views und Admin rufen nur diese Funktion auf, damit es keinen zweiten Weg
gibt, Bestand zu veraendern.
"""

from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.utils import timezone

from .constants import CENT
from .models import (
    Firma,
    Lagerbewegung,
    Lieferung,
    Rechnung,
    RechnungPosition,
    Wechselkurs,
    naechste_belegnummer,
)

REFERENZTYP_LIEFERUNG = "Lieferung"
REFERENZTYP_BESCHAFFUNG = "Beschaffung"


class FreigabeFehler(Exception):
    """Die Lieferung kann nicht freigegeben werden.

    Die Nachricht ist fuer die Anzeige im Browser gedacht.
    """


@transaction.atomic
def lieferung_freigeben(lieferung, benutzer="", kurs=None):
    """Gibt eine Lieferung verbindlich frei.

    Dabei passiert in einer einzigen Transaktion:

    1. Lagerware: Pruefung, ob der Bestand im Ausgangslager fuer alle
       Positionen reicht. Kundenbezogene Beschaffung: statt der Pruefung je
       Produkt ein Wareneingang in derselben Hoehe wie der Abgang.
    2. Je Produkt eine Lagerbewegung mit negativer Menge.
    3. Statuswechsel der Lieferung auf "freigegeben".
    4. Anlage der Rechnung mit festgeschriebenen Preisen und Wechselkurs.

    Der Aufruf ist idempotent: Ist die Lieferung schon freigegeben, wird
    nichts veraendert und die bestehende Rechnung zurueckgegeben.

    Rueckgabe: (rechnung, neu_erzeugt)
    """
    # Frisch aus der Datenbank lesen, damit der Status aktuell ist.
    lieferung = (
        Lieferung.objects.select_related("kunde", "lager")
        .get(pk=lieferung.pk)
    )

    if lieferung.ist_freigegeben:
        bestehende = Rechnung.objects.filter(lieferung=lieferung).first()
        return bestehende, False

    positionen = list(
        lieferung.positionen.select_related("produkt").order_by("position_nr", "pk")
    )
    if not positionen:
        raise FreigabeFehler(
            "Die Lieferung hat keine Positionen. Bitte zuerst Produkte und "
            "Mengen erfassen."
        )

    # Mengen je Produkt zusammenfassen. Steht ein Produkt in zwei Zeilen,
    # entsteht trotzdem genau eine Lagerbewegung je Beleg (die
    # Datenbankregel erp_bewegung_einmal_pro_beleg verlangt das).
    mengen = {}
    for position in positionen:
        produkt, menge = mengen.get(position.produkt_id, (position.produkt, 0))
        mengen[position.produkt_id] = (produkt, menge + position.menge)

    if lieferung.ist_kundenbezogen:
        # Kundenbezogene Beschaffung: Die Ware wird eigens fuer diesen Kunden
        # eingekauft und geht direkt weiter. Deshalb keine Bestandspruefung,
        # sondern je Produkt ein Wareneingang und ein gleich grosser Abgang.
        # Der Bestand bleibt unveraendert, beide Buchungen sind nachvollziehbar.
        for produkt, menge in mengen.values():
            Lagerbewegung.objects.create(
                datum=lieferung.lieferdatum,
                produkt=produkt,
                lager=lieferung.lager,
                bewegungstyp="wareneingang",
                menge=menge,
                referenztyp=REFERENZTYP_BESCHAFFUNG,
                referenz_id=lieferung.lieferung_nr,
                erfasst_von=benutzer,
                notiz=f"Kundenbezogene Beschaffung {lieferung.lieferung_nr}",
            )
    else:
        # 1. Bestand pruefen, bevor irgendetwas gebucht wird.
        zu_wenig = []
        for produkt, menge in mengen.values():
            verfuegbar = produkt.bestand(lieferung.lager)
            if menge > verfuegbar:
                zu_wenig.append(
                    f"{produkt.sku_intern} {produkt.name_de}: "
                    f"{menge} angefordert, {verfuegbar} verfügbar"
                )
        if zu_wenig:
            raise FreigabeFehler(
                "Der Bestand im Lager "
                f"{lieferung.lager.lager_id} reicht nicht aus. "
                + "; ".join(zu_wenig)
            )

    # 2. Bestand abbuchen. Die Referenz ist die Lieferscheinnummer. Die
    #    Datenbankregel erp_bewegung_einmal_pro_beleg verhindert, dass zu
    #    derselben Lieferung ein zweites Mal gebucht wird.
    for produkt, menge in mengen.values():
        Lagerbewegung.objects.create(
            datum=lieferung.lieferdatum,
            produkt=produkt,
            lager=lieferung.lager,
            bewegungstyp="lieferfreigabe",
            menge=-menge,
            referenztyp=REFERENZTYP_LIEFERUNG,
            referenz_id=lieferung.lieferung_nr,
            erfasst_von=benutzer,
            notiz=f"Freigabe {lieferung.lieferung_nr}",
        )

    # 3. Status setzen.
    lieferung.status = Lieferung.Status.FREIGEGEBEN
    lieferung.freigegeben_am = timezone.now()
    lieferung.save(update_fields=["status", "freigegeben_am"])

    # 4. Rechnung erzeugen.
    rechnung = _rechnung_aus_lieferung(lieferung, positionen, kurs=kurs)
    return rechnung, True


def _rechnung_aus_lieferung(lieferung, positionen, kurs=None):
    """Legt die Rechnung zur Lieferung an und friert alle Werte ein."""
    firma = Firma.laden()
    kunde = lieferung.kunde

    if kurs is None and lieferung.waehrung != "EUR":
        kurs = Wechselkurs.aktueller(
            basis="EUR", ziel=lieferung.waehrung, bis_datum=lieferung.lieferdatum
        )

    rechnung = Rechnung(
        rechnung_nr=naechste_belegnummer("RE"),
        lieferung=lieferung,
        kunde=kunde,
        rechnungsdatum=lieferung.lieferdatum,
        waehrung=lieferung.waehrung,
        dokumentensprache=lieferung.dokumentensprache,
        zahlungsziel_tage=(
            kunde.zahlungsziel_tage or firma.standard_zahlungsziel_tage
        ),
        empfaenger_name=kunde.name_firma,
        empfaenger_kundennummer=kunde.kundennummer,
        empfaenger_steuer_id=kunde.steuer_id,
        rechnung_strasse=kunde.rechnung_strasse,
        rechnung_plz=kunde.rechnung_plz,
        rechnung_stadt=kunde.rechnung_stadt,
        rechnung_provinz=kunde.rechnung_provinz,
        rechnung_land=kunde.rechnung_land,
        ust_ausgewiesen=firma.ust_ausweisen,
        ust_satz_prozent=(
            firma.ust_satz_prozent if firma.ust_ausweisen else Decimal("0.00")
        ),
        steuerhinweis=firma.steuerhinweis,
    )

    if kurs is not None:
        rechnung.kurs_basiswaehrung = kurs.basiswaehrung
        rechnung.kurs_zielwaehrung = kurs.zielwaehrung
        rechnung.kurs_wert = kurs.kurs
        rechnung.kurs_quelle = kurs.get_quelle_display()
        rechnung.kurs_datum = kurs.kursdatum

    zwischensumme = Decimal("0.00")
    rechnungspositionen = []
    for position in positionen:
        summe = position.summe
        zwischensumme += summe
        rechnungspositionen.append(
            RechnungPosition(
                position_nr=position.position_nr,
                produkt=position.produkt,
                sku=position.sku,
                bezeichnung_de=position.bezeichnung_de,
                bezeichnung_en=position.bezeichnung_en,
                bezeichnung_vi=position.bezeichnung_vi,
                einheit=position.einheit,
                menge=position.menge,
                einzelpreis=position.einzelpreis,
                rabatt_prozent=position.rabatt_prozent,
                summe=summe,
            )
        )

    rechnung.zwischensumme = zwischensumme.quantize(CENT, rounding=ROUND_HALF_UP)
    if rechnung.ust_ausgewiesen and rechnung.ust_satz_prozent:
        rechnung.ust_betrag = (
            rechnung.zwischensumme * rechnung.ust_satz_prozent / Decimal("100")
        ).quantize(CENT, rounding=ROUND_HALF_UP)
    else:
        rechnung.ust_betrag = Decimal("0.00")
    rechnung.gesamtbetrag = (
        rechnung.zwischensumme - rechnung.rabatt_betrag + rechnung.ust_betrag
    ).quantize(CENT, rounding=ROUND_HALF_UP)
    rechnung.save()

    for rechnungsposition in rechnungspositionen:
        rechnungsposition.rechnung = rechnung
    RechnungPosition.objects.bulk_create(rechnungspositionen)

    # Verkaufshistorie fuer die Berichte (E5a) im selben Schritt fortschreiben.
    from .verkaeufe import rechnung_uebernehmen

    rechnung_uebernehmen(rechnung)
    return rechnung


@transaction.atomic
def wareneingang_buchen(produkt, lager, menge, datum=None, referenz="", benutzer=""):
    """Bucht einen Wareneingang. Menge muss positiv sein."""
    if menge <= 0:
        raise ValueError("Die Menge eines Wareneingangs muss positiv sein.")
    return Lagerbewegung.objects.create(
        datum=datum or timezone.localdate(),
        produkt=produkt,
        lager=lager,
        bewegungstyp="wareneingang",
        menge=menge,
        referenztyp="Wareneingang" if referenz else "",
        referenz_id=referenz,
        erfasst_von=benutzer,
    )

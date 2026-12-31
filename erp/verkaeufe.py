"""Verkaufshistorie fuer die Berichte (Roadmap E5a).

Zwei Wege fuellen die Tabellen Verkaufsbeleg und Verkaufsposition:

* ``kiotviet_importieren`` liest die beiden Exporte aus der KiotViet-UI
  (Bestellkoepfe und Bestellpositionen). Aufgerufen vom Befehl
  ``python manage.py import_kiotviet_verkaeufe``, spaeter vom Upload in E2.
* ``rechnung_uebernehmen`` schreibt eine freigegebene Swiftsuite-Rechnung
  in dieselbe Struktur. Aufgerufen bei der Freigabe in services.py.

Regeln aus dem Befund zum Verkaufsexport (Projektdokument):

* Alle Status zaehlen als Verkauf ("Draft" ist seit 2024 der Normalfall).
* Der Rabatt steht nur im Kopf und wird anteilig auf die Positionen verteilt.
* "PHÍ SHIP" ist kein Produkt, sondern Versandkosten.
* Positionen mit Preis 0 zaehlen als Menge, nicht als Umsatz.
* Artikelcodes laufen ueber die Code-Zuordnung aus E1 auf den fuehrenden Code.
* "{DEL}" im Kundennamen: Kunde wurde in KiotViet geloescht. Die Markierung
  wird entfernt, der Beleg bleibt im Bericht.
* Auffaellige Werte (z. B. Menge > 10.000) werden importiert, aber mit einer
  Warnung versehen, damit Berichte sie ausblenden koennen.

Der Import ist beliebig oft wiederholbar: Belege werden ueber Quelle und
Belegnummer abgeglichen, ihre Positionen ersetzt, nie doppelt angelegt.
"""

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from .constants import CENT
from .models import KiotVietCode, Kunde, Produkt, Verkaufsbeleg, Verkaufsposition

KIOTVIET = Verkaufsbeleg.Quelle.KIOTVIET
SWIFTSUITE = Verkaufsbeleg.Quelle.SWIFTSUITE
NULL = Decimal("0.00")

# Grenzen fuer die Plausibilitaetspruefung.
MENGE_AUFFAELLIG = Decimal("10000")
MENGE_AUFFAELLIG_PREIS_0 = Decimal("1000")

# Spaltennamen im Export. Die UI exportiert je nach Spracheinstellung
# englische oder vietnamesische Ueberschriften; verglichen wird ohne
# Gross-/Kleinschreibung und ohne Akzente. Doppelte Ueberschriften bekommen
# wie in pandas ".1", ".2" angehaengt (in der Detaildatei steht "Total"
# zweimal: zuerst der Bestellwert, dann der Positionsumsatz).
SPALTEN = {
    "belegnummer": ["order number", "ma dat hang"],
    "zeit": ["time", "thoi gian"],
    "kundennummer": ["customer number", "customer code", "ma khach hang"],
    "kundenname": ["customer name", "customer", "khach hang", "ten khach hang"],
    "status": ["status", "trang thai"],
    "artikelcode": ["product number", "product code", "ma hang"],
    "artikelname": ["product name", "ten hang"],
    "menge": ["quantity", "so luong"],
    "listenpreis": ["price", "don gia"],
    "verkaufspreis": ["sale price", "gia ban"],
    "positionsumsatz": ["total.1", "thanh tien.1", "thanh tien"],
    "rabatt": ["discount", "giam gia"],
    "zwischensumme": ["sub-total", "subtotal", "tong tien hang"],
    "gesamtbetrag": ["total", "khach can tra", "tong cong"],
}


def _schluessel(text):
    text = unicodedata.normalize("NFKD", str(text or "")).replace("đ", "d").replace("Đ", "D")
    text = "".join(z for z in text if not unicodedata.combining(z))
    return re.sub(r"\s+", " ", text).strip().lower()


def text(wert):
    if wert is None:
        return ""
    if isinstance(wert, float) and wert.is_integer():
        return str(int(wert))
    return str(wert).strip()


def betrag(wert, standard=NULL):
    """Zahl aus einer Excel-Zelle; Text wie "1,200,000" wird verstanden."""
    if wert is None or text(wert) == "":
        return standard
    if isinstance(wert, (int, float, Decimal)):
        return Decimal(str(wert))
    roh = text(wert).replace(" ", "")
    if re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?", roh):
        roh = roh.replace(",", "")
    elif re.fullmatch(r"-?\d{1,3}(\.\d{3})+(,\d+)?", roh):
        roh = roh.replace(".", "").replace(",", ".")
    try:
        return Decimal(roh)
    except InvalidOperation:
        return standard


def zeitpunkt(wert):
    """Excel-Datum oder Text "dd/mm/yyyy HH:MM[:SS]" → Zeitpunkt mit Zeitzone."""
    if isinstance(wert, datetime):
        dt = wert
    elif isinstance(wert, date):
        dt = datetime(wert.year, wert.month, wert.day)
    else:
        roh = text(wert)
        dt = None
        for muster in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y",
                       "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(roh, muster)
                break
            except ValueError:
                continue
        if dt is None:
            return None
    return timezone.make_aware(dt) if timezone.is_naive(dt) else dt


def ist_versandkosten(code, name):
    return "PHI SHIP" in _schluessel(name).upper() or _schluessel(code).upper() in {
        "PHISHIP", "PHI SHIP", "SHIP"
    }


def kundenname_bereinigen(name):
    """Entfernt die KiotViet-Markierung "{DEL}". Liefert (Name, geloescht)."""
    name = text(name)
    if "{DEL}" in name.upper():
        return re.sub(r"\{DEL\}", "", name, flags=re.IGNORECASE).strip(" -"), True
    return name, False


def rabatt_verteilen(umsaetze, rabatt):
    """Verteilt den Kopfrabatt anteilig nach Positionsumsatz.

    Gerundet wird je Position auf ganze Cent; die Rundungsdifferenz geht an
    die umsatzstaerkste Position, damit die Summe exakt dem Rabatt entspricht.
    """
    anteile = [NULL] * len(umsaetze)
    summe = sum(umsaetze, NULL)
    if not rabatt or summe <= 0:
        return anteile
    for i, umsatz in enumerate(umsaetze):
        anteile[i] = (rabatt * umsatz / summe).quantize(CENT, rounding=ROUND_HALF_UP)
    groesste = max(range(len(umsaetze)), key=lambda i: umsaetze[i])
    anteile[groesste] += rabatt - sum(anteile, NULL)
    return anteile


# ---------------------------------------------------------------------------
# Excel lesen
# ---------------------------------------------------------------------------


def zeilen_lesen(pfad):
    """Liest das erste Blatt einer Exportdatei als Liste von Dicts.

    Die Schluessel sind die internen Namen aus SPALTEN; unbekannte Spalten
    entfallen. Liefert (zeilen, gefundene_spalten).
    """
    from openpyxl import load_workbook

    mappe = load_workbook(pfad, read_only=True, data_only=True)
    blatt = mappe.worksheets[0]
    zeilen_iter = blatt.iter_rows(values_only=True)
    kopf_roh = next(zeilen_iter, None) or ()

    gesehen = {}
    kopf = []
    for zelle in kopf_roh:
        k = _schluessel(zelle)
        if k in gesehen:
            gesehen[k] += 1
            k = f"{k}.{gesehen[k]}"
        else:
            gesehen[k] = 0
        kopf.append(k)

    zuordnung = {}
    for intern, namen in SPALTEN.items():
        for name in namen:
            if name in kopf:
                zuordnung[intern] = kopf.index(name)
                break

    zeilen = []
    for werte in zeilen_iter:
        if not werte or all(w is None or text(w) == "" for w in werte):
            continue
        zeilen.append({
            intern: (werte[i] if i < len(werte) else None)
            for intern, i in zuordnung.items()
        })
    mappe.close()
    return zeilen, set(zuordnung)


# ---------------------------------------------------------------------------
# KiotViet-Import
# ---------------------------------------------------------------------------


@dataclass
class Ergebnis:
    belege_neu: int = 0
    belege_geaendert: int = 0
    belege_nur_kopf: int = 0
    positionen: int = 0
    positionen_ohne_produkt: int = 0
    versandpositionen: int = 0
    kunden_neu: list = field(default_factory=list)
    warnungen: list = field(default_factory=list)
    codes_ohne_produkt: dict = field(default_factory=dict)
    umsatz_je_jahr: dict = field(default_factory=dict)
    belege_je_jahr: dict = field(default_factory=dict)
    nicht_mehr_im_export: int = 0


def _produktzuordnung():
    """KiotViet-Code (auch alte, zusammengefuehrte) → Produkt-PK."""
    produkt_je_code = dict(
        Produkt.objects.exclude(kiotviet_code__isnull=True)
        .values_list("kiotviet_code", "pk")
    )
    zuordnung = dict(produkt_je_code)
    for code, fuehrend in KiotVietCode.objects.values_list("code", "fuehrender_code"):
        if fuehrend in produkt_je_code:
            zuordnung.setdefault(code, produkt_je_code[fuehrend])
    return zuordnung


def _kopf(zeile):
    name, geloescht = kundenname_bereinigen(zeile.get("kundenname"))
    zp = zeitpunkt(zeile.get("zeit"))
    return {
        "zeitpunkt": zp,
        "datum": timezone.localtime(zp).date() if zp else None,
        "kundennummer": text(zeile.get("kundennummer")),
        "kundenname": name,
        "kunde_geloescht": geloescht,
        "status": text(zeile.get("status")),
        "rabatt": betrag(zeile.get("rabatt")),
        "zwischensumme": betrag(zeile.get("zwischensumme"), None),
        "gesamtbetrag": betrag(zeile.get("gesamtbetrag"), None),
    }


def kiotviet_importieren(detail_pfad, summary_pfad=None, probe=False):
    """Importiert die KiotViet-Exporte. Mit probe=True wird nichts gespeichert.

    detail_pfad: Bestellpositionen (Pflicht). summary_pfad: Bestellkoepfe
    aller Jahre (optional); liefert die Belege ohne Positionen (2020-2022).
    """
    ergebnis = Ergebnis()
    belege = {}  # Belegnummer → Kopfdaten
    positionen = {}  # Belegnummer → Liste der Positionszeilen

    if summary_pfad:
        zeilen, spalten = zeilen_lesen(summary_pfad)
        fehlend = {"belegnummer", "zeit", "gesamtbetrag"} - spalten
        if fehlend:
            raise ValueError(f"Bestellkopf-Datei: Spalten fehlen: {', '.join(sorted(fehlend))}")
        for zeile in zeilen:
            nr = text(zeile.get("belegnummer"))
            if nr:
                belege[nr] = _kopf(zeile)

    zeilen, spalten = zeilen_lesen(detail_pfad)
    fehlend = {"belegnummer", "zeit", "artikelcode", "menge", "verkaufspreis"} - spalten
    if fehlend:
        raise ValueError(f"Positionsdatei: Spalten fehlen: {', '.join(sorted(fehlend))}")
    for zeile in zeilen:
        nr = text(zeile.get("belegnummer"))
        if not nr:
            continue
        kopf = _kopf(zeile)
        if nr in belege:
            summe_kopf = belege[nr]["gesamtbetrag"]
            if (summe_kopf is not None and kopf["gesamtbetrag"] is not None
                    and abs(summe_kopf - kopf["gesamtbetrag"]) > 1
                    and nr not in positionen):
                ergebnis.warnungen.append(
                    f"{nr}: Bestellwert {summe_kopf} in der Kopfdatei, "
                    f"{kopf['gesamtbetrag']} in der Positionsdatei"
                )
            # Kundennummer/Name aus der Kopfdatei behalten, falls in der
            # Positionsdatei leer.
            for k, v in kopf.items():
                if v not in (None, "") or k not in belege[nr]:
                    belege[nr][k] = v
        else:
            belege[nr] = kopf
        positionen.setdefault(nr, []).append(zeile)

    ohne_datum = [nr for nr, k in belege.items() if k["datum"] is None]
    for nr in ohne_datum:
        ergebnis.warnungen.append(f"{nr}: kein lesbares Datum, übersprungen")
        belege.pop(nr)
        positionen.pop(nr, None)

    produkt_je_code = _produktzuordnung()

    # Belege und Positionen berechnen.
    neue_positionen = {}  # Belegnummer → Liste Verkaufsposition (ohne beleg)
    for nr, kopf in belege.items():
        zeilen = positionen.get(nr)
        kopf["hat_positionen"] = bool(zeilen)
        kopf["versandkosten"] = NULL
        if not zeilen:
            ergebnis.belege_nur_kopf += 1
            gesamt = kopf["gesamtbetrag"] or NULL
            kopf["gesamtbetrag"] = gesamt
            if kopf["zwischensumme"] is None:
                kopf["zwischensumme"] = gesamt + (kopf["rabatt"] or NULL)
        else:
            umsaetze = []
            for zeile in zeilen:
                menge = betrag(zeile.get("menge"))
                vk = betrag(zeile.get("verkaufspreis"))
                umsatz = betrag(zeile.get("positionsumsatz"), None)
                if umsatz is None:
                    umsatz = (menge * vk).quantize(CENT, rounding=ROUND_HALF_UP)
                umsaetze.append(umsatz)
            summe = sum(umsaetze, NULL)
            if kopf["zwischensumme"] is not None and abs(summe - kopf["zwischensumme"]) > 1:
                ergebnis.warnungen.append(
                    f"{nr}: Summe der Positionen {summe} ≠ Zwischensumme {kopf['zwischensumme']}"
                )
            kopf["zwischensumme"] = summe
            rabatt = kopf["rabatt"] or NULL
            if kopf["gesamtbetrag"] is None:
                kopf["gesamtbetrag"] = summe - rabatt
            anteile = rabatt_verteilen(umsaetze, rabatt)

            liste = []
            for i, zeile in enumerate(zeilen):
                code = text(zeile.get("artikelcode"))
                name = text(zeile.get("artikelname"))
                menge = betrag(zeile.get("menge"))
                vk = betrag(zeile.get("verkaufspreis"))
                versand = ist_versandkosten(code, name)
                netto = umsaetze[i] - anteile[i]
                warnung = []
                if versand:
                    pass  # Versandkosten stehen oft als Menge × 1 VND, z. B. 30.000 × 1.
                elif menge > MENGE_AUFFAELLIG:
                    warnung.append("Menge > 10.000")
                elif vk == 0 and menge >= MENGE_AUFFAELLIG_PREIS_0:
                    warnung.append("Preis 0 bei großer Menge")
                if menge < 0 or umsaetze[i] < 0:
                    warnung.append("negativer Wert")
                if warnung:
                    ergebnis.warnungen.append(f"{nr}: {code} {name[:40]} – {', '.join(warnung)} (Menge {menge})")
                produkt_pk = None if versand else produkt_je_code.get(code)
                if versand:
                    kopf["versandkosten"] += netto
                    ergebnis.versandpositionen += 1
                elif produkt_pk is None:
                    ergebnis.positionen_ohne_produkt += 1
                    ergebnis.codes_ohne_produkt[code] = name
                liste.append(Verkaufsposition(
                    position_nr=i + 1,
                    produkt_id=produkt_pk,
                    kiotviet_code=code[:40],
                    produktname=name[:300],
                    menge=menge,
                    listenpreis=betrag(zeile.get("listenpreis"), vk),
                    verkaufspreis=vk,
                    positionsumsatz=umsaetze[i],
                    rabatt_anteil=anteile[i],
                    nettoumsatz=netto,
                    ist_versandkosten=versand,
                    warnung=", ".join(warnung)[:200],
                ))
            neue_positionen[nr] = liste
            ergebnis.positionen += len(liste)

        jahr = kopf["datum"].year
        ergebnis.belege_je_jahr[jahr] = ergebnis.belege_je_jahr.get(jahr, 0) + 1
        ergebnis.umsatz_je_jahr[jahr] = (
            ergebnis.umsatz_je_jahr.get(jahr, NULL) + kopf["gesamtbetrag"]
        )

    vorhandene = dict(
        Verkaufsbeleg.objects.filter(quelle=KIOTVIET).values_list("belegnummer", "pk")
    )
    ergebnis.belege_geaendert = sum(1 for nr in belege if nr in vorhandene)
    ergebnis.belege_neu = len(belege) - ergebnis.belege_geaendert
    if summary_pfad:
        ergebnis.nicht_mehr_im_export = len(set(vorhandene) - set(belege))

    kunden_je_nummer = dict(Kunde.objects.values_list("kundennummer", "pk"))
    fehlende_kunden = {}
    for kopf in belege.values():
        nummer = kopf["kundennummer"]
        if nummer and nummer not in kunden_je_nummer and nummer not in fehlende_kunden:
            fehlende_kunden[nummer] = (kopf["kundenname"], kopf["kunde_geloescht"])
    ergebnis.kunden_neu = sorted(fehlende_kunden)

    if probe:
        return ergebnis

    with transaction.atomic():
        belegte_ids = set(Kunde.objects.values_list("kunden_id", flat=True))
        heute_text = timezone.localdate().strftime("%d.%m.%Y")
        neue_kunden = []
        for nummer, (name, geloescht) in fehlende_kunden.items():
            kunden_id = nummer if nummer not in belegte_ids else f"KV-{nummer}"[:20]
            neue_kunden.append(Kunde(
                kunden_id=kunden_id,
                kundennummer=nummer,
                name_firma=(name or nummer)[:200],
                aktiv=not geloescht,
                interne_notizen=(
                    f"Aus dem KiotViet-Verkaufsexport angelegt ({heute_text})."
                    + (" In KiotViet gelöscht." if geloescht else "")
                ),
            ))
        Kunde.objects.bulk_create(neue_kunden)
        kunden_je_nummer = dict(Kunde.objects.values_list("kundennummer", "pk"))

        felder = ["datum", "zeitpunkt", "kunde_id", "kundennummer", "kundenname",
                  "kunde_geloescht", "status", "zwischensumme", "rabatt",
                  "versandkosten", "gesamtbetrag", "hat_positionen"]
        anlegen, aendern = [], []
        for nr, kopf in belege.items():
            beleg = Verkaufsbeleg(
                quelle=KIOTVIET,
                belegnummer=nr,
                datum=kopf["datum"],
                zeitpunkt=kopf["zeitpunkt"],
                kunde_id=kunden_je_nummer.get(kopf["kundennummer"]),
                kundennummer=kopf["kundennummer"][:20],
                kundenname=kopf["kundenname"][:200],
                kunde_geloescht=kopf["kunde_geloescht"],
                status=kopf["status"][:40],
                zwischensumme=kopf["zwischensumme"],
                rabatt=kopf["rabatt"] or NULL,
                versandkosten=kopf["versandkosten"],
                gesamtbetrag=kopf["gesamtbetrag"],
                hat_positionen=kopf["hat_positionen"],
                importiert_am=timezone.now(),
            )
            if nr in vorhandene:
                beleg.pk = vorhandene[nr]
                aendern.append(beleg)
            else:
                anlegen.append(beleg)
        Verkaufsbeleg.objects.bulk_create(anlegen, batch_size=500)
        Verkaufsbeleg.objects.bulk_update(aendern, felder + ["importiert_am"], batch_size=500)

        beleg_pk = dict(
            Verkaufsbeleg.objects.filter(quelle=KIOTVIET, belegnummer__in=list(belege))
            .values_list("belegnummer", "pk")
        )
        # Positionen der Belege aus der Positionsdatei ersetzen.
        Verkaufsposition.objects.filter(
            beleg__quelle=KIOTVIET, beleg__belegnummer__in=list(neue_positionen)
        ).delete()
        alle = []
        for nr, liste in neue_positionen.items():
            for position in liste:
                position.beleg_id = beleg_pk[nr]
                alle.append(position)
        Verkaufsposition.objects.bulk_create(alle, batch_size=1000)

    return ergebnis


# ---------------------------------------------------------------------------
# Swiftsuite-Rechnungen
# ---------------------------------------------------------------------------


def rechnung_uebernehmen(rechnung):
    """Schreibt eine freigegebene Rechnung als Verkaufsbeleg (wiederholbar).

    Der Umsatz ist netto, also ohne ausgewiesene Umsatzsteuer. Der EK je
    Stueck wird mit dem festgeschriebenen Rechnungskurs aus dem EK in EUR
    berechnet und damit fixiert.
    """
    with transaction.atomic():
        positionen = list(rechnung.positionen.select_related("produkt"))
        umsaetze = [p.summe for p in positionen]
        anteile = rabatt_verteilen(umsaetze, rechnung.rabatt_betrag)
        kunde = rechnung.kunde
        beleg, _ = Verkaufsbeleg.objects.update_or_create(
            quelle=SWIFTSUITE,
            belegnummer=rechnung.rechnung_nr,
            defaults={
                "datum": rechnung.rechnungsdatum,
                "zeitpunkt": None,
                "kunde": kunde,
                "kundennummer": rechnung.empfaenger_kundennummer or kunde.kundennummer,
                "kundenname": rechnung.empfaenger_name or kunde.name_firma,
                "kunde_geloescht": False,
                "status": "freigegeben",
                "zwischensumme": rechnung.zwischensumme,
                "rabatt": rechnung.rabatt_betrag,
                "versandkosten": NULL,
                "gesamtbetrag": rechnung.zwischensumme - rechnung.rabatt_betrag,
                "hat_positionen": True,
                "rechnung": rechnung,
            },
        )
        beleg.positionen.all().delete()
        neue = []
        for i, p in enumerate(positionen):
            ek = None
            if p.produkt and p.produkt.einkaufspreis_eur is not None:
                if rechnung.waehrung == "EUR":
                    ek = p.produkt.einkaufspreis_eur
                elif rechnung.kurs_wert:
                    ek = (p.produkt.einkaufspreis_eur * rechnung.kurs_wert).quantize(
                        CENT, rounding=ROUND_HALF_UP
                    )
            neue.append(Verkaufsposition(
                beleg=beleg,
                position_nr=i + 1,
                produkt=p.produkt,
                kiotviet_code=(p.produkt.kiotviet_code or "") if p.produkt else "",
                produktname=p.bezeichnung_vi or p.bezeichnung_de,
                menge=Decimal(p.menge),
                listenpreis=p.einzelpreis,
                verkaufspreis=p.einzelpreis,
                positionsumsatz=p.summe,
                rabatt_anteil=anteile[i],
                nettoumsatz=p.summe - anteile[i],
                ek_vnd=ek,
            ))
        Verkaufsposition.objects.bulk_create(neue)
    return beleg

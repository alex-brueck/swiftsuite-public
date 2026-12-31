"""Gemeinsame Grundlage aller Berichte (Roadmap E5b).

* ``BerichtFilter`` liest die Filter aus der URL (GET-Parameter). Weil die
  Filter in der URL stehen, laesst sich jede Ansicht als Lesezeichen
  speichern und an andere Berichte weitergeben.
* ``belege()`` und ``positionen()`` liefern die gefilterten Verkaeufe aus der
  Verkaufshistorie (E5a). Alle Berichte bauen darauf auf; so rechnet jeder
  Bericht mit denselben Regeln.
* ``excel_antwort()`` erzeugt aus einer Tabelle eine Excel-Datei mit einer
  Kopfzeile, die Bericht, Filter und Datenstand nennt.

Regeln:
* Datenbasis "beide": Verkaeufe vor dem Stichtag kommen aus KiotViet, ab dem
  Stichtag aus Swiftsuite. So wird im Parallelbetrieb nichts doppelt
  gezaehlt. Stichtag aus den Firmendaten, sonst das Datum der ersten
  Swiftsuite-Rechnung.
* Umsatz ist immer netto: nach Rabatt, ohne Umsatzsteuer und ohne
  Versandkosten (diese lassen sich per Filter einbeziehen).
* Positionen mit Plausibilitaetswarnung (z. B. Menge 1.350.000) sind
  standardmaessig ausgeblendet.
* Kategorie ist die aktuelle Kategorie des Produkts.
"""

import io
from dataclasses import dataclass, field
from datetime import date, timedelta

from django.db.models import Count, Max, Min, Q, Sum
from django.http import HttpResponse
from django.utils import timezone, translation
from django.utils.text import slugify
from django.utils.translation import gettext as _g
from django.utils.translation import gettext_lazy as _

from .constants import SPRACHCODES
from .models import Firma, Kategorie, Verkaufsbeleg, Verkaufsposition

KIOTVIET = Verkaufsbeleg.Quelle.KIOTVIET
SWIFTSUITE = Verkaufsbeleg.Quelle.SWIFTSUITE

DATENBASEN = [
    ("beide", _("KiotViet und Swiftsuite")),
    ("kiotviet", _("Nur KiotViet")),
    ("swiftsuite", _("Nur Swiftsuite")),
]

SCHNELLWAHL = [
    ("", _("Eigener Zeitraum")),
    ("monat", _("Dieser Monat")),
    ("3m", _("Letzte 3 Monate")),
    ("12m", _("Letzte 12 Monate")),
    ("jahr", _("Dieses Jahr")),
    ("vorjahr", _("Letztes Jahr")),
    ("alles", _("Gesamter Zeitraum")),
]

VERGLEICHE = [
    ("", _("Kein Vergleich")),
    ("vorperiode", _("Vorperiode")),
    ("vorjahr", _("Vorjahr")),
]

# Die Berichte aus der Roadmap (E5c). "verfuegbar" wird mit jedem fertigen
# Bericht auf True gesetzt; die Uebersicht zeigt die uebrigen als "folgt".
BERICHTE = [
    {"nr": 1, "slug": "produkte-monate", "titel": _("Umsatz und Absatz je Produkt und Monat"),
     "text": _("Matrix Produkt × Monat, auch je Kategorie."), "verfuegbar": True},
    {"nr": 2, "slug": "top-flop", "titel": _("Top- und Flop-Produkte"),
     "text": _("Ranglisten nach Umsatz, Menge und Kunden; stärkste Rückgänge."), "verfuegbar": True},
    {"nr": 3, "slug": "kunden", "titel": _("Umsatz und Gewinn je Kunde"),
     "text": _("Umsatz, Anteil, Bestellungen, Rohertrag, Veränderung."), "verfuegbar": True},
    {"nr": 4, "slug": "bestellhaeufigkeit", "titel": _("Bestellhäufigkeit"),
     "text": _("Abstände zwischen Bestellungen, überfällige Kunden."), "verfuegbar": True},
    {"nr": 5, "slug": "bestellwert", "titel": _("Ø Bestellwert"),
     "text": _("Durchschnitt und Median je Monat und Kunde."), "verfuegbar": True},
    {"nr": 6, "slug": "warenkorb", "titel": _("Häufig gemeinsam gekauft"),
     "text": _("Produkt- und Kategoriepaare in derselben Bestellung."), "verfuegbar": True},
    {"nr": 7, "slug": "kundenbindung", "titel": _("Kundenbindung"),
     "text": _("Aktive, neue, wiederkehrende und verlorene Kunden."), "verfuegbar": True},
    {"nr": 8, "slug": "ladenhueter", "titel": _("Ladenhüter"),
     "text": _("Produkte ohne Verkauf seit X Monaten."), "verfuegbar": True},
    {"nr": 9, "slug": "preise-margen", "titel": _("Produktmargen und Preisentwicklung"),
     "text": _("Ø Verkaufspreis im Zeitverlauf, Marge mit EK."), "verfuegbar": True},
]


def _datum(text):
    try:
        return date.fromisoformat(text) if text else None
    except ValueError:
        return None


def _zahl(text):
    try:
        return int(str(text).replace(".", "").replace(",", "").strip()) if text else None
    except ValueError:
        return None


def _liste(text):
    """'KH900010, KH000020 – Name' → ['KH900010', 'KH000020']"""
    nummern = []
    for teil in (text or "").replace(";", ",").split(","):
        teil = teil.strip()
        if teil:
            nummern.append(teil.split(" ")[0].strip())
    return nummern


def _monatsanfang(tag, monate_zurueck=0):
    jahr, monat = tag.year, tag.month - monate_zurueck
    while monat <= 0:
        monat += 12
        jahr -= 1
    return date(jahr, monat, 1)


def _jahre_verschieben(tag, jahre):
    try:
        return tag.replace(year=tag.year + jahre)
    except ValueError:  # 29. Februar
        return tag.replace(year=tag.year + jahre, day=28)


@dataclass
class BerichtFilter:
    von: date | None = None
    bis: date | None = None
    schnellwahl: str = ""
    vergleich: str = ""
    datenbasis: str = "beide"
    kunden: list = field(default_factory=list)
    ohne_kunden: list = field(default_factory=list)
    kategorie: str = ""
    marke: str = ""
    produkt: str = ""
    preis_von: int | None = None
    preis_bis: int | None = None
    versand: bool = False
    auffaellige: bool = False
    sprache: str = "de"

    # Parameter, die in die URL gehoeren (fuer Links zwischen Berichten).
    PARAMETER = ["von", "bis", "zeitraum", "vergleich", "basis", "kunden", "ohne",
                 "kategorie", "marke", "produkt", "preis_von", "preis_bis",
                 "versand", "auffaellige", "sprache"]

    @classmethod
    def aus_anfrage(cls, get, heute=None, standard_schnellwahl="12m"):
        heute = heute or timezone.localdate()
        sprache = get.get("sprache") or (translation.get_language() or "de")[:2]
        f = cls(
            von=_datum(get.get("von")),
            bis=_datum(get.get("bis")),
            schnellwahl=get.get("zeitraum", None),
            vergleich=get.get("vergleich", "") if get.get("vergleich", "") in dict(VERGLEICHE) else "",
            datenbasis=get.get("basis") if get.get("basis") in dict(DATENBASEN) else "beide",
            kunden=_liste(get.get("kunden")),
            ohne_kunden=_liste(get.get("ohne")),
            kategorie=(get.get("kategorie") or "").strip(),
            marke=(get.get("marke") or "").strip(),
            produkt=(get.get("produkt") or "").strip(),
            preis_von=_zahl(get.get("preis_von")),
            preis_bis=_zahl(get.get("preis_bis")),
            versand=get.get("versand") == "1",
            auffaellige=get.get("auffaellige") == "1",
            sprache=sprache if sprache in SPRACHCODES else "de",
        )
        if f.schnellwahl is None:
            # Ohne Angabe: eigener Zeitraum, wenn Daten gesetzt sind, sonst Standard.
            f.schnellwahl = "" if (f.von or f.bis) else standard_schnellwahl
        if f.schnellwahl not in dict(SCHNELLWAHL):
            f.schnellwahl = ""
        f._schnellwahl_anwenden(heute)
        return f

    def _schnellwahl_anwenden(self, heute):
        s = self.schnellwahl
        if s == "monat":
            self.von, self.bis = heute.replace(day=1), heute
        elif s == "3m":
            self.von, self.bis = _monatsanfang(heute, 2), heute
        elif s == "12m":
            self.von, self.bis = _monatsanfang(heute, 11), heute
        elif s == "jahr":
            self.von, self.bis = date(heute.year, 1, 1), heute
        elif s == "vorjahr":
            self.von, self.bis = date(heute.year - 1, 1, 1), date(heute.year - 1, 12, 31)
        elif s == "alles":
            self.von, self.bis = None, None
        if self.von and self.bis and self.von > self.bis:
            self.von, self.bis = self.bis, self.von

    # -- Hilfen fuer Anzeige und Links ---------------------------------

    @property
    def produktfilter_aktiv(self):
        """Filter, die nur auf Positionen wirken (ab 2023 vorhanden)."""
        return bool(self.kategorie or self.marke or self.produkt
                    or self.preis_von is not None or self.preis_bis is not None)

    def als_parameter(self):
        """Die Filter als Woerterbuch fuer eine URL (leere Werte entfallen)."""
        werte = {
            "zeitraum": self.schnellwahl,
            "von": self.von.isoformat() if self.von and not self.schnellwahl else "",
            "bis": self.bis.isoformat() if self.bis and not self.schnellwahl else "",
            "vergleich": self.vergleich,
            "basis": "" if self.datenbasis == "beide" else self.datenbasis,
            "kunden": ",".join(self.kunden),
            "ohne": ",".join(self.ohne_kunden),
            "kategorie": self.kategorie,
            "marke": self.marke,
            "produkt": self.produkt,
            "preis_von": self.preis_von if self.preis_von is not None else "",
            "preis_bis": self.preis_bis if self.preis_bis is not None else "",
            "versand": "1" if self.versand else "",
            "auffaellige": "1" if self.auffaellige else "",
            "sprache": self.sprache,
        }
        return {k: v for k, v in werte.items() if v not in ("", None)}

    def querystring(self):
        from urllib.parse import urlencode

        return urlencode(self.als_parameter())

    def vergleichszeitraum(self):
        """(von, bis) des Vergleichszeitraums oder None."""
        if not self.vergleich or not self.von or not self.bis:
            return None
        if self.vergleich == "vorjahr":
            return _jahre_verschieben(self.von, -1), _jahre_verschieben(self.bis, -1)
        laenge = (self.bis - self.von).days + 1
        return self.von - timedelta(days=laenge), self.von - timedelta(days=1)

    def beschreibung(self):
        """Die aktiven Filter in einer Zeile (fuer Excel und Seitenkopf).
        Gibt Text in der aktiven Sprache zurueck."""
        teile = []
        if self.von or self.bis:
            von = self.von.strftime("%d.%m.%Y") if self.von else "…"
            bis = self.bis.strftime("%d.%m.%Y") if self.bis else "…"
            teile.append(f"{_g('Zeitraum')}: {von} – {bis}")
        else:
            teile.append(f"{_g('Zeitraum')}: {_g('gesamt')}")
        vergleich = self.vergleichszeitraum()
        if vergleich:
            teile.append(
                f"{_g('Vergleich')}: {vergleich[0]:%d.%m.%Y} – {vergleich[1]:%d.%m.%Y}"
            )
        teile.append(f"{_g('Datenbasis')}: {dict(DATENBASEN)[self.datenbasis]}")
        if self.kunden:
            teile.append(f"{_g('Kunden')}: {', '.join(self.kunden)}")
        if self.ohne_kunden:
            teile.append(f"{_g('ohne')}: {', '.join(self.ohne_kunden)}")
        if self.kategorie:
            kat = Kategorie.objects.filter(code=self.kategorie).first()
            teile.append(f"{_g('Kategorie')}: {kat.name(self.sprache) if kat else self.kategorie}")
        if self.marke:
            teile.append(f"{_g('Marke')}: {self.marke}")
        if self.produkt:
            teile.append(f"{_g('Produkt')}: {self.produkt}")
        if self.preis_von is not None or self.preis_bis is not None:
            teile.append(
                f"{_g('Preis/Stück')}: {self.preis_von or 0:,} – "
                f"{self.preis_bis if self.preis_bis is not None else '…'}".replace(",", ".")
            )
        if self.versand:
            teile.append(_g("mit Versandkosten"))
        if self.auffaellige:
            teile.append(_g("mit auffälligen Positionen"))
        return " · ".join(teile)


# ---------------------------------------------------------------------------
# Datenzugriff
# ---------------------------------------------------------------------------


def stichtag():
    """Ab diesem Tag zaehlen bei Datenbasis "beide" die Swiftsuite-Verkaeufe.

    None heisst: Es gibt noch keine Swiftsuite-Verkaeufe, alles kommt aus
    KiotViet.
    """
    firma = Firma.objects.order_by("pk").first()
    if firma and firma.berichte_stichtag:
        return firma.berichte_stichtag
    return Verkaufsbeleg.objects.filter(quelle=SWIFTSUITE).aggregate(m=Min("datum"))["m"]


def _quelle_q(datenbasis, prefix=""):
    if datenbasis == "kiotviet":
        return Q(**{f"{prefix}quelle": KIOTVIET})
    if datenbasis == "swiftsuite":
        return Q(**{f"{prefix}quelle": SWIFTSUITE})
    tag = stichtag()
    if tag is None:
        return Q(**{f"{prefix}quelle": KIOTVIET})
    return Q(**{f"{prefix}quelle": KIOTVIET, f"{prefix}datum__lt": tag}) | Q(
        **{f"{prefix}quelle": SWIFTSUITE, f"{prefix}datum__gte": tag}
    )


def _beleg_q(f, prefix="", zeitraum=None):
    """Bedingungen auf Belegebene: Quelle, Zeitraum, Kunden."""
    von, bis = zeitraum if zeitraum else (f.von, f.bis)
    q = _quelle_q(f.datenbasis, prefix)
    if von:
        q &= Q(**{f"{prefix}datum__gte": von})
    if bis:
        q &= Q(**{f"{prefix}datum__lte": bis})
    if f.kunden:
        q &= Q(**{f"{prefix}kundennummer__in": f.kunden})
    if f.ohne_kunden:
        q &= ~Q(**{f"{prefix}kundennummer__in": f.ohne_kunden})
    return q


def belege(f, zeitraum=None):
    """Gefilterte Verkaufsbelege (Filter auf Produktebene wirken hier nicht)."""
    return Verkaufsbeleg.objects.filter(_beleg_q(f, zeitraum=zeitraum))


def positionen(f, zeitraum=None):
    """Gefilterte Verkaufspositionen mit allen Filtern."""
    qs = Verkaufsposition.objects.filter(_beleg_q(f, prefix="beleg__", zeitraum=zeitraum))
    if not f.versand:
        qs = qs.filter(ist_versandkosten=False)
    if not f.auffaellige:
        qs = qs.filter(warnung="")
    if f.kategorie:
        qs = qs.filter(
            Q(produkt__kategorie__code=f.kategorie)
            | Q(produkt__kategorie__oberkategorie__code=f.kategorie)
        )
    if f.marke:
        qs = qs.filter(produkt__marke__icontains=f.marke)
    if f.produkt:
        s = f.produkt
        qs = qs.filter(
            Q(produktname__icontains=s) | Q(kiotviet_code__icontains=s)
            | Q(produkt__name_de__icontains=s) | Q(produkt__name_en__icontains=s)
            | Q(produkt__name_vi__icontains=s)
        )
    if f.preis_von is not None:
        qs = qs.filter(verkaufspreis__gte=f.preis_von)
    if f.preis_bis is not None:
        qs = qs.filter(verkaufspreis__lte=f.preis_bis)
    return qs


def kennzahlen(f, zeitraum=None):
    """Umsatz, Bestellungen, Kunden und Ø Bestellwert fuer die Filter.

    Ohne Produktfilter rechnet sie auf Belegebene (alle Jahre); mit
    Produktfilter auf Positionsebene (Positionen gibt es ab 2023).
    """
    if f.produktfilter_aktiv:
        qs = positionen(f, zeitraum)
        werte = qs.aggregate(
            umsatz=Sum("nettoumsatz"),
            bestellungen=Count("beleg", distinct=True),
            kunden=Count("beleg__kundennummer", distinct=True),
            menge=Sum("menge"),
        )
    else:
        qs = belege(f, zeitraum)
        werte = qs.aggregate(
            gesamt=Sum("gesamtbetrag"),
            versand=Sum("versandkosten"),
            bestellungen=Count("pk"),
            kunden=Count("kundennummer", distinct=True),
        )
        gesamt = werte.pop("gesamt") or 0
        versand = werte.pop("versand") or 0
        werte["umsatz"] = gesamt if f.versand else gesamt - versand
        werte["menge"] = None
    werte["umsatz"] = werte["umsatz"] or 0
    werte["schnitt"] = (werte["umsatz"] / werte["bestellungen"]) if werte["bestellungen"] else 0
    return werte


def veraenderung(neu, alt):
    """Veraenderung in Prozent oder None (wenn alt 0 ist)."""
    if not alt:
        return None
    return (neu - alt) / abs(alt) * 100


def kundenauswahl():
    """Kundennummer und Name fuer die Vorschlagsliste des Kundenfilters,
    sortiert nach Umsatz (die wichtigsten zuerst)."""
    return (
        Verkaufsbeleg.objects.exclude(kundennummer="")
        .values("kundennummer")
        .annotate(umsatz=Sum("gesamtbetrag"), name=Min("kundenname"))
        .order_by("-umsatz")
    )


def produktname(position, sprache):
    """Name einer Verkaufsposition in der Berichtssprache."""
    if position.produkt_id and position.produkt:
        return position.produkt.name(sprache) or position.produktname
    return position.produktname


# ---------------------------------------------------------------------------
# Excel
# ---------------------------------------------------------------------------


def excel_antwort(titel, f, spalten, zeilen, dateiname):
    """Excel-Datei als Download.

    spalten: Liste von (Ueberschrift, Format), Format ist "text", "geld",
    "geld2" (mit Nachkommastellen), "menge", "prozent" oder "datum". zeilen: Listen mit Werten.
    Die Kopfzeilen nennen Bericht, Filter und Datenstand, damit eine
    weitergegebene Datei nachvollziehbar bleibt.
    """
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    formate = {
        "geld": "#,##0",
        "geld2": "#,##0.00",
        "menge": "#,##0.###",
        "prozent": "0.0%",
        "datum": "DD.MM.YYYY",
        "text": "@",
    }
    mappe = Workbook()
    blatt = mappe.active
    blatt.title = str(titel)[:31].replace("/", "-").replace(":", "")
    with translation.override(f.sprache):
        blatt.append([str(titel)])
        blatt.append([f.beschreibung()])
        blatt.append([f"{_g('Datenstand')}: {timezone.localtime():%d.%m.%Y %H:%M} · Swiftsuite"])
        blatt.append([])
        blatt.append([str(name) for name, _format in spalten])
    blatt["A1"].font = Font(bold=True, size=13)
    blatt["A2"].font = Font(italic=True, color="5B6764")
    blatt["A3"].font = Font(color="5B6764")
    kopfzeile = 5
    for zelle in blatt[kopfzeile]:
        zelle.font = Font(bold=True, color="FFFFFF")
        zelle.fill = PatternFill("solid", fgColor="10416C")
        zelle.alignment = Alignment(vertical="center")
    for zeile in zeilen:
        blatt.append([float(w) if hasattr(w, "as_tuple") else w for w in zeile])
    for i, (name, art) in enumerate(spalten, start=1):
        buchstabe = get_column_letter(i)
        for (zelle,) in blatt.iter_rows(min_row=kopfzeile + 1, min_col=i, max_col=i):
            if art in formate and art != "text":
                zelle.number_format = formate[art]
        breite = max([len(str(name))] + [len(str(z[i - 1])) for z in zeilen[:500] if z[i - 1] is not None])
        blatt.column_dimensions[buchstabe].width = min(max(10, breite + 2), 60)
    blatt.freeze_panes = blatt.cell(row=kopfzeile + 1, column=1)
    blatt.auto_filter.ref = f"A{kopfzeile}:{get_column_letter(len(spalten))}{kopfzeile + len(zeilen)}"

    puffer = io.BytesIO()
    mappe.save(puffer)
    antwort = HttpResponse(
        puffer.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    name = f"{slugify(dateiname) or 'bericht'}_{timezone.localdate():%Y-%m-%d}.xlsx"
    antwort["Content-Disposition"] = f'attachment; filename="{name}"'
    return antwort


# ---------------------------------------------------------------------------
# Bericht 3: Umsatz und Gewinn je Kunde
# ---------------------------------------------------------------------------


def _ek_je_produkt(produkt_ids):
    """Geschaetzter EK je Stueck in VND: aktueller EK EUR × aktueller Kurs."""
    from decimal import ROUND_HALF_UP, Decimal

    from .models import Produkt, Wechselkurs

    kurs = Wechselkurs.aktueller("EUR", "VND")
    if kurs is None:
        return {}
    ek = {}
    for pk, eur in Produkt.objects.filter(pk__in=produkt_ids).values_list("pk", "einkaufspreis_eur"):
        if eur:
            ek[pk] = (eur * kurs.kurs).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return ek


def rohertrag_je(f, schluessel, zeitraum=None):
    """Rohertrag je Gruppe aus den Positionen.

    schluessel: Feld zum Gruppieren, z. B. "beleg__kundennummer".
    EK: bei Swiftsuite-Rechnungen fixiert (ek_vnd), sonst geschaetzt aus dem
    aktuellen EK in EUR × aktuellem Kurs. Positionen ohne EK zaehlen nicht
    zum Rohertrag; dafuer gibt es die EK-Abdeckung (Anteil des Umsatzes mit
    EK). Ergebnis: {gruppe: {"rohertrag", "umsatz_mit_ek", "umsatz", "geschaetzt"}}
    """
    from decimal import Decimal

    from django.db.models import DecimalField, ExpressionWrapper, F

    qs = positionen(f, zeitraum).values(schluessel, "produkt_id").annotate(
        umsatz=Sum("nettoumsatz"),
        menge_ohne_ek=Sum("menge", filter=Q(ek_vnd__isnull=True)),
        umsatz_ohne_ek=Sum("nettoumsatz", filter=Q(ek_vnd__isnull=True)),
        kosten_fix=Sum(
            ExpressionWrapper(F("menge") * F("ek_vnd"), output_field=DecimalField(max_digits=20, decimal_places=2)),
            filter=Q(ek_vnd__isnull=False),
        ),
        umsatz_fix=Sum("nettoumsatz", filter=Q(ek_vnd__isnull=False)),
    )
    zeilen = list(qs)
    ek = _ek_je_produkt({z["produkt_id"] for z in zeilen if z["produkt_id"]})
    ergebnis = {}
    for z in zeilen:
        e = ergebnis.setdefault(z[schluessel], {
            "rohertrag": Decimal(0), "umsatz_mit_ek": Decimal(0), "umsatz": Decimal(0), "geschaetzt": False,
        })
        e["umsatz"] += z["umsatz"] or 0
        if z["umsatz_fix"]:
            e["rohertrag"] += z["umsatz_fix"] - (z["kosten_fix"] or 0)
            e["umsatz_mit_ek"] += z["umsatz_fix"]
        if z["umsatz_ohne_ek"] and z["produkt_id"] in ek:
            e["rohertrag"] += z["umsatz_ohne_ek"] - (z["menge_ohne_ek"] or 0) * ek[z["produkt_id"]]
            e["umsatz_mit_ek"] += z["umsatz_ohne_ek"]
            e["geschaetzt"] = True
    return ergebnis


KUNDEN_SORTIERUNG = {
    "umsatz": lambda z: z["umsatz"],
    "bestellungen": lambda z: z["bestellungen"],
    "schnitt": lambda z: z["schnitt"],
    "rohertrag": lambda z: z["rohertrag"] if z["rohertrag"] is not None else -10**18,
    "veraenderung": lambda z: z["veraenderung"] if z["veraenderung"] is not None else -10**18,
    "letzte": lambda z: z["letzte"] or date.min,
}


def _umsatz_je_kunde(f, zeitraum=None):
    """{kundennummer: {umsatz, bestellungen, letzte, name}} – je nach Filter
    auf Beleg- oder Positionsebene."""
    if f.produktfilter_aktiv:
        qs = positionen(f, zeitraum).values("beleg__kundennummer").annotate(
            umsatz=Sum("nettoumsatz"), bestellungen=Count("beleg", distinct=True),
            letzte=Max("beleg__datum"), name=Max("beleg__kundenname"),
        )
        return {z["beleg__kundennummer"]: z for z in qs}
    versand = Sum("versandkosten")
    qs = belege(f, zeitraum).values("kundennummer").annotate(
        gesamt=Sum("gesamtbetrag"), versand=versand, bestellungen=Count("pk"),
        letzte=Max("datum"), name=Max("kundenname"),
    )
    ergebnis = {}
    for z in qs:
        z["umsatz"] = z["gesamt"] if f.versand else z["gesamt"] - (z["versand"] or 0)
        ergebnis[z["kundennummer"]] = z
    return ergebnis


def bericht_kunden(f, sortierung="umsatz"):
    """Zeilen fuer Bericht 3 und die Summen."""
    aktuell = _umsatz_je_kunde(f)
    vergleichszeitraum = f.vergleichszeitraum()
    vorher = _umsatz_je_kunde(f, vergleichszeitraum) if vergleichszeitraum else {}
    ertrag = rohertrag_je(f, "beleg__kundennummer")
    gesamt = sum((z["umsatz"] or 0) for z in aktuell.values())

    zeilen = []
    for nummer, z in aktuell.items():
        umsatz = z["umsatz"] or 0
        e = ertrag.get(nummer)
        rohertrag = e["rohertrag"] if e and e["umsatz_mit_ek"] else None
        alt = vorher.get(nummer, {}).get("umsatz") if vergleichszeitraum else None
        zeilen.append({
            "kundennummer": nummer or "–",
            "name": z["name"] or "",
            "umsatz": umsatz,
            "anteil": (umsatz / gesamt * 100) if gesamt else 0,
            "bestellungen": z["bestellungen"],
            "schnitt": umsatz / z["bestellungen"] if z["bestellungen"] else 0,
            "letzte": z["letzte"],
            "rohertrag": rohertrag,
            "marge": (rohertrag / e["umsatz_mit_ek"] * 100) if rohertrag is not None else None,
            "ek_abdeckung": (e["umsatz_mit_ek"] / e["umsatz"] * 100) if e and e["umsatz"] else None,
            "geschaetzt": bool(e and e["geschaetzt"]),
            "vorher": alt,
            "veraenderung": veraenderung(umsatz, alt or 0) if vergleichszeitraum else None,
        })
    # Kunden, die nur im Vergleichszeitraum gekauft haben (verloren)
    for nummer, z in vorher.items():
        if nummer not in aktuell:
            zeilen.append({
                "kundennummer": nummer or "–", "name": z["name"] or "", "umsatz": 0, "anteil": 0,
                "bestellungen": 0, "schnitt": 0, "letzte": None, "rohertrag": None, "marge": None,
                "ek_abdeckung": None, "geschaetzt": False, "vorher": z["umsatz"] or 0,
                "veraenderung": -100 if z["umsatz"] else None,
            })
    schluessel = KUNDEN_SORTIERUNG.get(sortierung, KUNDEN_SORTIERUNG["umsatz"])
    zeilen.sort(key=schluessel, reverse=True)
    for rang, zeile in enumerate(zeilen, start=1):
        zeile["rang"] = rang

    rohertrag_summe = sum(e["rohertrag"] for e in ertrag.values() if e["umsatz_mit_ek"])
    umsatz_mit_ek = sum(e["umsatz_mit_ek"] for e in ertrag.values())
    umsatz_positionen = sum(e["umsatz"] for e in ertrag.values())
    summen = {
        "umsatz": gesamt,
        "kunden": len(aktuell),
        "bestellungen": sum(z["bestellungen"] for z in aktuell.values()),
        "vorher": sum((z["umsatz"] or 0) for z in vorher.values()) if vergleichszeitraum else None,
        "rohertrag": rohertrag_summe if umsatz_mit_ek else None,
        "marge": (rohertrag_summe / umsatz_mit_ek * 100) if umsatz_mit_ek else None,
        "ek_abdeckung": (umsatz_mit_ek / umsatz_positionen * 100) if umsatz_positionen else None,
        "verloren": sum(1 for n in vorher if n not in aktuell),
        "neu": sum(1 for n in aktuell if vergleichszeitraum and n not in vorher),
    }
    summen["veraenderung"] = veraenderung(gesamt, summen["vorher"] or 0) if vergleichszeitraum else None
    summen["schnitt"] = gesamt / summen["bestellungen"] if summen["bestellungen"] else 0
    return zeilen, summen


# ---------------------------------------------------------------------------
# Bericht 1: Umsatz und Absatz je Produkt und Monat
# ---------------------------------------------------------------------------

EBENEN = [
    ("produkt", _("Produkt")),
    ("unterkategorie", _("Unterkategorie")),
    ("hauptkategorie", _("Hauptkategorie")),
]
WERTE = [
    ("umsatz", _("Umsatz")),
    ("menge", _("Menge")),
]


def _monate(von, bis):
    monate = []
    tag = date(von.year, von.month, 1)
    while tag <= bis:
        monate.append(tag)
        tag = date(tag.year + (tag.month == 12), tag.month % 12 + 1, 1)
    return monate


def bericht_produkte_monate(f, ebene="produkt", wert="umsatz"):
    """Matrix Gruppe × Monat. Liefert (monate, zeilen, summen_je_monat, gesamt).

    Zeilen sind nach Gesamtwert absteigend sortiert; jede Zeile hat
    name, code, werte (Liste je Monat) und summe.
    """
    from decimal import Decimal

    from django.db.models.functions import TruncMonth

    from .models import Produkt

    qs = positionen(f)
    if ebene == "hauptkategorie":
        gruppe = ["produkt__kategorie__oberkategorie_id", "produkt__kategorie_id"]
    elif ebene == "unterkategorie":
        gruppe = ["produkt__kategorie_id"]
    else:
        gruppe = ["produkt_id", "kiotviet_code"]
    feld = "nettoumsatz" if wert == "umsatz" else "menge"
    daten = list(
        qs.annotate(monat=TruncMonth("beleg__datum"))
        .values("monat", *gruppe)
        .annotate(wert=Sum(feld), name=Max("produktname"))
        .order_by()
    )
    if not daten:
        return [], [], [], Decimal(0)

    letzter = max(d["monat"] for d in daten)
    letzter = letzter.date() if hasattr(letzter, "date") else letzter
    von = f.von or min(d["monat"] for d in daten)
    von = von.date() if hasattr(von, "date") else von
    bis = min(f.bis, letzter) if f.bis else letzter
    monate = _monate(von, bis)
    index = {m: i for i, m in enumerate(monate)}

    kategorien = {k.pk: k for k in Kategorie.objects.select_related("oberkategorie")}
    zeilen = {}
    for d in daten:
        if ebene == "hauptkategorie":
            kat = kategorien.get(d["produkt__kategorie__oberkategorie_id"] or d["produkt__kategorie_id"])
            schluessel = kat.pk if kat else None
        elif ebene == "unterkategorie":
            schluessel = d["produkt__kategorie_id"]
        else:
            schluessel = d["produkt_id"] or f"code:{d['kiotviet_code']}"
        z = zeilen.setdefault(schluessel, {"schluessel": schluessel, "werte": [Decimal(0)] * len(monate),
                                           "summe": Decimal(0), "name": d["name"], "code": ""})
        monat = d["monat"].date() if hasattr(d["monat"], "date") else d["monat"]
        if monat in index:
            z["werte"][index[monat]] += d["wert"] or 0
            z["summe"] += d["wert"] or 0

    # Namen in der Berichtssprache
    if ebene == "produkt":
        produkte = Produkt.objects.in_bulk([k for k in zeilen if isinstance(k, int)])
        for k, z in zeilen.items():
            p = produkte.get(k) if isinstance(k, int) else None
            if p:
                z["name"] = p.name(f.sprache) or z["name"]
                z["code"] = p.kiotviet_code or p.produkt_id
            elif isinstance(k, str):
                z["code"] = k.removeprefix("code:")
    else:
        for k, z in zeilen.items():
            kat = kategorien.get(k)
            if kat:
                z["name"] = kat.name(f.sprache)
                z["code"] = kat.hauptkategorie.name(f.sprache) if not kat.ist_hauptkategorie else ""
            else:
                z["name"] = _g("Ohne Kategorie")

    liste = sorted(zeilen.values(), key=lambda z: z["summe"], reverse=True)
    liste = [z for z in liste if z["summe"]]
    summen = [sum(z["werte"][i] for z in liste) for i in range(len(monate))]
    gesamt = sum(summen)
    for z in liste:
        z["anteil"] = (z["summe"] / gesamt * 100) if gesamt else 0
    return monate, liste, summen, gesamt


# ---------------------------------------------------------------------------
# Bericht 2: Top- und Flop-Produkte
# ---------------------------------------------------------------------------

TOP_NACH = [
    ("umsatz", _("Umsatz")),
    ("menge", _("Menge")),
    ("kunden", _("Kunden")),
]


def _je_produkt(f, zeitraum=None):
    qs = positionen(f, zeitraum).values("produkt_id", "kiotviet_code").annotate(
        umsatz=Sum("nettoumsatz"), menge=Sum("menge"),
        kunden=Count("beleg__kundennummer", distinct=True),
        bestellungen=Count("beleg", distinct=True), name=Max("produktname"),
    )
    ergebnis = {}
    for z in qs:
        schluessel = z["produkt_id"] or f"code:{z['kiotviet_code']}"
        e = ergebnis.setdefault(schluessel, {"umsatz": 0, "menge": 0, "kunden": 0, "bestellungen": 0,
                                             "name": z["name"], "produkt_id": z["produkt_id"],
                                             "code": z["kiotviet_code"]})
        for k in ("umsatz", "menge", "kunden", "bestellungen"):
            e[k] += z[k] or 0
    return ergebnis


def _produktangaben(zeilen, sprache):
    """Name, Code und Kategorie der Produkte in der Berichtssprache ergaenzen."""
    from .models import Produkt

    produkte = Produkt.objects.select_related("kategorie__oberkategorie").in_bulk(
        [z["produkt_id"] for z in zeilen if z["produkt_id"]]
    )
    for z in zeilen:
        p = produkte.get(z["produkt_id"])
        z["kategorie"] = ""
        if p:
            z["name"] = p.name(sprache) or z["name"]
            z["code"] = p.kiotviet_code or p.produkt_id
            if p.kategorie_id:
                k = p.kategorie
                z["kategorie"] = k.name(sprache) if k.ist_hauptkategorie else (
                    f"{k.hauptkategorie.name(sprache)} › {k.name(sprache)}")


def bericht_top_flop(f, nach="umsatz", anzahl=50):
    """Rangliste der Produkte und die staerksten Rueckgaenge.

    Ohne gewaehlten Vergleich wird fuer die Rueckgaenge die Vorperiode
    genommen. Liefert (top, rueckgaenge, vergleichszeitraum, summen).
    """
    from dataclasses import replace

    aktuell = _je_produkt(f)
    zeitraum = f.vergleichszeitraum()
    if zeitraum is None and f.von and f.bis:
        zeitraum = replace(f, vergleich="vorperiode").vergleichszeitraum()
    vorher = _je_produkt(f, zeitraum) if zeitraum else {}

    gesamt = sum(z["umsatz"] for z in aktuell.values())
    zeilen = []
    for k, z in aktuell.items():
        alt = vorher.get(k, {}).get("umsatz", 0)
        zeilen.append({**z, "anteil": (z["umsatz"] / gesamt * 100) if gesamt else 0,
                       "preis": z["umsatz"] / z["menge"] if z["menge"] else 0,
                       "vorher": alt if zeitraum else None,
                       "veraenderung": veraenderung(z["umsatz"], alt) if zeitraum else None})
    zeilen.sort(key=lambda z: z[nach], reverse=True)
    top = zeilen[:anzahl]
    for i, z in enumerate(top, start=1):
        z["rang"] = i

    rueckgaenge = []
    for k, alt in vorher.items():
        neu = aktuell.get(k, {}).get("umsatz", 0)
        if alt["umsatz"] > neu:
            rueckgaenge.append({**alt, "vorher": alt["umsatz"], "umsatz": neu,
                                "differenz": neu - alt["umsatz"],
                                "veraenderung": veraenderung(neu, alt["umsatz"])})
    rueckgaenge.sort(key=lambda z: z["differenz"])
    rueckgaenge = rueckgaenge[:25]
    _produktangaben(top + rueckgaenge, f.sprache)
    summen = {"produkte": len(aktuell), "umsatz": gesamt,
              "ohne_verkauf_jetzt": sum(1 for k in vorher if k not in aktuell)}
    return top, rueckgaenge, zeitraum, summen


# ---------------------------------------------------------------------------
# Bericht 4: Bestellhaeufigkeit
# ---------------------------------------------------------------------------

UEBERFAELLIG_FAKTOR = 1.5
UEBERFAELLIG_MIN_BESTELLTAGE = 3
INAKTIV_NACH_TAGEN = 365


def bericht_bestellhaeufigkeit(f, stichtag_bezug=None):
    """Je Kunde: Bestelltage, Abstaende, letzte Bestellung, Status.

    Mehrere Bestellungen am selben Tag zaehlen als ein Bestelltag.
    "Ueberfaellig": mindestens drei Bestelltage und seit der letzten
    Bestellung mehr als das 1,5-Fache des ueblichen Abstands vergangen.
    "Inaktiv": seit mehr als einem Jahr keine Bestellung (dann ist eine
    Erinnerung meist zu spaet; diese Kunden stehen getrennt).
    Bezugstag ist der letzte Verkauf im Datenbestand, hoechstens das Ende des
    Zeitraums: Ein Export, der ein paar Wochen alt ist, macht sonst alle
    Kunden "ueberfaellig".
    """
    from collections import defaultdict
    from dataclasses import replace

    letzter_verkauf = belege(replace(f, von=None, bis=None)).aggregate(m=Max("datum"))["m"]
    bezug = stichtag_bezug or min(
        d for d in (f.bis, timezone.localdate(), letzter_verkauf) if d is not None
    )
    daten = (
        belege(f).exclude(kundennummer="")
        .values_list("kundennummer", "kundenname", "datum", "gesamtbetrag", "versandkosten")
    )
    kunden = defaultdict(lambda: {"tage": set(), "umsatz": 0, "bestellungen": 0, "name": ""})
    for nummer, name, datum, gesamt, versand in daten:
        k = kunden[nummer]
        k["tage"].add(datum)
        k["umsatz"] += gesamt if f.versand else gesamt - versand
        k["bestellungen"] += 1
        k["name"] = name or k["name"]

    zeilen = []
    for nummer, k in kunden.items():
        tage = sorted(k["tage"])
        abstaende = [(b - a).days for a, b in zip(tage, tage[1:])]
        schnitt = sum(abstaende) / len(abstaende) if abstaende else None
        seit = (bezug - tage[-1]).days
        if seit > INAKTIV_NACH_TAGEN:
            status = "inaktiv"
        elif len(tage) == 1:
            status = "einmalig"
        elif (len(tage) >= UEBERFAELLIG_MIN_BESTELLTAGE and schnitt
              and seit > UEBERFAELLIG_FAKTOR * schnitt):
            status = "ueberfaellig"
        else:
            status = "aktiv"
        zeilen.append({
            "kundennummer": nummer, "name": k["name"], "bestellungen": k["bestellungen"],
            "bestelltage": len(tage), "umsatz": k["umsatz"], "erste": tage[0], "letzte": tage[-1],
            "schnitt_tage": schnitt, "seit": seit, "status": status,
            "faellig_seit": round(seit - schnitt) if status == "ueberfaellig" else None,
        })
    rang = {"ueberfaellig": 0, "aktiv": 1, "einmalig": 2, "inaktiv": 3}
    zeilen.sort(key=lambda z: (rang[z["status"]], -z["umsatz"]))
    summen = {s: sum(1 for z in zeilen if z["status"] == s) for s in rang}
    summen["bezug"] = bezug
    return zeilen, summen


# ---------------------------------------------------------------------------
# Bericht 5: Durchschnittlicher Bestellwert
# ---------------------------------------------------------------------------


def _median(werte):
    werte = sorted(werte)
    n = len(werte)
    if not n:
        return 0
    mitte = n // 2
    return werte[mitte] if n % 2 else (werte[mitte - 1] + werte[mitte]) / 2


def bericht_bestellwert(f):
    """Ø und Median des Bestellwerts je Monat und je Kunde (Belegebene)."""
    from collections import defaultdict

    daten = belege(f).values_list("datum", "kundennummer", "kundenname", "gesamtbetrag", "versandkosten")
    je_monat = defaultdict(list)
    je_kunde = defaultdict(lambda: {"werte": [], "name": ""})
    for datum, nummer, name, gesamt, versand in daten:
        wert = gesamt if f.versand else gesamt - versand
        je_monat[date(datum.year, datum.month, 1)].append(wert)
        k = je_kunde[nummer or "–"]
        k["werte"].append(wert)
        k["name"] = name or k["name"]

    if je_monat:
        monate = _monate(f.von or min(je_monat), min(f.bis or max(je_monat), max(je_monat)))
    else:
        monate = []
    monatszeilen = []
    for m in monate:
        w = je_monat.get(m, [])
        monatszeilen.append({"monat": m, "bestellungen": len(w), "umsatz": sum(w),
                             "schnitt": sum(w) / len(w) if w else 0, "median": _median(w),
                             "max": max(w) if w else 0})
    kundenzeilen = sorted(
        ({"kundennummer": n, "name": k["name"], "bestellungen": len(k["werte"]),
          "umsatz": sum(k["werte"]), "schnitt": sum(k["werte"]) / len(k["werte"]),
          "median": _median(k["werte"]), "max": max(k["werte"])}
         for n, k in je_kunde.items()),
        key=lambda z: z["umsatz"], reverse=True,
    )
    alle = [w for werte in je_monat.values() for w in werte]
    summen = {"bestellungen": len(alle), "umsatz": sum(alle),
              "schnitt": sum(alle) / len(alle) if alle else 0, "median": _median(alle)}
    return monatszeilen, kundenzeilen, summen


# ---------------------------------------------------------------------------
# Bericht 7: Kundenbindung
# ---------------------------------------------------------------------------

FENSTER = [(3, _("3 Monate")), (6, _("6 Monate")), (12, _("12 Monate"))]


def _monatsindex(tag):
    return tag.year * 12 + tag.month - 1


def bericht_kundenbindung(f, fenster=6):
    """Aktive, neue, wiederkehrende, reaktivierte und verlorene Kunden je Monat.

    Fuer jeden Monat m des Zeitraums:
    * neu: erster Kauf ueberhaupt in m
    * wiederkehrend: Kauf in m und auch in den `fenster` Monaten davor
    * reaktiviert: Kauf in m, frueher schon gekauft, aber nicht in den
      `fenster` Monaten davor
    * verloren: letzter Kauf genau `fenster` Monate vor m, seitdem keiner
      (der Kunde ueberschreitet in m die Inaktivitaetsgrenze)
    Die Vorgeschichte vor dem Zeitraum wird dafuer immer mitgelesen.
    Ausserdem Kohorten: aktive Kunden je Jahr nach Jahr des Erstkaufs.
    """
    from collections import defaultdict
    from dataclasses import replace

    ohne_zeitraum = replace(f, von=None, bis=f.bis)
    monate_je_kunde = defaultdict(set)
    for nummer, datum in belege(ohne_zeitraum).exclude(kundennummer="").values_list("kundennummer", "datum"):
        monate_je_kunde[nummer].add(_monatsindex(datum))
    if not monate_je_kunde:
        return [], [], []

    alle_monate = [m for s in monate_je_kunde.values() for m in s]
    start = _monatsindex(f.von) if f.von else min(alle_monate)
    ende = min(_monatsindex(f.bis), max(alle_monate)) if f.bis else max(alle_monate)
    erster = {k: min(s) for k, s in monate_je_kunde.items()}

    zeilen = []
    for m in range(start, ende + 1):
        werte = {"aktiv": 0, "neu": 0, "wiederkehrend": 0, "reaktiviert": 0, "verloren": 0}
        for kunde, s in monate_je_kunde.items():
            if m in s:
                werte["aktiv"] += 1
                if erster[kunde] == m:
                    werte["neu"] += 1
                elif any(m - i in s for i in range(1, fenster + 1)):
                    werte["wiederkehrend"] += 1
                else:
                    werte["reaktiviert"] += 1
            elif (m - fenster) in s and not any(m - i in s for i in range(0, fenster)):
                werte["verloren"] += 1
        zeilen.append({"monat": date(m // 12, m % 12 + 1, 1), **werte})

    # Kohorten nach Erstkaufjahr
    jahre = sorted({m // 12 for m in range(start, ende + 1)})
    kohorten = defaultdict(lambda: defaultdict(int))
    for kunde, s in monate_je_kunde.items():
        jahr_erst = erster[kunde] // 12
        for jahr in {m // 12 for m in s if start <= m <= ende}:
            kohorten[jahr_erst][jahr] += 1
    kohortenzeilen = [
        {"jahr": j, "werte": [kohorten[j].get(x, 0) if x >= j else None for x in jahre],
         "groesse": sum(1 for k in erster.values() if k // 12 == j)}
        for j in sorted(kohorten)
    ]
    return zeilen, kohortenzeilen, jahre


# ---------------------------------------------------------------------------
# Bericht 6: Haeufig gemeinsam gekauft
# ---------------------------------------------------------------------------

WARENKORB_EBENEN = [
    ("produkt", _("Produkt")),
    ("unterkategorie", _("Unterkategorie")),
]


def _ohne_produktfilter(f):
    from dataclasses import replace

    return replace(f, kategorie="", marke="", produkt="", preis_von=None, preis_bis=None)


def bericht_warenkorb(f, ebene="produkt", mindestanzahl=3, anzahl=100):
    """Paare, die oft in derselben Bestellung stehen.

    Je Paar: gemeinsame Bestellungen, Anteil der Bestellungen mit A, die
    auch B enthalten (und umgekehrt), und Lift. Lift > 1 heisst: Die beiden
    werden haeufiger zusammen gekauft, als es der Zufall erwarten liesse.
    Produktfilter waehlen die Paare aus, in denen mindestens ein passendes
    Produkt steht; die Bestellungen selbst werden immer vollstaendig gelesen.
    """
    from collections import Counter, defaultdict
    from itertools import combinations

    from .models import Produkt

    feld = "produkt_id" if ebene == "produkt" else "produkt__kategorie_id"
    koerbe = defaultdict(set)
    for beleg_id, schluessel in positionen(_ohne_produktfilter(f)).exclude(
        **{f"{feld}__isnull": True}
    ).values_list("beleg_id", feld):
        koerbe[beleg_id].add(schluessel)

    passend = None
    if f.produktfilter_aktiv:
        passend = set(positionen(f).exclude(**{f"{feld}__isnull": True}).values_list(feld, flat=True))

    einzeln = Counter()
    paare = Counter()
    for korb in koerbe.values():
        einzeln.update(korb)
        if len(korb) > 1:
            paare.update(combinations(sorted(korb), 2))
    n = len(koerbe)

    zeilen = []
    for (a, b), gemeinsam in paare.items():
        if gemeinsam < mindestanzahl:
            continue
        if passend is not None and a not in passend and b not in passend:
            continue
        zeilen.append({
            "a": a, "b": b, "gemeinsam": gemeinsam,
            "a_dann_b": gemeinsam / einzeln[a] * 100, "b_dann_a": gemeinsam / einzeln[b] * 100,
            "lift": gemeinsam * n / (einzeln[a] * einzeln[b]),
            "anzahl_a": einzeln[a], "anzahl_b": einzeln[b],
        })
    zeilen.sort(key=lambda z: (z["gemeinsam"], z["lift"]), reverse=True)
    gesamt_paare = len(zeilen)
    zeilen = zeilen[:anzahl]

    schluessel = {z["a"] for z in zeilen} | {z["b"] for z in zeilen}
    if ebene == "produkt":
        objekte = Produkt.objects.in_bulk(schluessel)
        name = lambda k: (objekte[k].name(f.sprache), objekte[k].kiotviet_code or objekte[k].produkt_id) if k in objekte else (str(k), "")  # noqa: E731
    else:
        objekte = Kategorie.objects.select_related("oberkategorie").in_bulk(schluessel)

        def name(k):
            kat = objekte.get(k)
            if not kat:
                return str(k), ""
            return kat.name(f.sprache), "" if kat.ist_hauptkategorie else kat.hauptkategorie.name(f.sprache)
    for z in zeilen:
        z["name_a"], z["code_a"] = name(z["a"])
        z["name_b"], z["code_b"] = name(z["b"])
    summen = {"bestellungen": n, "mehrere": sum(1 for k in koerbe.values() if len(k) > 1),
              "paare": gesamt_paare}
    return zeilen, summen


# ---------------------------------------------------------------------------
# Bericht 8: Ladenhueter
# ---------------------------------------------------------------------------

LADENHUETER_MONATE = [(3, _("3 Monate")), (6, _("6 Monate")), (12, _("12 Monate"))]


def bericht_ladenhueter(f, monate=6, mit_inaktiven=False):
    """Produkte, die frueher verkauft wurden, seit `monate` Monaten aber nicht mehr.

    Bezugstag ist der letzte Verkauf im Datenbestand (hoechstens Ende des
    Zeitraums). Gelesen wird die ganze Verkaufshistorie bis dahin; Kunden-
    und Produktfilter wirken. Standardmaessig nur aktive Produkte.
    Ausserdem: aktive Produkte ohne jeden Verkauf.
    """
    from dataclasses import replace

    from .models import Lagerort, Produkt

    historie = replace(f, von=None)
    letzter_verkauf = belege(replace(f, von=None, bis=None)).aggregate(m=Max("datum"))["m"]
    kandidaten = [d for d in (f.bis, timezone.localdate(), letzter_verkauf) if d is not None]
    bezug = min(kandidaten)
    # Grenze: gleicher Kalendertag `monate` Monate vor dem Bezugstag
    jahr, monat = bezug.year, bezug.month - monate
    while monat <= 0:
        monat += 12
        jahr -= 1
    grenze = date(jahr, monat, min(bezug.day, 28))

    je_produkt = (
        positionen(replace(historie, bis=bezug)).exclude(produkt_id__isnull=True)
        .values("produkt_id")
        .annotate(letzter=Max("beleg__datum"), umsatz=Sum("nettoumsatz"), menge=Sum("menge"),
                  verkaeufe=Count("beleg", distinct=True), kunden=Count("beleg__kundennummer", distinct=True))
    )
    alt = {z["produkt_id"]: z for z in je_produkt if z["letzter"] < grenze}
    produkte_qs = Produkt.objects.filter(pk__in=alt).select_related("kategorie__oberkategorie")
    if not mit_inaktiven:
        produkte_qs = produkte_qs.filter(aktiv=True)
    produkte_qs = produkte_qs.mit_bestand(Lagerort.standard())

    zeilen = []
    for p in produkte_qs:
        z = alt[p.pk]
        k = p.kategorie
        zeilen.append({
            "produkt": p, "name": p.name(f.sprache), "code": p.kiotviet_code or p.produkt_id,
            "kategorie": (k.name(f.sprache) if k.ist_hauptkategorie else
                          f"{k.hauptkategorie.name(f.sprache)} › {k.name(f.sprache)}") if k else "",
            "letzter": z["letzter"], "tage": (bezug - z["letzter"]).days,
            "umsatz": z["umsatz"] or 0, "menge": z["menge"] or 0, "verkaeufe": z["verkaeufe"],
            "kunden": z["kunden"], "bestand": p.bestand_summe, "aktiv": p.aktiv,
            "preis": p.verkaufspreis_vnd,
        })
    zeilen.sort(key=lambda z: (-(z["bestand"] or 0), -z["umsatz"]))

    verkaufte = {z["produkt_id"] for z in je_produkt}
    nie = Produkt.objects.filter(aktiv=True).exclude(pk__in=verkaufte)
    if f.kategorie:
        nie = nie.filter(Q(kategorie__code=f.kategorie) | Q(kategorie__oberkategorie__code=f.kategorie))
    summen = {"bezug": bezug, "grenze": grenze, "anzahl": len(zeilen),
              "mit_bestand": sum(1 for z in zeilen if z["bestand"]), "nie_verkauft": nie.count()}
    return zeilen, summen


# ---------------------------------------------------------------------------
# Bericht 9: Produktmargen und Preisentwicklung
# ---------------------------------------------------------------------------


def bericht_preise(f, anzahl=100):
    """Je Produkt: Absatz, Ø/min/max Verkaufspreis, Preisveraenderung vom
    ersten zum letzten Verkaufsmonat im Zeitraum, aktueller Listenpreis und
    Marge mit geschaetztem EK. Nur Positionen mit Preis > 0."""
    from collections import defaultdict

    from django.db.models.functions import TruncMonth

    from .models import Produkt

    qs = positionen(f).filter(verkaufspreis__gt=0).exclude(produkt_id__isnull=True)
    basis = {z["produkt_id"]: z for z in qs.values("produkt_id").annotate(
        umsatz=Sum("nettoumsatz"), menge=Sum("menge"), min=Min("verkaufspreis"),
        max=Max("verkaufspreis"), kunden=Count("beleg__kundennummer", distinct=True),
    )}
    top = sorted(basis.values(), key=lambda z: z["umsatz"] or 0, reverse=True)[:anzahl]
    ids = [z["produkt_id"] for z in top]
    monatlich = defaultdict(dict)
    for z in qs.filter(produkt_id__in=ids).annotate(m=TruncMonth("beleg__datum")).values(
        "produkt_id", "m").annotate(umsatz=Sum("nettoumsatz"), menge=Sum("menge")):
        if z["menge"]:
            monatlich[z["produkt_id"]][z["m"]] = z["umsatz"] / z["menge"]
    ek = _ek_je_produkt(ids)
    produkte = Produkt.objects.in_bulk(ids)
    zeilen = []
    for z in top:
        p = produkte[z["produkt_id"]]
        reihe = [monatlich[p.pk][m] for m in sorted(monatlich[p.pk])]
        schnitt = z["umsatz"] / z["menge"] if z["menge"] else 0
        zeilen.append({
            "produkt_id": p.pk, "name": p.name(f.sprache), "code": p.kiotviet_code or p.produkt_id,
            "menge": z["menge"], "umsatz": z["umsatz"], "kunden": z["kunden"], "schnitt": schnitt,
            "min": z["min"], "max": z["max"],
            "erster": reihe[0] if reihe else None, "letzter": reihe[-1] if reihe else None,
            "preis_veraenderung": veraenderung(reihe[-1], reihe[0]) if len(reihe) > 1 else None,
            "listenpreis": p.verkaufspreis_vnd, "ek": ek.get(p.pk),
            "marge": ((schnitt - ek[p.pk]) / schnitt * 100) if p.pk in ek and schnitt else None,
        })
    return zeilen, {"produkte": len(basis), "mit_ek": sum(1 for z in zeilen if z["ek"])}


def preisverlauf_produkt(f, produkt):
    """Fuer ein Produkt: Ø/min/max Verkaufspreis je Monat und Preise je Kunde."""
    from django.db.models.functions import TruncMonth

    qs = positionen(_ohne_produktfilter(f)).filter(produkt=produkt, verkaufspreis__gt=0)
    monate = []
    for z in qs.annotate(m=TruncMonth("beleg__datum")).values("m").annotate(
        umsatz=Sum("nettoumsatz"), menge=Sum("menge"), min=Min("verkaufspreis"), max=Max("verkaufspreis"),
    ).order_by("m"):
        monat = z["m"].date() if hasattr(z["m"], "date") else z["m"]
        monate.append({"monat": monat, "menge": z["menge"], "schnitt": z["umsatz"] / z["menge"] if z["menge"] else 0,
                       "min": z["min"], "max": z["max"]})
    kunden = list(qs.values("beleg__kundennummer").annotate(
        name=Max("beleg__kundenname"), menge=Sum("menge"), umsatz=Sum("nettoumsatz"),
        min=Min("verkaufspreis"), max=Max("verkaufspreis"), letzter=Max("beleg__datum"),
    ).order_by("-umsatz"))
    for k in kunden:
        k["schnitt"] = k["umsatz"] / k["menge"] if k["menge"] else 0
    return monate, kunden

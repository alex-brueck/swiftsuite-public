"""Kundenkonten (Roadmap E9e).

Jeder Kunde hat ein Zahlungskonto. Der Saldo ist kein Feld, sondern wird aus
den Bewegungen berechnet, genau wie der Lagerbestand:

* Rechnungen erhoehen die Forderung,
* Zahlungseingaenge senken sie,
* Saldenkorrekturen wirken in beide Richtungen.

Vorzeichen: Ein positiver Saldo heisst, der Kunde schuldet uns Geld; ein
negativer ist ein Guthaben des Kunden. Salden werden je Waehrung getrennt
gefuehrt und nie umgerechnet. Die importierte KiotViet-Historie zaehlt nicht.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from django.db.models import Sum
from django.urls import reverse
from django.utils import translation
from django.utils.translation import gettext as _g
from django.utils.translation import gettext_lazy as _

from .constants import CENT
from .models import Firma, Kunde, Rechnung, Saldenkorrektur, Zahlung, heute

NULL = Decimal("0.00")

AUSWAHL = [
    ("bewegt", _("Konten mit Bewegungen")),
    ("offen", _("Offene Forderungen")),
    ("ueberfaellig", _("Überfällig")),
    ("guthaben", _("Guthaben")),
    ("alle", _("Alle Kunden")),
]


@dataclass
class Bewegung:
    """Eine Zeile im Kontoauszug. betrag ist positiv, wenn die Forderung steigt."""

    datum: date
    art: str
    beleg: str
    betrag: Decimal
    text: str = ""
    url: str = ""
    faellig: date | None = None
    ueberfaellig: bool = False
    saldo: Decimal = NULL

    ARTEN = {
        "rechnung": _("Rechnung"),
        "zahlung": _("Zahlungseingang"),
        "korrektur": _("Saldenkorrektur"),
    }

    @property
    def art_anzeige(self):
        return self.ARTEN[self.art]


@dataclass
class Konto:
    """Stand eines Kundenkontos in einer Waehrung."""

    kunde: Kunde
    waehrung: str
    zahlungsziel: int
    saldo: Decimal = NULL
    ueberfaellig: Decimal = NULL
    naechste_faelligkeit: date | None = None
    letzte_bewegung: date | None = None
    bewegungen: list = field(default_factory=list)

    def buchen(self, betrag, datum):
        self.saldo += betrag
        if self.letzte_bewegung is None or datum > self.letzte_bewegung:
            self.letzte_bewegung = datum

    def offene_rechnung(self, faellig, offen):
        if faellig < heute():
            self.ueberfaellig += offen
        elif self.naechste_faelligkeit is None or faellig < self.naechste_faelligkeit:
            self.naechste_faelligkeit = faellig


def _betrag(wert):
    # SQLite liefert Summen als Gleitkommazahl zurueck.
    return Decimal(wert or 0).quantize(CENT)


def zahlungsziel(kunde, firma=None):
    """Standard-Zahlungsziel wie bei der Rechnungsstellung (services.py)."""
    return kunde.zahlungsziel_tage or (firma or Firma.laden()).standard_zahlungsziel_tage


def saldo(kunde, waehrung):
    """Aktueller Saldo eines Kunden in einer Waehrung."""
    def summe(qs, feld):
        return _betrag(qs.aggregate(s=Sum(feld))["s"])

    return (
        summe(Rechnung.objects.filter(kunde=kunde, waehrung=waehrung), "gesamtbetrag")
        - summe(Zahlung.objects.filter(rechnung__kunde=kunde, rechnung__waehrung=waehrung), "betrag")
        + summe(Saldenkorrektur.objects.filter(kunde=kunde, waehrung=waehrung), "betrag")
    )


def auszuege(kunde):
    """Kontoauszuege des Kunden, einer je Waehrung mit Bewegungen.

    Ohne Bewegungen gibt es einen leeren Auszug in der Zahlungswaehrung.
    """
    firma = Firma.laden()
    konten = {}

    def konto(waehrung):
        if waehrung not in konten:
            konten[waehrung] = Konto(kunde, waehrung, zahlungsziel(kunde, firma))
        return konten[waehrung]

    for r in Rechnung.objects.filter(kunde=kunde).annotate(bezahlt=Sum("zahlungen__betrag")):
        k = konto(r.waehrung)
        offen = r.gesamtbetrag - _betrag(r.bezahlt)
        faellig = r.faelligkeitsdatum
        if offen > 0:
            k.offene_rechnung(faellig, offen)
        k.bewegungen.append(Bewegung(
            r.rechnungsdatum, "rechnung", r.rechnung_nr, r.gesamtbetrag,
            url=reverse("erp:rechnung_detail", args=[r.pk]), faellig=faellig,
            ueberfaellig=offen > 0 and faellig < heute(),
        ))
    for z in Zahlung.objects.filter(rechnung__kunde=kunde).select_related("rechnung"):
        konto(z.rechnung.waehrung).bewegungen.append(Bewegung(
            z.datum, "zahlung", z.rechnung.rechnung_nr, -z.betrag, text=z.notiz,
            url=reverse("erp:rechnung_detail", args=[z.rechnung_id]),
        ))
    for s in Saldenkorrektur.objects.filter(kunde=kunde):
        konto(s.waehrung).bewegungen.append(Bewegung(
            s.datum, "korrektur", "", s.betrag, text=s.begruendung,
        ))
    if not konten:
        konto(kunde.zahlungswaehrung)

    # Am selben Tag steht die Rechnung vor der Zahlung. sort() ist stabil,
    # gleichartige Bewegungen bleiben also in der Reihenfolge der Abfrage.
    rang = {"rechnung": 0, "korrektur": 1, "zahlung": 2}
    for k in konten.values():
        k.bewegungen.sort(key=lambda b: (b.datum, rang[b.art]))
        for b in k.bewegungen:
            k.buchen(b.betrag, b.datum)
            b.saldo = k.saldo
    return sorted(konten.values(), key=lambda k: (k.waehrung != kunde.zahlungswaehrung, k.waehrung))


def uebersicht():
    """Alle Kunden mit ihren Kontostaenden, ohne Einzelabfrage je Kunde."""
    firma = Firma.laden()
    kunden = {k.pk: k for k in Kunde.objects.all()}
    konten = {}

    def konto(kunde_id, waehrung):
        schluessel = (kunde_id, waehrung)
        if schluessel not in konten:
            kunde = kunden[kunde_id]
            konten[schluessel] = Konto(kunde, waehrung, zahlungsziel(kunde, firma))
        return konten[schluessel]

    for r in Rechnung.objects.annotate(bezahlt=Sum("zahlungen__betrag")):
        k = konto(r.kunde_id, r.waehrung)
        k.buchen(r.gesamtbetrag, r.rechnungsdatum)
        offen = r.gesamtbetrag - _betrag(r.bezahlt)
        if offen > 0:
            k.offene_rechnung(r.faelligkeitsdatum, offen)
    for kunde_id, waehrung, datum, betrag in Zahlung.objects.values_list(
        "rechnung__kunde", "rechnung__waehrung", "datum", "betrag"
    ):
        konto(kunde_id, waehrung).buchen(-betrag, datum)
    for s in Saldenkorrektur.objects.all():
        konto(s.kunde_id, s.waehrung).buchen(s.betrag, s.datum)

    mit_konto = {kunde_id for kunde_id, _w in konten}
    for kunde in kunden.values():
        if kunde.pk not in mit_konto:
            konto(kunde.pk, kunde.zahlungswaehrung)
    return sorted(konten.values(), key=lambda k: (-k.saldo, k.kunde.name_firma.casefold()))


def summen(konten):
    """Offene Forderungen, Ueberfaelliges und Guthaben je Waehrung."""
    ergebnis = {}
    for k in konten:
        if k.letzte_bewegung is None:
            continue
        s = ergebnis.setdefault(
            k.waehrung, {"waehrung": k.waehrung, "offen": NULL, "ueberfaellig": NULL, "guthaben": NULL}
        )
        s["offen"] += max(k.saldo, NULL)
        s["guthaben"] += max(-k.saldo, NULL)
        s["ueberfaellig"] += k.ueberfaellig
    return sorted(ergebnis.values(), key=lambda s: s["waehrung"], reverse=True)


def filtern(konten, auswahl, suche=""):
    bedingung = {
        "offen": lambda k: k.saldo > 0,
        "ueberfaellig": lambda k: k.ueberfaellig > 0,
        "guthaben": lambda k: k.saldo < 0,
        "alle": lambda k: True,
    }.get(auswahl, lambda k: k.letzte_bewegung is not None)
    gesucht = suche.casefold()
    return [
        k for k in konten
        if bedingung(k)
        and gesucht in f"{k.kunde.kundennummer} {k.kunde.name_firma}".casefold()
    ]


class _Kopf:
    """Kopfangaben fuer berichte.excel_antwort."""

    def __init__(self, sprache, text):
        self.sprache, self._text = sprache, text

    def beschreibung(self):
        return self._text


def auszug_excel(kunde, konten):
    """Kontoauszug als Excel-Datei in der Oberflaechensprache."""
    from .berichte import excel_antwort

    geld = "geld2" if any(k.waehrung != "VND" for k in konten) else "geld"
    spalten = [
        (_g("Datum"), "datum"), (_g("Vorgang"), "text"), (_g("Beleg"), "text"),
        (_g("Notiz"), "text"), (_g("Fällig am"), "datum"), (_g("Währung"), "text"),
        (_g("Betrag"), geld), (_g("Saldo"), geld),
    ]
    zeilen = [
        [b.datum, str(b.art_anzeige), b.beleg, b.text, b.faellig, k.waehrung, b.betrag, b.saldo]
        for k in konten for b in k.bewegungen
    ]
    text = f"{kunde} · " + _g("Positiver Saldo: Forderung. Negativer Saldo: Guthaben des Kunden.")
    return excel_antwort(
        _g("Kontoauszug"), _Kopf(translation.get_language() or "de", text), spalten, zeilen,
        f"kontoauszug-{kunde.kundennummer}",
    )

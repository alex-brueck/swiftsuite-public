"""Datenmodell von Swiftsuite.

Grundregeln, die aus der Spezifikation und der Stammdaten-Vorlage kommen:

* Der Bestand ist KEIN Feld, sondern die Summe der Lagerbewegungen.
* Eine Lieferung bucht den Bestand erst bei der verbindlichen Freigabe ab,
  und das genau einmal (siehe services.lieferung_freigeben).
* Eine Rechnung schreibt Preise, Mengen und den Wechselkurs fest. Spaeter
  geaenderte Produktpreise oder Kurse veraendern einen fertigen Beleg nicht.
* Adressen werden beim Anlegen des Belegs kopiert, damit ein spaeter
  umgezogener Kunde alte Belege nicht veraendert.
"""

from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import F, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils import translation
from django.utils.translation import gettext_lazy as _

from .constants import (
    BEWEGUNGSTYPEN,
    CENT,
    EINHEITEN,
    HERKUNFT,
    KUNDENTYPEN,
    KURSQUELLEN,
    LAGERSTATUS,
    SPRACHEN,
    UEBERSETZUNGSSTATUS,
    WAEHRUNGEN,
    mehrsprachig,
)


def heute():
    """Heutiges Datum in der konfigurierten Zeitzone."""
    return timezone.localdate()


# ---------------------------------------------------------------------------
# Belegnummern
# ---------------------------------------------------------------------------


class Nummernkreis(models.Model):
    """Fortlaufende Zaehler je Belegart und Jahr, z. B. LS-2026-0001."""

    schluessel = models.CharField(_("Schlüssel"), max_length=10)
    jahr = models.IntegerField(_("Jahr"))
    letzter_wert = models.IntegerField(_("Letzter Wert"), default=0)

    class Meta:
        verbose_name = _("Nummernkreis")
        verbose_name_plural = _("Nummernkreise")
        constraints = [
            models.UniqueConstraint(
                fields=["schluessel", "jahr"], name="erp_nummernkreis_einmalig"
            )
        ]

    def __str__(self):
        return f"{self.schluessel}-{self.jahr}: {self.letzter_wert}"


def naechste_belegnummer(schluessel, jahr=None, breite=4):
    """Liefert die naechste Belegnummer, z. B. "RE-2026-0007".

    Der Zaehler wird mit einem F-Ausdruck direkt in der Datenbank erhoeht.
    Dadurch kann dieselbe Nummer nicht zweimal herauskommen, auch wenn der
    Aufruf doppelt passiert. Innerhalb einer Transaktion aufrufen.
    """
    if jahr is None:
        jahr = heute().year
    kreis, _ = Nummernkreis.objects.get_or_create(schluessel=schluessel, jahr=jahr)
    Nummernkreis.objects.filter(pk=kreis.pk).update(letzter_wert=F("letzter_wert") + 1)
    kreis.refresh_from_db(fields=["letzter_wert"])
    return f"{schluessel}-{jahr}-{kreis.letzter_wert:0{breite}d}"


def naechste_produktnummer():
    """Naechste freie eigene Produktnummer, z. B. "P00042".

    Produkte aus KiotViet behalten ihren KiotViet-Code als Produkt-ID.
    Alle anderen Produkte (manuell oder aus einem Shop angelegt) bekommen
    eine eigene fortlaufende Nummer. Der Zaehler laeuft ueber alle Jahre
    (jahr=0). Ist eine Nummer schon vergeben, etwa durch einen Import,
    wird die naechste genommen.
    """
    while True:
        kreis, _ = Nummernkreis.objects.get_or_create(schluessel="P", jahr=0)
        Nummernkreis.objects.filter(pk=kreis.pk).update(letzter_wert=F("letzter_wert") + 1)
        kreis.refresh_from_db(fields=["letzter_wert"])
        nummer = f"P{kreis.letzter_wert:05d}"
        if not Produkt.objects.filter(Q(produkt_id=nummer) | Q(sku_intern=nummer)).exists():
            return nummer


# ---------------------------------------------------------------------------
# Stammdaten
# ---------------------------------------------------------------------------


class Firma(models.Model):
    """Eigene Firmendaten und Standardwerte. Es gibt genau einen Datensatz."""

    name = models.CharField(_("Firmenname"), max_length=200, default="[FIRMENNAME]")
    adresszeile_1 = models.CharField(_("Adresszeile 1"), max_length=200, blank=True)
    adresszeile_2 = models.CharField(_("Adresszeile 2"), max_length=200, blank=True)
    plz = models.CharField(_("PLZ"), max_length=20, blank=True)
    stadt = models.CharField(_("Stadt"), max_length=100, blank=True)
    bundesland = models.CharField(_("Bundesland / Provinz"), max_length=100, blank=True)
    land = models.CharField(_("Land"), max_length=100, default="Deutschland")
    ust_id = models.CharField(_("USt-ID"), max_length=50, blank=True)
    email = models.EmailField(_("E-Mail"), blank=True)
    telefon = models.CharField(_("Telefon"), max_length=50, blank=True)
    bankhinweis = models.TextField(
        _("Bankverbindung / Zahlungshinweis"), blank=True,
        help_text=_("Erscheint im Fussbereich der Rechnung."),
    )

    standard_dokumentsprache = models.CharField(
        _("Standard-Dokumentensprache"), max_length=2, choices=SPRACHEN, default="vi"
    )
    standard_waehrung = models.CharField(
        _("Standard-Rechnungswährung"), max_length=3, choices=WAEHRUNGEN, default="VND"
    )
    standard_zahlungsziel_tage = models.PositiveIntegerField(
        _("Standard-Zahlungsziel (Tage)"), default=14
    )

    ust_ausweisen = models.BooleanField(
        _("Umsatzsteuer auf Rechnungen ausweisen"), default=False,
        help_text=_(
            "Reine Darstellungs- und Berechnungsoption. Sie ist keine Aussage "
            "darüber, ob Umsatzsteuer rechtlich geschuldet ist. Steuersatz und "
            "Pflichtangaben vor dem Produktivbetrieb fachlich klären."
        ),
    )
    ust_satz_prozent = models.DecimalField(
        _("Steuersatz in Prozent"), max_digits=5, decimal_places=2, default=Decimal("0.00")
    )
    steuerhinweis = models.TextField(
        _("Steuerlicher Pflichthinweis auf der Rechnung"), blank=True
    )
    berichte_stichtag = models.DateField(
        _("Berichte: Stichtag KiotViet → Swiftsuite"), null=True, blank=True,
        help_text=_(
            "Bei der Datenbasis „beide“ zählen Verkäufe vor diesem Tag aus KiotViet, "
            "ab diesem Tag aus Swiftsuite. Leer: Datum der ersten Swiftsuite-Rechnung."
        ),
    )

    class Meta:
        verbose_name = _("Firmendaten")
        verbose_name_plural = _("Firmendaten")

    def __str__(self):
        return self.name

    @classmethod
    def laden(cls):
        """Holt den einen Firmendatensatz und legt ihn beim ersten Mal an."""
        firma = cls.objects.order_by("pk").first()
        if firma is None:
            firma = cls.objects.create()
        return firma

    def adresszeilen(self):
        teile = [self.adresszeile_1, self.adresszeile_2]
        ort = " ".join(x for x in [self.plz, self.stadt] if x)
        teile.extend([ort, self.land])
        return [t for t in teile if t]


class Lagerort(models.Model):
    lager_id = models.CharField(_("Lager-ID"), max_length=20, unique=True)
    name = models.CharField(_("Lagername"), max_length=100)
    land = models.CharField(_("Land"), max_length=100, blank=True)
    adresse = models.TextField(_("Adresse"), blank=True)
    status = models.CharField(
        _("Lagerstatus"), max_length=10, choices=LAGERSTATUS, default="aktiv"
    )
    ist_standard_ausgang = models.BooleanField(
        _("Standard-Ausgangslager"), default=False,
        help_text=_("Aus diesem Lager werden Lieferungen vorbelegt."),
    )
    notizen = models.TextField(_("Notizen"), blank=True)

    class Meta:
        verbose_name = _("Lagerort")
        verbose_name_plural = _("Lagerorte")
        ordering = ["lager_id"]

    def __str__(self):
        return f"{self.lager_id} · {self.name}"

    @classmethod
    def standard(cls):
        return (
            cls.objects.filter(ist_standard_ausgang=True, status="aktiv").first()
            or cls.objects.filter(status="aktiv").order_by("lager_id").first()
        )


class Kategorie(models.Model):
    """Produktkategorie mit zwei Ebenen: Hauptkategorie und Unterkategorie.

    Eine Hauptkategorie hat keine Oberkategorie. Eine Unterkategorie verweist
    auf ihre Hauptkategorie. Die Namen stehen in drei Sprachen am Datensatz,
    damit Listen, Filter und Auswertungen in jeder Sprache funktionieren.
    Der Code ist sprachunabhaengig und wird nicht geaendert.
    """

    code = models.SlugField(_("Code"), max_length=40, unique=True)
    oberkategorie = models.ForeignKey(
        "self", verbose_name=_("Hauptkategorie"), null=True, blank=True,
        on_delete=models.PROTECT, related_name="unterkategorien",
        help_text=_("Leer lassen, wenn dies selbst eine Hauptkategorie ist."),
    )
    name_de = models.CharField(_("Name (Deutsch)"), max_length=100)
    name_en = models.CharField(_("Name (English)"), max_length=100, blank=True)
    name_vi = models.CharField(_("Name (Tiếng Việt)"), max_length=100, blank=True)
    reihenfolge = models.PositiveIntegerField(_("Reihenfolge"), default=0)
    aktiv = models.BooleanField(_("Aktiv"), default=True)

    class Meta:
        verbose_name = _("Kategorie")
        verbose_name_plural = _("Kategorien")
        ordering = ["reihenfolge", "name_de"]

    def __str__(self):
        if self.oberkategorie_id:
            return f"{self.oberkategorie.name()} › {self.name()}"
        return self.name()

    def name(self, sprache=None):
        """Name in der gewuenschten Sprache, ohne Angabe in der aktiven
        Oberflaechensprache. Rueckfall auf Deutsch."""
        if sprache is None:
            sprache = translation.get_language() or "de"
        return mehrsprachig(
            {"de": self.name_de, "en": self.name_en, "vi": self.name_vi},
            sprache[:2],
        ) or self.code

    @property
    def ist_hauptkategorie(self):
        return self.oberkategorie_id is None

    @property
    def hauptkategorie(self):
        return self if self.oberkategorie_id is None else self.oberkategorie

    @classmethod
    def baum(cls):
        """Aktive Hauptkategorien mit ihren aktiven Unterkategorien,
        z. B. fuer Auswahllisten mit Gruppen."""
        haupt = list(
            cls.objects.filter(oberkategorie__isnull=True, aktiv=True)
            .prefetch_related("unterkategorien")
        )
        return [
            (h, [u for u in h.unterkategorien.all() if u.aktiv]) for h in haupt
        ]


class ProduktQuerySet(models.QuerySet):
    def mit_bestand(self, lager=None):
        """Haengt die Spalte bestand_summe an, damit Listen ohne viele
        Einzelabfragen auskommen."""
        filter_ = Q(bewegungen__lager=lager) if lager is not None else Q()
        return self.annotate(
            bestand_summe=Coalesce(
                Sum("bewegungen__menge", filter=filter_), Value(0)
            )
        )


class Produkt(models.Model):
    produkt_id = models.CharField(
        _("Produkt-ID"), max_length=20, unique=True, blank=True,
        help_text=_("Leer lassen: Swiftsuite vergibt eine eigene Nummer (P00001 …). "
                    "Produkte aus KiotViet behalten ihren KiotViet-Code."),
    )
    sku_intern = models.CharField(
        _("Interne SKU"), max_length=40, unique=True, blank=True,
        help_text=_("Leer lassen: wird wie die Produkt-ID gesetzt."),
    )
    sku_lieferant = models.CharField(_("SKU des Lieferanten"), max_length=40, blank=True)

    name_de = models.CharField(_("Name (Deutsch)"), max_length=200)
    name_en = models.CharField(_("Name (English)"), max_length=200, blank=True)
    name_vi = models.CharField(_("Name (Tiếng Việt)"), max_length=200, blank=True)
    beschreibung_de = models.TextField(_("Beschreibung (Deutsch)"), blank=True)
    beschreibung_en = models.TextField(_("Beschreibung (English)"), blank=True)
    beschreibung_vi = models.TextField(_("Beschreibung (Tiếng Việt)"), blank=True)

    kategorie = models.ForeignKey(
        Kategorie, verbose_name=_("Kategorie"), null=True, blank=True,
        on_delete=models.PROTECT, related_name="produkte",
        help_text=_("Möglichst eine Unterkategorie wählen."),
    )
    lieferant_name = models.CharField(_("Lieferant"), max_length=200, blank=True)
    einheit = models.CharField(
        _("Einheit"), max_length=20, choices=EINHEITEN, default="stueck"
    )

    einkaufspreis_eur = models.DecimalField(
        _("Einkaufspreis EUR"), max_digits=12, decimal_places=2, default=Decimal("0.00")
    )
    verkaufspreis_vnd = models.DecimalField(
        _("Verkaufspreis VND"), max_digits=14, decimal_places=2, default=Decimal("0.00"),
        help_text=_("Verbindlicher Verkaufspreis. Der EUR-Wert ist nur Referenz."),
    )
    referenzpreis_eur = models.DecimalField(
        _("Referenzpreis EUR"), max_digits=12, decimal_places=2, null=True, blank=True
    )
    wechselkurs_referenz = models.DecimalField(
        _("Referenzkurs EUR → VND"), max_digits=14, decimal_places=4, null=True, blank=True
    )

    mindestbestand = models.IntegerField(_("Mindestbestand"), default=0)
    nettogewicht_kg = models.DecimalField(
        _("Nettogewicht (kg)"), max_digits=9, decimal_places=3, null=True, blank=True
    )
    bruttogewicht_kg = models.DecimalField(
        _("Bruttogewicht (kg)"), max_digits=9, decimal_places=3, null=True, blank=True
    )
    verpackungsinfo = models.CharField(_("Verpackungsinfo"), max_length=200, blank=True)
    ursprungsland = models.CharField(_("Ursprungsland"), max_length=100, blank=True)

    aktiv = models.BooleanField(_("Aktiv"), default=True)
    notizen = models.TextField(_("Notizen"), blank=True)

    # Herkunft und Abgleich mit KiotViet (Roadmap E1)
    marke = models.CharField(_("Marke"), max_length=100, blank=True)
    herkunft = models.CharField(
        _("Herkunft"), max_length=10, choices=HERKUNFT, default="manuell"
    )
    kiotviet_code = models.CharField(
        _("KiotViet-Code"), max_length=40, unique=True, null=True, blank=True,
        help_text=_("Schlüssel für den wiederholten Abgleich mit KiotViet."),
    )
    kiotviet_angelegt_am = models.DateTimeField(
        _("Angelegt in KiotViet"), null=True, blank=True
    )
    haendler = models.CharField(_("Händler"), max_length=100, blank=True)
    quell_url = models.URLField(_("Quell-URL"), max_length=500, blank=True)

    # Zustand der Sprachfassungen. Ein Import ueberschreibt nur "maschinell".
    uebersetzung_de = models.CharField(
        _("Übersetzungsstatus DE"), max_length=10, choices=UEBERSETZUNGSSTATUS,
        default="manuell",
    )
    uebersetzung_en = models.CharField(
        _("Übersetzungsstatus EN"), max_length=10, choices=UEBERSETZUNGSSTATUS,
        default="manuell",
    )
    uebersetzung_vi = models.CharField(
        _("Übersetzungsstatus VI"), max_length=10, choices=UEBERSETZUNGSSTATUS,
        default="manuell",
    )

    objects = ProduktQuerySet.as_manager()

    class Meta:
        verbose_name = _("Produkt")
        verbose_name_plural = _("Produkte")
        ordering = ["name_de"]

    def __str__(self):
        return f"{self.sku_intern} · {self.name_de}"

    def save(self, *args, **kwargs):
        if not self.produkt_id:
            self.produkt_id = naechste_produktnummer()
        if not self.sku_intern:
            self.sku_intern = self.produkt_id
        super().save(*args, **kwargs)

    def einkaufspreis_in_vnd(self, kurs):
        """Einkaufspreis umgerechnet in VND, auf ganze Dong gerundet.

        kurs ist ein Wechselkurs EUR -> VND (Modell Wechselkurs). Der Wert
        wird nur angezeigt und nicht gespeichert, damit er dem aktuellen
        Kurs folgt. In Belegen bleibt der Kurs wie bisher festgeschrieben.
        """
        if kurs is None or not self.einkaufspreis_eur:
            return None
        if (kurs.basiswaehrung, kurs.zielwaehrung) != ("EUR", "VND"):
            return None
        return (self.einkaufspreis_eur * kurs.kurs).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )

    def name(self, sprache="de"):
        """Produktname in der gewuenschten Sprache, mit Rueckfall auf Deutsch."""
        return mehrsprachig(
            {"de": self.name_de, "en": self.name_en, "vi": self.name_vi}, sprache
        ) or self.sku_intern

    def beschreibung(self, sprache="de"):
        """Produktbeschreibung in der gewuenschten Sprache."""
        return mehrsprachig(
            {
                "de": self.beschreibung_de,
                "en": self.beschreibung_en,
                "vi": self.beschreibung_vi,
            },
            sprache,
        )

    def bestand(self, lager=None):
        """Bestand als Summe aller Lagerbewegungen."""
        bewegungen = self.bewegungen.all()
        if lager is not None:
            bewegungen = bewegungen.filter(lager=lager)
        return bewegungen.aggregate(summe=Sum("menge"))["summe"] or 0

    @property
    def bestand_gesamt(self):
        """Bestand aus der Liste (annotiert) oder notfalls frisch berechnet."""
        if hasattr(self, "bestand_summe"):
            return self.bestand_summe
        return self.bestand()

    def unter_mindestbestand(self, lager=None):
        return self.bestand(lager) < self.mindestbestand


class KiotVietCode(models.Model):
    """Zuordnung aller Artikelcodes aus KiotViet.

    Beim Bereinigen des KiotViet-Bestands wurden doppelte Artikel
    zusammengefuehrt und alte Artikel (vor 2023) weggelassen. Diese Tabelle
    haelt fuer jeden alten Code fest, was aus ihm geworden ist. Ein
    spaeterer Import aus KiotViet nutzt sie, damit zusammengefuehrte oder
    geloeschte Artikel nicht wieder als neue Produkte erscheinen.
    """

    class Status(models.TextChoices):
        FUEHREND = "fuehrend", _("führend")
        ZUSAMMENGEFUEHRT = "zusammengefuehrt", _("zusammengeführt")
        GELOESCHT = "geloescht", _("gelöscht (vor 2023)")

    code = models.CharField(_("KiotViet-Code"), max_length=40, unique=True)
    fuehrender_code = models.CharField(_("Führender Code"), max_length=40, db_index=True)
    status = models.CharField(_("Status"), max_length=20, choices=Status.choices)
    name_vi = models.CharField(_("Name (Tiếng Việt)"), max_length=300, blank=True)
    verkaufspreis_vnd = models.DecimalField(
        _("Verkaufspreis VND"), max_digits=14, decimal_places=2, null=True, blank=True
    )
    angelegt_am = models.DateTimeField(_("Angelegt in KiotViet"), null=True, blank=True)

    class Meta:
        verbose_name = _("KiotViet-Code")
        verbose_name_plural = _("KiotViet-Codes")
        ordering = ["code"]

    def __str__(self):
        if self.code == self.fuehrender_code:
            return f"{self.code} ({self.get_status_display()})"
        return f"{self.code} → {self.fuehrender_code} ({self.get_status_display()})"

    @classmethod
    def ziel_fuer(cls, code):
        """Liefert (Status, fuehrender Code) fuer einen KiotViet-Code oder
        (None, code), wenn der Code noch unbekannt ist."""
        eintrag = cls.objects.filter(code=code).first()
        if eintrag is None:
            return None, code
        return eintrag.status, eintrag.fuehrender_code


# Bestellarten einer Lieferung. Die Werte stehen hier, weil schon der Kunde
# (Standard-Bestellart) sie braucht; Lieferung.Art verwendet dieselben Werte.
BESTELLART_LAGER = "lager"
BESTELLART_KUNDENBEZOGEN = "kundenbezogen"


class Kunde(models.Model):
    kunden_id = models.CharField(_("Kunden-ID"), max_length=20, unique=True)
    kundennummer = models.CharField(_("Kundennummer"), max_length=20, unique=True)
    kundentyp = models.CharField(
        _("Kundentyp"), max_length=20, choices=KUNDENTYPEN, default="unternehmen"
    )
    name_firma = models.CharField(_("Name / Firma"), max_length=200)
    kontaktperson = models.CharField(_("Kontaktperson"), max_length=200, blank=True)
    steuer_id = models.CharField(_("Steuer-ID"), max_length=50, blank=True)

    rechnung_strasse = models.CharField(_("Rechnung: Straße"), max_length=200, blank=True)
    rechnung_plz = models.CharField(_("Rechnung: PLZ"), max_length=20, blank=True)
    rechnung_stadt = models.CharField(_("Rechnung: Stadt"), max_length=100, blank=True)
    rechnung_provinz = models.CharField(_("Rechnung: Provinz"), max_length=100, blank=True)
    rechnung_land = models.CharField(_("Rechnung: Land"), max_length=100, default="Vietnam")

    liefer_strasse = models.CharField(_("Lieferung: Straße"), max_length=200, blank=True)
    liefer_plz = models.CharField(_("Lieferung: PLZ"), max_length=20, blank=True)
    liefer_stadt = models.CharField(_("Lieferung: Stadt"), max_length=100, blank=True)
    liefer_provinz = models.CharField(_("Lieferung: Provinz"), max_length=100, blank=True)
    liefer_land = models.CharField(_("Lieferung: Land"), max_length=100, default="Vietnam")

    email = models.EmailField(_("E-Mail"), blank=True)
    telefon = models.CharField(_("Telefon"), max_length=50, blank=True)

    zahlungswaehrung = models.CharField(
        _("Zahlungswährung"), max_length=3, choices=WAEHRUNGEN, default="VND"
    )
    zahlungsziel_tage = models.PositiveIntegerField(_("Zahlungsziel (Tage)"), default=14)
    dokumentensprache = models.CharField(
        _("Dokumentensprache"), max_length=2, choices=SPRACHEN, default="vi"
    )
    standard_bestellart = models.CharField(
        _("Standard-Bestellart"),
        max_length=20,
        choices=[
            (BESTELLART_LAGER, _("Lagerware")),
            (BESTELLART_KUNDENBEZOGEN, _("Kundenbezogene Beschaffung")),
        ],
        default=BESTELLART_LAGER,
        help_text=_(
            "Wird bei einer neuen Bestellung mit der Kundenauswahl vorausgewählt "
            "und bleibt änderbar."
        ),
    )
    aktiv = models.BooleanField(_("Aktiv"), default=True)
    interne_notizen = models.TextField(_("Interne Notizen"), blank=True)

    class Meta:
        verbose_name = _("Kunde")
        verbose_name_plural = _("Kunden")
        ordering = ["name_firma"]

    def __str__(self):
        return f"{self.kundennummer} · {self.name_firma}"

    def rechnungsadresse_zeilen(self):
        ort = " ".join(x for x in [self.rechnung_plz, self.rechnung_stadt] if x)
        teile = [self.rechnung_strasse, ort, self.rechnung_provinz, self.rechnung_land]
        return [t for t in teile if t]

    def lieferadresse_zeilen(self):
        ort = " ".join(x for x in [self.liefer_plz, self.liefer_stadt] if x)
        teile = [self.liefer_strasse, ort, self.liefer_provinz, self.liefer_land]
        return [t for t in teile if t]


class Wechselkurs(models.Model):
    kurs_id = models.CharField(_("Kurs-ID"), max_length=20, unique=True, blank=True)
    kursdatum = models.DateField(_("Kursdatum"), default=heute)
    basiswaehrung = models.CharField(
        _("Basiswährung"), max_length=3, choices=WAEHRUNGEN, default="EUR"
    )
    zielwaehrung = models.CharField(
        _("Zielwährung"), max_length=3, choices=WAEHRUNGEN, default="VND"
    )
    kurs = models.DecimalField(
        _("Kurs Basis → Ziel"), max_digits=14, decimal_places=4,
        help_text=_("Beispiel: 28000 bedeutet 1 EUR = 28.000 VND."),
    )
    quelle = models.CharField(
        _("Quelle"), max_length=20, choices=KURSQUELLEN, default="manuell"
    )
    manuell_gesetzt = models.BooleanField(_("Manuell gesetzt"), default=True)
    abrufzeitpunkt = models.DateTimeField(_("Abrufzeitpunkt"), default=timezone.now)
    notiz = models.TextField(_("Notiz"), blank=True)

    class Meta:
        verbose_name = _("Wechselkurs")
        verbose_name_plural = _("Wechselkurse")
        ordering = ["-kursdatum", "-abrufzeitpunkt"]

    def __str__(self):
        return (
            f"{self.kursdatum}: 1 {self.basiswaehrung} = "
            f"{self.kurs:,.4f} {self.zielwaehrung}"
        )

    def save(self, *args, **kwargs):
        if not self.kurs_id:
            self.kurs_id = naechste_belegnummer("FX", jahr=self.kursdatum.year)
        super().save(*args, **kwargs)

    @classmethod
    def aktueller(cls, basis="EUR", ziel="VND", bis_datum=None):
        """Jüngster Kurs, der am Stichtag schon gültig war."""
        qs = cls.objects.filter(basiswaehrung=basis, zielwaehrung=ziel)
        if bis_datum is not None:
            qs = qs.filter(kursdatum__lte=bis_datum)
        return qs.first()


# ---------------------------------------------------------------------------
# Lager
# ---------------------------------------------------------------------------


class Lagerbewegung(models.Model):
    """Eine einzelne Bestandsveraenderung.

    Zugaenge haben eine positive Menge, Abgaenge eine negative. Der Bestand
    eines Produkts ist die Summe dieser Mengen.
    """

    bewegung_id = models.CharField(_("Bewegung-ID"), max_length=30, unique=True, blank=True)
    datum = models.DateField(_("Datum"), default=heute)
    produkt = models.ForeignKey(
        Produkt, verbose_name=_("Produkt"), on_delete=models.PROTECT,
        related_name="bewegungen",
    )
    lager = models.ForeignKey(
        Lagerort, verbose_name=_("Lager"), on_delete=models.PROTECT,
        related_name="bewegungen",
    )
    bewegungstyp = models.CharField(_("Bewegungstyp"), max_length=20, choices=BEWEGUNGSTYPEN)
    menge = models.IntegerField(
        _("Menge (+/-)"), help_text=_("Zugang positiv, Abgang negativ.")
    )
    referenztyp = models.CharField(_("Referenztyp"), max_length=30, blank=True)
    referenz_id = models.CharField(_("Referenz"), max_length=40, blank=True)
    erfasst_von = models.CharField(_("Erfasst von"), max_length=60, blank=True)
    notiz = models.TextField(_("Notiz"), blank=True)
    erstellt_am = models.DateTimeField(_("Erstellt am"), auto_now_add=True)

    class Meta:
        verbose_name = _("Lagerbewegung")
        verbose_name_plural = _("Lagerbewegungen")
        ordering = ["-datum", "-pk"]
        constraints = [
            # Diese Regel ist der eigentliche Schutz gegen Doppelbuchungen:
            # Zu einem Beleg kann es je Produkt und Lager nur eine Bewegung
            # desselben Typs geben. Ein zweiter Versuch, dieselbe Lieferung
            # freizugeben, scheitert damit bereits in der Datenbank.
            models.UniqueConstraint(
                fields=["referenztyp", "referenz_id", "produkt", "lager"],
                condition=~Q(referenz_id=""),
                name="erp_bewegung_einmal_pro_beleg",
            )
        ]

    def __str__(self):
        return f"{self.bewegung_id} · {self.produkt.sku_intern} · {self.menge:+d}"

    def save(self, *args, **kwargs):
        if not self.bewegung_id:
            self.bewegung_id = naechste_belegnummer("LM", breite=5)
        super().save(*args, **kwargs)


# ---------------------------------------------------------------------------
# Lieferung
# ---------------------------------------------------------------------------


class Lieferung(models.Model):
    class Status(models.TextChoices):
        ENTWURF = "entwurf", _("Entwurf")
        FREIGEGEBEN = "freigegeben", _("Freigegeben")

    class Art(models.TextChoices):
        # Lagerware: Die Ware liegt schon im Lager. Die Freigabe prueft den
        # Bestand und bucht ihn ab.
        LAGER = BESTELLART_LAGER, _("Lagerware")
        # Kundenbezogene Beschaffung (nahezu Streckengeschaeft): Die Ware wird
        # eigens fuer diesen Kunden eingekauft. Die Freigabe bucht Wareneingang
        # und Abgang zugleich, der Bestand bleibt unveraendert.
        KUNDENBEZOGEN = BESTELLART_KUNDENBEZOGEN, _("Kundenbezogene Beschaffung")

    lieferung_nr = models.CharField(
        _("Lieferscheinnummer"), max_length=30, unique=True, blank=True
    )
    kunde = models.ForeignKey(
        Kunde, verbose_name=_("Kunde"), on_delete=models.PROTECT, related_name="lieferungen"
    )
    lager = models.ForeignKey(
        Lagerort, verbose_name=_("Ausgangslager"), on_delete=models.PROTECT,
        related_name="lieferungen",
    )
    lieferdatum = models.DateField(_("Lieferdatum"), default=heute)
    status = models.CharField(
        _("Status"), max_length=20, choices=Status.choices, default=Status.ENTWURF
    )
    art = models.CharField(
        _("Bestellart"), max_length=20, choices=Art.choices, default=Art.LAGER,
        help_text=_("Kundenbezogene Beschaffung bucht bei der Freigabe Wareneingang "
                    "und Abgang zugleich, ohne Bestandsprüfung."),
    )
    waehrung = models.CharField(_("Währung"), max_length=3, choices=WAEHRUNGEN, default="VND")
    dokumentensprache = models.CharField(
        _("Dokumentensprache"), max_length=2, choices=SPRACHEN, default="vi"
    )

    # Kopie der Lieferadresse zum Zeitpunkt der Erstellung.
    liefer_strasse = models.CharField(_("Straße"), max_length=200, blank=True)
    liefer_plz = models.CharField(_("PLZ"), max_length=20, blank=True)
    liefer_stadt = models.CharField(_("Stadt"), max_length=100, blank=True)
    liefer_provinz = models.CharField(_("Provinz"), max_length=100, blank=True)
    liefer_land = models.CharField(_("Land"), max_length=100, blank=True)

    spediteur = models.CharField(_("Spediteur"), max_length=200, blank=True)
    sendungsreferenz = models.CharField(_("Sendungsreferenz"), max_length=60, blank=True)
    notiz = models.TextField(_("Notiz"), blank=True)

    freigegeben_am = models.DateTimeField(_("Freigegeben am"), null=True, blank=True)
    erstellt_am = models.DateTimeField(_("Erstellt am"), auto_now_add=True)

    class Meta:
        verbose_name = _("Lieferung")
        verbose_name_plural = _("Lieferungen")
        ordering = ["-lieferdatum", "-pk"]

    def __str__(self):
        return self.lieferung_nr or f"Lieferung #{self.pk}"

    def save(self, *args, **kwargs):
        # Die Lieferscheinnummer entsteht schon beim Anlegen des Entwurfs,
        # damit die Freigabe eine feste Referenz hat, auf die sich der
        # Doppelbuchungsschutz der Lagerbewegungen stuetzen kann.
        if not self.lieferung_nr:
            self.lieferung_nr = naechste_belegnummer("LS")
            if "update_fields" in kwargs and kwargs["update_fields"] is not None:
                kwargs["update_fields"] = list(kwargs["update_fields"]) + ["lieferung_nr"]
        if self.kunde_id and not any(
            [self.liefer_strasse, self.liefer_plz, self.liefer_stadt, self.liefer_land]
        ):
            self.liefer_strasse = self.kunde.liefer_strasse
            self.liefer_plz = self.kunde.liefer_plz
            self.liefer_stadt = self.kunde.liefer_stadt
            self.liefer_provinz = self.kunde.liefer_provinz
            self.liefer_land = self.kunde.liefer_land
        super().save(*args, **kwargs)

    @property
    def ist_entwurf(self):
        return self.status == self.Status.ENTWURF

    @property
    def ist_freigegeben(self):
        return self.status == self.Status.FREIGEGEBEN

    @property
    def ist_kundenbezogen(self):
        return self.art == self.Art.KUNDENBEZOGEN

    def lieferadresse_zeilen(self):
        ort = " ".join(x for x in [self.liefer_plz, self.liefer_stadt] if x)
        teile = [self.liefer_strasse, ort, self.liefer_provinz, self.liefer_land]
        return [t for t in teile if t]

    @property
    def zwischensumme(self):
        return sum(
            (p.summe for p in self.positionen.all()), Decimal("0.00")
        ).quantize(CENT, rounding=ROUND_HALF_UP)

    @property
    def menge_gesamt(self):
        return sum(p.menge for p in self.positionen.all())

    @property
    def gewicht_netto(self):
        gesamt = Decimal("0.000")
        for p in self.positionen.select_related("produkt"):
            if p.produkt.nettogewicht_kg:
                gesamt += p.produkt.nettogewicht_kg * p.menge
        return gesamt

    @property
    def gewicht_brutto(self):
        gesamt = Decimal("0.000")
        for p in self.positionen.select_related("produkt"):
            if p.produkt.bruttogewicht_kg:
                gesamt += p.produkt.bruttogewicht_kg * p.menge
        return gesamt


class LieferPosition(models.Model):
    lieferung = models.ForeignKey(
        Lieferung, on_delete=models.CASCADE, related_name="positionen"
    )
    position_nr = models.PositiveIntegerField(_("Position"), default=0)
    produkt = models.ForeignKey(
        Produkt, verbose_name=_("Produkt"), on_delete=models.PROTECT, related_name="+"
    )

    # Kopien zum Zeitpunkt der Erfassung.
    sku = models.CharField(_("SKU"), max_length=40, blank=True)
    bezeichnung_de = models.CharField(_("Bezeichnung (Deutsch)"), max_length=200, blank=True)
    bezeichnung_en = models.CharField(_("Bezeichnung (English)"), max_length=200, blank=True)
    bezeichnung_vi = models.CharField(_("Bezeichnung (Tiếng Việt)"), max_length=200, blank=True)
    einheit = models.CharField(_("Einheit"), max_length=20, blank=True)

    menge = models.PositiveIntegerField(_("Menge"), validators=[MinValueValidator(1)])
    einzelpreis = models.DecimalField(
        _("Einzelpreis"), max_digits=14, decimal_places=2, null=True, blank=True,
        help_text=_("Leer lassen übernimmt den Verkaufspreis aus dem Produkt."),
    )
    rabatt_prozent = models.DecimalField(
        _("Rabatt in Prozent"), max_digits=5, decimal_places=2, default=Decimal("0.00")
    )
    notiz = models.CharField(_("Notiz"), max_length=200, blank=True)

    class Meta:
        verbose_name = _("Lieferposition")
        verbose_name_plural = _("Lieferpositionen")
        ordering = ["position_nr", "pk"]

    def __str__(self):
        return f"{self.menge} × {self.bezeichnung_de or self.produkt.name_de}"

    def save(self, *args, **kwargs):
        if self.produkt_id:
            if not self.sku:
                self.sku = self.produkt.sku_intern
            if not self.bezeichnung_de:
                self.bezeichnung_de = self.produkt.name_de
            if not self.bezeichnung_en:
                self.bezeichnung_en = self.produkt.name_en
            if not self.bezeichnung_vi:
                self.bezeichnung_vi = self.produkt.name_vi
            if not self.einheit:
                self.einheit = self.produkt.einheit
            if self.einzelpreis is None:
                self.einzelpreis = self.produkt.verkaufspreis_vnd
        if not self.position_nr:
            letzte = (
                LieferPosition.objects.filter(lieferung_id=self.lieferung_id)
                .exclude(pk=self.pk)
                .order_by("-position_nr")
                .values_list("position_nr", flat=True)
                .first()
            )
            self.position_nr = (letzte or 0) + 1
        super().save(*args, **kwargs)

    def bezeichnung(self, sprache="de"):
        """Bezeichnung in der Dokumentensprache, mit Rueckfall auf Deutsch."""
        return mehrsprachig(
            {
                "de": self.bezeichnung_de,
                "en": self.bezeichnung_en,
                "vi": self.bezeichnung_vi,
            },
            sprache,
        )

    @property
    def einheit_anzeige(self):
        for code, text in EINHEITEN:
            if code == self.einheit:
                return text
        return self.einheit

    @property
    def summe(self):
        if self.einzelpreis is None:
            return Decimal("0.00")
        betrag = Decimal(self.menge) * self.einzelpreis
        if self.rabatt_prozent:
            betrag = betrag * (Decimal("100") - self.rabatt_prozent) / Decimal("100")
        return betrag.quantize(CENT, rounding=ROUND_HALF_UP)

    @property
    def bestand_jetzt(self):
        return self.produkt.bestand(self.lieferung.lager)

    @property
    def bestand_nach_freigabe(self):
        # Bei kundenbezogener Beschaffung heben sich Eingang und Abgang auf.
        if self.lieferung.ist_freigegeben or self.lieferung.ist_kundenbezogen:
            return self.bestand_jetzt
        return self.bestand_jetzt - self.menge

    @property
    def bestand_reicht(self):
        if self.lieferung.ist_freigegeben or self.lieferung.ist_kundenbezogen:
            return True
        return self.bestand_jetzt >= self.menge


# ---------------------------------------------------------------------------
# Rechnung und Zahlungen
# ---------------------------------------------------------------------------


class Rechnung(models.Model):
    class Zahlungsstatus(models.TextChoices):
        OFFEN = "offen", _("Noch nicht bezahlt")
        TEILWEISE = "teilweise", _("Teilweise bezahlt")
        BEZAHLT = "bezahlt", _("Vollständig bezahlt")

    rechnung_nr = models.CharField(
        _("Rechnungsnummer"), max_length=30, unique=True, blank=True
    )
    lieferung = models.OneToOneField(
        Lieferung, verbose_name=_("Lieferung"), on_delete=models.PROTECT,
        related_name="rechnung",
    )
    kunde = models.ForeignKey(
        Kunde, verbose_name=_("Kunde"), on_delete=models.PROTECT, related_name="rechnungen"
    )
    rechnungsdatum = models.DateField(_("Rechnungsdatum"), default=heute)
    waehrung = models.CharField(_("Währung"), max_length=3, choices=WAEHRUNGEN, default="VND")
    dokumentensprache = models.CharField(
        _("Dokumentensprache"), max_length=2, choices=SPRACHEN, default="vi"
    )
    zahlungsziel_tage = models.PositiveIntegerField(_("Zahlungsziel (Tage)"), default=14)

    # Kopie des Empfaengers.
    empfaenger_name = models.CharField(_("Empfänger"), max_length=200, blank=True)
    empfaenger_kundennummer = models.CharField(_("Kundennummer"), max_length=20, blank=True)
    empfaenger_steuer_id = models.CharField(_("Steuer-ID"), max_length=50, blank=True)
    rechnung_strasse = models.CharField(_("Straße"), max_length=200, blank=True)
    rechnung_plz = models.CharField(_("PLZ"), max_length=20, blank=True)
    rechnung_stadt = models.CharField(_("Stadt"), max_length=100, blank=True)
    rechnung_provinz = models.CharField(_("Provinz"), max_length=100, blank=True)
    rechnung_land = models.CharField(_("Land"), max_length=100, blank=True)

    # Festgeschriebener Wechselkurs.
    kurs_basiswaehrung = models.CharField(_("Kurs: Basiswährung"), max_length=3, blank=True)
    kurs_zielwaehrung = models.CharField(_("Kurs: Zielwährung"), max_length=3, blank=True)
    kurs_wert = models.DecimalField(
        _("Kurs"), max_digits=14, decimal_places=4, null=True, blank=True
    )
    kurs_quelle = models.CharField(_("Kursquelle"), max_length=40, blank=True)
    kurs_datum = models.DateField(_("Kursdatum"), null=True, blank=True)

    # Festgeschriebene Betraege.
    zwischensumme = models.DecimalField(
        _("Zwischensumme"), max_digits=16, decimal_places=2, default=Decimal("0.00")
    )
    rabatt_betrag = models.DecimalField(
        _("Rabatt"), max_digits=16, decimal_places=2, default=Decimal("0.00")
    )
    ust_ausgewiesen = models.BooleanField(_("Umsatzsteuer ausgewiesen"), default=False)
    ust_satz_prozent = models.DecimalField(
        _("Steuersatz"), max_digits=5, decimal_places=2, default=Decimal("0.00")
    )
    ust_betrag = models.DecimalField(
        _("Steuerbetrag"), max_digits=16, decimal_places=2, default=Decimal("0.00")
    )
    gesamtbetrag = models.DecimalField(
        _("Gesamtbetrag"), max_digits=16, decimal_places=2, default=Decimal("0.00")
    )
    steuerhinweis = models.TextField(_("Steuerhinweis"), blank=True)

    erstellt_am = models.DateTimeField(_("Erstellt am"), auto_now_add=True)

    class Meta:
        verbose_name = _("Rechnung")
        verbose_name_plural = _("Rechnungen")
        ordering = ["-rechnungsdatum", "-pk"]

    def __str__(self):
        return self.rechnung_nr or f"Rechnung #{self.pk}"

    @property
    def faelligkeitsdatum(self):
        return self.rechnungsdatum + timedelta(days=self.zahlungsziel_tage)

    @property
    def bezahlt_betrag(self):
        summe = self.zahlungen.aggregate(s=Sum("betrag"))["s"] or Decimal("0.00")
        return Decimal(summe).quantize(CENT, rounding=ROUND_HALF_UP)

    @property
    def offener_betrag(self):
        return (self.gesamtbetrag - self.bezahlt_betrag).quantize(
            CENT, rounding=ROUND_HALF_UP
        )

    @property
    def zahlungsstatus(self):
        bezahlt = self.bezahlt_betrag
        if bezahlt <= 0:
            return self.Zahlungsstatus.OFFEN
        if bezahlt < self.gesamtbetrag:
            return self.Zahlungsstatus.TEILWEISE
        return self.Zahlungsstatus.BEZAHLT

    @property
    def zahlungsstatus_anzeige(self):
        return self.Zahlungsstatus(self.zahlungsstatus).label

    @property
    def ist_ueberfaellig(self):
        return (
            self.zahlungsstatus != self.Zahlungsstatus.BEZAHLT
            and self.faelligkeitsdatum < heute()
        )

    @property
    def betrag_in_basiswaehrung(self):
        """Gegenwert in der Kurs-Basiswaehrung, mit dem festgeschriebenen Kurs."""
        if not self.kurs_wert or self.kurs_wert == 0:
            return None
        return (self.gesamtbetrag / self.kurs_wert).quantize(
            CENT, rounding=ROUND_HALF_UP
        )


class RechnungPosition(models.Model):
    rechnung = models.ForeignKey(
        Rechnung, on_delete=models.CASCADE, related_name="positionen"
    )
    position_nr = models.PositiveIntegerField(_("Position"), default=0)
    produkt = models.ForeignKey(
        Produkt, verbose_name=_("Produkt"), on_delete=models.SET_NULL,
        null=True, blank=True, related_name="+",
    )
    sku = models.CharField(_("SKU"), max_length=40, blank=True)
    bezeichnung_de = models.CharField(_("Bezeichnung (Deutsch)"), max_length=200, blank=True)
    bezeichnung_en = models.CharField(_("Bezeichnung (English)"), max_length=200, blank=True)
    bezeichnung_vi = models.CharField(_("Bezeichnung (Tiếng Việt)"), max_length=200, blank=True)
    einheit = models.CharField(_("Einheit"), max_length=20, blank=True)
    menge = models.PositiveIntegerField(_("Menge"))
    einzelpreis = models.DecimalField(_("Einzelpreis"), max_digits=14, decimal_places=2)
    rabatt_prozent = models.DecimalField(
        _("Rabatt in Prozent"), max_digits=5, decimal_places=2, default=Decimal("0.00")
    )
    summe = models.DecimalField(_("Summe"), max_digits=16, decimal_places=2)

    class Meta:
        verbose_name = _("Rechnungsposition")
        verbose_name_plural = _("Rechnungspositionen")
        ordering = ["position_nr", "pk"]

    def __str__(self):
        return f"{self.menge} × {self.bezeichnung_de}"

    def bezeichnung(self, sprache="de"):
        """Bezeichnung in der Dokumentensprache, mit Rueckfall auf Deutsch."""
        return mehrsprachig(
            {
                "de": self.bezeichnung_de,
                "en": self.bezeichnung_en,
                "vi": self.bezeichnung_vi,
            },
            sprache,
        )

    @property
    def einheit_anzeige(self):
        for code, text in EINHEITEN:
            if code == self.einheit:
                return text
        return self.einheit


class Zahlung(models.Model):
    rechnung = models.ForeignKey(
        Rechnung, verbose_name=_("Rechnung"), on_delete=models.CASCADE,
        related_name="zahlungen",
    )
    datum = models.DateField(_("Zahlungsdatum"), default=heute)
    betrag = models.DecimalField(_("Betrag"), max_digits=16, decimal_places=2)
    notiz = models.CharField(_("Notiz"), max_length=200, blank=True)

    class Meta:
        verbose_name = _("Zahlung")
        verbose_name_plural = _("Zahlungen")
        ordering = ["datum", "pk"]

    def __str__(self):
        return f"{self.datum}: {self.betrag}"


class Saldenkorrektur(models.Model):
    """Korrektur des Kundenkontos, z. B. fuer eine nachgetragene Altforderung.

    Der Saldo eines Kunden ist (wie der Lagerbestand) KEIN Feld, sondern die
    Summe seiner Kontobewegungen, siehe konten.py. Eine Korrektur ist eine
    eigene Bewegung: Sie veraendert weder Rechnungen noch Zahlungen und auch
    nicht die Umsaetze in den Berichten. Gebuchte Korrekturen bleiben stehen;
    ein Irrtum wird mit einer zweiten Korrektur ausgeglichen.
    """

    kunde = models.ForeignKey(
        Kunde, verbose_name=_("Kunde"), on_delete=models.PROTECT,
        related_name="saldenkorrekturen",
    )
    datum = models.DateField(_("Datum"), default=heute)
    waehrung = models.CharField(_("Währung"), max_length=3, choices=WAEHRUNGEN, default="VND")
    betrag = models.DecimalField(
        _("Betrag (+/-)"), max_digits=16, decimal_places=2,
        help_text=_("Positiv: Der Kunde schuldet mehr. Negativ: Der Kunde schuldet weniger."),
    )
    begruendung = models.CharField(_("Begründung"), max_length=200)
    erfasst_von = models.CharField(_("Erfasst von"), max_length=150, blank=True)
    erstellt_am = models.DateTimeField(_("Erstellt am"), auto_now_add=True)

    class Meta:
        verbose_name = _("Saldenkorrektur")
        verbose_name_plural = _("Saldenkorrekturen")
        ordering = ["-datum", "-pk"]

    def __str__(self):
        return f"{self.datum}: {self.betrag:+} {self.waehrung}"


# ---------------------------------------------------------------------------
# Verkaufshistorie fuer Berichte (Roadmap E5a)
# ---------------------------------------------------------------------------


class Verkaufsbeleg(models.Model):
    """Ein Verkauf (Bestellung bzw. Rechnung) als Grundlage der Berichte.

    Quelle ist entweder die importierte KiotViet-Historie oder eine
    freigegebene Swiftsuite-Rechnung. Die Werte sind Kopien: Spaetere
    Aenderungen an Kunde oder Produkt veraendern historische Umsaetze nicht.
    KiotViet-Bestellungen 2020-2022 haben nur Kopfdaten, keine Positionen.
    """

    class Quelle(models.TextChoices):
        KIOTVIET = "kiotviet", "KiotViet"
        SWIFTSUITE = "swiftsuite", "Swiftsuite"

    quelle = models.CharField(_("Quelle"), max_length=10, choices=Quelle.choices)
    belegnummer = models.CharField(_("Belegnummer"), max_length=40)
    datum = models.DateField(_("Datum"), db_index=True)
    zeitpunkt = models.DateTimeField(_("Zeitpunkt"), null=True, blank=True)
    kunde = models.ForeignKey(
        Kunde, verbose_name=_("Kunde"), on_delete=models.SET_NULL,
        null=True, blank=True, related_name="verkaufsbelege",
    )
    kundennummer = models.CharField(_("Kundennummer"), max_length=20, blank=True)
    kundenname = models.CharField(_("Kundenname"), max_length=200, blank=True)
    kunde_geloescht = models.BooleanField(_("Kunde in KiotViet gelöscht"), default=False)
    status = models.CharField(_("Status"), max_length=40, blank=True)
    zwischensumme = models.DecimalField(
        _("Zwischensumme"), max_digits=16, decimal_places=2, default=Decimal("0.00")
    )
    rabatt = models.DecimalField(
        _("Rabatt"), max_digits=16, decimal_places=2, default=Decimal("0.00")
    )
    versandkosten = models.DecimalField(
        _("Versandkosten"), max_digits=16, decimal_places=2, default=Decimal("0.00")
    )
    gesamtbetrag = models.DecimalField(
        _("Gesamtbetrag"), max_digits=16, decimal_places=2, default=Decimal("0.00")
    )
    hat_positionen = models.BooleanField(_("Mit Positionen"), default=False)
    rechnung = models.OneToOneField(
        Rechnung, verbose_name=_("Rechnung"), on_delete=models.CASCADE,
        null=True, blank=True, related_name="verkaufsbeleg",
    )
    importiert_am = models.DateTimeField(_("Übernommen am"), auto_now=True)

    class Meta:
        verbose_name = _("Verkaufsbeleg")
        verbose_name_plural = _("Verkaufsbelege")
        ordering = ["-datum", "-belegnummer"]
        constraints = [
            models.UniqueConstraint(
                fields=["quelle", "belegnummer"], name="erp_verkaufsbeleg_einmal"
            )
        ]

    def __str__(self):
        return f"{self.belegnummer} ({self.get_quelle_display()}, {self.datum})"

    @property
    def nettoumsatz(self):
        """Umsatz ohne Versandkosten, nach Rabatt."""
        return self.gesamtbetrag - self.versandkosten


class Verkaufsposition(models.Model):
    """Eine verkaufte Position. Gemeinsame Grundlage aller Produktberichte."""

    beleg = models.ForeignKey(
        Verkaufsbeleg, verbose_name=_("Verkaufsbeleg"), on_delete=models.CASCADE,
        related_name="positionen",
    )
    position_nr = models.PositiveIntegerField(_("Position"))
    produkt = models.ForeignKey(
        Produkt, verbose_name=_("Produkt"), on_delete=models.SET_NULL,
        null=True, blank=True, related_name="verkaufspositionen",
    )
    kiotviet_code = models.CharField(
        _("KiotViet-Code"), max_length=40, blank=True,
        help_text=_("Code wie im Export, vor der Zuordnung zum führenden Code."),
    )
    produktname = models.CharField(_("Name zum Zeitpunkt"), max_length=300, blank=True)
    menge = models.DecimalField(_("Menge"), max_digits=14, decimal_places=3)
    listenpreis = models.DecimalField(
        _("Listenpreis"), max_digits=16, decimal_places=2, default=Decimal("0.00")
    )
    verkaufspreis = models.DecimalField(
        _("Verkaufspreis"), max_digits=16, decimal_places=2, default=Decimal("0.00")
    )
    positionsumsatz = models.DecimalField(
        _("Positionsumsatz"), max_digits=16, decimal_places=2, default=Decimal("0.00")
    )
    rabatt_anteil = models.DecimalField(
        _("Anteiliger Kopfrabatt"), max_digits=16, decimal_places=2,
        default=Decimal("0.00"),
    )
    nettoumsatz = models.DecimalField(
        _("Nettoumsatz"), max_digits=16, decimal_places=2, default=Decimal("0.00")
    )
    ek_vnd = models.DecimalField(
        _("EK je Stück (VND)"), max_digits=16, decimal_places=2, null=True, blank=True,
        help_text=_("Bei der Freigabe festgeschrieben. Leer: Schätzung aus aktuellem EK × Kurs."),
    )
    ist_versandkosten = models.BooleanField(_("Versandkosten"), default=False)
    warnung = models.CharField(
        _("Plausibilitätswarnung"), max_length=200, blank=True,
        help_text=_("Auffälliger Wert aus dem Import, z. B. sehr große Menge."),
    )

    class Meta:
        verbose_name = _("Verkaufsposition")
        verbose_name_plural = _("Verkaufspositionen")
        ordering = ["beleg", "position_nr"]
        constraints = [
            models.UniqueConstraint(
                fields=["beleg", "position_nr"], name="erp_verkaufsposition_einmal"
            )
        ]

    def __str__(self):
        return f"{self.beleg.belegnummer}/{self.position_nr}: {self.menge} × {self.produktname}"

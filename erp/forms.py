"""Formulare fuer Anmeldung, Lieferungen und Zahlungen."""

from decimal import Decimal

from django import forms
from django.contrib.auth.forms import AuthenticationForm
from django.forms import inlineformset_factory
from django.urls import reverse
from django.utils import translation
from django.utils.html import format_html
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from .models import Firma, Kunde, Lagerort, LieferPosition, Lieferung, Produkt, Rechnung, Saldenkorrektur, Zahlung, heute

# Gemeinsame CSS-Klassen, damit die Felder zum Stil der Oberflaeche passen.
FELD = {"class": "feld"}
FELD_KLEIN = {"class": "feld feld-klein"}


class ProduktSuchfeld(forms.Widget):
    """Produktauswahl mit Suche statt einer langen Auswahlliste.

    Bei mehreren tausend Produkten waere ein <select> mit allen Produkten
    in jeder Positionszeile mehrere Megabyte gross und auf dem iPhone
    traege. Dieses Feld besteht deshalb aus zwei Teilen:

    * einem versteckten Feld mit der Produkt-ID, das mitgeschickt wird,
    * einem sichtbaren Textfeld ohne Namen, in das man tippt. Das
      JavaScript in lieferung_form.html fragt dazu die Such-Schnittstelle
      ab (views.produkt_suche) und traegt das gewaehlte Produkt ein.

    Fuer Django sieht das Feld aus wie vorher: Es kommt eine Produkt-ID an,
    und die Pruefung uebernimmt weiterhin das ModelChoiceField.
    """

    def render(self, name, value, attrs=None, renderer=None):
        attrs = attrs or {}
        feld_id = attrs.get("id", f"id_{name}")
        anzeige = ""
        if value not in (None, ""):
            produkt = Produkt.objects.filter(pk=value).first()
            if produkt is not None:
                anzeige = produkt_anzeige(produkt, translation.get_language())
        return format_html(
            '<div class="produktsuche">'
            '<input type="hidden" name="{}" id="{}" value="{}">'
            '<input type="text" class="feld" data-produktsuche="{}" data-ziel="{}" '
            'value="{}" placeholder="{}" autocomplete="off" aria-autocomplete="list">'
            '<ul class="produktsuche-treffer" hidden></ul>'
            "</div>",
            name, feld_id, value if value not in (None, "") else "",
            reverse("erp:produkt_suche"), feld_id, anzeige,
            _("Produkt suchen: Name, SKU oder Code"),
        )

    def value_from_datadict(self, data, files, name):
        return data.get(name)


def produkt_anzeige(produkt, sprache):
    """Text, mit dem ein Produkt im Suchfeld erscheint."""
    return f"{produkt.name(sprache)} · {produkt.sku_intern}"


class LieferungForm(forms.ModelForm):
    class Meta:
        model = Lieferung
        fields = [
            "art",
            "kunde",
            "lager",
            "lieferdatum",
            "waehrung",
            "dokumentensprache",
            "liefer_strasse",
            "liefer_plz",
            "liefer_stadt",
            "liefer_provinz",
            "liefer_land",
            "spediteur",
            "sendungsreferenz",
            "notiz",
        ]
        widgets = {
            "art": forms.Select(attrs=FELD),
            "kunde": forms.Select(attrs=FELD),
            "lager": forms.Select(attrs=FELD),
            "lieferdatum": forms.DateInput(attrs={**FELD, "type": "date"}, format="%Y-%m-%d"),
            "waehrung": forms.Select(attrs=FELD),
            "dokumentensprache": forms.Select(attrs=FELD),
            "liefer_strasse": forms.TextInput(attrs=FELD),
            "liefer_plz": forms.TextInput(attrs=FELD),
            "liefer_stadt": forms.TextInput(attrs=FELD),
            "liefer_provinz": forms.TextInput(attrs=FELD),
            "liefer_land": forms.TextInput(attrs=FELD),
            "spediteur": forms.TextInput(attrs=FELD),
            "sendungsreferenz": forms.TextInput(attrs=FELD),
            "notiz": forms.Textarea(attrs={**FELD, "rows": 2}),
        }
        help_texts = {
            "liefer_strasse": "Leer lassen übernimmt die Lieferadresse des Kunden.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["kunde"].queryset = Kunde.objects.filter(aktiv=True).order_by(
            "name_firma"
        )
        self.fields["lager"].queryset = Lagerort.objects.filter(status="aktiv").order_by(
            "lager_id"
        )
        for name in ["liefer_strasse", "liefer_plz", "liefer_stadt", "liefer_provinz", "liefer_land"]:
            self.fields[name].required = False
        # Ohne Angabe gilt eine Bestellung als Lagerware (bisheriges Verhalten).
        self.fields["art"].required = False

        if not self.instance.pk:
            firma = Firma.laden()
            standardlager = Lagerort.standard()
            if standardlager is not None:
                self.fields["lager"].initial = standardlager.pk
            self.fields["waehrung"].initial = firma.standard_waehrung
            self.fields["dokumentensprache"].initial = firma.standard_dokumentsprache


    def clean_art(self):
        return self.cleaned_data.get("art") or Lieferung.Art.LAGER


class LieferPositionForm(forms.ModelForm):
    """Eine Zeile der Lieferung: Produkt auswaehlen, Menge eingeben.

    Der Einzelpreis bleibt normalerweise leer; beim Speichern wird dann der
    Verkaufspreis aus dem Produkt uebernommen (siehe LieferPosition.save).
    """

    class Meta:
        model = LieferPosition
        fields = ["produkt", "menge", "einzelpreis", "rabatt_prozent", "notiz"]
        widgets = {
            "produkt": ProduktSuchfeld(),
            "menge": forms.NumberInput(attrs={**FELD_KLEIN, "min": 1, "step": 1}),
            "einzelpreis": forms.NumberInput(attrs={**FELD_KLEIN, "step": "0.01", "placeholder": "Standardpreis"}),
            "rabatt_prozent": forms.NumberInput(attrs={**FELD_KLEIN, "step": "0.01", "min": 0, "max": 100}),
            "notiz": forms.TextInput(attrs=FELD),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["produkt"].queryset = Produkt.objects.filter(aktiv=True).order_by(
            "name_de"
        )
        self.fields["einzelpreis"].required = False
        self.fields["rabatt_prozent"].required = False
        self.fields["notiz"].required = False

    def clean_rabatt_prozent(self):
        wert = self.cleaned_data.get("rabatt_prozent")
        if wert in (None, ""):
            return 0
        return wert

    def has_changed(self):
        """Eine neue Zeile ohne Produkt und ohne Menge gilt als leer.

        Das Formular zeigt mehrere leere Zeilen auf Vorrat an. Django
        überspringt eine solche Zeile nur dann, wenn ausnahmslos jedes Feld
        noch seinem Startwert entspricht. Das Feld "Rabatt in Prozent" hat
        im Modell aber den Startwert 0,00. Wird es geleert, hält Django die
        Zeile für ausgefüllt und bemängelt die fehlenden Pflichtfelder
        Produkt und Menge.

        Deshalb entscheidet hier allein, ob Produkt oder Menge angegeben
        sind. Zeilen, die bereits in der Datenbank stehen, bleiben davon
        unberührt: Sie werden wie gehabt geprüft und über das Häkchen
        "Löschen" entfernt.
        """
        if self.is_bound and self.instance.pk is None:
            produkt = self.data.get(self.add_prefix("produkt"))
            menge = self.data.get(self.add_prefix("menge"))
            if not produkt and not menge:
                return False
        return super().has_changed()


LieferPositionFormSet = inlineformset_factory(
    Lieferung,
    LieferPosition,
    form=LieferPositionForm,
    extra=5,
    can_delete=True,
)


class ZahlungForm(forms.ModelForm):
    class Meta:
        model = Zahlung
        fields = ["datum", "betrag", "notiz"]
        widgets = {
            "datum": forms.DateInput(attrs={**FELD, "type": "date"}, format="%Y-%m-%d"),
            "betrag": forms.NumberInput(attrs={**FELD, "step": "0.01", "min": "0.01"}),
            "notiz": forms.TextInput(attrs=FELD),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["notiz"].required = False

    def clean_betrag(self):
        betrag = self.cleaned_data["betrag"]
        if betrag <= 0:
            raise forms.ValidationError("Der Betrag muss größer als null sein.")
        return betrag


class ZahlungseingangForm(ZahlungForm):
    """Neuer Zahlungseingang aus dem Hauptmenue: zuerst die Rechnung waehlen.

    Zur Auswahl stehen nur Rechnungen mit offenem Betrag. Jede Option nennt
    Rechnungsnummer, Kunde und offenen Betrag, damit die Zuordnung eines
    Zahlungseingangs ohne Nachschlagen gelingt.
    """

    rechnung = forms.ModelChoiceField(
        queryset=Rechnung.objects.none(),
        label=gettext_lazy("Rechnung"),
        widget=forms.Select(attrs=FELD),
    )

    class Meta(ZahlungForm.Meta):
        fields = ["rechnung", "datum", "betrag", "notiz"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        offene = [
            r for r in Rechnung.objects.all()
            if r.offener_betrag > 0
        ]
        auswahl = {r.pk for r in offene}
        self.fields["rechnung"].queryset = (
            Rechnung.objects.filter(pk__in=auswahl).select_related("kunde")
            .order_by("rechnungsdatum", "pk")
        )
        self.fields["rechnung"].label_from_instance = self._rechnung_text
        self.fields["rechnung"].empty_label = _("Rechnung auswählen")

    @staticmethod
    def _rechnung_text(rechnung):
        offen = f"{rechnung.offener_betrag:,.0f}".replace(",", ".")
        return (
            f"{rechnung.rechnung_nr} · {rechnung.empfaenger_name} · "
            f"{_('offen')} {offen} {rechnung.waehrung}"
        )


class SaldenkorrekturForm(forms.ModelForm):
    """Saldenkorrektur: entweder den richtigen Saldo oder die Differenz eingeben."""

    ZIEL = "ziel"
    DIFFERENZ = "differenz"

    eingabeart = forms.ChoiceField(
        label=gettext_lazy("Eingabe als"),
        choices=[
            (ZIEL, gettext_lazy("Richtiger Saldo")),
            (DIFFERENZ, gettext_lazy("Differenz (+/-)")),
        ],
        widget=forms.Select(attrs=FELD),
    )

    class Meta:
        model = Saldenkorrektur
        fields = ["kunde", "waehrung", "eingabeart", "betrag", "datum", "begruendung"]
        widgets = {
            "kunde": forms.Select(attrs=FELD),
            "waehrung": forms.Select(attrs=FELD),
            "betrag": forms.NumberInput(attrs={**FELD, "step": "0.01"}),
            "datum": forms.DateInput(attrs={**FELD, "type": "date"}, format="%Y-%m-%d"),
            "begruendung": forms.TextInput(attrs=FELD),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["kunde"].queryset = Kunde.objects.order_by("name_firma")
        self.fields["kunde"].empty_label = _("Kunde auswählen")
        self.fields["betrag"].label = _("Betrag")
        self.fields["betrag"].help_text = _(
            "Positiv: Der Kunde schuldet uns Geld. Negativ: Der Kunde hat ein Guthaben."
        )

    def clean_datum(self):
        datum = self.cleaned_data["datum"]
        if datum > heute():
            raise forms.ValidationError(_("Das Datum darf nicht in der Zukunft liegen."))
        return datum

    def differenz(self, saldo):
        """Buchungsbetrag, ausgehend vom aktuellen Saldo."""
        betrag = self.cleaned_data["betrag"]
        if self.cleaned_data["eingabeart"] == self.ZIEL:
            betrag = betrag - saldo
        return betrag.quantize(Decimal("0.01"))


class AnmeldeForm(AuthenticationForm):
    """Anmeldung auf der Startseite, im Stil der Oberflaeche."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["username"].widget.attrs.update({**FELD, "autocomplete": "username", "autofocus": True})
        self.fields["password"].widget.attrs.update({**FELD, "autocomplete": "current-password"})
        self.fields["username"].label = _("Benutzername")
        self.fields["password"].label = _("Passwort")

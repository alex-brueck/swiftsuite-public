"""Verwaltungsoberflaeche.

Die Admin-Oberflaeche ist der schnelle Weg, Stammdaten zu pflegen. Die
eigenen Seiten unter / sind der Weg fuer die taeglichen Abläufe.
"""

from django.contrib import admin, messages
from django.db import IntegrityError
from django.shortcuts import redirect
from django.utils.translation import gettext_lazy as _

from .models import (
    Firma,
    Kategorie,
    KiotVietCode,
    Kunde,
    Lagerbewegung,
    Lagerort,
    LieferPosition,
    Lieferung,
    Nummernkreis,
    Produkt,
    Rechnung,
    RechnungPosition,
    Saldenkorrektur,
    Verkaufsbeleg,
    Verkaufsposition,
    Wechselkurs,
    Zahlung,
)
from .services import FreigabeFehler, lieferung_freigeben


@admin.register(Firma)
class FirmaAdmin(admin.ModelAdmin):
    list_display = ["name", "stadt", "land", "ust_ausweisen", "ust_satz_prozent"]

    def has_add_permission(self, request):
        # Es gibt genau einen Firmendatensatz.
        return not Firma.objects.exists()


@admin.register(Lagerort)
class LagerortAdmin(admin.ModelAdmin):
    list_display = ["lager_id", "name", "land", "status", "ist_standard_ausgang"]
    list_filter = ["status", "land"]
    search_fields = ["lager_id", "name"]


@admin.register(Kategorie)
class KategorieAdmin(admin.ModelAdmin):
    list_display = ["name_de", "name_en", "name_vi", "oberkategorie", "code", "reihenfolge", "aktiv"]
    list_filter = ["aktiv", "oberkategorie"]
    list_editable = ["reihenfolge", "aktiv"]
    search_fields = ["code", "name_de", "name_en", "name_vi"]
    list_select_related = ["oberkategorie"]
    ordering = ["reihenfolge"]


@admin.register(Produkt)
class ProduktAdmin(admin.ModelAdmin):
    list_display = [
        "sku_intern",
        "name_de",
        "name_en",
        "name_vi",
        "kategorie",
        "bestand_anzeige",
        "mindestbestand",
        "einkaufspreis_eur",
        "verkaufspreis_vnd",
        "aktiv",
    ]
    list_filter = [
        "aktiv", "herkunft", "kategorie__oberkategorie", "kategorie",
        "uebersetzung_de", "uebersetzung_en", "einheit",
    ]
    list_select_related = ["kategorie__oberkategorie"]
    list_per_page = 100
    search_fields = [
        "produkt_id", "sku_intern", "sku_lieferant", "kiotviet_code", "marke",
        "name_de", "name_en", "name_vi",
    ]
    ordering = ["name_de"]
    autocomplete_fields = ["kategorie"]
    fieldsets = [
        (None, {"fields": [
            "produkt_id", "sku_intern", "sku_lieferant", "kategorie", "marke", "aktiv",
        ]}),
        (_("Namen und Beschreibungen"), {"fields": [
            ("name_de", "uebersetzung_de"), ("name_en", "uebersetzung_en"),
            ("name_vi", "uebersetzung_vi"),
            "beschreibung_de", "beschreibung_en", "beschreibung_vi",
        ]}),
        (_("Preise"), {"fields": [
            "einkaufspreis_eur", "verkaufspreis_vnd", "referenzpreis_eur",
            "wechselkurs_referenz",
        ]}),
        (_("Lager und Versand"), {"fields": [
            "einheit", "mindestbestand", "nettogewicht_kg", "bruttogewicht_kg",
            "verpackungsinfo", "ursprungsland", "lieferant_name",
        ]}),
        (_("Herkunft"), {"fields": [
            "herkunft", "kiotviet_code", "kiotviet_angelegt_am", "haendler", "quell_url",
        ]}),
        (_("Notizen"), {"fields": ["notizen"]}),
    ]

    @admin.display(description="Bestand")
    def bestand_anzeige(self, obj):
        return obj.bestand()


@admin.register(KiotVietCode)
class KiotVietCodeAdmin(admin.ModelAdmin):
    list_display = ["code", "fuehrender_code", "status", "name_vi", "verkaufspreis_vnd", "angelegt_am"]
    list_filter = ["status"]
    search_fields = ["code", "fuehrender_code", "name_vi"]
    list_per_page = 100


@admin.register(Kunde)
class KundeAdmin(admin.ModelAdmin):
    list_display = [
        "kundennummer",
        "name_firma",
        "liefer_stadt",
        "zahlungswaehrung",
        "zahlungsziel_tage",
        "dokumentensprache",
        "standard_bestellart",
        "aktiv",
    ]
    list_filter = ["aktiv", "kundentyp", "dokumentensprache", "standard_bestellart"]
    search_fields = ["kunden_id", "kundennummer", "name_firma", "kontaktperson"]


@admin.register(Wechselkurs)
class WechselkursAdmin(admin.ModelAdmin):
    list_display = [
        "kursdatum",
        "basiswaehrung",
        "zielwaehrung",
        "kurs",
        "quelle",
        "manuell_gesetzt",
    ]
    list_filter = ["basiswaehrung", "zielwaehrung", "quelle"]


@admin.register(Lagerbewegung)
class LagerbewegungAdmin(admin.ModelAdmin):
    list_display = [
        "bewegung_id",
        "datum",
        "produkt",
        "lager",
        "bewegungstyp",
        "menge",
        "referenz_id",
    ]
    list_filter = ["bewegungstyp", "lager", "datum"]
    search_fields = ["bewegung_id", "referenz_id", "produkt__sku_intern"]
    autocomplete_fields = ["produkt", "lager"]
    date_hierarchy = "datum"


class LieferPositionInline(admin.TabularInline):
    model = LieferPosition
    extra = 3
    autocomplete_fields = ["produkt"]
    fields = ["position_nr", "produkt", "menge", "einzelpreis", "rabatt_prozent", "notiz"]


@admin.register(Lieferung)
class LieferungAdmin(admin.ModelAdmin):
    list_display = [
        "lieferung_nr",
        "lieferdatum",
        "kunde",
        "lager",
        "art",
        "status",
        "waehrung",
        "dokumentensprache",
    ]
    list_filter = ["status", "art", "lager", "dokumentensprache"]
    search_fields = ["lieferung_nr", "kunde__name_firma", "sendungsreferenz"]
    inlines = [LieferPositionInline]
    actions = ["aktion_freigeben"]

    def get_readonly_fields(self, request, obj=None):
        if obj is not None and obj.ist_freigegeben:
            # Ein freigegebener Beleg wird nicht mehr veraendert.
            return [feld.name for feld in self.model._meta.fields]
        return ["status", "freigegeben_am"]

    @admin.action(description="Ausgewählte Lieferungen verbindlich freigeben")
    def aktion_freigeben(self, request, queryset):
        freigegeben = 0
        for lieferung in queryset:
            try:
                _, neu = lieferung_freigeben(
                    lieferung, benutzer=request.user.get_username()
                )
            except (FreigabeFehler, IntegrityError) as fehler:
                self.message_user(
                    request,
                    f"{lieferung}: {fehler}",
                    level=messages.ERROR,
                )
                continue
            if neu:
                freigegeben += 1
        if freigegeben:
            self.message_user(
                request,
                f"{freigegeben} Lieferung(en) freigegeben, Bestand abgebucht und "
                "Rechnung angelegt.",
                level=messages.SUCCESS,
            )


class RechnungPositionInline(admin.TabularInline):
    model = RechnungPosition
    extra = 0
    can_delete = False
    fields = ["position_nr", "sku", "bezeichnung_de", "menge", "einzelpreis", "summe"]
    readonly_fields = fields


class ZahlungInline(admin.TabularInline):
    model = Zahlung
    extra = 1
    fields = ["datum", "betrag", "notiz"]


@admin.register(Rechnung)
class RechnungAdmin(admin.ModelAdmin):
    list_display = [
        "rechnung_nr",
        "rechnungsdatum",
        "kunde",
        "gesamtbetrag",
        "waehrung",
        "zahlungsstatus_anzeige",
        "faelligkeitsdatum",
    ]
    list_filter = ["waehrung", "ust_ausgewiesen", "rechnungsdatum"]
    search_fields = ["rechnung_nr", "kunde__name_firma", "lieferung__lieferung_nr"]
    inlines = [RechnungPositionInline, ZahlungInline]

    def get_readonly_fields(self, request, obj=None):
        # Eine Rechnung ist ein historischer Beleg. Nur Zahlungen kommen hinzu.
        return [feld.name for feld in self.model._meta.fields]

    def has_add_permission(self, request):
        # Rechnungen entstehen ausschliesslich bei der Lieferfreigabe.
        return False


@admin.register(Zahlung)
class ZahlungAdmin(admin.ModelAdmin):
    list_display = ["rechnung", "datum", "betrag", "notiz"]
    list_filter = ["datum"]
    search_fields = ["rechnung__rechnung_nr"]


@admin.register(Saldenkorrektur)
class SaldenkorrekturAdmin(admin.ModelAdmin):
    """Liste der Korrekturen. "Hinzufügen" führt zum eigenen Formular mit
    Vorschau; gebuchte Korrekturen werden nicht geändert oder gelöscht."""

    list_display = ["datum", "kunde", "betrag", "waehrung", "begruendung", "erfasst_von"]
    list_filter = ["waehrung", "datum"]
    search_fields = ["kunde__name_firma", "kunde__kundennummer", "begruendung"]
    list_select_related = ["kunde"]

    def add_view(self, request, form_url="", extra_context=None):
        return redirect("erp:saldenkorrektur_neu")

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class VerkaufspositionInline(admin.TabularInline):
    model = Verkaufsposition
    extra = 0
    can_delete = False
    fields = ["position_nr", "kiotviet_code", "produktname", "produkt", "menge",
              "verkaufspreis", "positionsumsatz", "rabatt_anteil", "nettoumsatz",
              "ek_vnd", "ist_versandkosten", "warnung"]
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Verkaufsbeleg)
class VerkaufsbelegAdmin(admin.ModelAdmin):
    """Nur zum Nachsehen: Die Verkaufshistorie entsteht aus dem KiotViet-Import
    und aus freigegebenen Rechnungen, nie von Hand."""

    list_display = ["belegnummer", "quelle", "datum", "kundennummer", "kundenname",
                    "status", "gesamtbetrag", "versandkosten", "hat_positionen"]
    list_filter = ["quelle", "hat_positionen", "kunde_geloescht", "status"]
    search_fields = ["belegnummer", "kundennummer", "kundenname"]
    date_hierarchy = "datum"
    inlines = [VerkaufspositionInline]

    def get_readonly_fields(self, request, obj=None):
        return [feld.name for feld in self.model._meta.fields]

    def has_add_permission(self, request):
        return False


@admin.register(Verkaufsposition)
class VerkaufspositionAdmin(admin.ModelAdmin):
    list_display = ["beleg", "kiotviet_code", "produktname", "produkt", "menge",
                    "verkaufspreis", "nettoumsatz", "ist_versandkosten", "warnung"]
    list_filter = ["beleg__quelle", "ist_versandkosten"]
    search_fields = ["beleg__belegnummer", "kiotviet_code", "produktname"]
    list_select_related = ["beleg", "produkt"]
    raw_id_fields = ["beleg", "produkt"]

    def get_readonly_fields(self, request, obj=None):
        return [feld.name for feld in self.model._meta.fields]

    def has_add_permission(self, request):
        return False


@admin.register(Nummernkreis)
class NummernkreisAdmin(admin.ModelAdmin):
    list_display = ["schluessel", "jahr", "letzter_wert"]


admin.site.site_header = "Swiftsuite"
admin.site.site_title = "Swiftsuite"
admin.site.index_title = _("Verwaltung")
# Kein Link "Website anzeigen": Der Weg zurück ist der Knopf
# "Zurück zum Hauptmenü" in templates/admin/base_site.html.
admin.site.site_url = None

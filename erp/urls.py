from django.urls import path

from . import views

app_name = "erp"

urlpatterns = [
    path("", views.startseite, name="start"),
    path("produkte/", views.produktliste, name="produkte"),
    path("bewegungen/", views.bewegungsliste, name="bewegungen"),
    path("produkte/suche/", views.produkt_suche, name="produkt_suche"),

    path("lieferungen/", views.lieferungsliste, name="lieferungen"),
    path("lieferungen/neu/", views.lieferung_bearbeiten, name="lieferung_neu"),
    path("lieferungen/<int:pk>/", views.lieferung_detail, name="lieferung_detail"),
    path(
        "lieferungen/<int:pk>/bearbeiten/",
        views.lieferung_bearbeiten,
        name="lieferung_bearbeiten",
    ),
    path(
        "lieferungen/<int:pk>/freigeben/",
        views.lieferung_freigeben_view,
        name="lieferung_freigeben",
    ),
    path(
        "lieferungen/<int:pk>/lieferschein/",
        views.lieferschein,
        name="lieferschein",
    ),

    path("rechnungen/", views.rechnungsliste, name="rechnungen"),
    path("rechnungen/<int:pk>/", views.rechnung_detail, name="rechnung_detail"),
    path(
        "rechnungen/<int:pk>/zahlung/",
        views.zahlung_erfassen,
        name="zahlung_erfassen",
    ),
    path("rechnungen/<int:pk>/beleg/", views.rechnung_beleg, name="rechnung_beleg"),

    path("zahlungen/", views.zahlungsliste, name="zahlungen"),
    path("zahlungen/neu/", views.zahlung_neu, name="zahlung_neu"),

    path("konten/", views.kontenliste, name="konten"),
    path("konten/<int:pk>/", views.konto_detail, name="konto_detail"),
    path("konten/korrektur/", views.saldenkorrektur_neu, name="saldenkorrektur_neu"),

    path("berichte/", views.berichte_uebersicht, name="berichte"),
    path("berichte/kunden/", views.bericht_kunden, name="bericht_kunden"),
    path("berichte/produkte-monate/", views.bericht_produkte_monate, name="bericht_produkte_monate"),
    path("berichte/top-flop/", views.bericht_top_flop, name="bericht_top_flop"),
    path("berichte/bestellhaeufigkeit/", views.bericht_bestellhaeufigkeit, name="bericht_bestellhaeufigkeit"),
    path("berichte/bestellwert/", views.bericht_bestellwert, name="bericht_bestellwert"),
    path("berichte/kundenbindung/", views.bericht_kundenbindung, name="bericht_kundenbindung"),
    path("berichte/warenkorb/", views.bericht_warenkorb, name="bericht_warenkorb"),
    path("berichte/ladenhueter/", views.bericht_ladenhueter, name="bericht_ladenhueter"),
    path("berichte/preise-margen/", views.bericht_preise, name="bericht_preise"),
    path(
        "berichte/verkaufspositionen/",
        views.bericht_verkaufspositionen,
        name="bericht_verkaufspositionen",
    ),
]

"""Views von Swiftsuite.

Alle Seiten verlangen eine Anmeldung (LoginRequiredMiddleware in
config/settings.py). Einzige Ausnahme ist die Startseite: Ohne Anmeldung
zeigt sie das Anmeldeformular, danach die wichtigsten Vorgaenge des
Tagesgeschaefts als Kacheln.
"""

from decimal import Decimal

from django.contrib import messages
from django.contrib.auth import get_user_model, login
from django.contrib.auth.decorators import login_not_required, permission_required
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Max, Min, Q, Sum
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import translation
from django.utils.translation import gettext_lazy as _
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from . import konten
from .constants import SPRACHEN, belegtexte, sprache_oder_standard
from .forms import (
    AnmeldeForm,
    LieferPositionFormSet,
    LieferungForm,
    SaldenkorrekturForm,
    ZahlungForm,
    ZahlungseingangForm,
    produkt_anzeige,
)
from .models import (
    Firma,
    Kategorie,
    Kunde,
    Lagerbewegung,
    Lagerort,
    Lieferung,
    Produkt,
    Rechnung,
    Wechselkurs,
    Zahlung,
)
from .services import FreigabeFehler, lieferung_freigeben

SESSION_LAGER = "erp_lager_id"
PRODUKTE_PRO_SEITE = 100


def _aktives_lager(request):
    """Das Lager, auf das sich Bestandsangaben in der Oberflaeche beziehen."""
    lager_id = request.GET.get("lager") or request.session.get(SESSION_LAGER)
    lager = None
    if lager_id:
        lager = Lagerort.objects.filter(lager_id=lager_id).first()
    if lager is None:
        lager = Lagerort.standard()
    if lager is not None:
        request.session[SESSION_LAGER] = lager.lager_id
    return lager


def _benutzername(request):
    if request.user.is_authenticated:
        return request.user.get_username()
    return "Lokal"


def _grunddaten(request):
    """Werte, die in der Kopfzeile jeder Seite erscheinen."""
    lager = _aktives_lager(request)
    return {
        "firma": Firma.laden(),
        "sprachen": SPRACHEN,
        "aktives_lager": lager,
        "lagerorte": Lagerort.objects.filter(status="aktiv").order_by("lager_id"),
        "aktueller_kurs": Wechselkurs.aktueller("EUR", "VND"),
    }


def _offene_forderungen():
    """Summe der noch nicht bezahlten Rechnungsbetraege."""
    offen = Decimal("0.00")
    rechnungen = Rechnung.objects.annotate(bezahlt=Sum("zahlungen__betrag"))
    for rechnung in rechnungen:
        bezahlt = rechnung.bezahlt or Decimal("0.00")
        rest = rechnung.gesamtbetrag - bezahlt
        if rest > 0:
            offen += rest
    return offen


# ---------------------------------------------------------------------------
# Startseite: Anmeldung und Hauptmenue
# ---------------------------------------------------------------------------


def _kacheln():
    """Die wichtigsten Vorgaenge des Tagesgeschaefts, in dieser Reihenfolge."""
    neue_lieferung = reverse("erp:lieferung_neu")
    return [
        {
            "nr": 1,
            "titel": _("Neue Bestellung"),
            "zusatz": _("Lagerware"),
            "text": _("Ware aus dem Lager. Die Freigabe prüft und bucht den Bestand."),
            "url": f"{neue_lieferung}?art={Lieferung.Art.LAGER}",
            "symbol": "lager",
            "haupt": True,
        },
        {
            "nr": 2,
            "titel": _("Neue Bestellung"),
            "zusatz": _("Kundenbezogene Beschaffung"),
            "text": _("Ware wird eigens für den Kunden eingekauft. Eingang und Abgang werden zugleich gebucht."),
            "url": f"{neue_lieferung}?art={Lieferung.Art.KUNDENBEZOGEN}",
            "symbol": "strecke",
            "haupt": True,
        },
        {
            "nr": 3,
            "titel": _("Neuer Zahlungseingang"),
            "zusatz": "",
            "text": _("Zahlung einer offenen Rechnung zuordnen."),
            "url": reverse("erp:zahlung_neu"),
            "symbol": "zahlung",
        },
        {
            "nr": 4,
            "titel": _("Neues Produkt"),
            "zusatz": "",
            "text": _("Produkt mit Namen, Preisen und Kategorie anlegen."),
            "url": reverse("admin:erp_produkt_add"),
            "symbol": "produkt",
        },
        {
            "nr": 5,
            "titel": _("Neuer Umrechnungskurs"),
            "zusatz": "",
            "text": _("EUR/VND-Kurs mit Datum erfassen."),
            "url": reverse("admin:erp_wechselkurs_add"),
            "symbol": "kurs",
        },
        {
            "nr": 6,
            "titel": _("Berichte"),
            "zusatz": "",
            "text": _("Umsatz nach Kunde, Produkt und Monat – mit Filtern, Excel-Download und Diagrammen."),
            "url": reverse("erp:berichte"),
            "symbol": "bericht",
            "voll": True,
        },
    ]


@login_not_required
def startseite(request):
    """Startseite: ohne Anmeldung das Anmeldeformular, danach das Hauptmenue."""
    if not request.user.is_authenticated:
        weiter = request.POST.get("next") or request.GET.get("next") or ""
        if not url_has_allowed_host_and_scheme(
            weiter, allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        ):
            weiter = ""
        if request.method == "POST":
            form = AnmeldeForm(request, data=request.POST)
            if form.is_valid():
                login(request, form.get_user())
                return redirect(weiter or "erp:start")
        else:
            form = AnmeldeForm(request)
        return render(
            request,
            "erp/start.html",
            {
                "sprachen": SPRACHEN,
                "form": form,
                "weiter": weiter,
                "ohne_benutzer": not get_user_model().objects.exists(),
            },
        )

    daten = _grunddaten(request)
    daten.update(
        {
            "bereich": "start",
            "kacheln": _kacheln(),
            "anzahl_entwuerfe": Lieferung.objects.filter(
                status=Lieferung.Status.ENTWURF
            ).count(),
            "offene_forderungen": _offene_forderungen(),
        }
    )
    return render(request, "erp/start.html", daten)


# ---------------------------------------------------------------------------
# Produkte und Bestand
# ---------------------------------------------------------------------------


def produktliste(request):
    daten = _grunddaten(request)
    lager = daten["aktives_lager"]

    produkte = Produkt.objects.mit_bestand(lager)

    suche = (request.GET.get("q") or "").strip()
    if suche:
        produkte = produkte.filter(
            Q(name_de__icontains=suche)
            | Q(name_en__icontains=suche)
            | Q(name_vi__icontains=suche)
            | Q(marke__icontains=suche)
            | Q(kiotviet_code__icontains=suche)
            | Q(sku_intern__icontains=suche)
            | Q(sku_lieferant__icontains=suche)
            | Q(produkt_id__icontains=suche)
        )

    # Gefiltert wird ueber den Code. Eine Hauptkategorie zeigt auch alle
    # Produkte ihrer Unterkategorien.
    kategorie = request.GET.get("kategorie") or ""
    if kategorie:
        produkte = produkte.filter(
            Q(kategorie__code=kategorie) | Q(kategorie__oberkategorie__code=kategorie)
        )

    alle_zeigen = request.GET.get("alle") == "1"
    if not alle_zeigen:
        produkte = produkte.filter(aktiv=True)

    nur_knapp = request.GET.get("knapp") == "1"
    if nur_knapp:
        produkte = produkte.filter(bestand_summe__lt=F("mindestbestand"))

    produkte = produkte.select_related("kategorie__oberkategorie").order_by("name_de")

    # Bei mehreren tausend Artikeln wird die Liste seitenweise angezeigt.
    seite = Paginator(produkte, PRODUKTE_PRO_SEITE).get_page(request.GET.get("seite"))
    kurs = daten["aktueller_kurs"]
    for produkt in seite:
        produkt.ek_vnd = produkt.einkaufspreis_in_vnd(kurs)
    filter_ohne_seite = request.GET.copy()
    filter_ohne_seite.pop("seite", None)

    knapp_gesamt = (
        Produkt.objects.filter(aktiv=True)
        .mit_bestand(lager)
        .filter(bestand_summe__lt=F("mindestbestand"))
        .count()
    )

    daten.update(
        {
            "bereich": "produkte",
            "produkte": seite,
            "seite": seite,
            "filter_query": filter_ohne_seite.urlencode(),
            "suche": suche,
            "kategorie": kategorie,
            "kategoriebaum": Kategorie.baum(),
            "alle_zeigen": alle_zeigen,
            "nur_knapp": nur_knapp,
            "anzahl_aktiv": Produkt.objects.filter(aktiv=True).count(),
            "anzahl_knapp": knapp_gesamt,
            "anzahl_entwuerfe": Lieferung.objects.filter(
                status=Lieferung.Status.ENTWURF
            ).count(),
            "offene_forderungen": _offene_forderungen(),
        }
    )
    return render(request, "erp/produkte.html", daten)


PRODUKTSUCHE_TREFFER = 20


def produkt_suche(request):
    """Such-Schnittstelle fuer das Produktfeld im Lieferformular.

    Liefert hoechstens 20 aktive Produkte als JSON. Gesucht wird in den
    drei Namen, Marke, SKU, Produkt-ID und KiotViet-Code. Mehrere Woerter
    muessen alle vorkommen, die Reihenfolge ist egal ("wmf flasche").
    """
    suche = (request.GET.get("q") or "").strip()
    if len(suche) < 2:
        return JsonResponse({"treffer": []})

    produkte = Produkt.objects.filter(aktiv=True)
    for wort in suche.split():
        produkte = produkte.filter(
            Q(name_de__icontains=wort)
            | Q(name_en__icontains=wort)
            | Q(name_vi__icontains=wort)
            | Q(marke__icontains=wort)
            | Q(sku_intern__icontains=wort)
            | Q(produkt_id__icontains=wort)
            | Q(kiotviet_code__icontains=wort)
        )
    sprache = translation.get_language()
    treffer = [
        {
            "id": produkt.pk,
            "text": produkt_anzeige(produkt, sprache),
            "preis": f"{produkt.verkaufspreis_vnd:,.0f}".replace(",", "."),
        }
        for produkt in produkte.order_by("name_de")[:PRODUKTSUCHE_TREFFER]
    ]
    return JsonResponse({"treffer": treffer})


def bewegungsliste(request):
    daten = _grunddaten(request)
    bewegungen = (
        Lagerbewegung.objects.select_related("produkt", "lager")
        .order_by("-datum", "-pk")[:300]
    )
    daten["bereich"] = "bewegungen"
    daten["bewegungen"] = bewegungen
    return render(request, "erp/bewegungen.html", daten)


# ---------------------------------------------------------------------------
# Lieferungen
# ---------------------------------------------------------------------------


def lieferungsliste(request):
    daten = _grunddaten(request)
    daten["bereich"] = "lieferungen"
    daten["lieferungen"] = (
        Lieferung.objects.select_related("kunde", "lager")
        .prefetch_related("positionen")
        .order_by("-lieferdatum", "-pk")
    )
    return render(request, "erp/lieferungen.html", daten)


def lieferung_bearbeiten(request, pk=None):
    """Legt eine Lieferung an oder bearbeitet einen Entwurf."""
    lieferung = get_object_or_404(Lieferung, pk=pk) if pk else None

    if lieferung is not None and lieferung.ist_freigegeben:
        messages.warning(
            request,
            "Freigegebene Lieferungen können nicht mehr geändert werden.",
        )
        return redirect("erp:lieferung_detail", pk=lieferung.pk)

    if request.method == "POST":
        form = LieferungForm(request.POST, instance=lieferung)
        formset = LieferPositionFormSet(request.POST, instance=lieferung)
        if form.is_valid() and formset.is_valid():
            with transaction.atomic():
                gespeichert = form.save()
                formset.instance = gespeichert
                formset.save()
            messages.success(
                request,
                f"Lieferung {gespeichert.lieferung_nr} gespeichert.",
            )
            return redirect("erp:lieferung_detail", pk=gespeichert.pk)
        messages.error(request, "Bitte die markierten Felder prüfen.")
    else:
        anfang = {}
        art = request.GET.get("art")
        if lieferung is None and art in Lieferung.Art.values:
            anfang["art"] = art
        form = LieferungForm(instance=lieferung, initial=anfang)
        formset = LieferPositionFormSet(instance=lieferung)

    art = form["art"].value() or Lieferung.Art.LAGER
    daten = _grunddaten(request)
    daten.update(
        {
            "bereich": "lieferungen",
            "form": form,
            "formset": formset,
            "lieferung": lieferung,
            "ist_neu": lieferung is None,
            "kundenbezogen": art == Lieferung.Art.KUNDENBEZOGEN,
            # Standard-Bestellart je Kunde; das Formular waehlt sie bei einer
            # neuen Bestellung mit der Kundenauswahl vor.
            "kunden_bestellart": {
                str(pk): bestellart
                for pk, bestellart in Kunde.objects.values_list(
                    "pk", "standard_bestellart"
                )
            },
        }
    )
    return render(request, "erp/lieferung_form.html", daten)


def lieferung_detail(request, pk):
    daten = _grunddaten(request)
    lieferung = get_object_or_404(
        Lieferung.objects.select_related("kunde", "lager"), pk=pk
    )
    positionen = list(
        lieferung.positionen.select_related("produkt").order_by("position_nr", "pk")
    )
    rechnung = Rechnung.objects.filter(lieferung=lieferung).first()

    daten.update(
        {
            "bereich": "lieferungen",
            "lieferung": lieferung,
            "positionen": positionen,
            "rechnung": rechnung,
            "alle_bestaende_reichen": all(p.bestand_reicht for p in positionen),
        }
    )
    return render(request, "erp/lieferung_detail.html", daten)


@require_POST
def lieferung_freigeben_view(request, pk):
    lieferung = get_object_or_404(Lieferung, pk=pk)
    try:
        rechnung, neu_erzeugt = lieferung_freigeben(
            lieferung, benutzer=_benutzername(request)
        )
    except FreigabeFehler as fehler:
        messages.error(request, str(fehler))
        return redirect("erp:lieferung_detail", pk=pk)
    except IntegrityError:
        # Greift, wenn zu dieser Lieferung schon Lagerbewegungen existieren.
        messages.error(
            request,
            "Diese Lieferung wurde bereits freigegeben. Es wurde nichts "
            "doppelt gebucht.",
        )
        return redirect("erp:lieferung_detail", pk=pk)

    if neu_erzeugt and lieferung.ist_kundenbezogen:
        messages.success(
            request,
            f"Lieferung {lieferung.lieferung_nr} freigegeben. Wareneingang und "
            f"Abgang gebucht, Rechnung {rechnung.rechnung_nr} angelegt.",
        )
    elif neu_erzeugt:
        messages.success(
            request,
            f"Lieferung {lieferung.lieferung_nr} freigegeben, Bestand abgebucht "
            f"und Rechnung {rechnung.rechnung_nr} angelegt.",
        )
    else:
        messages.info(
            request,
            "Die Lieferung war bereits freigegeben. Es wurde nichts verändert.",
        )

    if rechnung is None:
        return redirect("erp:lieferung_detail", pk=pk)
    return redirect("erp:rechnung_detail", pk=rechnung.pk)


def lieferschein(request, pk):
    """Druckfertiger Lieferschein in der Dokumentensprache der Lieferung."""
    lieferung = get_object_or_404(
        Lieferung.objects.select_related("kunde", "lager"), pk=pk
    )
    sprache = sprache_oder_standard(
        request.GET.get("sprache") or lieferung.dokumentensprache
    )
    return render(
        request,
        "erp/beleg_lieferschein.html",
        {
            "firma": Firma.laden(),
            "sprachen": SPRACHEN,
            "lieferung": lieferung,
            "positionen": lieferung.positionen.select_related("produkt").order_by(
                "position_nr", "pk"
            ),
            "sprache": sprache,
            "t": belegtexte(sprache),
        },
    )


# ---------------------------------------------------------------------------
# Rechnungen und Zahlungen
# ---------------------------------------------------------------------------


def rechnungsliste(request):
    daten = _grunddaten(request)
    daten["bereich"] = "rechnungen"
    daten["rechnungen"] = (
        Rechnung.objects.select_related("kunde", "lieferung")
        .prefetch_related("zahlungen")
        .order_by("-rechnungsdatum", "-pk")
    )
    daten["offene_forderungen"] = _offene_forderungen()
    return render(request, "erp/rechnungen.html", daten)


def rechnung_detail(request, pk):
    daten = _grunddaten(request)
    rechnung = get_object_or_404(
        Rechnung.objects.select_related("kunde", "lieferung"), pk=pk
    )
    daten.update(
        {
            "bereich": "rechnungen",
            "rechnung": rechnung,
            "positionen": rechnung.positionen.order_by("position_nr", "pk"),
            "zahlungen": rechnung.zahlungen.order_by("datum", "pk"),
            "zahlungsform": ZahlungForm(initial={"betrag": rechnung.offener_betrag}),
        }
    )
    return render(request, "erp/rechnung_detail.html", daten)


@require_POST
def zahlung_erfassen(request, pk):
    rechnung = get_object_or_404(Rechnung, pk=pk)
    form = ZahlungForm(request.POST)
    if form.is_valid():
        zahlung = form.save(commit=False)
        zahlung.rechnung = rechnung
        zahlung.save()
        messages.success(request, "Zahlung erfasst.")
    else:
        fehler = "; ".join(
            f"{feld}: {', '.join(texte)}" for feld, texte in form.errors.items()
        )
        messages.error(request, f"Zahlung nicht gespeichert. {fehler}")
    return redirect("erp:rechnung_detail", pk=pk)


def zahlungsliste(request):
    """Alle Zahlungseingaenge, neueste zuerst, dazu die offenen Rechnungen."""
    daten = _grunddaten(request)
    rechnungen = Rechnung.objects.select_related("kunde").order_by("rechnungsdatum", "pk")
    offene = [r for r in rechnungen if r.offener_betrag > 0]
    daten.update(
        {
            "bereich": "zahlungen",
            "zahlungen": Zahlung.objects.select_related("rechnung").order_by(
                "-datum", "-pk"
            )[:300],
            "offene_rechnungen": offene,
            "offene_forderungen": _offene_forderungen(),
        }
    )
    return render(request, "erp/zahlungen.html", daten)


def zahlung_neu(request):
    """Neuer Zahlungseingang: Rechnung waehlen, Betrag und Datum erfassen."""
    if request.method == "POST":
        form = ZahlungseingangForm(request.POST)
        if form.is_valid():
            zahlung = form.save()
            rechnung = zahlung.rechnung
            messages.success(
                request,
                f"Zahlung zu Rechnung {rechnung.rechnung_nr} erfasst.",
            )
            if rechnung.offener_betrag < 0:
                messages.warning(
                    request,
                    f"Rechnung {rechnung.rechnung_nr} ist jetzt überzahlt.",
                )
            return redirect("erp:zahlungen")
        messages.error(request, "Bitte die markierten Felder prüfen.")
    else:
        anfang = {}
        rechnung = Rechnung.objects.filter(pk=request.GET.get("rechnung") or 0).first()
        if rechnung is not None:
            anfang = {"rechnung": rechnung.pk, "betrag": rechnung.offener_betrag}
        form = ZahlungseingangForm(initial=anfang)

    daten = _grunddaten(request)
    daten.update({"bereich": "zahlungen", "form": form})
    return render(request, "erp/zahlung_form.html", daten)


def rechnung_beleg(request, pk):
    """Druckfertige Rechnung in der Dokumentensprache des Belegs."""
    rechnung = get_object_or_404(
        Rechnung.objects.select_related("kunde", "lieferung"), pk=pk
    )
    sprache = sprache_oder_standard(
        request.GET.get("sprache") or rechnung.dokumentensprache
    )
    return render(
        request,
        "erp/beleg_rechnung.html",
        {
            "firma": Firma.laden(),
            "sprachen": SPRACHEN,
            "rechnung": rechnung,
            "positionen": rechnung.positionen.order_by("position_nr", "pk"),
            "sprache": sprache,
            "t": belegtexte(sprache),
        },
    )


# ---------------------------------------------------------------------------
# Kundenkonten (Roadmap E9e)
# ---------------------------------------------------------------------------

KONTEN_PRO_SEITE = 100


def kontenliste(request):
    """Uebersicht aller Kundenkonten mit Saldo, je Waehrung eine Zeile."""
    daten = _grunddaten(request)
    auswahl = request.GET.get("zeige") or "bewegt"
    suche = (request.GET.get("q") or "").strip()
    zeilen = konten.uebersicht()
    summen = konten.summen(zeilen)
    zeilen = konten.filtern(zeilen, auswahl, suche)

    ohne_seite = request.GET.copy()
    ohne_seite.pop("seite", None)
    seite = Paginator(zeilen, KONTEN_PRO_SEITE).get_page(request.GET.get("seite"))
    daten.update(
        {
            "bereich": "konten",
            "seite": seite,
            "bericht_qs": ohne_seite.urlencode(),
            "summen": summen,
            "auswahl": auswahl,
            "auswahlliste": konten.AUSWAHL,
            "suche": suche,
        }
    )
    return render(request, "erp/konten.html", daten)


def konto_detail(request, pk):
    """Kontoauszug eines Kunden; mit ?format=xlsx als Excel-Datei."""
    kunde = get_object_or_404(Kunde, pk=pk)
    auszuege = konten.auszuege(kunde)
    if request.GET.get("format") == "xlsx":
        return konten.auszug_excel(kunde, auszuege)
    daten = _grunddaten(request)
    daten.update({"bereich": "konten", "kunde": kunde, "auszuege": auszuege,
                  "zahlungsziel": konten.zahlungsziel(kunde, daten["firma"])})
    return render(request, "erp/konto_detail.html", daten)


@permission_required("erp.add_saldenkorrektur", raise_exception=True)
def saldenkorrektur_neu(request):
    """Saldenkorrektur in zwei Schritten: Eingabe, Vorschau, dann Buchung.

    Die Vorschau schickt den angezeigten alten Saldo mit. Hat er sich bis zur
    Bestaetigung geaendert (oder wird doppelt geklickt), wird nicht gebucht,
    sondern eine neue Vorschau gezeigt.
    """
    vorschau = None
    if request.method == "POST":
        form = SaldenkorrekturForm(request.POST)
        if form.is_valid():
            kunde = form.cleaned_data["kunde"]
            waehrung = form.cleaned_data["waehrung"]
            with transaction.atomic():
                alt = konten.saldo(kunde, waehrung)
                differenz = form.differenz(alt)
                aktion = request.POST.get("aktion")
                if differenz == 0:
                    form.add_error("betrag", _("Der Saldo ändert sich dadurch nicht."))
                elif aktion == "buchen" and request.POST.get("alter_saldo") == str(alt):
                    korrektur = form.save(commit=False)
                    korrektur.betrag = differenz
                    korrektur.erfasst_von = _benutzername(request)
                    korrektur.save()
                    messages.success(request, _("Saldenkorrektur gebucht."))
                    return redirect("erp:konto_detail", pk=kunde.pk)
                elif aktion != "zurueck":
                    if aktion == "buchen":
                        messages.warning(request, _(
                            "Der Saldo hat sich inzwischen geändert. Bitte die Vorschau noch einmal prüfen."
                        ))
                    vorschau = {"kunde": kunde, "waehrung": waehrung, "alt": alt,
                                "differenz": differenz, "neu": alt + differenz}
    else:
        kunde = Kunde.objects.filter(pk=request.GET.get("kunde") or 0).first()
        form = SaldenkorrekturForm(initial={
            "kunde": kunde.pk if kunde else None,
            "waehrung": kunde.zahlungswaehrung if kunde else Firma.laden().standard_waehrung,
        })
    daten = _grunddaten(request)
    daten.update({"bereich": "konten", "form": form, "vorschau": vorschau})
    return render(request, "erp/saldenkorrektur.html", daten)


# ---------------------------------------------------------------------------
# Berichte (Roadmap E5)
# ---------------------------------------------------------------------------

BERICHT_ZEILEN_PRO_SEITE = 100


def _berichtsdaten(request, titel, slug, zusatz=None):
    """Gemeinsamer Rahmen aller Berichtsseiten: Filter, Auswahllisten, Links.

    zusatz: berichtseigene Parameter (z. B. Sortierung), die beim Anwenden
    der Filter erhalten bleiben sollen.
    """
    from . import berichte

    f = berichte.BerichtFilter.aus_anfrage(request.GET)
    daten = _grunddaten(request)
    zusatz = {k: v for k, v in (zusatz or {}).items() if v}
    from urllib.parse import urlencode

    daten.update({
        "zusatzparameter": zusatz,
        "bericht_qs": "&".join(x for x in [f.querystring(), urlencode(zusatz)] if x),
        "bereich": "berichte",
        "bericht_titel": titel,
        "bericht_slug": slug,
        "filter": f,
        "filter_qs": f.querystring(),
        "filter_beschreibung": f.beschreibung(),
        "datenbasen": berichte.DATENBASEN,
        "schnellwahlen": berichte.SCHNELLWAHL,
        "vergleiche": berichte.VERGLEICHE,
        "kategorien": Kategorie.baum(),
        "kundenauswahl": berichte.kundenauswahl(),
        "berichtsliste": berichte.BERICHTE,
        "stichtag": berichte.stichtag(),
    })
    return f, daten


def berichte_uebersicht(request):
    """Startseite der Berichte: Kennzahlen fuer die Filter und alle Berichte."""
    from . import berichte
    from .models import Verkaufsbeleg

    f, daten = _berichtsdaten(request, _("Berichte"), "")
    aktuell = berichte.kennzahlen(f)
    vergleich = None
    zeitraum = f.vergleichszeitraum()
    if zeitraum:
        alt = berichte.kennzahlen(f, zeitraum)
        vergleich = {
            schluessel: berichte.veraenderung(aktuell[schluessel] or 0, alt[schluessel] or 0)
            for schluessel in ("umsatz", "bestellungen", "kunden", "schnitt")
        }
        vergleich["werte"] = alt
    bestand = Verkaufsbeleg.objects.aggregate(
        anzahl=Count("pk"), erstes=Min("datum"), letztes=Max("datum"), importiert=Max("importiert_am")
    )
    daten.update({"kennzahlen": aktuell, "vergleich": vergleich, "bestand": bestand})
    return render(request, "erp/berichte.html", daten)


def bericht_verkaufspositionen(request):
    """Rohdaten: eine Zeile je Verkaufsposition mit allen Merkmalen,
    z. B. fuer eigene Auswertungen in Excel oder Tableau."""
    from . import berichte

    f, daten = _berichtsdaten(request, _("Verkaufspositionen (Rohdaten)"), "verkaufspositionen")
    qs = (
        berichte.positionen(f)
        .select_related("beleg", "produkt__kategorie__oberkategorie")
        .order_by("-beleg__datum", "beleg__belegnummer", "position_nr")
    )

    def zeile(p):
        kategorie = p.produkt.kategorie if p.produkt_id and p.produkt.kategorie_id else None
        haupt = kategorie.hauptkategorie if kategorie else None
        return [
            p.beleg.datum, p.beleg.belegnummer, p.beleg.get_quelle_display(),
            p.beleg.kundennummer, p.beleg.kundenname, p.kiotviet_code,
            berichte.produktname(p, f.sprache),
            haupt.name(f.sprache) if haupt else "",
            kategorie.name(f.sprache) if kategorie and not kategorie.ist_hauptkategorie else "",
            p.produkt.marke if p.produkt_id else "",
            p.menge, p.verkaufspreis, p.rabatt_anteil, p.nettoumsatz,
        ]

    if request.GET.get("format") == "xlsx":
        with translation.override(f.sprache):
            spalten = [
                (_("Datum"), "datum"), (_("Beleg"), "text"), (_("Quelle"), "text"),
                (_("Kundennummer"), "text"), (_("Kunde"), "text"), (_("Artikelcode"), "text"),
                (_("Produkt"), "text"), (_("Hauptkategorie"), "text"), (_("Unterkategorie"), "text"),
                (_("Marke"), "text"), (_("Menge"), "menge"), (_("Preis/Stück"), "geld"),
                (_("Rabattanteil"), "geld"), (_("Nettoumsatz"), "geld"),
            ]
            spalten = [(str(n), a) for n, a in spalten]
            titel = str(_("Verkaufspositionen (Rohdaten)"))
        return berichte.excel_antwort(
            titel, f, spalten, [zeile(p) for p in qs.iterator(chunk_size=2000)],
            "verkaufspositionen",
        )

    summen = qs.aggregate(umsatz=Sum("nettoumsatz"), menge=Sum("menge"), anzahl=Count("pk"))
    seite = Paginator(qs, BERICHT_ZEILEN_PRO_SEITE).get_page(request.GET.get("seite"))
    daten.update({"seite": seite, "zeilen": [zeile(p) for p in seite], "summen": summen})
    return render(request, "erp/bericht_verkaufspositionen.html", daten)


def _prozent_als_anteil(wert):
    return float(wert) / 100 if wert is not None else None


def bericht_kunden(request):
    """Bericht 3: Umsatz und Gewinn je Kunde."""
    from . import berichte

    sortierung = request.GET.get("sortierung") or "umsatz"
    if sortierung not in berichte.KUNDEN_SORTIERUNG:
        sortierung = "umsatz"
    f, daten = _berichtsdaten(
        request, _("Umsatz und Gewinn je Kunde"), "kunden",
        {"sortierung": "" if sortierung == "umsatz" else sortierung},
    )
    zeilen, summen = berichte.bericht_kunden(f, sortierung)

    if request.GET.get("format") == "xlsx":
        with translation.override(f.sprache):
            spalten = [
                (_("Rang"), "menge"), (_("Kundennummer"), "text"), (_("Kunde"), "text"),
                (_("Umsatz netto"), "geld"), (_("Anteil"), "prozent"), (_("Bestellungen"), "menge"),
                (_("Ø Bestellwert"), "geld"), (_("Letzte Bestellung"), "datum"),
                (_("Rohertrag"), "geld"), (_("Marge"), "prozent"), (_("EK-Abdeckung"), "prozent"),
                (_("Umsatz Vergleichszeitraum"), "geld"), (_("Veränderung"), "prozent"),
            ]
            spalten = [(str(n), a) for n, a in spalten]
            titel = str(_("Umsatz und Gewinn je Kunde"))
        werte = [[
            z["rang"], z["kundennummer"], z["name"], z["umsatz"], _prozent_als_anteil(z["anteil"]),
            z["bestellungen"], z["schnitt"], z["letzte"], z["rohertrag"],
            _prozent_als_anteil(z["marge"]), _prozent_als_anteil(z["ek_abdeckung"]),
            z["vorher"], _prozent_als_anteil(z["veraenderung"]),
        ] for z in zeilen]
        return berichte.excel_antwort(titel, f, spalten, werte, "umsatz-je-kunde")

    seite = Paginator(zeilen, BERICHT_ZEILEN_PRO_SEITE).get_page(request.GET.get("seite"))
    top = [z for z in zeilen if z["umsatz"]][:15]
    daten.update({
        "seite": seite,
        "summen": summen,
        "sortierung": sortierung,
        "mit_vergleich": bool(f.vergleichszeitraum()),
        "diagramm": {
            "typ": "balken",
            "hoehe": 80 + 30 * len(top),
            "beschriftungen": [f"{z['name'] or z['kundennummer']}" for z in top],
            "reihen": [{"name": str(_("Umsatz netto")), "werte": [float(z["umsatz"]) for z in top]}]
            + ([{"name": str(_("Vergleichszeitraum")), "werte": [float(z["vorher"] or 0) for z in top]}]
               if f.vergleichszeitraum() else []),
        },
    })
    return render(request, "erp/bericht_kunden.html", daten)


def bericht_produkte_monate(request):
    """Bericht 1: Umsatz und Absatz je Produkt (oder Kategorie) und Monat."""
    from . import berichte

    ebene = request.GET.get("ebene") or "produkt"
    if ebene not in dict(berichte.EBENEN):
        ebene = "produkt"
    wert = request.GET.get("wert") or "umsatz"
    if wert not in dict(berichte.WERTE):
        wert = "umsatz"
    f, daten = _berichtsdaten(
        request, _("Umsatz und Absatz je Produkt und Monat"), "produkte-monate",
        {"ebene": "" if ebene == "produkt" else ebene, "wert": "" if wert == "umsatz" else wert},
    )
    monate, zeilen, summen, gesamt = berichte.bericht_produkte_monate(f, ebene, wert)
    format_ = "geld" if wert == "umsatz" else "menge"

    if request.GET.get("format") == "xlsx":
        with translation.override(f.sprache):
            ebene_name = str(dict(berichte.EBENEN)[ebene])
            spalten = [(ebene_name, "text"),
                       (str(_("Code") if ebene == "produkt" else _("Hauptkategorie")), "text")]
            spalten += [(m.strftime("%m/%Y"), format_) for m in monate]
            spalten += [(str(_("Gesamt")), format_), (str(_("Anteil")), "prozent")]
            titel = f"{_('Umsatz und Absatz je Produkt und Monat')} – {dict(berichte.WERTE)[wert]}"
            werte = [[z["name"], z["code"], *z["werte"], z["summe"], _prozent_als_anteil(z["anteil"])]
                     for z in zeilen]
            werte.append([str(_("Gesamt")), "", *summen, gesamt, 1 if gesamt else None])
        return berichte.excel_antwort(titel, f, spalten, werte, "produkte-monate")

    angezeigt = zeilen[:BERICHT_ZEILEN_PRO_SEITE]
    top = zeilen[:5]
    beschriftungen = [m.strftime("%m/%y") for m in monate]
    daten.update({
        "ebene": ebene, "wert": wert, "ebenen": berichte.EBENEN, "werte_auswahl": berichte.WERTE,
        "monate": monate, "zeilen": angezeigt, "weitere": len(zeilen) - len(angezeigt),
        "anzahl_zeilen": len(zeilen), "summen": summen, "gesamt": gesamt, "format": format_,
        "diagramm": {
            "typ": "linie",
            "beschriftungen": beschriftungen,
            "reihen": [{"name": str(_("Gesamt")), "werte": [float(x) for x in summen]}]
            + [{"name": z["name"][:40], "werte": [float(x) for x in z["werte"]]} for z in top],
        } if monate else None,
    })
    return render(request, "erp/bericht_produkte_monate.html", daten)


def _excel_titel_spalten(f, titel, spalten):
    """Uebersetzt Titel und Spaltenueberschriften in die Berichtssprache."""
    with translation.override(f.sprache):
        return str(titel), [(str(n), a) for n, a in spalten]


def bericht_top_flop(request):
    """Bericht 2: Top- und Flop-Produkte."""
    from . import berichte

    nach = request.GET.get("nach") or "umsatz"
    if nach not in dict(berichte.TOP_NACH):
        nach = "umsatz"
    f, daten = _berichtsdaten(request, _("Top- und Flop-Produkte"), "top-flop",
                              {"nach": "" if nach == "umsatz" else nach})
    top, rueckgaenge, zeitraum, summen = berichte.bericht_top_flop(f, nach)

    if request.GET.get("format") == "xlsx":
        titel, spalten = _excel_titel_spalten(f, _("Top- und Flop-Produkte"), [
            (_("Rang"), "menge"), (_("Produkt"), "text"), (_("Code"), "text"), (_("Kategorie"), "text"),
            (_("Umsatz netto"), "geld"), (_("Anteil"), "prozent"), (_("Menge"), "menge"),
            (_("Kunden"), "menge"), (_("Bestellungen"), "menge"), (_("Ø Preis/Stück"), "geld"),
            (_("Umsatz Vergleichszeitraum"), "geld"), (_("Veränderung"), "prozent"),
        ])
        werte = [[z["rang"], z["name"], z["code"], z["kategorie"], z["umsatz"],
                  _prozent_als_anteil(z["anteil"]), z["menge"], z["kunden"], z["bestellungen"],
                  z["preis"], z["vorher"], _prozent_als_anteil(z["veraenderung"])] for z in top]
        return berichte.excel_antwort(titel, f, spalten, werte, "top-flop-produkte")

    grafik = top[:15]
    daten.update({
        "top": top, "rueckgaenge": rueckgaenge, "vergleich_von_bis": zeitraum, "summen": summen,
        "nach": nach, "nach_auswahl": berichte.TOP_NACH,
        "diagramm": {
            "typ": "balken", "hoehe": 80 + 30 * len(grafik),
            "beschriftungen": [z["name"] for z in grafik],
            "reihen": [{"name": str(dict(berichte.TOP_NACH)[nach]), "werte": [float(z[nach]) for z in grafik]}],
        },
    })
    return render(request, "erp/bericht_top_flop.html", daten)


def bericht_bestellhaeufigkeit(request):
    """Bericht 4: Bestellhaeufigkeit und ueberfaellige Kunden."""
    from . import berichte

    nur = request.GET.get("nur") or ""
    if nur not in ("", "ueberfaellig", "aktiv", "einmalig", "inaktiv"):
        nur = ""
    f, daten = _berichtsdaten(request, _("Bestellhäufigkeit"), "bestellhaeufigkeit", {"nur": nur})
    zeilen, summen = berichte.bericht_bestellhaeufigkeit(f)
    if nur:
        zeilen = [z for z in zeilen if z["status"] == nur]
    statusnamen = {"ueberfaellig": _("überfällig"), "aktiv": _("regelmäßig"), "einmalig": _("einmalig"),
                   "inaktiv": _("inaktiv")}

    if request.GET.get("format") == "xlsx":
        titel, spalten = _excel_titel_spalten(f, _("Bestellhäufigkeit"), [
            (_("Kundennummer"), "text"), (_("Kunde"), "text"), (_("Status"), "text"),
            (_("Bestellungen"), "menge"), (_("Bestelltage"), "menge"), (_("Umsatz netto"), "geld"),
            (_("Erste Bestellung"), "datum"), (_("Letzte Bestellung"), "datum"),
            (_("Ø Tage zwischen Bestellungen"), "menge"), (_("Tage seit letzter Bestellung"), "menge"),
        ])
        with translation.override(f.sprache):
            werte = [[z["kundennummer"], z["name"], str(statusnamen[z["status"]]), z["bestellungen"],
                      z["bestelltage"], z["umsatz"], z["erste"], z["letzte"],
                      round(z["schnitt_tage"]) if z["schnitt_tage"] is not None else None, z["seit"]]
                     for z in zeilen]
        return berichte.excel_antwort(titel, f, spalten, werte, "bestellhaeufigkeit")

    seite = Paginator(zeilen, BERICHT_ZEILEN_PRO_SEITE).get_page(request.GET.get("seite"))
    for z in seite:
        z["statusname"] = statusnamen[z["status"]]
    daten.update({"seite": seite, "summen": summen, "nur": nur})
    return render(request, "erp/bericht_bestellhaeufigkeit.html", daten)


def bericht_bestellwert(request):
    """Bericht 5: Durchschnittlicher Bestellwert je Monat und Kunde."""
    from . import berichte

    f, daten = _berichtsdaten(request, _("Ø Bestellwert"), "bestellwert")
    monate, kunden, summen = berichte.bericht_bestellwert(f)

    if request.GET.get("format") == "xlsx":
        titel, spalten = _excel_titel_spalten(f, _("Ø Bestellwert"), [
            (_("Monat"), "text"), (_("Bestellungen"), "menge"), (_("Umsatz netto"), "geld"),
            (_("Ø Bestellwert"), "geld"), (_("Median"), "geld"), (_("Größte Bestellung"), "geld"),
        ])
        werte = [[z["monat"].strftime("%m/%Y"), z["bestellungen"], z["umsatz"], z["schnitt"],
                  z["median"], z["max"]] for z in monate]
        return berichte.excel_antwort(titel, f, spalten, werte, "bestellwert")

    daten.update({
        "monate": monate, "kunden": kunden[:BERICHT_ZEILEN_PRO_SEITE], "summen": summen,
        "diagramm": {
            "typ": "linie",
            "beschriftungen": [z["monat"].strftime("%m/%y") for z in monate],
            "reihen": [
                {"name": str(_("Ø Bestellwert")), "werte": [float(z["schnitt"]) for z in monate]},
                {"name": str(_("Median")), "werte": [float(z["median"]) for z in monate]},
            ],
        } if monate else None,
    })
    return render(request, "erp/bericht_bestellwert.html", daten)


def bericht_kundenbindung(request):
    """Bericht 7: Kundenbindung und Kohorten."""
    from . import berichte

    try:
        fenster = int(request.GET.get("fenster") or 6)
    except ValueError:
        fenster = 6
    if fenster not in dict(berichte.FENSTER):
        fenster = 6
    f, daten = _berichtsdaten(request, _("Kundenbindung"), "kundenbindung",
                              {"fenster": "" if fenster == 6 else fenster})
    zeilen, kohorten, jahre = berichte.bericht_kundenbindung(f, fenster)

    if request.GET.get("format") == "xlsx":
        titel, spalten = _excel_titel_spalten(f, _("Kundenbindung"), [
            (_("Monat"), "text"), (_("Aktive Kunden"), "menge"), (_("Neu"), "menge"),
            (_("Wiederkehrend"), "menge"), (_("Reaktiviert"), "menge"), (_("Verloren"), "menge"),
        ])
        werte = [[z["monat"].strftime("%m/%Y"), z["aktiv"], z["neu"], z["wiederkehrend"],
                  z["reaktiviert"], z["verloren"]] for z in zeilen]
        return berichte.excel_antwort(titel, f, spalten, werte, "kundenbindung")

    daten.update({
        "zeilen": zeilen, "kohorten": kohorten, "jahre": jahre, "fenster": fenster,
        "fenster_auswahl": berichte.FENSTER,
        "diagramm": {
            "typ": "stapel", "hoehe": 320,
            "beschriftungen": [z["monat"].strftime("%m/%y") for z in zeilen],
            "reihen": [
                {"name": str(_("Wiederkehrend")), "werte": [z["wiederkehrend"] for z in zeilen], "farbe": "#10416c"},
                {"name": str(_("Reaktiviert")), "werte": [z["reaktiviert"] for z in zeilen], "farbe": "#20b2bf"},
                {"name": str(_("Neu")), "werte": [z["neu"] for z in zeilen], "farbe": "#4c9a2a"},
                {"name": str(_("Verloren")), "werte": [-z["verloren"] for z in zeilen], "farbe": "#c2453a"},
            ],
        } if zeilen else None,
    })
    return render(request, "erp/bericht_kundenbindung.html", daten)


def _int_param(request, name, erlaubt, standard):
    try:
        wert = int(request.GET.get(name) or standard)
    except ValueError:
        return standard
    return wert if wert in erlaubt else standard


def bericht_warenkorb(request):
    """Bericht 6: Haeufig gemeinsam gekauft."""
    from . import berichte

    ebene = request.GET.get("ebene") or "produkt"
    if ebene not in dict(berichte.WARENKORB_EBENEN):
        ebene = "produkt"
    mindestanzahl = _int_param(request, "min", range(2, 101), 3)
    f, daten = _berichtsdaten(request, _("Häufig gemeinsam gekauft"), "warenkorb",
                              {"ebene": "" if ebene == "produkt" else ebene,
                               "min": "" if mindestanzahl == 3 else mindestanzahl})
    zeilen, summen = berichte.bericht_warenkorb(f, ebene, mindestanzahl)

    if request.GET.get("format") == "xlsx":
        titel, spalten = _excel_titel_spalten(f, _("Häufig gemeinsam gekauft"), [
            (_("A"), "text"), (_("Code A"), "text"), (_("B"), "text"), (_("Code B"), "text"),
            (_("Gemeinsame Bestellungen"), "menge"), (_("Bestellungen mit A"), "menge"),
            (_("Bestellungen mit B"), "menge"), (_("Mit A auch B"), "prozent"),
            (_("Mit B auch A"), "prozent"), (_("Lift"), "menge"),
        ])
        werte = [[z["name_a"], z["code_a"], z["name_b"], z["code_b"], z["gemeinsam"], z["anzahl_a"],
                  z["anzahl_b"], _prozent_als_anteil(z["a_dann_b"]), _prozent_als_anteil(z["b_dann_a"]),
                  round(z["lift"], 2)] for z in zeilen]
        return berichte.excel_antwort(titel, f, spalten, werte, "gemeinsam-gekauft")

    daten.update({"zeilen": zeilen, "summen": summen, "ebene": ebene, "ebenen": berichte.WARENKORB_EBENEN,
                  "mindestanzahl": mindestanzahl, "mindest_auswahl": [2, 3, 5, 10]})
    return render(request, "erp/bericht_warenkorb.html", daten)


def bericht_ladenhueter(request):
    """Bericht 8: Ladenhueter (Produkte ohne Verkauf seit X Monaten)."""
    from . import berichte

    monate = _int_param(request, "monate", dict(berichte.LADENHUETER_MONATE), 6)
    mit_inaktiven = request.GET.get("inaktive") == "1"
    f, daten = _berichtsdaten(request, _("Ladenhüter"), "ladenhueter",
                              {"monate": "" if monate == 6 else monate, "inaktive": "1" if mit_inaktiven else ""})
    zeilen, summen = berichte.bericht_ladenhueter(f, monate, mit_inaktiven)

    if request.GET.get("format") == "xlsx":
        titel, spalten = _excel_titel_spalten(f, _("Ladenhüter"), [
            (_("Produkt"), "text"), (_("Code"), "text"), (_("Kategorie"), "text"),
            (_("Letzter Verkauf"), "datum"), (_("Tage seit letztem Verkauf"), "menge"),
            (_("Bestand"), "menge"), (_("Verkaufspreis"), "geld"), (_("Umsatz bisher"), "geld"),
            (_("Menge bisher"), "menge"), (_("Bestellungen"), "menge"), (_("Kunden"), "menge"),
        ])
        werte = [[z["name"], z["code"], z["kategorie"], z["letzter"], z["tage"], z["bestand"], z["preis"],
                  z["umsatz"], z["menge"], z["verkaeufe"], z["kunden"]] for z in zeilen]
        return berichte.excel_antwort(titel, f, spalten, werte, "ladenhueter")

    seite = Paginator(zeilen, BERICHT_ZEILEN_PRO_SEITE).get_page(request.GET.get("seite"))
    daten.update({"seite": seite, "summen": summen, "monate": monate, "mit_inaktiven": mit_inaktiven,
                  "monate_auswahl": berichte.LADENHUETER_MONATE})
    return render(request, "erp/bericht_ladenhueter.html", daten)


def bericht_preise(request):
    """Bericht 9: Produktmargen und Preisentwicklung; mit ?produkt_id= der
    Preisverlauf eines Produkts mit Preisen je Kunde."""
    from . import berichte

    produkt = None
    if request.GET.get("produkt_id", "").isdigit():
        produkt = Produkt.objects.filter(pk=int(request.GET["produkt_id"])).first()
    f, daten = _berichtsdaten(request, _("Produktmargen und Preisentwicklung"), "preise-margen",
                              {"produkt_id": produkt.pk if produkt else ""})

    if produkt:
        monate, kunden = berichte.preisverlauf_produkt(f, produkt)
        if request.GET.get("format") == "xlsx":
            titel, spalten = _excel_titel_spalten(f, produkt.name(f.sprache), [
                (_("Kundennummer"), "text"), (_("Kunde"), "text"), (_("Menge"), "menge"),
                (_("Umsatz netto"), "geld"), (_("Ø Preis/Stück"), "geld"), (_("Niedrigster Preis"), "geld"),
                (_("Höchster Preis"), "geld"), (_("Letzter Kauf"), "datum"),
            ])
            werte = [[k["beleg__kundennummer"], k["name"], k["menge"], k["umsatz"], k["schnitt"],
                      k["min"], k["max"], k["letzter"]] for k in kunden]
            return berichte.excel_antwort(titel, f, spalten, werte, f"preise-{produkt.produkt_id}")
        daten.update({
            "produkt": produkt, "produktname": produkt.name(f.sprache), "monate": monate, "kunden": kunden,
            "ek": berichte._ek_je_produkt([produkt.pk]).get(produkt.pk),
            "diagramm": {
                "typ": "linie",
                "beschriftungen": [m["monat"].strftime("%m/%y") for m in monate],
                "reihen": [
                    {"name": str(_("Ø Preis/Stück")), "werte": [float(m["schnitt"]) for m in monate]},
                    {"name": str(_("Niedrigster Preis")), "werte": [float(m["min"]) for m in monate], "gestrichelt": True, "farbe": "#8aa3bb"},
                    {"name": str(_("Höchster Preis")), "werte": [float(m["max"]) for m in monate], "gestrichelt": True, "farbe": "#20b2bf"},
                ],
            } if monate else None,
        })
        return render(request, "erp/bericht_preis_produkt.html", daten)

    zeilen, summen = berichte.bericht_preise(f)
    if request.GET.get("format") == "xlsx":
        titel, spalten = _excel_titel_spalten(f, _("Produktmargen und Preisentwicklung"), [
            (_("Produkt"), "text"), (_("Code"), "text"), (_("Menge"), "menge"), (_("Umsatz netto"), "geld"),
            (_("Kunden"), "menge"), (_("Ø Preis/Stück"), "geld"), (_("Niedrigster Preis"), "geld"),
            (_("Höchster Preis"), "geld"), (_("Preis erster Monat"), "geld"), (_("Preis letzter Monat"), "geld"),
            (_("Preisveränderung"), "prozent"), (_("Listenpreis"), "geld"), (_("EK (geschätzt)"), "geld"),
            (_("Marge"), "prozent"),
        ])
        werte = [[z["name"], z["code"], z["menge"], z["umsatz"], z["kunden"], z["schnitt"], z["min"], z["max"],
                  z["erster"], z["letzter"], _prozent_als_anteil(z["preis_veraenderung"]), z["listenpreis"],
                  z["ek"], _prozent_als_anteil(z["marge"])] for z in zeilen]
        return berichte.excel_antwort(titel, f, spalten, werte, "preise-margen")
    daten.update({"zeilen": zeilen, "summen": summen})
    return render(request, "erp/bericht_preise.html", daten)

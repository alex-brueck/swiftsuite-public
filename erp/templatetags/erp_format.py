"""Formatierung von Geldbetraegen, Mengen und Gewichten.

Die Formatierung steht hier und nicht in den Django-Lokalisierungen, weil
in einem Beleg deutsche und vietnamesische Texte zusammen mit festen
Zahlenformaten vorkommen. VND wird ohne Nachkommastellen dargestellt,
EUR mit zwei.
"""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django import template

register = template.Library()


def _als_decimal(wert):
    if wert is None or wert == "":
        return None
    try:
        return Decimal(str(wert))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _deutsch(text):
    """Tauscht Punkt und Komma: 1,234.50 wird zu 1.234,50."""
    return text.replace(",", "#").replace(".", ",").replace("#", ".")


@register.filter
def geld(wert, waehrung="VND"):
    """Betrag mit Tausenderpunkten. VND ohne, EUR mit zwei Nachkommastellen."""
    betrag = _als_decimal(wert)
    if betrag is None:
        return ""
    if (waehrung or "").upper() == "VND":
        gerundet = betrag.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        return f"{gerundet:,}".replace(",", ".")
    gerundet = betrag.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return _deutsch(f"{gerundet:,.2f}")


@register.filter
def geld_waehrung(wert, waehrung="VND"):
    """Wie geld, zusaetzlich mit Waehrungskuerzel."""
    formatiert = geld(wert, waehrung)
    if not formatiert:
        return ""
    return f"{formatiert} {(waehrung or '').upper()}"


@register.filter
def kurs(wert):
    """Wechselkurs ohne unnoetige Nullen: 28000 statt 28000,0000."""
    betrag = _als_decimal(wert)
    if betrag is None:
        return ""
    normalisiert = betrag.normalize()
    if normalisiert == normalisiert.to_integral_value():
        # quantize statt normalize: normalize macht aus 28550 die
        # Exponentenschreibweise 2.855E+4.
        ganz = betrag.quantize(Decimal("1"))
        return f"{ganz:,}".replace(",", ".")
    return _deutsch(f"{normalisiert:,f}")


@register.filter
def gewicht(wert):
    """Gewicht in kg mit drei Nachkommastellen, deutsche Schreibweise."""
    betrag = _als_decimal(wert)
    if betrag is None:
        return ""
    return _deutsch(f"{betrag.quantize(Decimal('0.001')):,.3f}")


@register.filter
def anzahl(wert):
    """Ganze Zahl mit Tausenderpunkten."""
    betrag = _als_decimal(wert)
    if betrag is None:
        return ""
    gerundet = betrag.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return f"{gerundet:,}".replace(",", ".")


@register.filter
def prozent(wert):
    betrag = _als_decimal(wert)
    if betrag is None:
        return ""
    if betrag == betrag.to_integral_value():
        return f"{betrag.to_integral_value()}"
    return _deutsch(f"{betrag.quantize(Decimal('0.01')):.2f}")


@register.filter
def bezeichnung(position, sprache):
    """Positionsbezeichnung in der Dokumentensprache."""
    return position.bezeichnung(sprache)


@register.filter
def produktname(produkt, sprache):
    """Produktname in der Dokumentensprache."""
    return produkt.name(sprache)



@register.filter
def kategoriename(kategorie, sprache):
    """Name einer Kategorie in der gewuenschten Sprache."""
    if kategorie is None:
        return ""
    return kategorie.name(sprache)


@register.filter
def nebenname(produkt, sprache):
    """Die uebrigen Sprachfassungen des Produktnamens, fuer die Zweitzeile.

    Gibt die gepflegten Namen zurueck, die nicht schon als Hauptname
    angezeigt werden, durch einen Mittelpunkt getrennt.
    """
    haupt = produkt.name(sprache)
    werte = [produkt.name_de, produkt.name_en, produkt.name_vi]
    andere = [wert for wert in werte if wert and wert != haupt]
    return " · ".join(dict.fromkeys(andere))


@register.filter
def nebenbezeichnung(position, sprache):
    """Wie nebenname, aber fuer eine Liefer- oder Rechnungsposition."""
    haupt = position.bezeichnung(sprache)
    werte = [position.bezeichnung_de, position.bezeichnung_en, position.bezeichnung_vi]
    andere = [wert for wert in werte if wert and wert != haupt]
    return " · ".join(dict.fromkeys(andere))


@register.filter
def veraenderung(wert):
    """Veraenderung in Prozent mit Vorzeichen: +12,3 % bzw. −4,0 %."""
    betrag = _als_decimal(wert)
    if betrag is None:
        return "–"
    gerundet = betrag.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    zeichen = "+" if gerundet > 0 else ("−" if gerundet < 0 else "±")
    return f"{zeichen}{_deutsch(f'{abs(gerundet):,.1f}')} %"


@register.filter
def datum(wert):
    """Datum als TT.MM.JJJJ, unabhaengig von der Oberflaechensprache."""
    return wert.strftime("%d.%m.%Y") if wert else ""


@register.filter
def prozent_eins(wert):
    """Prozentwert mit einer Nachkommastelle, deutsche Schreibweise."""
    betrag = _als_decimal(wert)
    if betrag is None:
        return ""
    return _deutsch(f"{betrag.quantize(Decimal('0.1'), rounding=ROUND_HALF_UP):,.1f}")

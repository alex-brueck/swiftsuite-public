"""Auswahllisten und Belegtexte.

Die Listen entsprechen dem Blatt "Listen" der Stammdaten-Vorlage
(siehe docs/stammdaten-struktur.md). Links steht der in der Datenbank
gespeicherte Code, rechts der angezeigte Text. Codes werden nie
geaendert, weil sie in der Datenbank liegen; Anzeigetexte duerfen sich
aendern und werden uebersetzt.

Die Anzeigetexte sind mit gettext_lazy markiert. Sie werden erst beim
Anzeigen in die aktive Sprache uebersetzt, nicht beim Import dieser
Datei. Der gespeicherte Code bleibt davon unberuehrt.
"""

from decimal import Decimal

from django.utils.translation import gettext_lazy as _
from django.utils.translation import override

CENT = Decimal("0.01")

# Die Sprachnamen stehen bewusst in ihrer eigenen Sprache und werden
# nicht uebersetzt. So findet jeder im Umschalter seine Sprache wieder.
SPRACHEN = [
    ("de", "Deutsch"),
    ("en", "English"),
    ("vi", "Tiếng Việt"),
]

SPRACHCODES = [code for code, _name in SPRACHEN]

WAEHRUNGEN = [
    ("EUR", "EUR"),
    ("VND", "VND"),
]

# Produktkategorien stehen seit E1 als Modell Kategorie in der Datenbank
# (zwei Ebenen, Namen in drei Sprachen). Die Grunddaten legt die Migration
# 0002_kategorien an.

EINHEITEN = [
    ("stueck", _("Stück")),
    ("packung", _("Packung")),
    ("karton", _("Karton")),
    ("kg", "kg"),
    ("g", "g"),
    ("liter", _("Liter")),
    ("ml", "ml"),
    ("set", _("Set")),
]

KUNDENTYPEN = [
    ("privat", _("Privatkunde")),
    ("unternehmen", _("Unternehmen")),
    ("sonstiges", _("Sonstiges")),
]

BEWEGUNGSTYPEN = [
    ("wareneingang", _("Wareneingang")),
    ("bestandskorrektur", _("Bestandskorrektur")),
    ("lieferfreigabe", _("Lieferfreigabe")),
    ("transfer_eingang", _("Transfer Eingang")),
    ("transfer_ausgang", _("Transfer Ausgang")),
    ("storno", _("Storno")),
]

LAGERSTATUS = [
    ("aktiv", _("Aktiv")),
    ("inaktiv", _("Inaktiv")),
]

# Woher ein Produkt stammt. Bestimmt unter anderem, welches System beim
# wiederholten Import fuehrend ist (siehe Roadmap E1).
HERKUNFT = [
    ("manuell", _("Manuell angelegt")),
    ("kiotviet", _("KiotViet")),
    ("shop", _("Online-/Ladenfund")),
]

# Zustand einer Sprachfassung (Name und Beschreibung). Ein Import darf nur
# Texte mit dem Status "maschinell" ueberschreiben. Manuell gepflegte oder
# gepruefte Texte bleiben immer erhalten.
UEBERSETZUNGSSTATUS = [
    ("manuell", _("manuell gepflegt")),
    ("maschinell", _("maschinell übersetzt")),
    ("geprueft", _("geprüft")),
]

KURSQUELLEN = [
    ("manuell", _("Manuell")),
    ("api", _("API")),
    ("bank", _("Bank")),
    ("sonstige", _("Sonstige")),
]


def code_fuer(text, auswahlliste, standard=""):
    """Wandelt einen Text aus der Excel-Datei in den gespeicherten Code um.

    Erkannt werden der Code selbst ("haushalt") und der Anzeigetext, und
    zwar sowohl in der aktiven Sprache als auch in der deutschen
    Originalfassung. Letzteres ist wichtig, weil die Excel-Vorlage
    deutsche Begriffe enthaelt, die Oberflaeche beim Import aber auf
    Englisch oder Vietnamesisch stehen kann. Unbekannte Werte ergeben
    den Standard.
    """
    if text is None:
        return standard
    gesucht = str(text).strip().casefold()
    if not gesucht:
        return standard

    moegliche = {}
    for code, anzeige in auswahlliste:
        moegliche.setdefault(code.casefold(), code)
        moegliche.setdefault(str(anzeige).casefold(), code)
    # Zusaetzlich die deutschen Originaltexte, unabhaengig von der
    # aktiven Sprache.
    with override("de"):
        for code, anzeige in auswahlliste:
            moegliche.setdefault(str(anzeige).casefold(), code)

    return moegliche.get(gesucht, standard)


def ja_nein_zu_bool(text, standard=True):
    """Wandelt "Ja"/"Nein" aus der Excel-Datei in True/False um."""
    if text is None:
        return standard
    if isinstance(text, bool):
        return text
    gesucht = str(text).strip().casefold()
    if gesucht in ("ja", "j", "yes", "y", "true", "wahr", "có", "1", "x"):
        return True
    if gesucht in ("nein", "n", "no", "false", "falsch", "không", "0"):
        return False
    return standard


def sprache_oder_standard(sprache, standard="de"):
    """Stellt sicher, dass nur eine der drei unterstuetzten Sprachen genutzt wird."""
    if sprache in SPRACHCODES:
        return sprache
    return standard


def mehrsprachig(werte, sprache, standard="de"):
    """Waehlt den Text in der gewuenschten Sprache mit Rueckfallkette.

    werte ist ein Woerterbuch {"de": ..., "en": ..., "vi": ...}. Fehlt der
    Text in der gewuenschten Sprache, wird die naechste gefuellte Sprache
    genommen: erst die Standardsprache, dann die uebrigen. So bleibt ein
    Beleg lesbar, auch wenn eine Uebersetzung noch fehlt.
    """
    gewuenscht = werte.get(sprache)
    if gewuenscht:
        return gewuenscht
    if werte.get(standard):
        return werte[standard]
    for code in SPRACHCODES:
        if werte.get(code):
            return werte[code]
    return ""


# ---------------------------------------------------------------------------
# Belegtexte
# ---------------------------------------------------------------------------
# Die Dokumentensprache ist unabhaengig von der Sprache der Oberflaeche
# (Abschnitt 5 der Spezifikation). Deshalb stehen die Texte der Belege
# hier als festes Woerterbuch und nicht in den Uebersetzungskatalogen:
# ein Beleg kann vietnamesisch sein, waehrend die App englisch bedient
# wird. Die Uebersetzungskataloge folgen immer der Oberflaeche, dieses
# Woerterbuch folgt dem Beleg.

BELEGTEXTE = {
    "de": {
        "lieferschein": "Lieferschein",
        "rechnung": "Rechnung",
        "empfaenger": "Rechnungsempfänger",
        "lieferadresse": "Lieferadresse",
        "kundennummer": "Kundennummer",
        "steuer_id": "Steuer-ID",
        "belegnummer": "Belegnummer",
        "rechnungsnummer": "Rechnungsnummer",
        "lieferscheinnummer": "Lieferscheinnummer",
        "datum": "Datum",
        "rechnungsdatum": "Rechnungsdatum",
        "lieferdatum": "Lieferdatum",
        "faellig_am": "Fällig am",
        "zahlungsziel": "Zahlungsziel",
        "tage": "Tage",
        "pos": "Pos.",
        "artikel": "Artikel",
        "menge": "Menge",
        "einheit": "Einheit",
        "einzelpreis": "Einzelpreis",
        "rabatt": "Rabatt",
        "summe": "Summe",
        "zwischensumme": "Zwischensumme",
        "umsatzsteuer": "Umsatzsteuer",
        "nicht_ausgewiesen": "nicht ausgewiesen",
        "gesamt": "Gesamtbetrag",
        "wechselkurs": "Wechselkurs",
        "entspricht": "entspricht",
        "quelle": "Quelle",
        "stand": "Stand",
        "zahlungsstatus": "Zahlungsstatus",
        "bezahlt": "bezahlt",
        "spediteur": "Spediteur",
        "sendungsreferenz": "Sendungsreferenz",
        "gewicht_netto": "Gewicht netto",
        "gewicht_brutto": "Gewicht brutto",
        "summe_menge": "Summe Menge",
        "entwurf_hinweis": "ENTWURF – noch nicht freigegeben",
        "steuerplatzhalter": "[Platzhalter für steuerliche Pflichtangaben – vor dem Produktivbetrieb fachlich zu klären.]",
        "bankplatzhalter": "[Platzhalter für Bankverbindung und Zahlungshinweis.]",
    },
    "en": {
        "lieferschein": "Delivery note",
        "rechnung": "Invoice",
        "empfaenger": "Invoice recipient",
        "lieferadresse": "Delivery address",
        "kundennummer": "Customer number",
        "steuer_id": "Tax ID",
        "belegnummer": "Document number",
        "rechnungsnummer": "Invoice number",
        "lieferscheinnummer": "Delivery note number",
        "datum": "Date",
        "rechnungsdatum": "Invoice date",
        "lieferdatum": "Delivery date",
        "faellig_am": "Due on",
        "zahlungsziel": "Payment terms",
        "tage": "days",
        "pos": "No.",
        "artikel": "Item",
        "menge": "Quantity",
        "einheit": "Unit",
        "einzelpreis": "Unit price",
        "rabatt": "Discount",
        "summe": "Amount",
        "zwischensumme": "Subtotal",
        "umsatzsteuer": "VAT",
        "nicht_ausgewiesen": "not stated",
        "gesamt": "Total",
        "wechselkurs": "Exchange rate",
        "entspricht": "equals",
        "quelle": "Source",
        "stand": "As of",
        "zahlungsstatus": "Payment status",
        "bezahlt": "paid",
        "spediteur": "Carrier",
        "sendungsreferenz": "Shipment reference",
        "gewicht_netto": "Net weight",
        "gewicht_brutto": "Gross weight",
        "summe_menge": "Total quantity",
        "entwurf_hinweis": "DRAFT – not yet released",
        "steuerplatzhalter": "[Placeholder for mandatory tax information – to be confirmed before live use.]",
        "bankplatzhalter": "[Placeholder for bank details and payment instructions.]",
    },
    "vi": {
        "lieferschein": "Phiếu giao hàng",
        "rechnung": "Hóa đơn",
        "empfaenger": "Người nhận hóa đơn",
        "lieferadresse": "Địa chỉ giao hàng",
        "kundennummer": "Mã khách hàng",
        "steuer_id": "Mã số thuế",
        "belegnummer": "Số chứng từ",
        "rechnungsnummer": "Số hóa đơn",
        "lieferscheinnummer": "Số phiếu giao hàng",
        "datum": "Ngày",
        "rechnungsdatum": "Ngày hóa đơn",
        "lieferdatum": "Ngày giao hàng",
        "faellig_am": "Ngày đến hạn",
        "zahlungsziel": "Điều khoản thanh toán",
        "tage": "ngày",
        "pos": "STT",
        "artikel": "Sản phẩm",
        "menge": "Số lượng",
        "einheit": "Đơn vị",
        "einzelpreis": "Đơn giá",
        "rabatt": "Giảm giá",
        "summe": "Thành tiền",
        "zwischensumme": "Tổng phụ",
        "umsatzsteuer": "Thuế GTGT",
        "nicht_ausgewiesen": "không kê khai",
        "gesamt": "Tổng cộng",
        "wechselkurs": "Tỷ giá",
        "entspricht": "tương đương",
        "quelle": "Nguồn",
        "stand": "Cập nhật",
        "zahlungsstatus": "Tình trạng thanh toán",
        "bezahlt": "đã thanh toán",
        "spediteur": "Đơn vị vận chuyển",
        "sendungsreferenz": "Mã vận đơn",
        "gewicht_netto": "Khối lượng tịnh",
        "gewicht_brutto": "Khối lượng cả bao bì",
        "summe_menge": "Tổng số lượng",
        "entwurf_hinweis": "BẢN NHÁP – chưa phát hành",
        "steuerplatzhalter": "[Chỗ dành cho thông tin thuế bắt buộc – cần xác nhận trước khi sử dụng chính thức.]",
        "bankplatzhalter": "[Chỗ dành cho thông tin ngân hàng và hướng dẫn thanh toán.]",
    },
}


def belegtexte(sprache):
    """Gibt das Textpaket fuer die gewuenschte Dokumentensprache zurueck."""
    return BELEGTEXTE.get(sprache, BELEGTEXTE["de"])

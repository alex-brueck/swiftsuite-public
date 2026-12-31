"""Produktkategorien als eigenes Modell mit zwei Ebenen (Roadmap E1).

Vorher war die Kategorie ein festes Auswahlfeld mit sieben Werten. Jetzt
gibt es das Modell Kategorie mit Haupt- und Unterkategorien und Namen in
Deutsch, Englisch und Vietnamesisch.

Die Migration
1. legt das Modell an,
2. traegt die festgelegten Kategorien ein (Stand 08.11.2026),
3. haengt bestehende Produkte an die passende Hauptkategorie und
4. ersetzt das alte Auswahlfeld durch den Verweis.

Die Daten stehen bewusst hier und nicht in einer anderen Datei: Eine
Migration muss auch in einem Jahr noch genau so laufen wie heute.
"""

import django.db.models.deletion
from django.db import migrations, models

# (code, de, en, vi, [(code, de, en, vi), ...])
KATEGORIEN = [
    ("haushalt", "Haushalt", "Household", "Đồ gia dụng", [
        ("toepfe-pfannen", "Töpfe & Pfannen", "Pots & pans", "Nồi & chảo"),
        ("kuechenhelfer-messer", "Küchenhelfer & Messer", "Kitchen utensils & knives", "Dụng cụ nhà bếp & dao"),
        ("geschirr-glaeser-besteck", "Geschirr, Gläser & Besteck", "Tableware, glasses & cutlery", "Bát đĩa, ly cốc & dao thìa dĩa"),
        ("aufbewahrung-vorratsdosen", "Aufbewahrung & Vorratsdosen", "Storage & food containers", "Hộp đựng & lưu trữ thực phẩm"),
        ("trinkflaschen-isolierkannen", "Trinkflaschen & Isolierkannen", "Bottles & vacuum flasks", "Bình nước & bình giữ nhiệt"),
        ("reinigung-putzmittel", "Reinigung & Putzmittel", "Cleaning & detergents", "Dụng cụ & chất tẩy rửa"),
        ("bad-waesche", "Bad & Wäsche", "Bath & laundry", "Phòng tắm & giặt là"),
        ("wohnen-deko", "Wohnen & Deko", "Home & decor", "Trang trí nhà cửa"),
        ("heimtextilien", "Heimtextilien", "Home textiles", "Đồ vải gia dụng"),
    ]),
    ("elektronik", "Elektronik", "Electronics", "Điện tử", [
        ("kuechengeraete", "Küchengeräte", "Kitchen appliances", "Thiết bị nhà bếp"),
        ("haushaltsgeraete", "Haushaltsgeräte", "Household appliances", "Đồ điện gia dụng"),
        ("licht-leuchten", "Licht & Leuchten", "Lighting", "Đèn & chiếu sáng"),
        ("elektronik-zubehoer", "Zubehör", "Accessories", "Phụ kiện điện tử"),
    ]),
    ("kosmetik", "Kosmetik", "Cosmetics", "Mỹ phẩm", [
        ("koerperpflege", "Körperpflege", "Body care", "Chăm sóc cơ thể"),
        ("gesichts-hautpflege", "Gesichts- & Hautpflege", "Face & skin care", "Chăm sóc da mặt & da"),
        ("haarpflege", "Haarpflege", "Hair care", "Chăm sóc tóc"),
        ("zahnpflege", "Zahnpflege", "Dental care", "Chăm sóc răng miệng"),
    ]),
    ("gesundheit", "Gesundheit", "Health", "Sức khỏe", [
        ("nahrungsergaenzung-arznei", "Nahrungsergänzung & Arznei", "Supplements & medicine", "Thực phẩm chức năng & thuốc"),
        ("medizin-wellnessgeraete", "Medizin- & Wellnessgeräte", "Medical & wellness devices", "Thiết bị y tế & chăm sóc sức khỏe"),
    ]),
    ("lebensmittel", "Lebensmittel", "Food", "Thực phẩm", []),
    ("spielwaren", "Spielwaren", "Toys", "Đồ chơi", [
        ("spielzeug", "Spielzeug", "Toys & games", "Đồ chơi & trò chơi"),
        ("baby-kinderartikel", "Baby- & Kinderartikel", "Baby & children's items", "Đồ dùng cho bé & trẻ em"),
    ]),
    ("kleidung-accessoires", "Kleidung & Accessoires", "Clothing & accessories", "Quần áo & phụ kiện", [
        ("kleidung", "Kleidung", "Clothing", "Quần áo"),
        ("taschen-reisegepaeck", "Taschen & Reisegepäck", "Bags & luggage", "Túi xách & hành lý"),
        ("uhren-brillen-schmuck", "Uhren, Brillen & Schmuck", "Watches, glasses & jewellery", "Đồng hồ, kính & trang sức"),
    ]),
    ("tierbedarf", "Tierbedarf", "Pet supplies", "Đồ dùng thú cưng", [
        ("tierpflege-zubehoer", "Tierpflege & Zubehör", "Pet care & accessories", "Chăm sóc & phụ kiện thú cưng"),
    ]),
    ("sonstiges", "Sonstiges", "Other", "Khác", [
        ("werkzeug-garten", "Werkzeug & Garten", "Tools & garden", "Dụng cụ & làm vườn"),
        ("auto-fahrrad", "Auto & Fahrrad", "Car & bicycle", "Ô tô & xe đạp"),
        ("sport-freizeit", "Sport & Freizeit", "Sports & leisure", "Thể thao & giải trí"),
    ]),
]

# Alte Codes des Auswahlfelds -> Code der neuen Hauptkategorie.
ALT_ZU_NEU = {
    "haushalt": "haushalt",
    "kosmetik": "kosmetik",
    "spielwaren": "spielwaren",
    "lebensmittel": "lebensmittel",
    "elektronik": "elektronik",
    "kleidung": "kleidung-accessoires",
    "sonstiges": "sonstiges",
}


def kategorien_anlegen(apps, schema_editor):
    Kategorie = apps.get_model("erp", "Kategorie")
    for h_nr, (code, de, en, vi, unter) in enumerate(KATEGORIEN, start=1):
        haupt, _ = Kategorie.objects.update_or_create(
            code=code,
            defaults={
                "name_de": de, "name_en": en, "name_vi": vi,
                "reihenfolge": h_nr * 100, "oberkategorie": None,
            },
        )
        for u_nr, (u_code, u_de, u_en, u_vi) in enumerate(unter, start=1):
            Kategorie.objects.update_or_create(
                code=u_code,
                defaults={
                    "name_de": u_de, "name_en": u_en, "name_vi": u_vi,
                    "reihenfolge": h_nr * 100 + u_nr, "oberkategorie": haupt,
                },
            )


def produkte_zuordnen(apps, schema_editor):
    Kategorie = apps.get_model("erp", "Kategorie")
    Produkt = apps.get_model("erp", "Produkt")
    nach_code = {k.code: k for k in Kategorie.objects.all()}
    for produkt in Produkt.objects.all():
        neu = ALT_ZU_NEU.get(produkt.kategorie, "sonstiges")
        produkt.kategorie_neu = nach_code[neu]
        produkt.save(update_fields=["kategorie_neu"])


def produkte_zuruecksetzen(apps, schema_editor):
    """Rueckweg: Hauptkategorie wieder in den alten Code uebersetzen."""
    Produkt = apps.get_model("erp", "Produkt")
    neu_zu_alt = {neu: alt for alt, neu in ALT_ZU_NEU.items()}
    for produkt in Produkt.objects.select_related("kategorie_neu__oberkategorie"):
        kategorie = produkt.kategorie_neu
        if kategorie is not None and kategorie.oberkategorie_id:
            kategorie = kategorie.oberkategorie
        code = kategorie.code if kategorie else "sonstiges"
        produkt.kategorie = neu_zu_alt.get(code, "sonstiges")
        produkt.save(update_fields=["kategorie"])


class Migration(migrations.Migration):

    dependencies = [
        ("erp", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="Kategorie",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("code", models.SlugField(max_length=40, unique=True, verbose_name="Code")),
                ("name_de", models.CharField(max_length=100, verbose_name="Name (Deutsch)")),
                ("name_en", models.CharField(blank=True, max_length=100, verbose_name="Name (English)")),
                ("name_vi", models.CharField(blank=True, max_length=100, verbose_name="Name (Tiếng Việt)")),
                ("reihenfolge", models.PositiveIntegerField(default=0, verbose_name="Reihenfolge")),
                ("aktiv", models.BooleanField(default=True, verbose_name="Aktiv")),
                ("oberkategorie", models.ForeignKey(
                    blank=True, null=True, help_text="Leer lassen, wenn dies selbst eine Hauptkategorie ist.",
                    on_delete=django.db.models.deletion.PROTECT, related_name="unterkategorien",
                    to="erp.kategorie", verbose_name="Hauptkategorie",
                )),
            ],
            options={
                "verbose_name": "Kategorie",
                "verbose_name_plural": "Kategorien",
                "ordering": ["reihenfolge", "name_de"],
            },
        ),
        migrations.RunPython(kategorien_anlegen, migrations.RunPython.noop),
        migrations.AddField(
            model_name="produkt",
            name="kategorie_neu",
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                related_name="+", to="erp.kategorie",
            ),
        ),
        migrations.RunPython(produkte_zuordnen, produkte_zuruecksetzen),
        migrations.RemoveField(model_name="produkt", name="kategorie"),
        migrations.RenameField(model_name="produkt", old_name="kategorie_neu", new_name="kategorie"),
        migrations.AlterField(
            model_name="produkt",
            name="kategorie",
            field=models.ForeignKey(
                blank=True, null=True, help_text="Möglichst eine Unterkategorie wählen.",
                on_delete=django.db.models.deletion.PROTECT, related_name="produkte",
                to="erp.kategorie", verbose_name="Kategorie",
            ),
        ),
    ]

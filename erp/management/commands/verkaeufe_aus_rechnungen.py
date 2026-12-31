"""Schreibt alle freigegebenen Rechnungen in die Verkaufshistorie (E5a).

Neue Rechnungen landen bei der Freigabe automatisch dort. Dieser Befehl
holt Rechnungen nach, die vor E5 entstanden sind. Wiederholbar.

Aufruf: python manage.py verkaeufe_aus_rechnungen
"""

from django.core.management.base import BaseCommand

from erp.models import Rechnung
from erp.verkaeufe import rechnung_uebernehmen


class Command(BaseCommand):
    help = "Übernimmt alle Rechnungen in die Verkaufshistorie für die Berichte."

    def handle(self, *args, **optionen):
        anzahl = 0
        for rechnung in Rechnung.objects.select_related("kunde").order_by("pk"):
            rechnung_uebernehmen(rechnung)
            anzahl += 1
        self.stdout.write(self.style.SUCCESS(f"{anzahl} Rechnungen übernommen."))

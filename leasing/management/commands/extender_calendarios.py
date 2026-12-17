"""Extiende el calendario de rentas de todos los contratos vivos (activos y vencidos-ocupados...).

Cada mes entran periodos nuevos al horizonte de 24 meses; los vencidos-ocupados siguen generando.
No toca rentas aprobadas. Por omisión simula. Cron diario:  python manage.py extender_calendarios --aplicar
"""
from django.core.management.base import BaseCommand

from leasing.models import Contrato
from leasing.services.calendario import generar_calendario_contrato


class Command(BaseCommand):
    help = "Genera las rentas esperadas que falten de los contratos activos y vencidos-ocupados."

    def add_arguments(self, parser):
        parser.add_argument("--aplicar", action="store_true")
        parser.add_argument("--empresa", type=int)

    def handle(self, *args, **o):
        qs = Contrato.objects.filter(
            tipo="LOCAL", estado__in=("ACTIVO", "VENCIDO_OCUPADO", "PROVISORIO", "RETENIDO")
        )
        if o["empresa"]:
            qs = qs.filter(empresa_id=o["empresa"])
        nuevas = actualizadas = con_pendientes = 0
        for c in qs:
            r = generar_calendario_contrato(c, dry_run=not o["aplicar"])
            nuevas += r["creadas"]
            actualizadas += r["actualizadas"]
            con_pendientes += bool(r["pendientes"])
        self.stdout.write(f"contratos: {qs.count()} | partidas nuevas: {nuevas} | actualizadas: {actualizadas} "
                          f"| con INPC pendiente: {con_pendientes}")
        self.stdout.write(self.style.SUCCESS("APLICADO") if o["aplicar"] else "PRUEBA: no se guardó nada (usa --aplicar).")

"""Genera el calendario de los contratos de la carga inicial que ya están activos.

Solo del mes en curso en adelante. Por omisión simula; con --aplicar guarda.
Uso:  python manage.py generar_calendarios_carga            (prueba)
      python manage.py generar_calendarios_carga --aplicar
"""
from django.core.management.base import BaseCommand

from leasing.models import Contrato
from leasing.services.calendario import generar_calendario_contrato


class Command(BaseCommand):
    help = "Genera las rentas esperadas de los contratos de la carga inicial ya activados."

    def add_arguments(self, parser):
        parser.add_argument("--aplicar", action="store_true")
        parser.add_argument("--empresa", type=int)

    def handle(self, *args, **o):
        qs = Contrato.objects.filter(
            notas__startswith="Carga inicial del rent roll",
            estado__in=("ACTIVO", "VENCIDO_OCUPADO", "PROVISORIO", "RETENIDO"),
        )
        if o["empresa"]:
            qs = qs.filter(empresa_id=o["empresa"])
        total = {"creadas": 0, "actualizadas": 0}
        sin_calendario = con_pendientes = 0
        pendientes = {}
        for c in qs:
            r = generar_calendario_contrato(c, dry_run=not o["aplicar"])
            total["creadas"] += r["creadas"]
            total["actualizadas"] += r["actualizadas"]
            if not (r["creadas"] or r["actualizadas"]):
                sin_calendario += 1
            if r["pendientes"]:
                con_pendientes += 1
                for p in r["pendientes"]:
                    pendientes[p] = pendientes.get(p, 0) + 1
        self.stdout.write(
            f"contratos: {qs.count()} | partidas nuevas: {total['creadas']} | actualizadas: {total['actualizadas']} "
            f"| sin partidas por generar: {sin_calendario} | con INPC pendiente: {con_pendientes}"
        )
        for p, n in sorted(pendientes.items(), key=lambda x: -x[1])[:8]:
            self.stdout.write(f"  {n} x {p}")
        self.stdout.write(self.style.SUCCESS("APLICADO") if o["aplicar"] else "PRUEBA: no se guardó nada (usa --aplicar).")

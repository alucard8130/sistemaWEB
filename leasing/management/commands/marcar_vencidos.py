"""Pasa a «Vencido-ocupado» los contratos activos cuya vigencia ya terminó (sin renovación en curso).

Por omisión solo simula. Para el cron diario:  python manage.py marcar_vencidos --aplicar
"""
from django.core.management.base import BaseCommand

from leasing.services import espacios as espacios_svc
from leasing.services.contratos import marcar_vencidos


class Command(BaseCommand):
    help = "Marca como vencido-ocupado los contratos activos con la vigencia terminada."

    def add_arguments(self, parser):
        parser.add_argument("--aplicar", action="store_true")
        parser.add_argument("--empresa", type=int)

    def handle(self, *args, **o):
        from empresas.models import Empresa

        empresa = Empresa.objects.filter(pk=o["empresa"]).first() if o["empresa"] else None
        r = marcar_vencidos(empresa=empresa, dry_run=not o["aplicar"])
        self.stdout.write(f"A vencido-ocupado: {len(r['marcados'])} | con renovación en curso (no se tocan): "
                          f"{len(r['con_renovacion'])}")
        ve = espacios_svc.marcar_vencidos(empresa=empresa, dry_run=not o["aplicar"])
        self.stdout.write(f"Contratos de espacios que pasan a vencido: {len(ve)}")
        if r["marcados"]:
            self.stdout.write("  Ejemplos: " + ", ".join(r["marcados"][:8]))
        self.stdout.write(self.style.SUCCESS("APLICADO") if o["aplicar"] else "PRUEBA: no se guardó nada (usa --aplicar).")

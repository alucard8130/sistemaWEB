"""Activa los contratos de la carga inicial del rent roll con el estado que tenían en Oracle.

Por omisión solo muestra qué haría. Con --aplicar guarda los cambios.
Uso:  python manage.py activar_carga_inicial            (prueba)
      python manage.py activar_carga_inicial --aplicar
"""
from collections import Counter

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand

from leasing.models import Contrato
from leasing.services.contratos import ESTADO_DESDE_ORACLE, activar_carga_inicial, estado_oracle_de


class Command(BaseCommand):
    help = "Activa los borradores de la carga inicial sin exigir el documento firmado (quedan marcados)."

    def add_arguments(self, parser):
        parser.add_argument("--aplicar", action="store_true", help="Guarda los cambios (sin esto solo simula).")
        parser.add_argument("--empresa", type=int, help="ID de la empresa (opcional).")

    def handle(self, *args, **opts):
        qs = Contrato.objects.filter(estado="BORRADOR", notas__startswith="Carga inicial del rent roll")
        if opts["empresa"]:
            qs = qs.filter(empresa_id=opts["empresa"])
        cuenta, sin_estado = Counter(), []
        for c in qs.select_related("empresa"):
            nuevo = ESTADO_DESDE_ORACLE.get(estado_oracle_de(c) or "")
            if nuevo is None:
                sin_estado.append(c.folio)
                continue
            if opts["aplicar"]:
                try:
                    activar_carga_inicial(c, None)
                except ValidationError as exc:
                    self.stderr.write(f"{c.folio}: {' '.join(exc.messages)}")
                    continue
            cuenta[nuevo] += 1
        for estado, n in sorted(cuenta.items()):
            self.stdout.write(f"{estado}: {n}")
        if sin_estado:
            self.stdout.write(f"Sin estado legible en notas ({len(sin_estado)}): {', '.join(sin_estado[:10])}")
        self.stdout.write(
            self.style.SUCCESS("APLICADO") if opts["aplicar"] else "PRUEBA: no se guardó nada (usa --aplicar)."
        )

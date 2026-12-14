"""Une los fondos de efectivo mensuales de Campus en UN SOLO fondo fijo por
categoria (IPC) o por fuente (Cafeteria, Colegiaturas), para que el saldo se
acumule mes con mes como una caja chica normal. Pasa a ese fondo los cobros,
gastos y vales de los fondos mensuales y suma importes y saldos. Es seguro
correrlo varias veces. Correrlo ANTES de reclasificar_ingresos_escuela.

    python manage.py unificar_fondos_efectivo --dry-run
    python manage.py unificar_fondos_efectivo
"""
import re
from collections import defaultdict
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction

from caja_chica.models import FondeoCajaChica, GastoCajaChica, ValeCaja
from escuelas.models import IngresoEscuela

PATRON_MES = re.compile(r'^(EFE-.+?)-\d{4}-\d{2}$')
CERO = Decimal('0.00')


class Command(BaseCommand):
    help = 'Une los fondos de efectivo mensuales en un fondo fijo por categoria.'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='Solo muestra lo que haria.')

    def handle(self, *args, **opts):
        dry = opts['dry_run']
        grupos = defaultdict(list)
        qs = FondeoCajaChica.objects.filter(
            origen='cobros_efectivo', numero_cheque__startswith='EFE-'
        ).order_by('empresa_id', 'fecha', 'id')
        for f in qs:
            m = PATRON_MES.match(f.numero_cheque)
            grupos[(f.empresa_id, m.group(1) if m else f.numero_cheque)].append(f)

        hubo = False
        for (empresa_id, destino), lista in sorted(grupos.items(), key=lambda kv: (kv[0][0] or 0, kv[0][1])):
            if len(lista) == 1 and lista[0].numero_cheque == destino:
                continue
            hubo = True
            importe = sum((x.importe_cheque for x in lista), CERO)
            saldo = sum((x.saldo for x in lista), CERO)
            self.stdout.write(
                f'Empresa {empresa_id}: {len(lista)} fondo(s) -> {destino}  '
                f'ingresado ${importe:,.2f}  saldo ${saldo:,.2f}'
            )
            for x in lista:
                self.stdout.write(f'     {x.numero_cheque}  saldo ${x.saldo:,.2f}')
            if dry:
                continue
            with transaction.atomic():
                bloqueados = list(
                    FondeoCajaChica.objects.select_for_update()
                    .filter(pk__in=[x.pk for x in lista]).order_by('fecha', 'id')
                )
                principal = next((x for x in bloqueados if x.numero_cheque == destino), bloqueados[0])
                otros = [x for x in bloqueados if x.pk != principal.pk]
                for o in otros:
                    IngresoEscuela.objects.filter(fondeo=o).update(fondeo=principal)
                    GastoCajaChica.objects.filter(fondeo=o).update(fondeo=principal)
                    ValeCaja.objects.filter(fondeo=o).update(fondeo=principal)
                principal.numero_cheque = destino
                principal.importe_cheque = importe
                principal.saldo = saldo
                principal.fecha = max(x.fecha for x in bloqueados)
                principal.save()
                for o in otros:
                    o.delete()
        if not hubo:
            self.stdout.write('Nada que unir: los fondos ya estan unificados.')
        self.stdout.write(self.style.SUCCESS('Listo.' + (' (dry-run, sin cambios)' if dry else '')))

"""Revisión diaria de asistencia: faltas automáticas y salidas olvidadas.

Solo revisa empresas que usan el reloj (alguna marca en los últimos 30 días).
Pensado para correr una vez al día (cron de Render), de madrugada. Revisa hoy y
los 2 días anteriores, para alcanzar también los turnos nocturnos que terminan
al día siguiente. Es idempotente: se puede ejecutar varias veces sin duplicar nada.

    python manage.py revisar_asistencia            # aplica
    python manage.py revisar_asistencia --dry-run  # solo muestra lo que haría
"""
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from empleados.tareas_asistencia import detectar_y_registrar_faltas, marcar_salidas_olvidadas


class Command(BaseCommand):
    help = "Detecta faltas automáticas y marca salidas olvidadas (hoy y 2 días atrás)."

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help="No guarda nada; solo muestra.")
        parser.add_argument('--dias', type=int, default=2, help="Días hacia atrás a revisar (default 2).")

    def handle(self, *args, **opts):
        ahora = timezone.localtime()
        hoy = ahora.date()
        fechas = [hoy - timedelta(days=n) for n in range(opts['dias'], -1, -1)]
        total_faltas = total_olvidos = 0

        with transaction.atomic():
            for fecha in fechas:
                for empleado in detectar_y_registrar_faltas(
                    fecha, ahora=ahora, solo_empresas_con_reloj=True
                ):
                    total_faltas += 1
                    self.stdout.write(f"FALTA   {fecha}  {empleado.nombre} ({empleado.empresa})")
            for registro in marcar_salidas_olvidadas(ahora=ahora):
                total_olvidos += 1
                self.stdout.write(f"SIN SALIDA  {registro.fecha}  {registro.empleado.nombre}")
            if opts['dry_run']:
                transaction.set_rollback(True)

        etiqueta = " (dry-run, sin cambios)" if opts['dry_run'] else ""
        self.stdout.write(self.style.SUCCESS(
            f"Listo{etiqueta}. Faltas nuevas: {total_faltas}. Salidas olvidadas: {total_olvidos}."
        ))

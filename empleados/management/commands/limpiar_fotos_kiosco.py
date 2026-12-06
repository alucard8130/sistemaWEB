from django.core.management.base import BaseCommand

from empleados.kiosco import DIAS_RETENCION_FOTOS, borrar_fotos_vencidas


class Command(BaseCommand):
    help = f"Borra las fotos del kiosco con mas de {DIAS_RETENCION_FOTOS} dias."

    def handle(self, *args, **options):
        self.stdout.write(f"Fotos borradas: {borrar_fotos_vencidas()}")

"""Crea los grupos de IA:  python manage.py crear_rol_ia

- «Asistente IA»: consulta en lenguaje natural (verá solo lo que sus permisos de cada módulo permitan).
"""
from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand

GRUPOS = {
    "Asistente IA": ["usar_asistente"],
}


class Command(BaseCommand):
    help = "Crea los grupos de permisos de las funciones de IA."

    def handle(self, *args, **o):
        # Se retiró la lectura de contratos desde PDF: se elimina su grupo si existe.
        Group.objects.filter(name="Alta de contratos con IA").delete()
        for nombre, codigos in GRUPOS.items():
            g, _ = Group.objects.get_or_create(name=nombre)
            ps = Permission.objects.filter(content_type__app_label="leasing", codename__in=codigos)
            g.permissions.set(ps)
            self.stdout.write(f"Grupo «{nombre}» listo ({ps.count()} permisos).")
        self.stdout.write("El asistente muestra solo los módulos para los que el usuario ya tiene permiso de consulta.")

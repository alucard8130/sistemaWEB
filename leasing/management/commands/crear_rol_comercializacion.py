"""Crea (o actualiza) el grupo «Comercialización».

Ve disponibilidad, fichas, prospectos y oportunidades; puede crear el contrato borrador de una
oportunidad cerrada, pero NO ve contratos, calendario de rentas, partidas ni documentos legales.
Después se asigna el grupo al usuario desde /admin/ (Usuarios → Grupos).

    python manage.py crear_rol_comercializacion
"""
from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand

PERMISOS = [
    "view_oportunidad", "add_oportunidad", "change_oportunidad", "convertir_oportunidad",
    "view_prospecto", "add_prospecto", "change_prospecto",
    "view_fichalocal", "add_fichalocal", "change_fichalocal",
    "view_archivolocal", "add_archivolocal", "delete_archivolocal",
    "view_actividad", "add_actividad",
]


class Command(BaseCommand):
    help = "Crea el grupo Comercialización con sus permisos."

    def handle(self, *a, **o):
        g, creado = Group.objects.get_or_create(name="Comercialización")
        perms = list(Permission.objects.filter(content_type__app_label="leasing", codename__in=PERMISOS))
        faltan = set(PERMISOS) - {p.codename for p in perms}
        if faltan:
            self.stderr.write(f"No existen estos permisos (¿falta migrar?): {', '.join(sorted(faltan))}")
        g.permissions.set(perms)
        self.stdout.write(f"Grupo «Comercialización» {'creado' if creado else 'actualizado'} con {len(perms)} permisos.")

"""Crea el grupo «Renta de espacios» (captura contratos de espacios comerciales y promocionales).

Quien además deba autorizar, cancelar y bajar el archivo para Oracle necesita el permiso
«autorizar_contratoespacio»: el grupo «Renta de espacios (aprobador)» lo incluye.

    python manage.py crear_rol_espacios
"""
from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand

BASE = ["view_contratoespacio", "add_contratoespacio", "change_contratoespacio", "view_lineaespacio",
        "add_lineaespacio", "change_lineaespacio", "delete_lineaespacio", "view_exhibicion", "add_exhibicion",
        "change_exhibicion", "view_inmueble"]
GRUPOS = {"Renta de espacios": BASE, "Renta de espacios (aprobador)": BASE + ["autorizar_contratoespacio"]}


class Command(BaseCommand):
    help = "Crea los grupos de renta de espacios."

    def handle(self, *a, **o):
        for nombre, codigos in GRUPOS.items():
            g, creado = Group.objects.get_or_create(name=nombre)
            perms = list(Permission.objects.filter(content_type__app_label="leasing", codename__in=codigos))
            faltan = set(codigos) - {p.codename for p in perms}
            if faltan:
                self.stderr.write(f"Faltan permisos (¿falta migrar?): {', '.join(sorted(faltan))}")
            g.permissions.set(perms)
            self.stdout.write(f"Grupo «{nombre}» {'creado' if creado else 'actualizado'} ({len(perms)} permisos).")

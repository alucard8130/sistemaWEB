"""Crea los grupos de mantenimiento.

* «Mantenimiento»: gerente central. Ve todas las incidencias, las atiende, cierra y cancela.
* «Reportante de mantenimiento»: gerente de tienda o administrador de plaza. Reporta y ve SOLO los
  inmuebles que se le asignen en /admin/ (Accesos a inmuebles).

Cobrar al locatario una reparación requiere el permiso «cobrar_reparacion»: asígnalo a arrendamientos.

    python manage.py crear_roles_mantenimiento
"""
from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand

GRUPOS = {
    "Mantenimiento": [
        "view_incidencia", "add_incidencia", "change_incidencia",
        "view_fotoincidencia", "add_fotoincidencia", "view_enlacereporte", "add_enlacereporte",
        "change_enlacereporte",
    ],
    "Reportante de mantenimiento": ["view_incidencia", "add_incidencia", "view_fotoincidencia", "add_fotoincidencia"],
}


class Command(BaseCommand):
    help = "Crea los grupos Mantenimiento y Reportante de mantenimiento."

    def handle(self, *a, **o):
        for nombre, codigos in GRUPOS.items():
            g, creado = Group.objects.get_or_create(name=nombre)
            perms = list(Permission.objects.filter(content_type__app_label="leasing", codename__in=codigos))
            faltan = set(codigos) - {p.codename for p in perms}
            if faltan:
                self.stderr.write(f"Faltan permisos (¿falta migrar?): {', '.join(sorted(faltan))}")
            g.permissions.set(perms)
            self.stdout.write(f"Grupo «{nombre}» {'creado' if creado else 'actualizado'} ({len(perms)} permisos).")
        self.stdout.write("Recuerda: el permiso «cobrar_reparacion» se asigna a quien cobra en arrendamientos.")

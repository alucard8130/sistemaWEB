"""Crea (o recrea) una empresa DEMO del segmento habitacional, con un usuario de pruebas.

Uso:
  python manage.py crear_demo_habitacional --email tucorreo@dominio.com --usuario demo --password 'Clave-Segura-123'
  python manage.py crear_demo_habitacional --email tucorreo@dominio.com --usuario demo --reset   # recrea la demo
  python manage.py crear_demo_habitacional --borrar                                               # solo la borra

- Todos los condóminos de la demo llevan TU correo, así los recordatorios te llegan a ti.
- Las cuotas se crean con vencimientos relativos a HOY, para que `recordatorios_cuotas` tenga algo que enviar.
- Si no das --password, se genera una al azar y se muestra una sola vez.
- Por defecto la empresa queda en estado "prueba": los procesos automáticos (facturación mensual y
  recordatorios) la IGNORAN, así no ensucia la operación real. Usa --activa si quieres que participe.
- El usuario es normal (no staff ni superusuario), con membresía premium sin vencimiento.
"""
import datetime as dt
from decimal import Decimal

import secrets

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError

from clientes.models import Cliente
from empresas.models import CuentaBancaria, Empresa
from facturacion.models import Factura
from locales.models import LocalComercial

RFC_DEMO = "DEMO010101AA1"

# (unidad, familia, días de vencimiento respecto a hoy [positivo = vence en el futuro], etapa esperada)
CASOS = [
    ("101", "Familia Ramírez", +3, "preventivo (3 días antes)"),
    ("102", "Familia Torres", 0, "vence hoy"),
    ("103", "Familia Mendoza", -3, "vencida 3 días"),
    ("201", "Familia Salgado", -7, "vencida 7 días"),
    ("202", "Familia Ortega", -22, "vencida 22 días (recurrente)"),
    ("203", "Familia Vega", -30, "vencida, hoy NO toca recordatorio"),
    ("301", "Familia Núñez", +10, "vigente, hoy NO toca recordatorio"),
    ("302", "Familia Cruz", None, "al corriente (sin adeudo)"),
]
CUOTA = Decimal("1500.00")


def _borrar():
    emp = Empresa.objects.filter(rfc=RFC_DEMO).first()
    if not emp:
        return False
    # usuarios de pruebas de esta demo (nunca staff ni superusuarios)
    User.objects.filter(perfilusuario__empresa=emp, is_staff=False, is_superuser=False).delete()
    Factura.objects.filter(empresa=emp).delete()
    LocalComercial.objects.filter(empresa=emp).delete()
    Cliente.objects.filter(empresa=emp).delete()
    CuentaBancaria.objects.filter(empresa=emp).delete()
    emp.delete()
    return True


class Command(BaseCommand):
    help = "Crea una empresa demo del segmento habitacional (solo desarrollo)."

    def add_arguments(self, parser):
        parser.add_argument("--email", help="Correo donde recibirás los recordatorios de la demo.")
        parser.add_argument("--usuario", help="Nombre de usuario de pruebas (se crea con membresía premium).")
        parser.add_argument("--password", help="Contraseña del usuario de pruebas (si no, se genera una).")
        parser.add_argument("--activa", action="store_true", help="Deja la empresa en estado 'activa' (participa en procesos automáticos).")
        parser.add_argument("--reset", action="store_true", help="Borra la demo existente y la crea de nuevo.")
        parser.add_argument("--borrar", action="store_true", help="Solo borra la demo.")

    def handle(self, *args, **o):
        if o["borrar"]:
            self.stdout.write("Demo borrada." if _borrar() else "No había demo.")
            return
        if Empresa.objects.filter(rfc=RFC_DEMO).exists():
            if not o["reset"]:
                raise CommandError("La demo ya existe. Usa --reset para recrearla o --borrar para quitarla.")
            _borrar()

        if o.get("usuario") and User.objects.filter(username=o["usuario"]).exists():
            raise CommandError(f"El usuario '{o['usuario']}' ya existe; elige otro nombre.")

        hoy = dt.date.today()  # noqa: DTZ011
        emp = Empresa.objects.create(
            nombre="Condominio Demo Las Palmas",
            rfc=RFC_DEMO,
            regimen_fiscal="603",
            direccion="Calle Ejemplo 123, Col. Centro, CDMX",
            codigo_postal="06000",
            telefono="5500000000",
            email=o.get("email") or None,
            segmento="habitacional",
            estado="activa" if o["activa"] else "prueba",
            es_premium=True,
        )
        CuentaBancaria.objects.create(
            empresa=emp, banco="BBVA", numero_cuenta="0123456789",
            clabe="012180001234567897", moneda="MXN", activa=True,
            mostrar_en_referencia_pago=True,
        )

        n_fact = 0
        for unidad, familia, dias, etapa in CASOS:
            cli = Cliente.objects.create(
                empresa=emp, nombre=familia, email=o.get("email") or None,
                telefono="5500000000", tipo_contribuyente="Fisica",
                regimen_fiscal="616", uso_cfdi="S01", objeto_impuesto="01",
            )
            loc = LocalComercial.objects.create(
                empresa=emp, propietario=familia, cliente=cli, numero=f"Depto {unidad}",
                cuota=CUOTA, tipo_propiedad="departamento", status="ocupado",
            )
            if dias is None:
                continue
            venc = hoy + dt.timedelta(days=dias)
            n_fact += 1
            Factura.objects.create(
                empresa=emp, cliente=cli, local=loc, tipo_cuota="mantenimiento",
                folio=f"DEMO-{unidad}-A", fecha_emision=venc - dt.timedelta(days=15),
                fecha_vencimiento=venc, monto=CUOTA, estatus="pendiente",
            )
            if unidad == "103":  # una segunda cuota atrasada para ver el listado consolidado
                n_fact += 1
                v2 = venc - dt.timedelta(days=30)
                Factura.objects.create(
                    empresa=emp, cliente=cli, local=loc, tipo_cuota="mantenimiento",
                    folio=f"DEMO-{unidad}-B", fecha_emision=v2 - dt.timedelta(days=15),
                    fecha_vencimiento=v2, monto=CUOTA, estatus="pendiente",
                )

        usuario_txt = ""
        if o.get("usuario"):
            clave = o.get("password") or secrets.token_urlsafe(9)
            u = User.objects.create_user(username=o["usuario"], email=o.get("email") or "", password=clave)
            perfil = u.perfilusuario  # lo crea la señal post_save
            perfil.empresa = emp
            perfil.tipo_usuario = "premium"
            perfil.fecha_vencimiento = None  # sin vencimiento: no se degrada ni se bloquea
            perfil.mostrar_wizard = False
            perfil.ha_visto_tour_inicial = True
            perfil.save()
            usuario_txt = f"\nUsuario de pruebas: {o['usuario']}" + ("" if o.get("password") else f"   Contraseña generada: {clave}")

        self.stdout.write(self.style.SUCCESS(f"Empresa demo creada (id {emp.pk}): {len(CASOS)} unidades, {n_fact} cuotas."))
        for unidad, familia, dias, etapa in CASOS:
            self.stdout.write(f"  Depto {unidad} - {familia}: {etapa}")
        self.stdout.write(f"Estado de la empresa: {emp.estado}{' (los procesos automáticos la ignoran)' if emp.estado != 'activa' else ''}")
        if usuario_txt:
            self.stdout.write(usuario_txt)
        self.stdout.write(f"\nProbar recordatorios (requiere estado activa): python manage.py recordatorios_cuotas --empresa {emp.pk} --dry-run")

from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from clientes.models import Cliente
from empresas.models import Empresa
from facturacion.models import Factura, Pago
from gastos.models import Gasto, GrupoGasto, SubgrupoGasto, TipoGasto
from principal.models import PerfilUsuario

from . import services
from .models import ParametrosPrestamo, SolicitudPrestamo


def _crear_empresa(nombre="Plaza Demo", segmento="comercial"):
    rfc = f"TST{Empresa.objects.count() + 1:09d}"
    return Empresa.objects.create(nombre=nombre, rfc=rfc, direccion="Calle 1", segmento=segmento)


def _crear_usuario(empresa, username, superuser=False):
    user = User.objects.create_user(username, password="x", is_superuser=superuser, is_staff=superuser)
    PerfilUsuario.objects.update_or_create(usuario=user, defaults={"empresa": empresa})
    return user


def _cargar_historial(empresa, meses=12, cuota=10000, cobrar=True, vencidas=0):
    """12 meses de cuotas de $10,000 (todas cobradas), más `vencidas` facturas sin pagar."""
    cliente = Cliente.objects.create(empresa=empresa, nombre="Local 1")
    hoy = date.today()
    for i in range(meses):
        fecha = hoy - timedelta(days=30 * (i + 1))
        f = Factura.objects.create(
            empresa=empresa, cliente=cliente, tipo_cuota="mantenimiento", folio=f"F{i}",
            fecha_emision=fecha, fecha_vencimiento=fecha + timedelta(days=10), monto=cuota,
            estatus="cobrada" if cobrar else "pendiente")
        if cobrar:
            Pago.objects.create(factura=f, fecha_pago=fecha + timedelta(days=5), monto=cuota)
    for j in range(vencidas):
        fecha = hoy - timedelta(days=60 + j)
        Factura.objects.create(
            empresa=empresa, cliente=cliente, tipo_cuota="mantenimiento", folio=f"V{j}",
            fecha_emision=fecha, fecha_vencimiento=fecha + timedelta(days=10), monto=cuota, estatus="pendiente")
    grupo = GrupoGasto.objects.create(nombre=f"G-{empresa.pk}")
    sub = SubgrupoGasto.objects.create(grupo=grupo, nombre="S")
    tipo = TipoGasto.objects.create(empresa=empresa, subgrupo=sub, nombre="Limpieza")
    Gasto.objects.create(empresa=empresa, tipo_gasto=tipo, fecha=hoy - timedelta(days=20), monto=24000)


class CalculoTests(TestCase):
    def test_pago_mensual_coincide_con_pmt_de_la_hoja(self):
        # Mismo ejemplo de la hoja de cálculo: $300,000 al 24% a 24 meses.
        self.assertEqual(services.pago_mensual(300000, 24, 24), Decimal("15861.33"))

    def test_calendario_liquida_el_saldo(self):
        filas = services.calendario(300000, 24, 24, 16)
        self.assertEqual(len(filas), 24)
        self.assertEqual(filas[0]["interes"], Decimal("6000.00"))
        self.assertEqual(filas[0]["iva"], Decimal("960.00"))
        self.assertEqual(filas[-1]["saldo_final"], Decimal("0.00"))
        self.assertEqual(sum(f["capital"] for f in filas), Decimal("300000.00"))

    def test_perfil_financiero(self):
        empresa = _crear_empresa()
        _cargar_historial(empresa, vencidas=1)
        perfil = services.perfil_financiero(empresa)
        self.assertEqual(Decimal(perfil["facturado_12m"]), Decimal("130000.00"))
        self.assertEqual(Decimal(perfil["cobrado_12m"]), Decimal("120000.00"))
        self.assertEqual(Decimal(perfil["gastos_12m"]), Decimal("24000.00"))
        self.assertEqual(Decimal(perfil["cartera_vencida"]), Decimal("10000.00"))
        self.assertEqual(Decimal(perfil["flujo_mensual"]), Decimal("8000.00"))

    def test_evaluar_aprueba_rechaza_y_revisa(self):
        empresa = _crear_empresa()
        _cargar_historial(empresa)
        perfil = services.perfil_financiero(empresa)
        p = ParametrosPrestamo.obtener()
        bueno = services.evaluar(perfil, p, Decimal("25000"), 12, Decimal("5000"), True)
        self.assertEqual(bueno["recomendacion"], "aprobar", bueno["motivos"])
        sin_acta = services.evaluar(perfil, p, Decimal("25000"), 12, Decimal("5000"), False)
        self.assertEqual(sin_acta["recomendacion"], "revisar")
        imposible = services.evaluar(perfil, p, Decimal("500000"), 12, Decimal("0"), True)
        self.assertEqual(imposible["recomendacion"], "rechazar")


class VistasTests(TestCase):
    def setUp(self):
        self.empresa = _crear_empresa()
        _cargar_historial(self.empresa)
        self.cliente_user = _crear_usuario(self.empresa, "admin_plaza")
        self.otra = _crear_empresa("Otra Plaza")
        self.otro_user = _crear_usuario(self.otra, "admin_otra")
        self.su = _crear_usuario(self.empresa, "jaime", superuser=True)
        self.datos = {
            "proyecto": "Paneles solares", "descripcion": "Ahorro de luz", "monto_solicitado": "25000",
            "plazo_meses": "12", "ahorro_mensual_estimado": "5000", "acepta_uso_datos": "on",
        }

    def test_programa_apagado_bloquea_a_clientes_pero_no_al_superusuario(self):
        self.client.force_login(self.cliente_user)
        r = self.client.get(reverse("solicitar_prestamo"))
        self.assertEqual(r.status_code, 302)
        self.client.force_login(self.su)
        self.assertEqual(self.client.get(reverse("solicitar_prestamo")).status_code, 200)

    def test_menu_mi_cuenta_solo_con_programa_activo(self):
        self.client.force_login(self.cliente_user)
        r = self.client.get(reverse("mis_facturas_membresia"))
        self.assertNotContains(r, "Solicitar un préstamo")
        ParametrosPrestamo.objects.update_or_create(pk=ParametrosPrestamo.obtener().pk, defaults={"activo": True})
        r = self.client.get(reverse("mis_facturas_membresia"))
        self.assertContains(r, "Solicitar un préstamo")

    def test_calcular_y_enviar(self):
        p = ParametrosPrestamo.obtener()
        p.activo = True
        p.save()
        self.client.force_login(self.cliente_user)
        r = self.client.post(reverse("solicitar_prestamo"), {**self.datos, "accion": "calcular"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Pre-evaluación")
        self.assertEqual(SolicitudPrestamo.objects.count(), 0)
        r = self.client.post(reverse("solicitar_prestamo"), {**self.datos, "accion": "enviar"})
        self.assertEqual(r.status_code, 302)
        s = SolicitudPrestamo.objects.get()
        self.assertEqual(s.empresa, self.empresa)
        self.assertEqual(s.estatus, "enviada")
        self.assertEqual(s.pago_mensual, services.pago_mensual(25000, p.tasa_anual, 12))
        self.assertEqual(self.client.get(reverse("detalle_solicitud_prestamo", args=[s.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("mis_solicitudes_prestamo")).status_code, 200)

    def test_requiere_autorizar_uso_de_datos(self):
        p = ParametrosPrestamo.obtener()
        p.activo = True
        p.save()
        self.client.force_login(self.cliente_user)
        datos = {k: v for k, v in self.datos.items() if k != "acepta_uso_datos"}
        self.client.post(reverse("solicitar_prestamo"), {**datos, "accion": "enviar"})
        self.assertEqual(SolicitudPrestamo.objects.count(), 0)

    def test_otra_empresa_no_ve_la_solicitud_y_no_puede_decidir(self):
        s = SolicitudPrestamo.objects.create(empresa=self.empresa, solicitante=self.cliente_user, proyecto="X",
                                             monto_solicitado=1000, plazo_meses=6)
        self.client.force_login(self.otro_user)
        r = self.client.get(reverse("detalle_solicitud_prestamo", args=[s.pk]))
        self.assertEqual(r.status_code, 302)
        self.client.force_login(self.cliente_user)
        self.client.post(reverse("detalle_solicitud_prestamo", args=[s.pk]),
                         {"accion": "aprobar", "monto_aprobado": "1000", "tasa_aprobada": "1", "plazo_aprobado": "6"})
        s.refresh_from_db()
        self.assertEqual(s.estatus, "enviada")
        self.assertEqual(self.client.get(reverse("solicitudes_prestamo_admin")).status_code, 302)
        self.assertEqual(self.client.get(reverse("parametros_prestamo")).status_code, 302)

    def test_superusuario_aprueba_y_se_ve_calendario(self):
        s = SolicitudPrestamo.objects.create(empresa=self.empresa, solicitante=self.cliente_user, proyecto="X",
                                             monto_solicitado=25000, plazo_meses=12)
        self.client.force_login(self.su)
        self.assertEqual(self.client.get(reverse("solicitudes_prestamo_admin")).status_code, 200)
        self.assertEqual(self.client.get(reverse("parametros_prestamo")).status_code, 200)
        url = reverse("detalle_solicitud_prestamo", args=[s.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.post(url, {"accion": "aprobar", "monto_aprobado": "25000", "tasa_aprobada": "24",
                               "plazo_aprobado": "12", "notas_decision": "ok"})
        s.refresh_from_db()
        self.assertEqual(s.estatus, "aprobada")
        r = self.client.get(url)
        self.assertContains(r, "Calendario de pagos")

    def test_escuela_no_tiene_prestamos(self):
        escuela = _crear_empresa("Colegio", segmento="escuela")
        user = _crear_usuario(escuela, "colegio")
        p = ParametrosPrestamo.obtener()
        p.activo = True
        p.save()
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse("solicitar_prestamo")).status_code, 302)

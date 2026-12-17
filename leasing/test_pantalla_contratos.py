"""Pruebas de la pantalla única de captura de contratos de locales."""
from datetime import date

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse

from empresas.models import Empresa
from principal.models import PerfilUsuario

from .models import Apoderado, Contraparte, Contrato, Giro, Inmueble, Unidad
from .services.contratos import DatosContrato, guardar_contrato

User = get_user_model()


def usuario(nombre, empresa, permisos=None):
    u = User.objects.create(username=nombre)
    PerfilUsuario.objects.update_or_create(usuario=u, defaults={"empresa": empresa})
    qs = Permission.objects.filter(content_type__app_label="leasing")
    if permisos is not None:
        qs = qs.filter(codename__in=permisos)
    u.user_permissions.add(*qs)
    return User.objects.get(pk=u.pk)


class PantallaContratoTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.emp = Empresa.objects.create(nombre="Plaza Demo", rfc="PDE010101AB1", direccion="x", segmento="arrendamiento")
        cls.otra = Empresa.objects.create(nombre="Otra Demo", rfc="OTD010101AB1", direccion="x", segmento="arrendamiento")
        cls.ana = usuario("ana", cls.emp)
        cls.lector = usuario("lector", cls.emp, permisos=["view_contrato"])
        cls.inm = Inmueble.objects.create(empresa=cls.emp, clave="CC900", nombre="Plaza", entidad_federativa="CDMX")
        cls.l1 = Unidad.objects.create(empresa=cls.emp, inmueble=cls.inm, clave="L1", m2_rentables=50)
        cls.l2 = Unidad.objects.create(empresa=cls.emp, inmueble=cls.inm, clave="L2", m2_rentables=80)
        cls.cli = Contraparte.objects.create(empresa=cls.emp, tipo="PM", razon_social="Cliente Demo", rfc="CDE010101AB1")
        cls.apo = Apoderado.objects.create(empresa=cls.emp, nombre="Apoderado Demo")
        cls.giro = Giro.objects.create(empresa=cls.emp, nombre="Papelería")
        # datos de otra empresa: no deben poder usarse
        cls.inm_o = Inmueble.objects.create(empresa=cls.otra, clave="X1", nombre="Ajena", entidad_federativa="CDMX")
        cls.l_ajena = Unidad.objects.create(empresa=cls.otra, inmueble=cls.inm_o, clave="A1", m2_rentables=10)

    def setUp(self):
        self.client.force_login(self.ana)

    def post_nuevo(self, **kw):
        datos = {
            "rol": "INGRESO", "duracion": "ANUAL", "unidad": self.l1.pk, "cliente": self.cli.pk,
            "fecha_firma": "2026-01-01", "periodos_meses": 12, "renta": "10000", "mantenimiento": "1500",
            "deposito": "0", "tasa_moratoria_pct": "6.00",
        }
        datos.update(kw)
        return self.client.post(reverse("leasing:contrato_nuevo"), datos)

    # ---- alta ----
    def test_formulario_carga(self):
        r = self.client.get(reverse("leasing:contrato_nuevo"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Nuevo contrato de local")
        self.assertContains(r, "id_renta")

    def test_alta_guarda_borrador_y_redirige_al_detalle(self):
        r = self.post_nuevo()
        c = Contrato.objects.get(empresa=self.emp)
        self.assertRedirects(r, reverse("leasing:contrato", args=[c.pk]))
        self.assertEqual((c.folio, c.estado, c.capturado_por), ("02000001", "BORRADOR", self.ana))
        self.assertEqual(self.client.get(reverse("leasing:contrato", args=[c.pk])).status_code, 200)

    def test_alta_con_error_muestra_mensaje_y_no_guarda(self):
        r = self.post_nuevo(renta="-5")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Revisa los campos marcados")
        self.assertFalse(Contrato.objects.exists())

    def test_traslape_se_muestra_como_error_del_campo_local(self):
        self.post_nuevo()
        r = self.post_nuevo(fecha_firma="2026-06-01")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "ya tiene el contrato 02000001")
        self.assertEqual(Contrato.objects.count(), 1)

    def test_no_se_puede_usar_local_ni_cliente_de_otra_empresa(self):
        r = self.post_nuevo(unidad=self.l_ajena.pk)
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Contrato.objects.exists())

    def test_subarrendamiento_exige_maestro(self):
        r = self.post_nuevo(rol="SUBARRIENDO")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "requiere el contrato maestro")

    def test_solo_con_permiso_de_alta(self):
        self.client.force_login(self.lector)
        self.assertEqual(self.client.get(reverse("leasing:contrato_nuevo")).status_code, 403)
        self.assertEqual(self.post_nuevo().status_code, 403)
        self.assertFalse(Contrato.objects.exists())

    # ---- edición ----
    def _borrador(self):
        return guardar_contrato(self.emp, self.ana, DatosContrato(
            rol="INGRESO", duracion="MULTIANUAL", unidad=self.l1, cliente=self.cli, fecha_firma=date(2026, 1, 1),
            periodos_meses=24, renta=10000, mantenimiento=1500, giro=self.giro, apoderado=self.apo,
        ))

    def test_editar_carga_valores_y_guarda_cambios(self):
        c = self._borrador()
        r = self.client.get(reverse("leasing:contrato_editar", args=[c.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'value="10000.00"')
        r = self.client.post(reverse("leasing:contrato_editar", args=[c.pk]), {
            "rol": "INGRESO", "duracion": "MULTIANUAL", "unidad": self.l1.pk, "cliente": self.cli.pk,
            "fecha_firma": "2026-01-01", "periodos_meses": 24, "renta": "11000", "mantenimiento": "1500",
            "tasa_moratoria_pct": "6.00",
        })
        self.assertRedirects(r, reverse("leasing:contrato", args=[c.pk]))
        renta = c.version_vigente.terminos.get(concepto__clave="RENTA")
        self.assertEqual(str(renta.monto), "11000.00")

    def test_contrato_activo_no_se_edita_desde_la_pantalla(self):
        c = self._borrador()
        Contrato.objects.filter(pk=c.pk).update(estado="ACTIVO")
        r = self.client.get(reverse("leasing:contrato_editar", args=[c.pk]))
        self.assertRedirects(r, reverse("leasing:contrato", args=[c.pk]))

    def test_aislamiento_entre_empresas(self):
        c = self._borrador()
        u = usuario("intruso", self.otra)
        self.client.force_login(u)
        for nombre in ("contrato", "contrato_editar"):
            self.assertEqual(self.client.get(reverse(f"leasing:{nombre}", args=[c.pk])).status_code, 404)
        r = self.client.post(reverse("leasing:contrato_estado", args=[c.pk]), {"estado": "TERMINADO", "fecha_cancelacion": "2026-02-01"})
        self.assertEqual(r.status_code, 404)

    # ---- copiar y estados ----
    def test_copiar_como_renovacion_lleva_a_editar_la_copia(self):
        c = self._borrador()
        Contrato.objects.filter(pk=c.pk).update(estado="ACTIVO")
        r = self.client.post(reverse("leasing:contrato_copiar", args=[c.pk]), {"modo": "RENOVACION"})
        copia = Contrato.objects.get(contrato_padre=c)
        self.assertRedirects(r, reverse("leasing:contrato_editar", args=[copia.pk]))
        self.assertEqual(copia.folio, f"{c.folio}-0002")

    def test_copiar_borrador_da_error_sin_romper(self):
        c = self._borrador()
        r = self.client.post(reverse("leasing:contrato_copiar", args=[c.pk]), {"modo": "NUEVO"}, follow=True)
        self.assertContains(r, "Solo se copian contratos activos")
        self.assertEqual(Contrato.objects.count(), 1)

    def test_cancelar_desde_la_pantalla(self):
        c = self._borrador()
        Contrato.objects.filter(pk=c.pk).update(estado="ACTIVO")
        r = self.client.post(
            reverse("leasing:contrato_estado", args=[c.pk]),
            {"estado": "TERMINADO", "fecha_cancelacion": "2026-08-15", "motivo": "Rescisión"}, follow=True,
        )
        c.refresh_from_db()
        self.assertEqual((c.estado, c.fecha_cancelacion), ("TERMINADO", date(2026, 8, 15)))
        self.assertContains(r, "Cancelado el")

    def test_cancelar_sin_fecha_y_estado_invalido_muestran_error(self):
        c = self._borrador()
        Contrato.objects.filter(pk=c.pk).update(estado="ACTIVO")
        r = self.client.post(reverse("leasing:contrato_estado", args=[c.pk]), {"estado": "TERMINADO"}, follow=True)
        self.assertContains(r, "requiere fecha")
        r = self.client.post(reverse("leasing:contrato_estado", args=[c.pk]), {"estado": "XXX"}, follow=True)
        self.assertContains(r, "Estado inválido")
        c.refresh_from_db()
        self.assertEqual(c.estado, "ACTIVO")

    def test_get_en_acciones_post_no_permitido(self):
        c = self._borrador()
        for nombre in ("contrato_copiar", "contrato_estado"):
            self.assertEqual(self.client.get(reverse(f"leasing:{nombre}", args=[c.pk])).status_code, 405)

    def test_lista_muestra_boton_nuevo_solo_con_permiso(self):
        self.assertContains(self.client.get(reverse("leasing:contratos")), "Nuevo contrato")
        self.client.force_login(self.lector)
        self.assertNotContains(self.client.get(reverse("leasing:contratos")), "Nuevo contrato")

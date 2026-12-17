"""Pruebas de la impresión de contratos de locales (machotes → Word)."""
import io
from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from docx import Document

from empresas.models import Empresa
from principal.models import PerfilUsuario

from .models import Apoderado, ConfiguracionArrendamiento, Contraparte, Contrato, ContratoVersion, Giro, Inmueble, Unidad
from .services.contratos import DatosContrato, guardar_contrato
from .services.impresion import LINEA, contrato_docx, fecha_larga, importe_en_letra, nombre_machote, texto_contrato

User = get_user_model()


class LetrasTests(SimpleTestCase):
    def test_importes_en_letra(self):
        self.assertEqual(importe_en_letra(Decimal("10000")), "DIEZ MIL PESOS 00/100 M.N.")
        self.assertEqual(importe_en_letra(Decimal("1")), "UN PESO 00/100 M.N.")
        self.assertEqual(importe_en_letra(Decimal("1234.56")), "MIL DOSCIENTOS TREINTA Y CUATRO PESOS 56/100 M.N.")

    def test_fecha_larga(self):
        self.assertEqual(fecha_larga(date(2026, 3, 5)), "5 de marzo de 2026")


class ImpresionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.emp = Empresa.objects.create(nombre="Plaza Demo", rfc="PDE010101AB1", direccion="x", segmento="arrendamiento")
        ConfiguracionArrendamiento.objects.create(
            empresa=cls.emp, domicilio_notificaciones="Calle Falsa 123, Col. Demo", banco_cobranza="Banco Demo", cuenta_cobranza="0123456789",
        )
        cls.user = User.objects.create(username="ana")
        PerfilUsuario.objects.update_or_create(usuario=cls.user, defaults={"empresa": cls.emp})
        cls.user.user_permissions.add(*Permission.objects.filter(content_type__app_label="leasing"))
        cls.user = User.objects.get(pk=cls.user.pk)
        inm = Inmueble.objects.create(empresa=cls.emp, clave="CC1", nombre="Plaza Demo", direccion="Av. Demo 1", entidad_federativa="CDMX")
        cls.local = Unidad.objects.create(empresa=cls.emp, inmueble=inm, clave="L-12", m2_rentables=45.5)
        cls.cli = Contraparte.objects.create(
            empresa=cls.emp, tipo="PM", razon_social="Cliente Demo SA", rfc="CDE010101AB1", representante_legal="Rep Demo",
        )
        cls.apo = Apoderado.objects.create(empresa=cls.emp, nombre="Lic. Apoderado Demo")
        cls.giro = Giro.objects.create(empresa=cls.emp, nombre="Papelería")

    def contrato(self, duracion="ANUAL", rol="INGRESO", **kw):
        datos = dict(
            rol=rol, duracion=duracion, unidad=self.local, cliente=self.cli, fecha_firma=date(2026, 1, 1),
            fecha_inicio_renta=date(2026, 2, 1), periodos_meses=24 if duracion == "MULTIANUAL" else 12,
            renta=Decimal("10000"), mantenimiento=Decimal("1500"), deposito=Decimal("20000"),
            giro=self.giro, apoderado=self.apo, plazo_apertura_dias=30,
            fiador_nombre="Fiador Demo", fiador_direccion="Calle Fiador 9", inmueble_garantia="Casa 5", registro_publico="Folio 77",
        )
        datos.update(kw)
        return guardar_contrato(self.emp, self.user, DatosContrato(**datos))

    def test_selecciona_machote(self):
        self.assertEqual(nombre_machote(self.contrato()), "arrendamiento_anual")
        self.assertEqual(nombre_machote(self.contrato("MULTIANUAL", unidad=self._otro())), "arrendamiento_multianual")

    def _otro(self):
        return Unidad.objects.create(empresa=self.emp, inmueble=self.local.inmueble, clave="L-99", m2_rentables=10)

    def test_anual_llena_datos_y_conserva_el_texto_legal(self):
        texto, falta = texto_contrato(self.contrato())
        for esperado in ("PLAZA DEMO", "CLIENTE DEMO SA", "L-12", "45.50", "10,000.00", "DIEZ MIL PESOS 00/100 M.N.",
                         "1,500.00", "0123456789", "Banco Demo", "1 año", "1 de febrero de 2026", "papelería".capitalize(),
                         "Calle Falsa 123", "LIC. APODERADO DEMO", "FIADOR DEMO", "20,000.00", "1 de enero de 2026"):
            self.assertIn(esperado, texto, esperado)
        self.assertNotIn("{{", texto)
        self.assertNotIn("JUAN BLANCO", texto)
        self.assertIn("6 % mensual", texto)  # el texto legal del machote sigue intacto
        self.assertEqual(falta, [])

    def test_plazo_de_gracia_en_dias(self):
        texto, _ = texto_contrato(self.contrato())
        self.assertIn("plazo de gracia de 31 días", texto)

    def test_multianual_incluye_clausula_inpc(self):
        texto, _ = texto_contrato(self.contrato("MULTIANUAL", unidad=self._otro()))
        self.assertIn("treceavo mes", texto)
        self.assertIn("2 años", texto)

    def test_subarrendamiento_usa_su_machote(self):
        c = self.contrato(rol="SUBARRIENDO", maestro=self._maestro(), m2_subarrendados=Decimal("10"))
        self.assertEqual(nombre_machote(c), "subarrendamiento_anual")
        texto, _ = texto_contrato(c)
        self.assertIn("SUBARRENDADORA", texto)
        self.assertNotIn("{{", texto)

    def _maestro(self):
        maestro = Contrato.objects.create(empresa=self.emp, folio="M-1", rol="EGRESO")
        vm = ContratoVersion(
            empresa=self.emp, contrato=maestro, numero=1, fecha_efectiva=date(2025, 1, 1),
            fecha_inicio=date(2025, 1, 1), fecha_fin=date(2035, 12, 31), subarriendo_permitido="GENERAL",
        )
        vm.save()
        vm.marcar_vigente()
        vm.unidades.create(empresa=self.emp, unidad=self.local, m2_asignados=45)
        return maestro

    def test_datos_faltantes_quedan_en_blanco_y_se_avisan(self):
        c = self.contrato(giro=None, apoderado=None, deposito=Decimal("0"), fiador_nombre="", plazo_apertura_dias=None)
        texto, falta = texto_contrato(c)
        self.assertIn(LINEA, texto)
        self.assertIn("Giro autorizado", falta)
        self.assertIn("Apoderado de la arrendadora", falta)
        self.assertIn("Fiador", falta)

    def test_genera_word_valido(self):
        contenido, _ = contrato_docx(self.contrato())
        doc = Document(io.BytesIO(contenido))
        texto = "\n".join(p.text for p in doc.paragraphs)
        self.assertIn("CONTRATO DE ARRENDAMIENTO", texto)
        self.assertIn("CLIENTE DEMO SA", texto)
        self.assertEqual(len(doc.tables), 1)  # bloque de firmas

    def test_descarga_desde_la_pantalla(self):
        c = self.contrato()
        self.client.force_login(self.user)
        r = self.client.get(reverse("leasing:contrato_imprimir", args=[c.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertIn("wordprocessingml", r["Content-Type"])
        self.assertIn(f"contrato_{c.folio}.docx", r["Content-Disposition"])
        self.assertContains(self.client.get(reverse("leasing:contrato", args=[c.pk])), "Imprimir contrato")

    def test_no_imprime_contratos_de_otra_empresa_ni_sin_permiso(self):
        c = self.contrato()
        otra = Empresa.objects.create(nombre="Otra", rfc="OTR010101AB1", direccion="x", segmento="arrendamiento")
        u = User.objects.create(username="intruso")
        PerfilUsuario.objects.update_or_create(usuario=u, defaults={"empresa": otra})
        u.user_permissions.add(*Permission.objects.filter(content_type__app_label="leasing"))
        self.client.force_login(User.objects.get(pk=u.pk))
        self.assertEqual(self.client.get(reverse("leasing:contrato_imprimir", args=[c.pk])).status_code, 404)
        sin = User.objects.create(username="sin")
        PerfilUsuario.objects.update_or_create(usuario=sin, defaults={"empresa": self.emp})
        self.client.force_login(User.objects.get(pk=sin.pk))
        self.assertEqual(self.client.get(reverse("leasing:contrato_imprimir", args=[c.pk])).status_code, 403)

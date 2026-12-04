from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase, override_settings

from principal import facturacion_membresia as fm

EMISOR = dict(
    FACTURAMA_USER="u", FACTURAMA_PASSWORD="p", FACTURAMA_HOST="https://apisandbox.facturama.mx",
    FACTURAMA_TIMEOUT=5, FACTURAMA_CFDI_PATH="/api-lite/3/cfdis",
    FACTURAMA_EMISOR_RFC="EKU9003173C9", FACTURAMA_EMISOR_NOMBRE="ESCUELA KEMPER URGATE",
    FACTURAMA_EMISOR_REGIMEN="601", FACTURAMA_EMISOR_CP="78000",
    FACTURAMA_MEMBRESIA_SERIE="MEM", FACTURAMA_MEMBRESIA_PRODUCTO="43231513",
    FACTURAMA_MEMBRESIA_UNIDAD="E48",
)


def pago_falso(monto="1160.00", **kw):
    empresa = SimpleNamespace(segmento="escuela", rfc="URE180429TM6", nombre="X", regimen_fiscal="601", codigo_postal="86991")
    base = dict(
        pk=7, monto=Decimal(monto), meses_cubiertos=1,
        perfil_usuario=SimpleNamespace(empresa=empresa),
        get_plan_solicitado_display=lambda: "Premium",
        cfdi_rfc="URE180429TM6", cfdi_razon_social="UNIVERSIDAD ROBOTICA ESPAÑOLA",
        cfdi_regimen="601", cfdi_cp="86991", cfdi_uso="G03",
    )
    base.update(kw)
    return SimpleNamespace(**base)


class DesgloseIvaTests(SimpleTestCase):
    def test_total_siempre_igual_al_monto_pagado(self):
        # Con IVA redondeado por partida, algunos montos (p. ej. 15.48) no se
        # pueden formar exactamente: la diferencia maxima es de 1 centavo.
        exactos = 0
        for centavos in range(1000, 200000, 137):
            monto = Decimal(centavos) / 100
            subtotal, iva, total = fm.desglosar_iva(monto)
            self.assertLessEqual(abs(total - monto), Decimal("0.01"), monto)
            self.assertEqual(subtotal + iva, total)
            self.assertEqual(iva, (subtotal * Decimal("0.16")).quantize(Decimal("0.01")))
            exactos += total == monto
        self.assertGreater(exactos, 1200)

    def test_monto_redondo(self):
        self.assertEqual(fm.desglosar_iva("1160"), (Decimal("1000.00"), Decimal("160.00"), Decimal("1160.00")))


class ValidacionTests(SimpleTestCase):
    def test_datos_validos_se_normalizan(self):
        datos, errores = fm.validar_datos_fiscales(" ure180429tm6 ", " universidad  robotica ", "601", "86991", "g03")
        self.assertEqual(errores, [])
        self.assertEqual(datos["rfc"], "URE180429TM6")
        self.assertEqual(datos["razon_social"], "UNIVERSIDAD ROBOTICA")
        self.assertEqual(datos["uso"], "G03")

    def test_datos_invalidos(self):
        _, errores = fm.validar_datos_fiscales("123", "", "999", "8699", "ZZ")
        self.assertEqual(len(errores), 5)


@override_settings(**EMISOR)
class PayloadTests(SimpleTestCase):
    def test_payload_cfdi40(self):
        p = fm.construir_payload(pago_falso())
        self.assertEqual(p["PaymentForm"], "03")
        self.assertEqual(p["PaymentMethod"], "PUE")
        self.assertEqual(p["Exportation"], "01")
        self.assertEqual(p["Issuer"]["Rfc"], "EKU9003173C9")
        self.assertEqual(p["Receiver"]["TaxZipCode"], "86991")
        item = p["Items"][0]
        self.assertEqual(item["ProductCode"], "43231513")
        self.assertEqual(item["UnitCode"], "E48")
        self.assertEqual(item["TaxObject"], "02")
        self.assertEqual(item["Subtotal"], 1000.0)
        self.assertEqual(item["Taxes"][0]["Total"], 160.0)
        self.assertEqual(item["Total"], 1160.0)
        self.assertIn("GESAC Campus", item["Description"])

    def test_emisor_configurado(self):
        self.assertTrue(fm.emisor_configurado())
        with override_settings(FACTURAMA_EMISOR_RFC=""):
            self.assertFalse(fm.emisor_configurado())


@override_settings(**EMISOR)
class DescargaTests(SimpleTestCase):
    def _resp(self, status=200, content=b"%PDF", ctype="application/pdf", json_data=None):
        r = mock.Mock(status_code=status, content=content, headers={"Content-Type": ctype})
        r.json.return_value = json_data
        return r

    def test_descarga_binaria(self):
        pago = pago_falso(cfdi_estatus="timbrada", cfdi_facturama_id="abc")
        with mock.patch("principal.facturacion_membresia.requests.get", return_value=self._resp()) as g:
            data, tipo, nombre = fm.descargar_cfdi(pago, "pdf")
        self.assertEqual((data, tipo, nombre), (b"%PDF", "application/pdf", "factura_MEM7.pdf"))
        #self.assertTrue(g.call_args.args[0].endswith("/api-lite/3/cfdis/abc/pdf"))
        self.assertTrue(g.call_args.args[0].endswith("/cfdi/pdf/issuedLite/abc"))

    def test_descarga_base64(self):
        import base64
        pago = pago_falso(cfdi_estatus="timbrada", cfdi_facturama_id="abc")
        resp = self._resp(ctype="application/json", json_data={"Content": base64.b64encode(b"<xml/>").decode()})
        with mock.patch("principal.facturacion_membresia.requests.get", return_value=resp):
            data, _, _ = fm.descargar_cfdi(pago, "xml")
        self.assertEqual(data, b"<xml/>")

    def test_prueba_rutas_alternas_si_la_primera_da_404(self):
        pago = pago_falso(cfdi_estatus="timbrada", cfdi_facturama_id="abc")
        r404 = self._resp(status=404, json_data={"Message": "no existe"})
        with mock.patch("principal.facturacion_membresia.requests.get", side_effect=[r404, self._resp()]) as g:
            data, _, _ = fm.descargar_cfdi(pago, "pdf")
        self.assertEqual(data, b"%PDF")
        self.assertTrue(g.call_args.args[0].endswith("/api-lite/4/cfdis/pdf/abc"))

    def test_sin_factura_no_descarga(self):
        with self.assertRaises(fm.FacturamaError):
            fm.descargar_cfdi(pago_falso(cfdi_estatus="pendiente", cfdi_facturama_id=""), "pdf")
        with self.assertRaises(fm.FacturamaError):
            fm.descargar_cfdi(pago_falso(cfdi_estatus="timbrada", cfdi_facturama_id="a"), "exe")


from django.contrib.auth.models import User  # noqa: E402
from django.test import TestCase  # noqa: E402

from empresas.models import Empresa  # noqa: E402
from principal.models import PagoMembresiaTransferencia, PerfilUsuario  # noqa: E402


@override_settings(**EMISOR)
class EmitirCfdiTests(TestCase):
    def setUp(self):
        user = User.objects.create_user("cli", password="x")
        empresa = Empresa.objects.create(nombre="ESC", rfc="URE180429TM6", segmento="escuela", direccion="x")
        # Una señal crea el perfil al crear el usuario.
        perfil, _ = PerfilUsuario.objects.get_or_create(usuario=user)
        perfil.empresa = empresa
        perfil.save()
        self.pago = PagoMembresiaTransferencia.objects.create(
            perfil_usuario=perfil, plan_solicitado="premium", monto=Decimal("1160.00"),
            fecha_transferencia="2026-12-01", comprobante="c.pdf", estatus="confirmado",
            cfdi_rfc="URE180429TM6", cfdi_razon_social="UNIVERSIDAD ROBOTICA ESPAÑOLA",
            cfdi_regimen="601", cfdi_cp="86991", cfdi_estatus="pendiente",
        )

    def _post(self, status, body):
        r = mock.Mock(status_code=status)
        r.json.return_value = body
        return mock.patch("principal.facturacion_membresia.requests.post", return_value=r)

    def test_timbra_y_guarda_ids(self):
        with self._post(201, {"Id": "fid", "Complement": {"TaxStamp": {"Uuid": "UUID-1"}}}) as post:
            ok, _ = fm.emitir_cfdi_membresia(self.pago.pk)
        self.assertTrue(ok)
        self.pago.refresh_from_db()
        self.assertEqual((self.pago.cfdi_estatus, self.pago.cfdi_facturama_id, self.pago.cfdi_uuid), ("timbrada", "fid", "UUID-1"))
        self.assertEqual(post.call_args.kwargs["json"]["Items"][0]["Total"], 1160.0)

    def test_idempotente(self):
        with self._post(201, {"Id": "fid", "Uuid": "U"}) as post:
            fm.emitir_cfdi_membresia(self.pago.pk)
            fm.emitir_cfdi_membresia(self.pago.pk)
        self.assertEqual(post.call_count, 1)

    def test_error_de_facturama_se_guarda_y_permite_reintento(self):
        with self._post(400, {"Message": "RFC inválido", "ModelState": {"Receiver.Rfc": ["no existe"]}}):
            ok, msg = fm.emitir_cfdi_membresia(self.pago.pk)
        self.assertFalse(ok)
        self.pago.refresh_from_db()
        self.assertEqual(self.pago.cfdi_estatus, "error")
        self.assertIn("RFC inválido", self.pago.cfdi_error)
        with self._post(200, {"Id": "fid", "Uuid": "U"}):
            self.assertTrue(fm.emitir_cfdi_membresia(self.pago.pk)[0])

    def test_no_factura_pago_no_confirmado_ni_sin_datos(self):
        PagoMembresiaTransferencia.objects.filter(pk=self.pago.pk).update(estatus="pendiente")
        with self._post(200, {}) as post:
            self.assertFalse(fm.emitir_cfdi_membresia(self.pago.pk)[0])
        PagoMembresiaTransferencia.objects.filter(pk=self.pago.pk).update(estatus="confirmado", cfdi_rfc="")
        with self._post(200, {}) as post:
            self.assertFalse(fm.emitir_cfdi_membresia(self.pago.pk)[0])
        self.assertEqual(post.call_count, 0)
        self.pago.refresh_from_db()
        self.assertEqual(self.pago.cfdi_estatus, "sin_datos")

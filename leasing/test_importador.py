"""Pruebas de la carga inicial del rent roll (datos ficticios)."""
import io
from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from empresas.models import Empresa
from principal.models import PerfilUsuario

from .models import Contraparte, Contrato, Giro, Inmueble, Unidad
from .services import importador_rentroll as rr

try:
    import xlwt
except ImportError:  # solo se usa para fabricar el archivo de prueba
    xlwt = None

User = get_user_model()
HOY = date(2026, 10, 13)


def fila(n, local="CC900-L1", estado="ACTIVO", **kw):
    f = {
        "fila": n, "compania": "99 Compañía Demo", "sucursal": "900 Plaza Demo", "local": local,
        "cliente_id": "1001", "cliente": "CLIENTE DEMO, SA DE CV", "giro": "Papelerías", "num_locales": 1.0, "m2": 50.0,
        "renta": 10000.0, "mantenimiento": 1500.0, "inicio": date(2021, 11, 2), "fin": date(2022, 11, 1),
        "contrato": str(2000000 + n), "duracion": "ANUAL", "estado": estado,
    }
    f.update(kw)
    return f


class AnalisisTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.emp = Empresa.objects.create(nombre="Demo", rfc="DEM010101AB1", direccion="x", segmento="arrendamiento")

    def analizar(self, *filas):
        return rr.analizar(list(filas), self.emp, hoy=HOY)

    def test_fila_valida(self):
        a = self.analizar(fila(2))
        self.assertEqual((a.resumen["validas"], a.resumen["con_error"], a.resumen["contratos_nuevos"]), (1, 0, 1))
        self.assertEqual(a.filas[0]["meses"], 12)
        self.assertEqual(a.filas[0]["ubicacion"], "CENTRO_COMERCIAL")

    def test_doble_t_se_corrige_y_se_avisa(self):
        a = self.analizar(fila(2, local="TT900-L1"))
        self.assertEqual((a.filas[0]["local"], a.filas[0]["ubicacion"]), ("T900-L1", "TIENDA"))
        self.assertTrue(any("doble T" in m for m in a.advertencias))

    def test_edificios_son_oficinas_sin_advertencia(self):
        a = self.analizar(fila(2, local="ED377-P1-OF1"))
        self.assertEqual(a.filas[0]["tipo"], "OFICINA")
        self.assertFalse(any("ubicación" in m for m in a.advertencias))

    def test_disponible_no_necesita_contrato(self):
        a = self.analizar(fila(2, estado="DISPONIBLE", cliente_id="", cliente="", inicio=None, fin=None, renta=0.0))
        self.assertEqual((a.resumen["disponibles"], a.resumen["con_error"]), (1, 0))

    def test_errores(self):
        a = self.analizar(
            fila(2), fila(3, local="CC900-L1"),                              # local repetido
            fila(4, local="CC900-L4", fin=date(2021, 1, 1)),                 # termina antes de empezar
            fila(5, local="CC900-L5", duracion="OTRA"),
            fila(6, local="CC900-L6", estado="RARO"),
            fila(7, local="CC900-L7", contrato="2000002"),                   # contrato repetido (fila 2)
            fila(8, local="CC900-L8", inicio=None),
        )
        self.assertEqual((a.resumen["validas"], a.resumen["con_error"]), (1, 6))

    def test_advertencias(self):
        a = self.analizar(
            fila(2, renta=0.0), fila(3, local="CC900-L3", estado="PROVISORIO", fin=date(2022, 1, 1)),
        )
        textos = " ".join(a.advertencias)
        self.assertIn("renta en cero", textos)
        self.assertIn("provisorio con vigencia ya vencida", textos)
        self.assertEqual(a.resumen["validas"], 2)


class CargaTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.emp = Empresa.objects.create(nombre="Demo", rfc="DEM010101AB1", direccion="x", segmento="arrendamiento")
        cls.user = User.objects.create(username="ana")

    def carga(self, *filas):
        a = rr.analizar(list(filas), self.emp, hoy=HOY)
        return rr.cargar(self.emp, self.user, a.filas)

    def test_crea_todo_y_contrato_queda_en_borrador(self):
        r = self.carga(fila(2), fila(3, local="CC900-L2", cliente_id="1002", cliente="JUAN PEREZ", duracion="MULTIANUAL", inicio=date(2021, 11, 2), fin=date(2023, 11, 1)),
                       fila(4, local="CC900-L3", estado="DISPONIBLE", cliente_id="", cliente="", inicio=None, fin=None))
        self.assertEqual((r["contratos"], r["unidades"], r["clientes"], r["inmuebles"], r["giros"]), (2, 3, 2, 1, 1))
        c = Contrato.objects.get(folio="2000002")
        self.assertEqual((c.estado, c.duracion, c.rol), ("BORRADOR", "ANUAL", "INGRESO"))
        self.assertIn("ACTIVO", c.notas)
        v = c.version_vigente
        self.assertEqual((v.fecha_inicio, v.fecha_fin), (date(2021, 11, 2), date(2022, 11, 1)))
        self.assertEqual(str(v.terminos.get(concepto__clave="RENTA").monto), "10000.00")
        multi = Contrato.objects.get(folio="2000003")
        self.assertEqual(multi.version_vigente.fecha_fin, date(2023, 11, 1))
        self.assertTrue(multi.version_vigente.terminos.get(concepto__clave="RENTA").escaladores.exists())
        self.assertEqual(Unidad.objects.get(clave="CC900-L3").estatus, "DISPONIBLE")
        self.assertEqual(Unidad.objects.get(clave="CC900-L1").estatus, "RENTADA")
        self.assertEqual(Contraparte.objects.get(oracle_customer_id="1001").tipo, "PM")
        self.assertEqual(Contraparte.objects.get(oracle_customer_id="1002").tipo, "PF")
        self.assertEqual(Contraparte.objects.get(oracle_customer_id="1001").rfc, "XAXX010101000")

    def test_es_idempotente(self):
        filas = (fila(2), fila(3, local="CC900-L2", cliente_id="1002"))
        self.carga(*filas)
        r = self.carga(*filas)
        self.assertEqual((r["contratos"], r["omitidos"], r["unidades"], r["clientes"]), (0, 2, 0, 0))
        self.assertEqual((Contrato.objects.count(), Unidad.objects.count(), Giro.objects.count(), Inmueble.objects.count()), (2, 2, 1, 1))

    def test_un_cliente_con_varios_locales_es_una_sola_contraparte(self):
        self.carga(fila(2), fila(3, local="CC900-L2"))
        self.assertEqual(Contraparte.objects.count(), 1)


@__import__("unittest").skipIf(xlwt is None, "xlwt no instalado")
class PantallaImportarTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.emp = Empresa.objects.create(nombre="Demo", rfc="DEM010101AB1", direccion="x", segmento="arrendamiento")
        u = User.objects.create(username="ana")
        PerfilUsuario.objects.update_or_create(usuario=u, defaults={"empresa": cls.emp})
        u.user_permissions.add(*Permission.objects.filter(content_type__app_label="leasing"))
        cls.ana = User.objects.get(pk=u.pk)
        lector = User.objects.create(username="lector")
        PerfilUsuario.objects.update_or_create(usuario=lector, defaults={"empresa": cls.emp})
        lector.user_permissions.add(Permission.objects.get(codename="view_contrato", content_type__app_label="leasing"))
        cls.lector = User.objects.get(pk=lector.pk)

    @staticmethod
    def xls():
        libro = xlwt.Workbook()
        h = libro.add_sheet("rr")
        for i, t in enumerate(rr.COLUMNAS.values()):
            h.write(0, i, t)
        fecha = xlwt.easyxf(num_format_str="DD/MM/YYYY")
        datos = [
            ("99 Demo", "900 Plaza Demo", "CC900-L1", 1001, "CLIENTE DEMO SA", "Papelerías", 1, 50, 10000, 1500, date(2026, 1, 1), date(2026, 12, 31), 2000001, "ANUAL", "ACTIVO"),
            ("99 Demo", "900 Plaza Demo", "CC900-L2", "", "", "", 1, 30, 0, 0, None, None, "", "", "DISPONIBLE"),
        ]
        for r, fila_ in enumerate(datos, start=1):
            for c, v in enumerate(fila_):
                if isinstance(v, date):
                    h.write(r, c, v, fecha)
                elif v is not None:
                    h.write(r, c, v)
        h.write(3, 6, 2)  # fila de totales: sin local
        buf = io.BytesIO()
        libro.save(buf)
        return buf.getvalue()

    def test_revisar_y_confirmar(self):
        self.client.force_login(self.ana)
        r = self.client.post(reverse("leasing:importar_rentroll"), {"archivo": SimpleUploadedFile("rr.xls", self.xls())})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Contratos nuevos")
        self.assertFalse(Contrato.objects.exists())            # revisar no escribe
        r = self.client.post(reverse("leasing:importar_rentroll_confirmar"), follow=True)
        self.assertContains(r, "Carga terminada: 1 contratos, 2 locales")
        self.assertEqual(Contrato.objects.get().folio, "2000001")

    def test_archivo_invalido_y_permisos(self):
        self.client.force_login(self.ana)
        r = self.client.post(reverse("leasing:importar_rentroll"), {"archivo": SimpleUploadedFile("x.xls", b"no es excel")})
        self.assertContains(r, "No se pudo abrir")
        self.client.force_login(self.lector)
        self.assertEqual(self.client.get(reverse("leasing:importar_rentroll")).status_code, 403)
        self.assertEqual(self.client.post(reverse("leasing:importar_rentroll_confirmar")).status_code, 403)

    def test_confirmar_sin_revision_previa(self):
        self.client.force_login(self.ana)
        r = self.client.post(reverse("leasing:importar_rentroll_confirmar"), follow=True)
        self.assertContains(r, "No hay una carga pendiente")

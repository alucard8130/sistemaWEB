"""Pruebas del análisis de mantenimiento (recurrencia, sugerencia) y de la renta de referencia. Sin IA."""
from datetime import date, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse

from .ia import cliente as ia
from .models import BitacoraAuditoria, FichaLocal, Incidencia, Inmueble, Unidad
from .services import ia_asistente as asis
from .services import mantenimiento as man
from .services import mantenimiento_analisis as ana
from .services import renta_referencia as rr
from .test_comercial_pantallas import usuario
from .test_comercializacion import _Base

D = Decimal
HOY = date.today()


class SugerenciaTests(_Base):
    def test_tipos_y_prioridades(self):
        casos = {
            "Hay una gotera en el techo cuando llueve": ("FILTRACION", "ALTA"),
            "Se fundió el foco del pasillo": ("ELECTRICO", "BAJA"),
            "Huele a gas en la bodega": ("OTRO", "URGENTE"),
            "Chispas en el contacto de la caja": ("ELECTRICO", "URGENTE"),
            "Fuga de agua en el baño": ("HIDRAULICO", "ALTA"),
            "El aire acondicionado no enfría": ("AIRE", "MEDIA"),
            "Tienen un gasto extra": ("OTRO", "MEDIA"),  # «gas» no cuenta dentro de «gasto»
            "": ("OTRO", "MEDIA"),
        }
        for texto, esperado in casos.items():
            s = ana.sugerir_clasificacion(texto)
            self.assertEqual((s["tipo"], s["prioridad"]), esperado, texto)

    def test_motivos_explican_la_sugerencia(self):
        self.assertIn("gotera", ana.sugerir_clasificacion("Gotera en bodega")["motivos"])


@override_settings(MEDIA_ROOT="/tmp/leasing_tests_media")
class MantenimientoAnalisisTests(_Base):
    def setUp(self):
        cache.clear()
        call_command("crear_roles_mantenimiento", verbosity=0)
        self.mant = usuario("mant", self.emp, grupo="Mantenimiento")
        self.rep = usuario("tienda", self.emp, grupo="Reportante de mantenimiento")  # sin acceso a inmuebles
        self.l2 = self.nuevo_local("L2")

    def inc(self, unidad=None, tipo="FILTRACION", dias=0, estado=None, costo="0", desc="Gotera en el techo"):
        i = man.reportar(self.emp, self.mant, unidad=unidad or self.local, tipo=tipo, descripcion=desc,
                         origen="MANTENIMIENTO", hoy=HOY - timedelta(days=dias))
        if estado:
            Incidencia.objects.filter(pk=i.pk).update(estado=estado, costo_real=D(costo), costo_estimado=D(costo))
            i.refresh_from_db()
        return i

    def test_recurrentes_agrupa_por_tipo_y_lugar(self):
        for d in (5, 40, 200):
            self.inc(dias=d, estado="CERRADA", costo="1000")
        self.inc(unidad=self.l2, dias=3)  # otro local: no suma
        self.inc(dias=2, tipo="ELECTRICO")  # otro tipo: no suma
        r = ana.recurrentes(self.mant, self.emp, hoy=HOY)
        self.assertEqual(len(r), 1)
        self.assertEqual((r[0]["n"], r[0]["costo"], r[0]["tipo"]), (3, D("3000"), "FILTRACION"))
        self.assertIn("L1", r[0]["lugar"])

    def test_recurrentes_ignora_canceladas_otro_y_fuera_de_ventana(self):
        for d in (5, 10):
            self.inc(dias=d)
        self.inc(dias=15, estado="CANCELADA")
        self.inc(dias=400)  # fuera de 12 meses
        self.assertEqual(ana.recurrentes(self.mant, self.emp, hoy=HOY), [])
        for d in (1, 2, 3):
            self.inc(tipo="OTRO", dias=d)
        self.assertEqual(ana.recurrentes(self.mant, self.emp, hoy=HOY), [])

    def test_recurrentes_respeta_visibilidad(self):
        for d in (1, 2, 3):
            self.inc(dias=d)
        self.assertEqual(len(ana.recurrentes(self.mant, self.emp, hoy=HOY)), 1)
        self.assertEqual(ana.recurrentes(self.rep, self.emp, hoy=HOY), [])

    def test_historial_cuenta_y_sugiere_reparacion_de_fondo(self):
        a = self.inc(dias=100, estado="CERRADA", costo="500")
        self.assertIsNone(ana.historial(a))  # primera vez
        b = self.inc(dias=50, estado="CERRADA", costo="700")
        h = ana.historial(b)
        self.assertEqual((h["n"], h["costo"], h["sugiere_fondo"]), (2, D("1200"), False))
        c = self.inc(dias=1)
        h = ana.historial(c)
        self.assertEqual((h["n"], h["sugiere_fondo"]), (3, True))
        self.assertEqual({x.pk for x in h["anteriores"]}, {a.pk, b.pk})
        self.assertIsNone(ana.historial(self.inc(tipo="OTRO")))

    def test_aplicar_clasificacion(self):
        i = self.inc(tipo="OTRO", desc="Gotera fuerte")
        ana.aplicar_clasificacion(i, self.mant, "FILTRACION", "ALTA")
        i.refresh_from_db()
        self.assertEqual((i.tipo, i.prioridad), ("FILTRACION", "ALTA"))
        self.assertTrue(BitacoraAuditoria.objects.filter(accion="RECLASIFICAR_INCIDENCIA", entidad_id=str(i.pk)).exists())
        with self.assertRaises(ValidationError):
            ana.aplicar_clasificacion(i, self.mant, "INVENTADO", "ALTA")
        man.cancelar(i, self.mant, "duplicada")
        with self.assertRaises(ValidationError):
            ana.aplicar_clasificacion(i, self.mant, "AIRE", "BAJA")

    def test_pantallas(self):
        i = self.inc(tipo="OTRO", desc="Gotera fuerte en la bodega")
        for d in (10, 20, 30):
            self.inc(dias=d)
        self.client.force_login(self.mant)
        r = self.client.get(reverse("leasing:incidencia", args=[i.pk]))
        self.assertContains(r, "Clasificación sugerida")
        self.assertContains(r, "Filtración de agua")
        self.assertContains(r, reverse("leasing:incidencia_reclasificar", args=[i.pk]))
        r = self.client.get(reverse("leasing:incidencias"))
        self.assertContains(r, "Fallas recurrentes")
        self.client.post(reverse("leasing:incidencia_reclasificar", args=[i.pk]), {"tipo": "FILTRACION", "prioridad": "ALTA"})
        i.refresh_from_db()
        self.assertEqual(i.tipo, "FILTRACION")
        r = self.client.get(reverse("leasing:incidencia", args=[i.pk]))
        self.assertNotContains(r, "Clasificación sugerida")  # ya coincide
        self.assertContains(r, "falla de «Filtración de agua»")

    def test_reclasificar_exige_gestor(self):
        i = self.inc(tipo="OTRO")
        inm = Inmueble.objects.get(pk=self.inm.pk)
        from .models import AccesoInmueble
        AccesoInmueble.objects.create(empresa=self.emp, usuario=self.rep, inmueble=inm)
        self.client.force_login(self.rep)
        r = self.client.post(reverse("leasing:incidencia_reclasificar", args=[i.pk]), {"tipo": "AIRE", "prioridad": "BAJA"})
        self.assertEqual(r.status_code, 403)
        i.refresh_from_db()
        self.assertEqual(i.tipo, "OTRO")

    def test_herramienta_del_asistente(self):
        for d in (1, 2, 3):
            self.inc(dias=d)
        r = asis._ejecutar("fallas_recurrentes", {}, self.emp, self.mant)
        self.assertEqual(r["total"], 1)
        self.assertEqual(r["fallas_recurrentes"][0]["veces"], 3)


class RentaReferenciaTests(_Base):
    def setUp(self):
        self.otro = Inmueble.objects.create(empresa=self.emp, clave="CC02", nombre="Plaza 2", entidad_federativa="CDMX")

    def ocupar(self, folio, clave, m2, renta, inmueble=None):
        u = Unidad.objects.create(empresa=self.emp, inmueble=inmueble or self.inm, clave=clave, m2_rentables=m2)
        self.arrendar(folio, u, HOY - timedelta(days=200), HOY + timedelta(days=200), renta=str(renta), cli=f"Cli {folio}")
        return u

    def test_mediana_del_mismo_inmueble(self):
        for i, (m2, renta) in enumerate([(50, 25000), (40, 24000), (60, 36000)]):  # 500, 600, 600 por m²
            self.ocupar(f"C{i}", f"X{i}", m2, renta)
        self.ocupar("OTRA", "Z1", 50, 100000, self.otro)  # otro inmueble: no cuenta si hay 3 locales propios
        r = rr.referencia(self.emp, self.local, renta_pedida=D("66000"))  # local de 100 m²
        self.assertTrue(r["ok"])
        self.assertEqual((r["nivel"], r["n"], r["mediana_m2"], r["sugerida"]), ("inmueble", 3, D("600.00"), D("60000.00")))
        self.assertEqual(r["vs_pedida_pct"], D("10.0"))
        self.assertLessEqual(r["bajo"], r["sugerida"])
        self.assertGreaterEqual(r["alto"], r["sugerida"])

    def test_cae_a_la_empresa_si_hay_pocos_en_el_inmueble(self):
        self.ocupar("A", "A1", 50, 25000)
        for i in range(3):
            self.ocupar(f"B{i}", f"B{i}", 50, 30000, self.otro)
        r = rr.referencia(self.emp, self.local)
        self.assertEqual((r["ok"], r["nivel"], r["n"]), (True, "empresa", 4))

    def test_pocos_comparables_no_inventa_cifra(self):
        self.ocupar("A", "A1", 50, 25000)
        self.ocupar("B", "A2", 50, 26000)
        r = rr.referencia(self.emp, self.local)
        self.assertFalse(r["ok"])
        self.assertIn("al menos 3", r["aviso"])

    def test_sin_m2_y_excluye_vencidos_y_multilocal(self):
        sin = Unidad.objects.create(empresa=self.emp, inmueble=self.inm, clave="S0", m2_rentables=0)
        self.assertIn("m² rentables", rr.referencia(self.emp, sin)["aviso"])
        for i in range(3):
            self.ocupar(f"V{i}", f"V{i}", 50, 25000)
        # un contrato terminado y uno que abarca dos locales no entran
        t = Unidad.objects.create(empresa=self.emp, inmueble=self.inm, clave="T1", m2_rentables=50)
        self.arrendar("TER", t, HOY - timedelta(days=900), HOY - timedelta(days=100), estado="TERMINADO", renta="90000")
        m1 = Unidad.objects.create(empresa=self.emp, inmueble=self.inm, clave="M1", m2_rentables=50)
        m2 = Unidad.objects.create(empresa=self.emp, inmueble=self.inm, clave="M2", m2_rentables=50)
        c = self.arrendar("MUL", m1, HOY - timedelta(days=100), HOY + timedelta(days=100), renta="500000")
        c.versiones.get(es_vigente=True).unidades.create(empresa=self.emp, unidad=m2)
        r = rr.referencia(self.emp, self.local)
        self.assertEqual((r["n"], r["mediana_m2"]), (3, D("500.00")))

    def test_pantallas_y_herramienta(self):
        for i in range(3):
            self.ocupar(f"C{i}", f"X{i}", 50, 25000)
        FichaLocal.objects.create(empresa=self.emp, unidad=self.local, renta_pedida=D("45000"))
        call_command("crear_rol_comercializacion", verbosity=0)
        com = usuario("vendedor", self.emp, grupo="Comercialización")
        self.client.force_login(com)
        r = self.client.get(reverse("leasing:comercial_local", args=[self.local.pk]))
        self.assertContains(r, "Renta de referencia")
        self.assertContains(r, "50,000.00")  # 500 por m² × 100 m²
        self.assertContains(r, "por debajo")
        self.assertNotContains(r, "Cli C0")  # no se exponen nombres de clientes
        res = asis._ejecutar("renta_de_referencia", {"local": "L1", "inmueble": "Centro"}, self.emp, com)
        self.assertEqual(D(str(res["renta_sugerida_mensual"])), D("50000.00"))
        self.assertEqual(res["comparables"], 3)

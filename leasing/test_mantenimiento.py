from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core import mail
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse

from .models import (
    AccesoInmueble,
    EnlaceReporte,
    Incidencia,
    Inmueble,
    PartidaCalendario,
    Unidad,
)
from .services import mantenimiento as man
from .test_comercial_pantallas import usuario
from .test_comercializacion import _Base

D = Decimal
HOY = date.today()
User = get_user_model()
GIF = b"GIF89a\x01\x00\x01\x00\x00\x00\x00;"


def foto(nombre="a.jpg"):
    return SimpleUploadedFile(nombre, GIF, content_type="image/jpeg")


@override_settings(MEDIA_ROOT="/tmp/leasing_tests_media")
class MantenimientoTests(_Base):
    def setUp(self):
        cache.clear()
        call_command("crear_roles_mantenimiento", verbosity=0)
        self.mant = usuario("mant", self.emp, grupo="Mantenimiento")
        self.mant.email = "mant@x.com"
        self.mant.save()
        self.rep = usuario("gerente_tienda", self.emp, grupo="Reportante de mantenimiento")
        self.inm2 = Inmueble.objects.create(empresa=self.emp, clave="CC02", nombre="Plaza 2", entidad_federativa="CDMX")
        self.l2 = Unidad.objects.create(empresa=self.emp, inmueble=self.inm2, clave="P1", m2_rentables=40)
        AccesoInmueble.objects.create(empresa=self.emp, usuario=self.rep, inmueble=self.inm)
        self.c = self.arrendar("MAN1", self.local, HOY - timedelta(days=100), HOY + timedelta(days=300))

    def reportar(self, **kw):
        base = dict(unidad=self.local, descripcion="Gotera en el techo", tipo="FILTRACION", origen="TIENDA",
                    nombre="Ana", contacto="555")
        base.update(kw)
        return man.reportar(self.emp, kw.pop("usuario", self.rep), **base)

    def test_reportar_liga_contrato_y_avisa(self):
        with self.captureOnCommitCallbacks(execute=True):
            inc = self.reportar(fotos=[foto()])
        self.assertEqual((inc.contrato, inc.estado, inc.origen), (self.c, "ABIERTA", "TIENDA"))
        self.assertEqual(inc.fotos.count(), 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["mant@x.com"])

    def test_validaciones_de_reporte(self):
        with self.assertRaises(ValidationError):
            self.reportar(descripcion="ab")
        with self.assertRaises(ValidationError):
            self.reportar(fotos=[SimpleUploadedFile("virus.exe", b"x")])
        with self.assertRaises(ValidationError):
            man.reportar(self.emp, self.rep, descripcion="Algo roto aquí")

    def test_flujo_atender_cerrar(self):
        inc = self.reportar()
        man.atender(inc, self.mant, ejecutor="INTERNO", responsable_costo="ARRENDATARIO",
                    costo_estimado=D("800"), fecha_compromiso=HOY + timedelta(days=2))
        inc.refresh_from_db()
        self.assertEqual((inc.estado, inc.recuperable), ("EN_PROCESO", True))
        with self.assertRaises(ValidationError):
            man.cerrar(inc, self.mant, resolucion="x")
        man.cerrar(inc, self.mant, resolucion="Se selló la losa", costo_real=D("950"), fotos=[foto()])
        inc.refresh_from_db()
        self.assertEqual((inc.estado, inc.costo_real, inc.fotos.filter(momento="CIERRE").count()), ("CERRADA", D("950"), 1))
        with self.assertRaises(ValidationError):
            man.cancelar(inc, self.mant, "tarde")

    def test_proveedor_obligatorio_si_es_externo(self):
        with self.assertRaises(ValidationError):
            man.atender(self.reportar(), self.mant, ejecutor="PROVEEDOR")

    def test_sla(self):
        inc = self.reportar(prioridad="URGENTE", hoy=HOY - timedelta(days=3))
        self.assertTrue(man.vencida(inc))
        inc2 = self.reportar(prioridad="BAJA")
        self.assertFalse(man.vencida(inc2))
        self.assertEqual(man.fecha_limite(inc2), HOY + timedelta(days=15))

    def test_cobro_recuperacion(self):
        inc = self.reportar()
        with self.assertRaises(ValidationError):
            man.cobrar_recuperacion(inc, self.u1)  # no cerrada
        man.atender(inc, self.mant, responsable_costo="ARRENDATARIO")
        man.cerrar(inc, self.mant, resolucion="Reparado", costo_real=D("1160"))
        p = man.cobrar_recuperacion(inc, self.u1)
        inc.refresh_from_db()
        self.assertEqual((p.monto, p.estado, p.termino.concepto.clave, inc.partida_recuperacion), (D("1160"), "PROYECTADA", "RECUPERACION", p))
        self.assertFalse(p.termino.concepto.es_componente_arrendamiento)
        with self.assertRaises(ValidationError):
            man.cobrar_recuperacion(inc, self.u1)  # ya cobrada

    def test_no_cobra_si_paga_el_arrendador(self):
        inc = self.reportar()
        man.atender(inc, self.mant, responsable_costo="ARRENDADOR")
        man.cerrar(inc, self.mant, resolucion="Reparado", costo_real=D("500"))
        with self.assertRaises(ValidationError):
            man.cobrar_recuperacion(inc, self.u1)

    def test_cobro_a_vencido_ocupado_y_sin_contrato(self):
        l3 = self.nuevo_local("L3")
        self.arrendar("VOC", l3, HOY - timedelta(days=900), HOY - timedelta(days=40), "VENCIDO_OCUPADO")
        inc = man.reportar(self.emp, self.rep, unidad=l3, descripcion="Corto circuito", tipo="ELECTRICO")
        man.atender(inc, self.mant, responsable_costo="ARRENDATARIO")
        man.cerrar(inc, self.mant, resolucion="Cambio de breaker", costo_real=D("300"))
        self.assertEqual(man.cobrar_recuperacion(inc, self.u1).monto, D("300"))
        vacio = self.nuevo_local("L9")
        inc2 = man.reportar(self.emp, self.rep, unidad=vacio, descripcion="Puerta dañada", tipo="OTRO")
        man.atender(inc2, self.mant, responsable_costo="ARRENDATARIO")
        man.cerrar(inc2, self.mant, resolucion="Reparada", costo_real=D("100"))
        with self.assertRaises(ValidationError):
            man.cobrar_recuperacion(inc2, self.u1)

    # ---------------- pantallas ----------------
    def test_reportante_solo_ve_sus_inmuebles(self):
        propia = self.reportar()
        ajena = man.reportar(self.emp, self.mant, unidad=self.l2, descripcion="Falla en plaza 2", tipo="OTRO")
        self.client.force_login(self.rep)
        r = self.client.get(reverse("leasing:incidencias"))
        self.assertEqual([i.pk for i in r.context["incidencias"]], [propia.pk])
        self.assertEqual(self.client.get(reverse("leasing:incidencia", args=[ajena.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("leasing:incidencia", args=[propia.pk])).status_code, 200)
        # no puede gestionar
        self.assertEqual(self.client.post(reverse("leasing:incidencia_atender", args=[propia.pk]), {}).status_code, 403)
        # inicio lo manda a la bandeja
        self.assertRedirects(self.client.get(reverse("leasing:inicio")), reverse("leasing:incidencias"))

    def test_reportante_no_reporta_en_inmueble_ajeno(self):
        self.client.force_login(self.rep)
        r = self.client.post(reverse("leasing:incidencia_nueva"), {
            "unidad": self.l2.pk, "tipo": "OTRO", "prioridad": "MEDIA", "origen": "TIENDA",
            "descripcion": "Intento en plaza ajena"})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Incidencia.objects.filter(unidad=self.l2).exists())

    def test_captura_por_pantalla_con_foto(self):
        self.client.force_login(self.rep)
        r = self.client.post(reverse("leasing:incidencia_nueva"), {
            "unidad": self.local.pk, "tipo": "AIRE", "prioridad": "ALTA", "origen": "TIENDA",
            "reportante_nombre": "Luis", "descripcion": "Clima no enfría", "fotos": [foto("1.jpg"), foto("2.png")]})
        inc = Incidencia.objects.get()
        self.assertRedirects(r, reverse("leasing:incidencia", args=[inc.pk]))
        self.assertEqual((inc.fotos.count(), inc.reportada_por), (2, self.rep))

    def test_gestor_atiende_cierra_y_arrendamientos_cobra(self):
        inc = self.reportar()
        self.client.force_login(self.mant)
        self.assertEqual(self.client.get(reverse("leasing:incidencia", args=[inc.pk])).status_code, 200)
        self.client.post(reverse("leasing:incidencia_atender", args=[inc.pk]), {
            "prioridad": "ALTA", "ejecutor": "INTERNO", "naturaleza": "OPEX",
            "responsable_costo": "ARRENDATARIO", "costo_estimado": "500"})
        self.client.post(reverse("leasing:incidencia_cerrar", args=[inc.pk]), {
            "resolucion": "Quedó sellado", "costo_real": "620", "responsable_costo": "ARRENDATARIO"})
        inc.refresh_from_db()
        self.assertEqual((inc.estado, inc.costo_real), ("CERRADA", D("620")))
        # mantenimiento no cobra
        self.assertEqual(self.client.post(reverse("leasing:incidencia_cobrar", args=[inc.pk]), {}).status_code, 403)
        arr = usuario("arrend", self.emp, perms=("view_contrato", "view_incidencia", "cobrar_reparacion"))
        self.client.force_login(arr)
        self.client.post(reverse("leasing:incidencia_cobrar", args=[inc.pk]), {"monto": ""})
        inc.refresh_from_db()
        self.assertEqual(inc.partida_recuperacion.monto, D("620"))
        self.assertEqual(PartidaCalendario.objects.filter(termino__concepto__clave="RECUPERACION").count(), 1)

    def test_bandeja_marca_vencidas(self):
        self.reportar(prioridad="URGENTE", hoy=HOY - timedelta(days=5))
        self.reportar(prioridad="BAJA")
        self.client.force_login(self.mant)
        r = self.client.get(reverse("leasing:incidencias"), {"vencidas": "1"})
        self.assertEqual(len(r.context["incidencias"]), 1)
        self.assertEqual((r.context["n_abiertas"], r.context["n_vencidas"]), (2, 1))

    # ---------------- enlace público ----------------
    def enlace(self):
        return EnlaceReporte.objects.create(empresa=self.emp, unidad=self.local)

    def test_publico_crea_reporte_sin_login(self):
        e = self.enlace()
        url = reverse("leasing:reporte_publico", args=[e.token])
        r = self.client.get(url)
        self.assertContains(r, "local L1")
        self.assertNotContains(r, "LCD010101AB1")
        r = self.client.post(url, {"tipo": "ELECTRICO", "descripcion": "No hay luz en el local", "nombre": "Pepe",
                                   "contacto": "pepe@x.com", "foto": foto()})
        self.assertContains(r, "Recibimos tu reporte")
        inc = Incidencia.objects.get()
        self.assertEqual((inc.origen, inc.reportada_por, inc.contrato, inc.fotos.count()), ("LOCATARIO", None, self.c, 1))

    def test_publico_proteccion(self):
        e = self.enlace()
        url = reverse("leasing:reporte_publico", args=[e.token])
        self.client.post(url, {"web": "spam", "tipo": "OTRO", "descripcion": "xxxxxxxx", "nombre": "b", "contacto": "b"})
        self.assertEqual(Incidencia.objects.count(), 0)  # honeypot
        r = self.client.post(url, {"tipo": "OTRO", "descripcion": "algo roto", "nombre": "", "contacto": ""})
        self.assertContains(r, "Escribe tu nombre")
        r = self.client.post(url, {"tipo": "OTRO", "descripcion": "algo roto", "nombre": "A", "contacto": "1",
                                   "foto": SimpleUploadedFile("a.exe", b"x")})
        self.assertContains(r, "Solo se aceptan fotos")
        self.assertEqual(self.client.get(reverse("leasing:reporte_publico", args=["inventado"])).status_code, 404)
        e.activo = False
        e.save()
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_publico_limite_por_ip(self):
        e = self.enlace()
        url = reverse("leasing:reporte_publico", args=[e.token])
        datos = {"tipo": "OTRO", "descripcion": "algo roto", "nombre": "A", "contacto": "1"}
        for _ in range(5):
            self.client.post(url, datos)
        r = self.client.post(url, datos)
        self.assertContains(r, "demasiados reportes")
        self.assertEqual(Incidencia.objects.count(), 5)

    def test_comando_enlaces(self):
        import os, tempfile
        ruta = os.path.join(tempfile.mkdtemp(), "e.csv")
        call_command("generar_enlaces_reporte", empresa=self.emp.pk, base_url="https://x.mx/", salida=ruta, verbosity=0)
        txt = open(ruta, encoding="utf-8-sig").read()
        self.assertIn("https://x.mx/", txt)
        self.assertEqual(EnlaceReporte.objects.count(), 1)  # solo el local con contrato
        antes = EnlaceReporte.objects.get().token
        call_command("generar_enlaces_reporte", empresa=self.emp.pk, base_url="https://x.mx", salida=ruta, regenerar=True, verbosity=0)
        self.assertNotEqual(EnlaceReporte.objects.get().token, antes)

from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.urls import reverse

from .models import Contraparte, ContratoEspacio, Exhibicion, Inmueble
from .services import espacios as es
from .test_comercial_pantallas import usuario
from .tests import BaseLeasing

D = Decimal
HOY = date(2026, 12, 1)


class _Base(BaseLeasing):
    def setUp(self):
        self.cli = Contraparte.objects.create(empresa=self.emp, tipo="PM", razon_social="Telefonía por Cable SA",
                                              rfc="TPC010101AA1", telefono="55 111", oracle_customer_id="1507769")
        self.s8 = Inmueble.objects.create(empresa=self.emp, clave="008", nombre="Mega La Villa", entidad_federativa="CDMX")
        self.s12 = Inmueble.objects.create(empresa=self.emp, clave="012", nombre="Satélite", entidad_federativa="Edo. Méx.")
        self.s99 = Inmueble.objects.create(empresa=self.emp, clave="099", nombre="Cerrada", entidad_federativa="CDMX", activo=False)
        self.ex = Exhibicion.objects.create(empresa=self.emp, codigo="ISL", descripcion="Isla central")
        self.exp = Exhibicion.objects.create(empresa=self.emp, codigo="CAB", descripcion="Cabecera", linea_negocio="PROMOCIONAL")

    def datos(self, **kw):
        d = dict(linea_negocio="COMERCIAL", tipo="ESPACIOS_COMERCIALES", telefono="", email="", apoderado_legal="LIC. JUAN BLANCO",
                 seccion="100 GERENCIA", categoria="", subcategoria="", marca_giro="Telefonía", caracteristicas="", comentarios="",
                 tipo_facturacion="MES", tipo_periodo="MES", periodos=3, fecha_firma=HOY, fecha_inicio=HOY)
        d.update(kw)
        return d

    def crear(self, **kw):
        return es.guardar(self.emp, self.u1, self.datos(**kw), self.cli)

    def con_lineas(self, precio="1000", **kw):
        c = self.crear(**kw)
        es.crear_lineas(c, self.u1, sucursales_texto="8, 12", exhibicion=self.ex if c.linea_negocio == "COMERCIAL" else self.exp,
                        precio=D(precio), cantidad=D("2"))
        return c


class ReglasTests(_Base):
    def test_folio_consecutivo_y_telefono_del_cliente(self):
        a = self.crear()
        b = self.crear()
        self.assertEqual((a.folio, b.folio), ("0000001", "0000002"))
        ContratoEspacio.objects.filter(pk=b.pk).update(folio="0006715")
        self.assertEqual(es.siguiente_folio(self.emp), "0006716")

    def test_termino_por_meses_y_dias(self):
        self.assertEqual(self.crear(fecha_inicio=date(2026, 1, 31), periodos=1).fecha_termino, date(2026, 2, 28))
        self.assertEqual(self.crear(tipo_periodo="DIAS", periodos=15, fecha_inicio=date(2026, 12, 20)).fecha_termino, date(2027, 1, 4))
        self.assertIsNone(self.crear(periodos=None).fecha_termino)

    def test_tipo_debe_ser_de_la_linea(self):
        with self.assertRaises(ValidationError):
            self.crear(tipo="PROMOCIONAL_1")

    def test_crear_lineas_por_numero_toleran_ceros_y_rechazan_inactivas(self):
        c = self.crear()
        self.assertEqual(es.crear_lineas(c, self.u1, sucursales_texto="8,012", exhibicion=self.ex, precio=D("500")), 2)
        with self.assertRaises(ValidationError):
            es.crear_lineas(c, self.u1, sucursales_texto="099", exhibicion=self.ex, precio=D("1"))
        with self.assertRaises(ValidationError):
            es.crear_lineas(c, self.u1, sucursales_texto="8", exhibicion=self.ex, precio=D("1"))  # ya estaba
        self.assertEqual(es.crear_lineas(self.crear(fecha_inicio=date(2030, 1, 1)), self.u1, todas=True, exhibicion=self.ex, precio=D("1")),
                         Inmueble.objects.de_empresa(self.emp).filter(activo=True).count())

    def test_exhibicion_de_otra_linea(self):
        with self.assertRaises(ValidationError):
            es.crear_lineas(self.crear(), self.u1, sucursales_texto="8", exhibicion=self.exp, precio=D("1"))

    def test_totales(self):
        c = self.con_lineas("1000")  # 2 líneas × 1000 × 2
        self.assertEqual((c.subtotal, c.iva, c.total), (D("4000.00"), D("640.00"), D("4640.00")))

    def test_disponibilidad_traslape(self):
        a = self.con_lineas()
        es.autorizar(a, self.u1)
        b = self.crear(fecha_inicio=date(2027, 1, 15))  # a termina 2027-03-01
        with self.assertRaises(ValidationError) as cm:
            es.crear_lineas(b, self.u1, sucursales_texto="8", exhibicion=self.ex, precio=D("1"))
        self.assertIn(a.folio, str(cm.exception))
        ok = self.crear(fecha_inicio=a.fecha_termino)  # empieza el día que termina el otro: libre
        self.assertEqual(es.crear_lineas(ok, self.u1, sucursales_texto="8", exhibicion=self.ex, precio=D("1")), 1)
        a2 = self.crear(fecha_inicio=date(2027, 6, 1))
        es.crear_lineas(a2, self.u1, sucursales_texto="8", exhibicion=self.ex, precio=D("1"))
        with self.assertRaises(ValidationError):  # cambiar fechas lo choca con el otro contrato
            es.guardar(self.emp, self.u1, self.datos(fecha_inicio=a.fecha_termino, periodos=8), self.cli, contrato=a2)

    def test_cancelado_libera_exhibicion(self):
        a = self.con_lineas()
        es.autorizar(a, self.u1)
        es.cancelar(a, self.u1, HOY, "Cliente se retira")
        b = self.crear()
        self.assertEqual(es.crear_lineas(b, self.u1, sucursales_texto="8", exhibicion=self.ex, precio=D("1")), 1)

    def test_autorizar_exige_datos(self):
        c = self.crear(apoderado_legal="", periodos=None)
        with self.assertRaises(ValidationError) as cm:
            es.autorizar(c, self.u1)
        self.assertIn("apoderado legal", str(cm.exception))
        c = self.con_lineas()
        self.assertEqual(es.autorizar(c, self.u1).estatus, "AUTORIZADO")
        with self.assertRaises(ValidationError):
            es.autorizar(c, self.u1)
        self.assertEqual(es.regresar_a_incompleto(c, self.u1).estatus, "INCOMPLETO")

    def test_cancelar_y_no_editar(self):
        c = self.con_lineas()
        with self.assertRaises(ValidationError):
            es.cancelar(c, self.u1, HOY, " ")
        es.cancelar(c, self.u1, date(2027, 1, 10), "Se retira")
        with self.assertRaises(ValidationError):
            es.guardar(self.emp, self.u1, self.datos(), self.cli, contrato=c)
        with self.assertRaises(ValidationError):
            es.crear_lineas(c, self.u1, sucursales_texto="8", exhibicion=self.ex, precio=D("1"))
        self.assertEqual([p["fecha"] for p in es.cobros(c)], [HOY, date(2027, 1, 1)])  # solo antes de cancelar

    def test_copia_comercial(self):
        c = self.con_lineas()
        es.autorizar(c, self.u1)
        n = es.copiar(c, self.u1, hoy=date(2027, 5, 5))
        self.assertEqual((n.estatus, n.periodos, n.fecha_termino, n.comentarios, n.fecha_inicio, n.fecha_firma, n.copiado_de),
                         ("INCOMPLETO", None, None, "", date(2027, 5, 5), date(2027, 5, 5), c))
        self.assertEqual(n.lineas.count(), 2)
        with self.assertRaises(ValidationError):  # comercial incompleto no se copia
            es.copiar(n, self.u1)

    def test_copia_promocional_solo_importes_distintos_de_cero(self):
        c = self.crear(linea_negocio="PROMOCIONAL", tipo="PROMOCIONAL_1")
        es.crear_lineas(c, self.u1, sucursales_texto="8", exhibicion=self.exp, precio=D("900"))
        es.crear_lineas(c, self.u1, sucursales_texto="12", exhibicion=self.exp, precio=D("0"))
        n = es.copiar(c, self.u1)  # incompleto sí se copia en promocionales
        self.assertEqual([ln.sucursal.clave for ln in n.lineas.all()], ["008"])

    def test_vencido_efectivo_y_marcado(self):
        c = self.con_lineas()
        es.autorizar(c, self.u1)
        self.assertEqual(es.estatus_efectivo(c, HOY), "AUTORIZADO")
        self.assertEqual(es.estatus_efectivo(c, date(2027, 3, 2)), "VENCIDO")
        self.assertEqual(es.marcar_vencidos(self.emp, hoy=date(2027, 3, 2), dry_run=False), [c.folio])
        c.refresh_from_db()
        self.assertEqual(c.estatus, "VENCIDO")

    def test_cobros_mensual_y_unica(self):
        c = self.con_lineas()
        p = es.cobros(c)
        self.assertEqual([x["fecha"] for x in p], [HOY, date(2027, 1, 1), date(2027, 2, 1)])
        self.assertEqual((p[0]["importe"], p[0]["total"], p[0]["referencia"]), (D("4000.00"), D("4640.00"), f"{c.folio}01"))
        u = self.con_lineas(tipo_facturacion="UNICA", fecha_inicio=date(2030, 1, 1))
        self.assertEqual(len(es.cobros(u)), 1)

    def test_archivo_oracle(self):
        c = self.con_lineas()
        pend = self.con_lineas(fecha_inicio=date(2030, 1, 1))
        es.autorizar(c, self.u1)  # pend queda incompleto: no sale
        filas, avisos = es.filas_para_oracle(self.emp, date(2027, 1, 1))
        self.assertEqual(len(filas), 1)
        self.assertEqual((filas[0]["FOLIO_CONTRATO"], filas[0]["TOTAL"], filas[0]["CLIENTE_ORACLE"], filas[0]["SUCURSALES"]),
                         (c.folio, "4640.00", "1507769", "008,012"))
        self.assertEqual(filas[0]["REFERENCIA"], f"GE-{self.emp.pk}-{c.pk}-2")
        self.assertTrue(es.a_csv(filas).startswith("REFERENCIA,"))
        self.assertEqual(es.filas_para_oracle(self.emp, date(2026, 12, 1))[0][0]["PERIODO"], "2026-12")
        Contraparte.objects.filter(pk=self.cli.pk).update(oracle_customer_id="")
        self.assertTrue(es.filas_para_oracle(self.emp, date(2027, 1, 1))[1])
        self.assertIsNotNone(pend)


class PantallasTests(_Base):
    def setUp(self):
        super().setUp()
        call_command("crear_rol_espacios", verbosity=0)
        self.cap = usuario("captura", self.emp, grupo="Renta de espacios")
        self.apr = usuario("aprobador_esp", self.emp, grupo="Renta de espacios (aprobador)")

    def post_nuevo(self, **kw):
        d = dict(tipo="ESPACIOS_COMERCIALES", cliente=self.cli.pk, apoderado_legal="LIC. X", seccion="100 GERENCIA",
                 tipo_facturacion="MES", tipo_periodo="MES", periodos=2, fecha_firma="2026-12-01", fecha_inicio="2026-12-01")
        d.update(kw)
        return self.client.post(reverse("leasing:espacio_nuevo"), d)

    def test_flujo_completo_por_pantalla(self):
        self.client.force_login(self.cap)
        r = self.post_nuevo()
        c = ContratoEspacio.objects.get()
        self.assertRedirects(r, reverse("leasing:espacio", args=[c.pk]))
        self.assertEqual((c.telefono, c.fecha_termino), ("55 111", date(2027, 2, 1)))
        self.client.post(reverse("leasing:espacio_lineas", args=[c.pk]), {"exhibicion": self.ex.pk, "sucursales": "8,12", "precio": "700", "cantidad": "1"})
        ln = c.lineas.first()
        self.client.post(reverse("leasing:espacio_linea", args=[c.pk, ln.pk]), {"precio": "800", "cantidad": "2"})
        ln.refresh_from_db()
        self.assertEqual(ln.importe, D("1600.00"))
        self.assertContains(self.client.get(reverse("leasing:espacio", args=[c.pk])), "Crear líneas")
        self.assertEqual(self.client.post(reverse("leasing:espacio_accion", args=[c.pk, "autorizar"])).status_code, 403)  # sin permiso
        self.client.force_login(self.apr)
        self.client.post(reverse("leasing:espacio_accion", args=[c.pk, "autorizar"]))
        c.refresh_from_db()
        self.assertEqual(c.estatus, "AUTORIZADO")
        self.assertContains(self.client.get(reverse("leasing:espacio_imprimir", args=[c.pk])), "CONTRATO DE RENTA")
        self.assertContains(self.client.get(reverse("leasing:espacio_pagos", args=[c.pk])), f"{c.folio}01")
        r = self.client.get(reverse("leasing:espacios_oracle"), {"mes": "2026-12"})
        self.assertEqual(r["Content-Type"], "text/csv; charset=utf-8")
        self.assertIn(c.folio, r.content.decode("utf-8-sig"))
        r = self.client.post(reverse("leasing:espacio_copiar", args=[c.pk]))
        self.assertEqual(ContratoEspacio.objects.count(), 2)
        self.client.post(reverse("leasing:espacio_accion", args=[c.pk, "cancelar"]), {"motivo": "Se retira", "fecha": "2027-01-05"})
        c.refresh_from_db()
        self.assertEqual((c.estatus, c.fecha_cancelacion), ("CANCELADO", date(2027, 1, 5)))

    def test_cliente_nuevo_y_busqueda(self):
        self.client.force_login(self.cap)
        self.post_nuevo(cliente="", razon_social="Pan Fresco SA", rfc="pfs010101aa1")
        self.assertTrue(Contraparte.objects.filter(rfc="PFS010101AA1").exists())
        r = self.client.get(reverse("leasing:espacios"), {"q": "pan fresco"})
        self.assertEqual(len(r.context["filas"]), 1)
        self.assertEqual(len(self.client.get(reverse("leasing:espacios"), {"q": "nadie"}).context["filas"]), 0)
        self.assertEqual(len(self.client.get(reverse("leasing:espacios"), {"sucursal": self.s8.pk}).context["filas"]), 0)

    def test_acceso(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("leasing:espacios")).status_code, 302)
        sin = usuario("sin_perm", self.emp)
        self.client.force_login(sin)
        self.assertEqual(self.client.get(reverse("leasing:espacios")).status_code, 403)
        self.client.force_login(self.cap)
        self.assertEqual(self.client.get(reverse("leasing:contratos")).status_code, 403)  # no ve contratos de local
        self.assertRedirects(self.client.get(reverse("leasing:inicio")), reverse("leasing:espacios"))
        self.assertEqual(self.client.get(reverse("leasing:espacios_oracle")).status_code, 403)

    def test_catalogos(self):
        self.client.force_login(self.cap)
        self.client.post(reverse("leasing:espacios_exhibiciones"), {"codigo": "gon", "descripcion": "Góndola", "linea_negocio": "COMERCIAL"})
        self.assertTrue(Exhibicion.objects.filter(codigo="GON").exists())
        self.assertEqual(self.client.get(reverse("leasing:espacios_sucursales")).status_code, 200)
        self.assertEqual(self.client.post(reverse("leasing:espacios_sucursal_toggle", args=[self.s8.pk])).status_code, 403)

    def test_otra_empresa_no_ve(self):
        from empresas.models import Empresa
        otra = Empresa.objects.create(nombre="Otra", rfc="OTR010101AA1", direccion="x")
        c = ContratoEspacio.objects.create(empresa=otra, folio="1", cliente=Contraparte.objects.create(
            empresa=otra, tipo="PM", razon_social="Z", rfc="ZZZ010101AA1"))
        self.client.force_login(self.cap)
        self.assertEqual(self.client.get(reverse("leasing:espacio", args=[c.pk])).status_code, 404)

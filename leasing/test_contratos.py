"""Pruebas de la captura de contratos de locales (servicio ``services.contratos``).

Ejecutar con:  python manage.py test leasing.test_contratos
Los datos son ficticios: no se usa información real de clientes ni de contratos de La Comer.
"""
from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase

from empresas.models import Empresa

from .models import (
    ConceptoCobro,
    Contraparte,
    Contrato,
    ContratoParte,
    ContratoVersion,
    Escalador,
    IndiceValor,
    Inmueble,
    PartidaCalendario,
    RelacionMaestroSub,
    Unidad,
)
from .services.calendario import generar_calendario
from .services.contratos import (
    DatosContrato,
    cambiar_estado,
    copiar_contrato,
    duracion_texto,
    fecha_fin_vigencia,
    guardar_contrato,
    meses_entre,
    siguiente_folio,
    totales,
)


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.emp = Empresa.objects.create(
            nombre="Demo Plaza", rfc="DPL010101AB1", direccion="CDMX", segmento="arrendamiento"
        )
        cls.otra = Empresa.objects.create(
            nombre="Otra", rfc="OTR010101AB1", direccion="CDMX", segmento="arrendamiento"
        )
        cls.u = get_user_model().objects.create(username="capturista")
        cls.inm = Inmueble.objects.create(empresa=cls.emp, clave="CC900", nombre="Plaza Demo", entidad_federativa="CDMX")
        cls.l1 = Unidad.objects.create(empresa=cls.emp, inmueble=cls.inm, clave="L1", m2_rentables=50)
        cls.l2 = Unidad.objects.create(empresa=cls.emp, inmueble=cls.inm, clave="L2", m2_rentables=80)
        cls.cli = Contraparte.objects.create(
            empresa=cls.emp, tipo="PM", razon_social="Cliente Demo SA", rfc="CDE010101AB1"
        )

    def datos(self, **kw):
        base = dict(
            rol="INGRESO", duracion="ANUAL", unidad=self.l1, cliente=self.cli,
            fecha_firma=date(2026, 1, 1), periodos_meses=12, renta=Decimal("10000"),
            mantenimiento=Decimal("1500"),
        )
        base.update(kw)
        return DatosContrato(**base)


class CalculosTests(TestCase):
    def test_fecha_fin_y_meses(self):
        self.assertEqual(fecha_fin_vigencia(date(2020, 11, 1), 12), date(2021, 10, 31))
        self.assertEqual(fecha_fin_vigencia(date(2020, 11, 15), 12), date(2021, 11, 14))
        self.assertEqual(meses_entre(date(2020, 11, 1), date(2021, 10, 31)), 12)
        self.assertEqual(meses_entre(date(2020, 11, 15), date(2021, 11, 14)), 12)
        self.assertEqual(meses_entre(date(2026, 1, 31), fecha_fin_vigencia(date(2026, 1, 31), 6)), 6)

    def test_duracion_en_texto(self):
        self.assertEqual(duracion_texto(date(2026, 1, 1), date(2026, 5, 31)), "5 meses")
        self.assertEqual(duracion_texto(date(2026, 1, 1), date(2026, 1, 31)), "1 mes")
        self.assertEqual(duracion_texto(date(2026, 1, 1), date(2026, 12, 31)), "1 año")
        self.assertEqual(duracion_texto(date(2026, 1, 1), date(2028, 12, 31)), "3 años")
        self.assertEqual(duracion_texto(date(2026, 1, 1), date(2028, 6, 30)), "2 años y 6 meses")

    def test_totales_con_iva(self):
        t = totales(Decimal("10000"), Decimal("1500"))
        self.assertEqual((t["subtotal"], t["iva"], t["total"]), (Decimal("11500.00"), Decimal("1840.00"), Decimal("13340.00")))


class FolioTests(Base):
    def test_folio_consecutivo_por_tipo(self):
        self.assertEqual(siguiente_folio(self.emp, "INGRESO"), "02000001")
        c = guardar_contrato(self.emp, self.u, self.datos())
        self.assertEqual(c.folio, "02000001")
        self.assertEqual(siguiente_folio(self.emp, "INGRESO"), "02000002")
        self.assertEqual(siguiente_folio(self.emp, "SUBARRIENDO"), "03000001")
        self.assertEqual(siguiente_folio(self.otra, "INGRESO"), "02000001")  # independiente por empresa


class GuardarTests(Base):
    def test_anual_no_lleva_escalador_y_crea_terminos(self):
        c = guardar_contrato(self.emp, self.u, self.datos(deposito=Decimal("20000")))
        v = c.version_vigente
        self.assertEqual(c.estado, "BORRADOR")
        self.assertEqual(v.fecha_fin, date(2026, 12, 31))
        claves = {t.concepto.clave: t.monto for t in v.terminos.select_related("concepto")}
        self.assertEqual(claves, {"RENTA": Decimal("10000"), "MANTENIMIENTO": Decimal("1500"), "DEPOSITO": Decimal("20000")})
        self.assertFalse(Escalador.objects.filter(termino__version=v).exists())
        self.assertEqual(c.partes.get(rol_parte="ARRENDATARIO").contraparte, self.cli)
        self.assertEqual(v.unidades.get().m2_asignados, Decimal("50"))

    def test_multianual_inpc_en_renta_y_mantenimiento_desde_mes_13(self):
        c = guardar_contrato(self.emp, self.u, self.datos(duracion="MULTIANUAL", periodos_meses=36))
        escs = Escalador.objects.filter(termino__version=c.version_vigente)
        self.assertEqual(escs.count(), 2)
        for e in escs:
            self.assertEqual(e.tipo, "INPC")
            self.assertEqual(e.periodicidad_meses, 12)
            self.assertEqual(e.aplicar_desde, date(2027, 1, 1))
        self.assertTrue(c.version_vigente.inscribible is False)  # 3 años: no inscribible

    def test_plazo_de_gracia_la_renta_inicia_despues_y_primer_mes_completo(self):
        d = self.datos(fecha_firma=date(2026, 1, 15), fecha_inicio_renta=date(2026, 2, 1), periodos_meses=12)
        c = guardar_contrato(self.emp, self.u, d)
        renta = c.version_vigente.terminos.get(concepto__clave="RENTA")
        self.assertEqual(renta.fecha_inicio, date(2026, 2, 1))
        res = generar_calendario(renta, date(2027, 12, 31), self.u)
        self.assertEqual(res.partidas[0], (date(2026, 2, 1), Decimal("10000.00")))  # sin prorrateo
        self.assertEqual(c.version_vigente.fecha_fin, date(2027, 1, 14))
        self.assertEqual(res.partidas[-1][0], date(2027, 1, 1))

    def test_la_renta_no_puede_iniciar_antes_de_la_firma(self):
        with self.assertRaises(ValidationError):
            guardar_contrato(self.emp, self.u, self.datos(fecha_inicio_renta=date(2025, 12, 1)))

    def test_local_no_puede_tener_dos_contratos_traslapados(self):
        guardar_contrato(self.emp, self.u, self.datos())
        with self.assertRaises(ValidationError) as ctx:
            guardar_contrato(self.emp, self.u, self.datos(fecha_firma=date(2026, 6, 1)))
        self.assertIn("unidad", ctx.exception.message_dict)
        # otro local o fechas posteriores sí
        guardar_contrato(self.emp, self.u, self.datos(unidad=self.l2))
        guardar_contrato(self.emp, self.u, self.datos(fecha_firma=date(2027, 1, 1)))

    def test_editar_borrador_reemplaza_terminos_y_activo_no_se_edita(self):
        c = guardar_contrato(self.emp, self.u, self.datos())
        c2 = guardar_contrato(self.emp, self.u, self.datos(renta=Decimal("12000"), mantenimiento=Decimal("0")), contrato=c)
        self.assertEqual(c2.pk, c.pk)
        self.assertEqual(c.versiones.count(), 1)
        terminos = {t.concepto.clave: t.monto for t in c.version_vigente.terminos.select_related("concepto")}
        self.assertEqual(terminos, {"RENTA": Decimal("12000")})
        Contrato.objects.filter(pk=c.pk).update(estado="ACTIVO")
        c.refresh_from_db()
        with self.assertRaises(ValidationError):
            guardar_contrato(self.emp, self.u, self.datos(renta=Decimal("1")), contrato=c)

    def test_fiador_con_garantia(self):
        c = guardar_contrato(self.emp, self.u, self.datos(
            fiador_nombre="Persona Fiadora", fiador_direccion="Calle 1", inmueble_garantia="Casa en Calle 2",
            registro_publico="Folio 123",
        ))
        f = c.partes.get(rol_parte=ContratoParte.RolParte.FIADOR)
        self.assertEqual((f.contraparte.razon_social, f.direccion, f.inmueble_garantia, f.registro_publico),
                         ("Persona Fiadora", "Calle 1", "Casa en Calle 2", "Folio 123"))

    def test_bitacora_registra_alta_y_edicion(self):
        from .models import BitacoraAuditoria

        c = guardar_contrato(self.emp, self.u, self.datos())
        guardar_contrato(self.emp, self.u, self.datos(renta=Decimal("11000")), contrato=c)
        acciones = list(BitacoraAuditoria.objects.filter(entidad="Contrato").values_list("accion", flat=True))
        self.assertEqual(acciones, ["CREAR_CONTRATO", "EDITAR_CONTRATO"])
        self.assertTrue(BitacoraAuditoria.verificar_cadena(self.emp))


class SubarrendamientoTests(Base):
    def test_sub_ligado_al_maestro(self):
        maestro = Contrato.objects.create(empresa=self.emp, folio="M-1", rol="EGRESO")
        vm = ContratoVersion(
            empresa=self.emp, contrato=maestro, numero=1, fecha_efectiva=date(2025, 1, 1),
            fecha_inicio=date(2025, 1, 1), fecha_fin=date(2035, 12, 31), subarriendo_permitido="GENERAL",
        )
        vm.save()
        vm.marcar_vigente()
        vm.unidades.create(empresa=self.emp, unidad=self.l2, m2_asignados=80)
        c = guardar_contrato(self.emp, self.u, self.datos(rol="SUBARRIENDO", unidad=self.l2, maestro=maestro))
        self.assertEqual(c.folio, "03000001")
        self.assertEqual(c.maestro, maestro)
        self.assertEqual(RelacionMaestroSub.objects.get(sub=c).m2_asignados, Decimal("80"))

    def test_sub_sin_maestro_falla(self):
        with self.assertRaises(ValidationError):
            guardar_contrato(self.emp, self.u, self.datos(rol="SUBARRIENDO"))


class EstadosYCopiaTests(Base):
    def _activo_multianual(self):
        IndiceValor.objects.create(indice="INPC", periodo=date(2025, 12, 1), valor=Decimal("100"))
        IndiceValor.objects.create(indice="INPC", periodo=date(2026, 12, 1), valor=Decimal("104"))
        c = guardar_contrato(self.emp, self.u, self.datos(
            duracion="MULTIANUAL", periodos_meses=24, fiador_nombre="Persona Fiadora", deposito=Decimal("5000"),
        ))
        for t in c.version_vigente.terminos.all():
            generar_calendario(t, date(2027, 12, 31), self.u)
        Contrato.objects.filter(pk=c.pk).update(estado="ACTIVO")
        c.refresh_from_db()
        return c

    def test_cancelar_requiere_fecha_y_cancela_rentas_posteriores(self):
        c = self._activo_multianual()
        with self.assertRaises(ValidationError):
            cambiar_estado(c, "TERMINADO", self.u)
        cambiar_estado(c, "TERMINADO", self.u, fecha_cancelacion=date(2026, 6, 15))
        c.refresh_from_db()
        self.assertEqual((c.estado, c.fecha_cancelacion), ("TERMINADO", date(2026, 6, 15)))
        vivas = c.partidas.exclude(estado="CANCELADA").filter(termino__concepto__clave="RENTA")
        self.assertEqual(vivas.order_by("-periodo").first().periodo, date(2026, 6, 1))
        with self.assertRaises(ValidationError):  # terminado ya no cambia
            cambiar_estado(c, "ACTIVO", self.u)

    def test_transiciones_validas_e_invalidas(self):
        c = self._activo_multianual()
        cambiar_estado(c, "VENCIDO_OCUPADO", self.u)
        cambiar_estado(c, "RETENIDO", self.u)
        cambiar_estado(c, "ACTIVO", self.u)
        c2 = guardar_contrato(self.emp, self.u, self.datos(unidad=self.l2))
        with self.assertRaises(ValidationError):  # borrador no pasa a retenido
            cambiar_estado(c2, "RETENIDO", self.u)

    def test_renovacion_conserva_folio_sube_numero_y_parte_de_la_renta_ajustada(self):
        c = self._activo_multianual()
        r = copiar_contrato(c, "RENOVACION", self.u)
        self.assertEqual(r.folio, f"{c.folio}-0002")
        self.assertEqual((r.numero_renovacion, r.contrato_padre, r.estado), (2, c, "BORRADOR"))
        v = r.version_vigente
        self.assertEqual(v.fecha_firma, date(2028, 1, 1))  # día siguiente al vencimiento
        self.assertEqual(v.terminos.get(concepto__clave="RENTA").monto, Decimal("10400.00"))  # +4 % INPC
        self.assertEqual(r.partes.get(rol_parte="FIADOR").contraparte.razon_social, "Persona Fiadora")

    def test_segunda_renovacion_usa_folio_base(self):
        c = self._activo_multianual()
        r = copiar_contrato(c, "RENOVACION", self.u)
        Contrato.objects.filter(pk=r.pk).update(estado="ACTIVO")
        r.refresh_from_db()
        r3 = copiar_contrato(r, "RENOVACION", self.u)
        self.assertEqual(r3.folio, f"{c.folio}-0003")
        self.assertEqual(r3.numero_renovacion, 3)

    def test_copia_nueva_no_copia_comentarios_y_empieza_en_borrador(self):
        c = self._activo_multianual()
        Contrato.objects.filter(pk=c.pk).update(notas="comentario del original")
        c.refresh_from_db()
        n = copiar_contrato(c, "NUEVO", self.u, hoy=date(2026, 9, 17))
        self.assertEqual((n.estado, n.notas, n.numero_renovacion), ("BORRADOR", "", 1))
        self.assertNotEqual(n.folio, c.folio)
        self.assertEqual(n.version_vigente.fecha_firma, date(2026, 9, 1))

    def test_borrador_no_se_copia(self):
        c = guardar_contrato(self.emp, self.u, self.datos())
        with self.assertRaises(ValidationError):
            copiar_contrato(c, "NUEVO", self.u)
        self.assertEqual(ConceptoCobro.objects.filter(empresa=self.emp).count(), 3)
        self.assertEqual(PartidaCalendario.objects.filter(contrato=c).count(), 0)

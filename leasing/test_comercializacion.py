from datetime import date, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings

from .models import (
    Actividad, BitacoraAuditoria, ConceptoCobro, Contraparte, Contrato, ContratoParte, Documento, FichaLocal,
    Oportunidad, Prospecto, TerminoFinanciero, Unidad,
)
from .services import comercializacion as com
from .services.contratos import cambiar_estado
from .tests import BaseLeasing

D = Decimal
HOY = date(2026, 12, 1)


@override_settings(MEDIA_ROOT="/tmp/leasing_tests_media")
class _Base(BaseLeasing):
    def arrendar(self, folio, unidad, inicio, fin, estado="ACTIVO", renta="10000", cli="Cliente X", rfc=None):
        rfc = rfc or f"{folio[:3].upper():X<3}010101AA1"
        c, v = self.contrato(folio, "INGRESO", inicio, fin)
        v.unidades.create(empresa=self.emp, unidad=unidad)
        k = Contraparte.objects.create(empresa=self.emp, tipo="PM", razon_social=cli, rfc=rfc)
        ContratoParte.objects.create(empresa=self.emp, contrato=c, contraparte=k, rol_parte="ARRENDATARIO")
        conc, _ = ConceptoCobro.objects.get_or_create(empresa=self.emp, clave="RENTA", defaults={"nombre": "Renta"})
        TerminoFinanciero.objects.create(empresa=self.emp, version=v, concepto=conc, monto=D(renta),
                                         frecuencia="MENSUAL", dia_vencimiento=5, fecha_inicio=inicio, fecha_fin=fin)
        Contrato.objects.filter(pk=c.pk).update(estado=estado)
        c.refresh_from_db()
        return c

    def nuevo_local(self, clave, m2=50):
        return Unidad.objects.create(empresa=self.emp, inmueble=self.inm, clave=clave, m2_rentables=m2)

    def prospecto(self, nombre="Café Luna", **kw):
        return Prospecto.objects.create(empresa=self.emp, nombre_comercial=nombre, **kw)


class DisponibilidadTests(_Base):
    def test_clasifica_vacios_y_vencimientos(self):
        l2, l3, l4, l5 = (self.nuevo_local(f"L{i}") for i in (2, 3, 4, 5))
        self.arrendar("A", self.local, HOY - timedelta(days=300), HOY + timedelta(days=60))        # vence en 60
        self.arrendar("B", l2, HOY - timedelta(days=300), HOY + timedelta(days=150))               # vence en 150
        self.arrendar("C", l3, HOY - timedelta(days=900), HOY - timedelta(days=40), "VENCIDO_OCUPADO")
        self.arrendar("D", l4, HOY - timedelta(days=900), HOY - timedelta(days=100), "TERMINADO")  # libre desde hace 100
        r = com.disponibilidad(self.emp, HOY)
        claves = lambda g: [i["unidad"].clave for i in r[g]]  # noqa: E731
        self.assertEqual(claves("vencen_90"), ["L1"])
        self.assertEqual(claves("vencen_180"), ["L2"])
        self.assertEqual(claves("vencidos_ocupados"), ["L3"])
        self.assertEqual(sorted(claves("vacios")), ["L4", "L5"])
        l4_item = next(i for i in r["vacios"] if i["unidad"].clave == "L4")
        self.assertEqual((l4_item["dias"], l4_item["vacio_desde"]), (100, HOY - timedelta(days=100)))

    def test_ficha_y_estacionamiento(self):
        Unidad.objects.create(empresa=self.emp, inmueble=self.inm, clave="E1", tipo="ESTACIONAMIENTO")
        FichaLocal.objects.create(empresa=self.emp, unidad=self.local, renta_pedida=D("25000"),
                                  disponible_desde=HOY - timedelta(days=20))
        r = com.disponibilidad(self.emp, HOY)
        self.assertEqual([i["unidad"].clave for i in r["vacios"]], ["L1"])
        self.assertEqual((r["vacios"][0]["renta_pedida"], r["vacios"][0]["dias"]), (D("25000"), 20))


class OportunidadTests(_Base):
    def test_crear_toma_renta_pedida_y_evita_duplicados(self):
        FichaLocal.objects.create(empresa=self.emp, unidad=self.local, renta_pedida=D("25000"))
        p = self.prospecto()
        op = com.crear_oportunidad(self.emp, self.u1, self.local, p)
        self.assertEqual((op.etapa, op.renta_pedida), ("PROSPECTO", D("25000")))
        self.assertEqual(op.actividades.count(), 1)
        with self.assertRaises(ValidationError):
            com.crear_oportunidad(self.emp, self.u1, self.local, p)
        with self.assertRaises(ValidationError):
            com.crear_oportunidad(self.emp, self.u1, self.local, None)

    def test_etapas_y_perdida(self):
        op = com.crear_oportunidad(self.emp, self.u1, self.local, self.prospecto())
        com.mover_etapa(op, "VISITA", self.u1)
        com.mover_etapa(op, "PROPUESTA", self.u1)
        with self.assertRaises(ValidationError):
            com.mover_etapa(op, "GANADA", self.u1)          # solo se gana al activar el contrato
        with self.assertRaises(ValidationError):
            com.mover_etapa(op, "PERDIDA", self.u1)         # exige motivo
        com.mover_etapa(op, "PERDIDA", self.u1, "Pidió renta menor")
        op.refresh_from_db()
        self.assertEqual((op.etapa, op.motivo_perdida), ("PERDIDA", "Pidió renta menor"))
        self.assertIsNotNone(op.fecha_cierre)
        with self.assertRaises(ValidationError):
            com.mover_etapa(op, "VISITA", self.u1)           # ya cerrada
        self.assertTrue(BitacoraAuditoria.objects.filter(accion="ETAPA_OPORTUNIDAD").exists())
        self.assertGreaterEqual(Actividad.objects.filter(oportunidad=op).count(), 4)


class ConversionTests(_Base):
    def preparar(self, **p):
        op = com.crear_oportunidad(self.emp, self.u1, self.local, self.prospecto(**p))
        op.renta_propuesta, op.periodos_meses = D("22000"), 24
        op.mantenimiento_propuesto = D("1500")
        op.fecha_firma_estimada = date(2027, 1, 1)
        op.save()
        return op

    def test_requiere_negociacion_y_datos(self):
        op = self.preparar()
        with self.assertRaises(ValidationError):
            com.convertir_a_contrato(op, self.u1)            # aún en Prospecto
        com.mover_etapa(op, "NEGOCIACION", self.u1)
        op.fecha_firma_estimada = None
        op.save()
        with self.assertRaises(ValidationError) as cm:
            com.convertir_a_contrato(op, self.u1)
        self.assertIn("fecha_firma_estimada", cm.exception.message_dict)

    def test_crea_borrador_con_cliente_y_terminos(self):
        op = self.preparar(razon_social="Cafés Luna SA de CV", rfc="CLU010101AB1", email="a@b.mx")
        com.mover_etapa(op, "NEGOCIACION", self.u1)
        c = com.convertir_a_contrato(op, self.u1)
        op.refresh_from_db()
        self.assertEqual((c.estado, c.rol), ("BORRADOR", "INGRESO"))
        self.assertEqual((op.contrato_id, op.etapa), (c.pk, "FIRMA"))
        cli = c.partes.get(rol_parte="ARRENDATARIO").contraparte
        self.assertEqual((cli.rfc, cli.razon_social, cli.tipo), ("CLU010101AB1", "Cafés Luna SA de CV", "PM"))
        v = c.version_vigente
        self.assertEqual((v.fecha_inicio, v.unidades.get().unidad_id), (date(2027, 1, 1), self.local.pk))
        t = {x.concepto.clave: x.monto for x in v.terminos.select_related("concepto")}
        self.assertEqual((t["RENTA"], t["MANTENIMIENTO"]), (D("22000.00"), D("1500.00")))
        with self.assertRaises(ValidationError):
            com.convertir_a_contrato(op, self.u1)            # ya tiene contrato

    def test_prospecto_sin_rfc_y_reutiliza_cliente(self):
        op = self.preparar()
        com.mover_etapa(op, "NEGOCIACION", self.u1)
        c = com.convertir_a_contrato(op, self.u1)
        self.assertEqual(c.partes.get(rol_parte="ARRENDATARIO").contraparte.rfc, "XAXX010101000")
        existente = Contraparte.objects.create(empresa=self.emp, tipo="PM", razon_social="Otro", rfc="OTR010101AA1")
        self.assertEqual(com._cliente_de(self.prospecto("Otro", razon_social="Otro", rfc="otr010101aa1")), existente)

    def test_ganada_al_activar_contrato(self):
        op = self.preparar(rfc="CLU010101AB1")
        com.mover_etapa(op, "NEGOCIACION", self.u1)
        c = com.convertir_a_contrato(op, self.u1)
        Documento.objects.create(
            empresa=self.emp, contrato=c, version=c.version_vigente, categoria="CONTRATO_FIRMADO", firmado=True,
            archivo=SimpleUploadedFile("contrato.pdf", b"%PDF-1.4 demo"),
        )
        c.activar()
        self.assertEqual(com.cerrar_por_contrato(c, self.u1), 1)
        op.refresh_from_db()
        self.assertEqual((op.etapa, op.fecha_cierre), ("GANADA", date(2027, 1, 1)))
        self.assertEqual(com.cerrar_por_contrato(c), 0)

    def test_local_ocupado_no_se_convierte(self):
        self.arrendar("A", self.local, date(2026, 6, 1), date(2027, 6, 1))
        op = self.preparar()
        com.mover_etapa(op, "NEGOCIACION", self.u1)
        with self.assertRaises(ValidationError):
            com.convertir_a_contrato(op, self.u1)


class RenovacionTests(_Base):
    def test_renovacion_con_renta_propuesta(self):
        c = self.arrendar("R1", self.local, date(2026, 1, 1), date(2026, 12, 31), renta="10000")
        filas = com.renovaciones(self.emp, date(2026, 11, 1))
        self.assertEqual([f["contrato"].folio for f in filas], ["R1"])
        self.assertIsNone(filas[0]["oportunidad"])
        op = com.crear_oportunidad(self.emp, self.u1, self.local, None, tipo="RENOVACION", contrato_origen=c)
        self.assertEqual((op.etapa, op.renta_actual), ("PROPUESTA", D("10000.00")))
        with self.assertRaises(ValidationError):
            com.crear_oportunidad(self.emp, self.u1, self.local, None, tipo="RENOVACION", contrato_origen=c)
        with self.assertRaises(ValidationError):
            com.convertir_renovacion(op, self.u1)            # falta renta propuesta
        op.renta_propuesta, op.periodos_meses = D("11500"), 24
        op.save()
        nuevo = com.convertir_renovacion(op, self.u1)
        op.refresh_from_db()
        self.assertEqual((nuevo.estado, nuevo.contrato_padre_id, op.etapa), ("BORRADOR", c.pk, "FIRMA"))
        v = nuevo.version_vigente
        self.assertEqual(v.fecha_inicio, date(2027, 1, 1))
        self.assertEqual(v.terminos.get(concepto__clave="RENTA").monto, D("11500.00"))
        self.assertEqual(op.diferencia_vs_pedida, D("1500.00"))
        self.assertEqual(com.renovaciones(self.emp, date(2026, 11, 1))[0]["oportunidad"].pk, op.pk)


class IndicadoresTests(_Base):
    def test_indicadores(self):
        l2 = self.nuevo_local("L2", 100)
        self.arrendar("A", l2, HOY - timedelta(days=300), HOY + timedelta(days=300))
        FichaLocal.objects.create(empresa=self.emp, unidad=self.local, renta_pedida=D("20000"))
        for nombre, propuesta, dias_ciclo, dias_vac in (("P1", "18000", 30, 60), ("P2", "22000", 50, 90)):
            op = com.crear_oportunidad(self.emp, self.u1, self.local, self.prospecto(nombre))
            Oportunidad.objects.filter(pk=op.pk).update(
                etapa="GANADA", renta_propuesta=D(propuesta), fecha_cierre=HOY,
                vacio_desde=HOY - timedelta(days=dias_vac))
            Oportunidad.objects.filter(pk=op.pk).update(creado_en=None) if False else None
        perdida = com.crear_oportunidad(self.emp, self.u1, self.local, self.prospecto("P3"))
        com.mover_etapa(perdida, "PERDIDA", self.u1, "Precio")
        r = com.indicadores(self.emp, HOY, desde=HOY - timedelta(days=400))
        self.assertEqual((r["ganadas"], r["perdidas"], r["conversion_pct"]), (2, 1, D("66.7")))
        self.assertEqual(r["dias_vacancia_prom"], 75)
        self.assertEqual(r["cerrada_vs_pedida_pct"], D("100.0"))   # (18000+22000)/(20000+20000)
        self.assertEqual((r["vacancia"]["unidades"], r["vacancia"]["vacias"], r["vacancia"]["pct"]), (2, 1, D("50.0")))

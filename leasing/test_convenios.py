"""Pruebas de convenios y prórrogas (``services.convenios``).

Ejecutar con:  python manage.py test leasing.test_convenios
"""
from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings

from .models import BitacoraAuditoria, Contrato, Documento, PartidaCalendario
from .services.calendario import generar_calendario
from .services.contratos import guardar_contrato
from .services.convenios import DatosConvenio, crear_convenio, montos_vigentes
from .test_contratos import Base

HOY = date(2026, 6, 15)


def _pdf(nombre="convenio.pdf"):
    return SimpleUploadedFile(nombre, b"%PDF-1.4 convenio")


@override_settings(MEDIA_ROOT="/tmp/leasing_test_media")
class ConvenioTests(Base):
    def _activo(self, estado="ACTIVO", **kw):
        c = guardar_contrato(self.emp, self.u, self.datos(fecha_firma=date(2026, 1, 1), **kw))
        Contrato.objects.filter(pk=c.pk).update(estado=estado)
        c.refresh_from_db()
        for t in c.version_vigente.terminos.all():
            generar_calendario(t, date(2026, 12, 31))
        return c

    def _montos(self, c, clave="RENTA"):
        qs = PartidaCalendario.objects.filter(contrato=c, termino__concepto__clave=clave).exclude(estado="CANCELADA")
        return {p.periodo: p.monto for p in qs}

    def test_aumento_de_renta_crea_version_y_regenera_desde_la_fecha_efectiva(self):
        c = self._activo()
        nv = crear_convenio(
            c, self.u, DatosConvenio("CONVENIO", date(2026, 7, 15), "Aumento pactado", renta=Decimal("12000")),
            _pdf(), hoy=HOY,
        )
        self.assertEqual((nv.numero, nv.es_vigente, nv.fecha_efectiva), (2, True, date(2026, 7, 1)))
        self.assertEqual(c.versiones.filter(es_vigente=True).count(), 1)
        rentas = self._montos(c)
        self.assertEqual(rentas[date(2026, 6, 1)], Decimal("10000.00"))   # antes del convenio, intacta
        self.assertEqual(rentas[date(2026, 7, 1)], Decimal("12000.00"))
        self.assertEqual(rentas[date(2026, 12, 1)], Decimal("12000.00"))
        self.assertEqual(len([p for p in rentas if p >= date(2026, 7, 1)]), 6)   # sin duplicados
        # el mantenimiento no cambió y se conserva
        self.assertEqual(self._montos(c, "MANTENIMIENTO")[date(2026, 9, 1)], Decimal("1500.00"))
        doc = Documento.objects.get(contrato=c, categoria="CONVENIO")
        self.assertEqual((doc.version, doc.firmado), (nv, True))
        self.assertTrue(BitacoraAuditoria.objects.filter(accion="CREAR_CONVENIO", entidad_id=str(c.pk)).exists())
        self.assertEqual(montos_vigentes(c, date(2026, 8, 1))["RENTA"], Decimal("12000.00"))

    def test_no_se_permite_si_hay_rentas_aprobadas_desde_la_fecha(self):
        c = self._activo()
        PartidaCalendario.objects.filter(contrato=c, periodo=date(2026, 8, 1)).update(estado="APROBADA")
        with self.assertRaises(ValidationError):
            crear_convenio(c, self.u, DatosConvenio("CONVENIO", date(2026, 7, 1), "x", renta=Decimal("12000")),
                           _pdf(), hoy=HOY)
        self.assertEqual(c.versiones.count(), 1)  # no quedó nada a medias
        self.assertEqual(self._montos(c)[date(2026, 7, 1)], Decimal("10000.00"))

    def test_validaciones(self):
        c = self._activo()
        base = dict(tipo_evento="CONVENIO", fecha_efectiva=date(2026, 7, 1), motivo="x", renta=Decimal("1"))
        for cambios, archivo in (
            ({"renta": None}, _pdf()),                  # no cambia nada
            ({}, None),                                  # sin documento
            ({"motivo": " "}, _pdf()),                   # sin motivo
            ({"tipo_evento": "PRORROGA"}, _pdf()),       # prórroga sin nueva fecha de fin
            ({"fecha_efectiva": date(2025, 1, 1)}, _pdf()),  # antes del inicio
        ):
            with self.subTest(cambios=cambios), self.assertRaises(ValidationError):
                crear_convenio(c, self.u, DatosConvenio(**{**base, **cambios}), archivo, hoy=HOY)

    def test_un_borrador_no_admite_convenio(self):
        c = guardar_contrato(self.emp, self.u, self.datos())
        with self.assertRaises(ValidationError):
            crear_convenio(c, self.u, DatosConvenio("CONVENIO", date(2026, 7, 1), "x", renta=Decimal("1")),
                           _pdf(), hoy=HOY)

    def test_prorroga_de_un_vencido_ocupado_lo_regresa_a_activo(self):
        c = self._activo(estado="VENCIDO_OCUPADO", periodos_meses=6)   # vigencia 2026-01-01 a 2026-06-30
        nv = crear_convenio(
            c, self.u, DatosConvenio("PRORROGA", date(2026, 7, 1), "Se prorroga un año", fecha_fin=date(2027, 6, 30)),
            _pdf(), hoy=HOY,
        )
        c.refresh_from_db()
        self.assertEqual((c.estado, nv.fecha_fin, nv.tipo_evento), ("ACTIVO", date(2027, 6, 30), "PRORROGA"))
        self.assertEqual(c.version_vigente.terminos.get(concepto__clave="RENTA").monto, Decimal("10000.00"))
        self.assertIn(date(2026, 12, 1), self._montos(c))   # el calendario sigue con la versión nueva

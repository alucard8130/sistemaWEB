"""Pruebas de la subida del contrato firmado y de la activación de la carga inicial.

Ejecutar con:  python manage.py test leasing.test_documentos
"""
from datetime import date
from decimal import Decimal

from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse

from .models import Contrato, Documento

from .models import PartidaCalendario
from .services.calendario import generar_calendario_contrato
from .services.contratos import activar_carga_inicial, guardar_contrato
from .test_contratos import Base


@override_settings(MEDIA_ROOT="/tmp/leasing_test_media")
class DocumentosTests(Base):
    def setUp(self):
        self.c = guardar_contrato(self.emp, self.u, self.datos())

    def _login(self):
        self.u.is_superuser = True
        self.u.save()
        self.client.force_login(self.u)
        s = self.client.session
        s["empresa_id"] = self.emp.pk
        s.save()

    def _subir(self, nombre="contrato.pdf", **extra):
        datos = {"categoria": "CONTRATO_FIRMADO", "firmado": "on",
                 "archivo": SimpleUploadedFile(nombre, b"%PDF-1.4 demo")}
        datos.update(extra)
        return self.client.post(reverse("leasing:contrato_documento", args=[self.c.pk]), datos)

    def test_subir_contrato_firmado_permite_activar(self):
        self._login()
        self.assertFalse(self.c.puede_activarse()[0])
        self._subir()
        d = Documento.objects.get(contrato=self.c)
        self.assertTrue(d.firmado)
        self.assertEqual(d.version, self.c.version_vigente)
        self.assertTrue(d.sha256)
        self.assertTrue(self.c.puede_activarse()[0])

    def test_rechaza_extension_no_permitida(self):
        self._login()
        self._subir("virus.exe")
        self.assertEqual(Documento.objects.count(), 0)

    def test_requiere_permiso(self):
        self.u.is_superuser = False
        self.u.save()
        self.u.user_permissions.add(Permission.objects.get(codename="view_contrato"))
        self.client.force_login(self.u)
        r = self._subir()
        self.assertIn(r.status_code, (302, 403))
        self.assertEqual(Documento.objects.count(), 0)


class CargaInicialTests(Base):
    def _carga(self, estado_rr):
        c = guardar_contrato(self.emp, self.u, self.datos())
        Contrato.objects.filter(pk=c.pk).update(
            notas=f"Carga inicial del rent roll. Estado en Oracle: {estado_rr}. Compañía: X."
        )
        c.refresh_from_db()
        return c

    def test_activa_con_el_estado_de_oracle_y_marca(self):
        c = activar_carga_inicial(self._carga("VENCIDO-OCUPADO"), self.u)
        self.assertEqual((c.estado, c.activado_sin_documento), ("VENCIDO_OCUPADO", True))

    def test_finalizado_queda_terminado_con_fecha(self):
        c = activar_carga_inicial(self._carga("FINALIZADO"), self.u)
        self.assertEqual(c.estado, "TERMINADO")
        self.assertEqual(c.fecha_cancelacion, c.version_vigente.fecha_fin)

    def test_no_aplica_a_contratos_capturados_a_mano(self):
        c = guardar_contrato(self.emp, self.u, self.datos(unidad=self.l2))
        with self.assertRaises(ValidationError):
            activar_carga_inicial(c, self.u)

    def test_queda_marcado_hasta_tener_su_documento(self):
        c = activar_carga_inicial(self._carga("ACTIVO"), self.u)
        self.assertTrue(c.activado_sin_documento)


class CalendarioAlActivarTests(Base):
    HOY = date(2026, 11, 9)

    def _contrato(self, carga):
        c = guardar_contrato(self.emp, self.u, self.datos(fecha_firma=date(2025, 3, 1), periodos_meses=24))
        if carga:
            Contrato.objects.filter(pk=c.pk).update(
                notas="Carga inicial del rent roll. Estado en Oracle: ACTIVO. Compañía: X."
            )
            c.refresh_from_db()
        return c

    def test_carga_inicial_genera_solo_del_mes_actual_en_adelante(self):
        c = self._contrato(carga=True)
        r = generar_calendario_contrato(c, hoy=self.HOY)
        periodos = sorted(set(PartidaCalendario.objects.filter(contrato=c).values_list("periodo", flat=True)))
        self.assertEqual((periodos[0], periodos[-1]), (date(2026, 11, 1), date(2027, 2, 1)))
        self.assertEqual(r["creadas"], 8)  # 4 meses x (renta + mantenimiento)

    def test_contrato_nuevo_genera_desde_el_inicio(self):
        c = self._contrato(carga=False)
        r = generar_calendario_contrato(c, hoy=self.HOY)
        self.assertEqual(r["creadas"], 48)  # 24 meses x 2 términos
        self.assertEqual(PartidaCalendario.objects.filter(contrato=c).order_by("periodo").first().periodo,
                         date(2025, 3, 1))

    def test_es_idempotente(self):
        c = self._contrato(carga=True)
        generar_calendario_contrato(c, hoy=self.HOY)
        r = generar_calendario_contrato(c, hoy=self.HOY)
        self.assertEqual((r["creadas"], r["actualizadas"]), (0, 0))


class InpcTests(Base):
    def test_parsea_respuesta_de_inegi_y_ignora_periodos_no_mensuales(self):
        from decimal import Decimal as D

        from .services.inpc import parsear_inegi
        datos = {"Series": [{"OBSERVATIONS": [
            {"TIME_PERIOD": "2021/12", "OBS_VALUE": "117.308"},
            {"TIME_PERIOD": "2021/01", "OBS_VALUE": "109.271"},
            {"TIME_PERIOD": "2021/01Q1", "OBS_VALUE": "1"},
        ]}]}
        self.assertEqual(parsear_inegi(datos), [(date(2021, 1, 1), D("109.271")), (date(2021, 12, 1), D("117.308"))])

    def test_csv_huecos_y_guardado_idempotente(self):
        from .models import IndiceValor
        from .services.inpc import guardar, huecos, parsear_csv
        serie = parsear_csv("periodo,valor\n2022-01,100\n2022-03,102\n")
        self.assertEqual(huecos(serie), [date(2022, 2, 1)])
        self.assertEqual(guardar(serie), (2, 0))
        self.assertEqual(guardar(serie), (0, 2))
        self.assertEqual(IndiceValor.objects.filter(indice="INPC").count(), 2)


class VencidosTests(Base):
    def _activo(self, unidad, firma=date(2025, 1, 1)):
        c = guardar_contrato(self.emp, self.u, self.datos(unidad=unidad, fecha_firma=firma))
        Contrato.objects.filter(pk=c.pk).update(estado="ACTIVO")
        c.refresh_from_db()
        return c

    def test_marca_solo_el_vencido(self):
        from .services.contratos import marcar_vencidos
        vencido = self._activo(self.l1)                      # 2025-01-01 a 2025-12-31
        vigente = self._activo(self.l2, date(2026, 6, 1))    # sigue vigente en nov-2026
        r = marcar_vencidos(hoy=date(2026, 11, 9))
        vencido.refresh_from_db(); vigente.refresh_from_db()
        self.assertEqual(r["marcados"], [vencido.folio])
        self.assertEqual((vencido.estado, vigente.estado), ("VENCIDO_OCUPADO", "ACTIVO"))

    def test_simulacion_no_guarda_y_con_renovacion_no_se_toca(self):
        from .services.contratos import copiar_contrato, marcar_vencidos
        c = self._activo(self.l1)
        r = marcar_vencidos(hoy=date(2026, 11, 9), dry_run=True)
        c.refresh_from_db()
        self.assertEqual((r["marcados"], c.estado), ([c.folio], "ACTIVO"))
        copiar_contrato(c, "RENOVACION", self.u)             # renovación en borrador
        r = marcar_vencidos(hoy=date(2026, 11, 9))
        self.assertEqual((r["marcados"], r["con_renovacion"]), ([], [c.folio]))


class VencidoOcupadoCalendarioTests(Base):
    HOY = date(2026, 11, 9)

    def _vencido(self, **kw):
        c = guardar_contrato(self.emp, self.u, self.datos(fecha_firma=date(2025, 1, 1), **kw))
        Contrato.objects.filter(pk=c.pk).update(estado="VENCIDO_OCUPADO")
        c.refresh_from_db()
        return c

    def test_sigue_generando_despues_de_la_vigencia_con_la_ultima_renta(self):
        c = self._vencido()  # vigencia 2025-01-01 a 2025-12-31, renta 10,000
        generar_calendario_contrato(c, hoy=self.HOY)
        p = PartidaCalendario.objects.filter(contrato=c, termino__concepto__clave="RENTA").order_by("periodo")
        self.assertEqual(p.last().periodo, date(2026, 12, 1))  # solo hasta el mes siguiente a hoy (nov-2026)
        self.assertEqual({x.monto for x in p}, {Decimal("10000.00")})

    def test_cada_mes_agrega_solo_el_siguiente(self):
        c = self._vencido()
        generar_calendario_contrato(c, hoy=self.HOY)
        r = generar_calendario_contrato(c, hoy=date(2026, 12, 3))
        self.assertEqual(r["creadas"], 2)  # enero-2027: renta + mantenimiento
        ultima = PartidaCalendario.objects.filter(contrato=c).order_by("-periodo").first()
        self.assertEqual(ultima.periodo, date(2027, 1, 1))

    def test_cancelar_corta_las_rentas_posteriores(self):
        from .services.contratos import cambiar_estado
        c = self._vencido()
        generar_calendario_contrato(c, hoy=self.HOY)
        cambiar_estado(c, "TERMINADO", self.u, fecha_cancelacion=date(2026, 12, 31))
        vivas = PartidaCalendario.objects.filter(contrato=c).exclude(estado="CANCELADA")
        self.assertEqual(vivas.order_by("-periodo").first().periodo, date(2026, 12, 1))

    def test_activar_la_renovacion_termina_el_contrato_anterior(self):
        from .services.contratos import cerrar_padre_al_renovar, copiar_contrato
        c = self._vencido()
        generar_calendario_contrato(c, hoy=self.HOY)
        r = copiar_contrato(c, "RENOVACION", self.u)  # empieza 2026-01-01
        Contrato.objects.filter(pk=r.pk).update(estado="ACTIVO")
        r.refresh_from_db()
        padre = cerrar_padre_al_renovar(r, self.u)
        padre.refresh_from_db()
        self.assertEqual((padre.estado, padre.fecha_cancelacion), ("TERMINADO", date(2025, 12, 31)))

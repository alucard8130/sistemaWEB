"""Pruebas del asistente de IA. No se llama a ningún servicio: se usa un cliente simulado."""
import os
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse

from empresas.models import Empresa

from .ia import cliente as ia
from .models import ConsultaIA, Contrato, Incidencia
from .services import ia_asistente as asis
from .test_comercial_pantallas import usuario
from .test_comercializacion import _Base

D = Decimal


@override_settings(MEDIA_ROOT="/tmp/leasing_tests_media", ANTHROPIC_API_KEY="")
class _IA(_Base):
    def setUp(self):
        super().setUp()
        # Aísla las pruebas del entorno: aunque exista una clave real, jamás se llama a la API.
        env = mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "", "GESAC_IA_MODELO": ""})
        env.start()
        self.addCleanup(env.stop)

    def tearDown(self):
        ia.usar_cliente(None)
        super().tearDown()

    def falso(self, **kw):
        c = ia.ClienteFalso(**kw)
        ia.usar_cliente(c)
        return c


class ClienteTests(_IA):
    def test_sin_clave_avisa(self):
        with self.assertRaises(ia.IANoDisponible):
            ia.obtener_cliente()

    def test_override(self):
        c = self.falso()
        self.assertIs(ia.obtener_cliente(), c)


def turno(texto="", llamadas=(), t_in=10, t_out=5):
    return ia.Turno(texto=texto, llamadas=[ia.Llamada(*ll) for ll in llamadas],
                    bruto=[{"type": "tool_use", "id": ll[0], "name": ll[1], "input": ll[2]} for ll in llamadas] or [{"type": "text", "text": texto}],
                    tokens_in=t_in, tokens_out=t_out)


class AsistenteTests(_IA):
    def setUp(self):
        super().setUp()
        call_command("crear_rol_ia", verbosity=0)
        call_command("crear_roles_mantenimiento", verbosity=0)
        self.u = usuario("consulta", self.emp, grupo="Asistente IA", perms=("view_contrato", "view_incidencia"))
        hoy = date.today()
        self.arrendar("A", self.local, hoy - timedelta(days=300), hoy + timedelta(days=60), cli="Óptica Visión", renta="35000")
        l2 = self.nuevo_local("L2")
        self.arrendar("B", l2, hoy - timedelta(days=300), hoy + timedelta(days=400), cli="Café Luna", renta="12000")
        self.nuevo_local("L3")  # vacío
        otra = Empresa.objects.create(nombre="Otra", rfc="OTR010101AA1", direccion="x")
        Contrato.objects.create(empresa=otra, folio="AJENO", rol="INGRESO")

    def test_herramientas_segun_permisos(self):
        nombres = {h["name"] for h in asis.herramientas_para(self.u)}
        self.assertIn("buscar_contratos", nombres)
        self.assertIn("buscar_incidencias", nombres)
        self.assertNotIn("buscar_espacios", nombres)
        solo = usuario("solo_mant", self.emp, perms=("view_incidencia", "usar_asistente"))
        self.assertEqual({h["name"] for h in asis.herramientas_para(solo)}, {"buscar_incidencias", "fallas_recurrentes"})

    def test_buscar_contratos_filtra_y_aisla_empresa(self):
        r = asis.buscar_contratos(self.emp, self.u, {})
        self.assertEqual(sorted(c["folio"] for c in r["contratos"]), ["A", "B"])   # no aparece AJENO
        r = asis.buscar_contratos(self.emp, self.u, {"renta_min": 20000})
        self.assertEqual([c["folio"] for c in r["contratos"]], ["A"])
        r = asis.buscar_contratos(self.emp, self.u, {"cliente": "luna", "limite": 999})
        self.assertEqual([c["cliente"] for c in r["contratos"]], ["Café Luna"])
        hoy = date.today()
        r = asis.buscar_contratos(self.emp, self.u, {"vence_hasta": str(hoy + timedelta(days=90))})
        self.assertEqual([c["folio"] for c in r["contratos"]], ["A"])

    def test_resumen_vencimientos_y_vacios(self):
        r = asis.resumen_cartera(self.emp, self.u, {})
        self.assertEqual((r["vencen_en_90_dias"], r["locales_vacios"]), (1, 1))
        v = asis.vencimientos(self.emp, self.u, {"dias": 90})
        self.assertEqual([c["folio"] for c in v["contratos"]], ["A"])
        self.assertEqual(asis.locales_vacios(self.emp, self.u, {})["locales"][0]["local"], "L3")

    def test_incidencias_fuera_de_tiempo(self):
        hoy = date.today()
        Incidencia.objects.create(empresa=self.emp, inmueble=self.inm, descripcion="Filtración", prioridad="URGENTE",
                                  fecha_reporte=hoy - timedelta(days=5))
        Incidencia.objects.create(empresa=self.emp, inmueble=self.inm, descripcion="Foco", prioridad="BAJA", fecha_reporte=hoy)
        r = asis.buscar_incidencias(self.emp, self.u, {"solo_fuera_de_tiempo": True})
        self.assertEqual((r["total_que_cumplen"], r["incidencias"][0]["descripcion"]), (1, "Filtración"))

    def test_herramienta_sin_permiso_o_desconocida(self):
        self.assertIn("error", asis._ejecutar("buscar_espacios", {}, self.emp, self.u))
        self.assertIn("error", asis._ejecutar("borrar_todo", {}, self.emp, self.u))

    def test_preguntar_ciclo_con_herramientas(self):
        cli = self.falso(turnos=[turno(llamadas=[("t1", "resumen_cartera", {})]), turno("Tienes 1 contrato por vencer.")])
        c = asis.preguntar(self.emp, self.u, "¿Cuántos vencen pronto?")
        self.assertEqual(c.respuesta, "Tienes 1 contrato por vencer.")
        self.assertEqual(c.herramientas, [{"nombre": "resumen_cartera", "args": {}}])
        self.assertEqual((c.tokens_entrada, c.tokens_salida), (20, 10))
        # el resultado de la herramienta se devolvió al modelo
        mensajes = cli.visto[1][2]
        self.assertEqual(mensajes[-1]["content"][0]["type"], "tool_result")
        self.assertIn("vencen_en_90_dias", mensajes[-1]["content"][0]["content"])
        self.assertIn("Solo consultas", cli.visto[0][1])

    def test_historial_se_reenvia(self):
        cli = self.falso(turnos=[turno("ok")])
        asis.preguntar(self.emp, self.u, "¿y en CDMX?", historial=[["¿Cuántos?", "Uno."]])
        self.assertEqual([m["content"] for m in cli.visto[0][2]], ["¿Cuántos?", "Uno.", "¿y en CDMX?"])

    def test_limites_y_validaciones(self):
        self.falso(turnos=[turno("x")] * 5)
        with self.assertRaises(ValidationError):
            asis.preguntar(self.emp, self.u, "  ")
        with self.assertRaises(ValidationError):
            asis.preguntar(self.emp, self.u, "a" * 1001)
        sin = usuario("sin_asistente", self.emp, perms=("view_contrato",))
        with self.assertRaises(ValidationError):
            asis.preguntar(self.emp, sin, "hola")
        with override_settings(GESAC_IA_LIMITE_DIARIO=1):
            asis.preguntar(self.emp, self.u, "uno")
            with self.assertRaises(ValidationError):
                asis.preguntar(self.emp, self.u, "dos")

    def test_demasiadas_rondas_y_ia_caida(self):
        self.falso(turnos=[turno(llamadas=[(f"t{i}", "resumen_cartera", {})]) for i in range(asis.MAX_RONDAS)])
        c = asis.preguntar(self.emp, self.u, "dame todo")
        self.assertIn("más concreta", c.respuesta)
        ia.usar_cliente(None)
        c = asis.preguntar(self.emp, self.u, "hola")
        self.assertIn("ANTHROPIC_API_KEY", c.error)
        self.assertEqual(ConsultaIA.objects.count(), 2)

    def test_pantalla_conversacion(self):
        self.falso(turnos=[turno("Hay 2 contratos."), turno("Uno vence pronto.")])
        self.client.force_login(self.u)
        url = reverse("leasing:ia_asistente")
        self.assertContains(self.client.get(url), "Ejemplos")
        self.client.post(url, {"pregunta": "¿Cuántos contratos?"})
        self.client.post(url, {"pregunta": "¿Y cuál vence?"})
        r = self.client.get(url)
        self.assertContains(r, "Hay 2 contratos.")
        self.assertContains(r, "Uno vence pronto.")
        self.client.post(reverse("leasing:ia_asistente_limpiar"))
        self.assertContains(self.client.get(url), "Ejemplos")

    def test_pantalla_sin_permiso(self):
        sin = usuario("sin_asistente2", self.emp, perms=("view_contrato",))
        self.client.force_login(sin)
        self.assertEqual(self.client.get(reverse("leasing:ia_asistente")).status_code, 403)


class ClienteAnthropicTests(_IA):
    """Verifica la forma de las peticiones y la lectura de respuestas con un servidor simulado (sin red)."""

    def _cliente(self):
        import json

        import anthropic
        import httpx
        vistas = []

        def manejar(req):
            cuerpo = json.loads(req.content)
            vistas.append(cuerpo)
            if cuerpo.get("tool_choice"):
                contenido = [{"type": "tool_use", "id": "t", "name": "registrar_contrato", "input": {"campos": [], "advertencias": ["ok"]}}]
                stop = "tool_use"
            else:
                contenido, stop = [{"type": "text", "text": "hola"}], "end_turn"
            return httpx.Response(200, json={"id": "m", "type": "message", "role": "assistant", "model": "x", "stop_reason": stop,
                                             "stop_sequence": None, "content": contenido,
                                             "usage": {"input_tokens": 7, "output_tokens": 3}})

        c = ia.ClienteAnthropic("k", "claude-sonnet-5-5")
        c._c = anthropic.Anthropic(api_key="k", http_client=httpx.Client(transport=httpx.MockTransport(manejar)))
        return c, vistas

    def test_turno_lee_texto(self):
        c, _ = self._cliente()
        t = c.turno(sistema="s", mensajes=[{"role": "user", "content": "q"}],
                    herramientas=[{"name": "x", "description": "d", "input_schema": {"type": "object", "properties": {}}}])
        self.assertEqual((t.texto, t.tokens_in, t.llamadas), ("hola", 7, []))

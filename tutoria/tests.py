import json
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from empresas.models import Empresa
from escuelas.models import Alumno
from principal.models import PerfilUsuario
from tutoria import services
from tutoria.models import SesionTutoria, TemaTutoria


def _crear_empresa(nombre, rfc, **kw):
    return Empresa.objects.create(nombre=nombre, rfc=rfc, direccion="x", segmento="escuela", **kw)


class TutoriaBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.empresa = _crear_empresa("ESC", "URE180429TM6", modulo_tutoria=True)
        cls.otra = _crear_empresa("OTRA", "XAXX010101000", modulo_tutoria=True)
        cls.user = User.objects.create_user("maestra", password="x")
        # Una senal crea el perfil al crear el usuario; solo lo configuramos.
        PerfilUsuario.objects.update_or_create(
            usuario=cls.user, defaults={"empresa": cls.empresa, "tipo_usuario": "plus"}
        )
        cls.alumno = Alumno.objects.create(
            empresa=cls.empresa, matricula="A1", nombre="Juanito Perez Lopez", nivel="primaria", grado="3", grupo="A"
        )
        cls.ajeno = Alumno.objects.create(
            empresa=cls.otra, matricula="B1", nombre="Otro Alumno", nivel="primaria", grado="3", grupo="A"
        )
        cls.tema = TemaTutoria.objects.create(grado=3, nombre="Tablas", objetivo="Resuelve multiplicaciones.")

    def setUp(self):
        self.client.force_login(self.user)


class ServicioTests(TutoriaBase):
    def _sesion(self):
        return SesionTutoria.objects.create(empresa=self.empresa, alumno=self.alumno, tema=self.tema)

    def test_prompt_no_incluye_datos_personales(self):
        prompt = services.construir_system_prompt(self.tema)
        self.assertNotIn("Juanito", prompt)
        self.assertNotIn("A1", prompt.split("TEMA:")[0])

    def test_nunca_se_envia_el_nombre_a_la_ia(self):
        sesion = self._sesion()
        with patch("tutoria.services._llamar_ia", return_value="¿Cuánto es 3 x 2?") as ia:
            services.iniciar_conversacion(sesion)
            services.responder(sesion, "no se")
        for llamada in ia.call_args_list:
            self.assertNotIn("Juanito", str(llamada))

    def test_pista_y_dominio_se_registran_y_marcas_se_ocultan(self):
        sesion = self._sesion()
        with patch("tutoria.services._llamar_ia", return_value="Piensa en grupos de 3. [[PISTA]]"):
            texto, dominado = services.responder(sesion, "no entiendo")
        self.assertEqual(texto, "Piensa en grupos de 3.")
        self.assertFalse(dominado)
        with patch("tutoria.services._llamar_ia", return_value="¡Lo lograste! [[DOMINADO]]"):
            texto, dominado = services.responder(sesion, "6 porque 3+3")
        sesion.refresh_from_db()
        self.assertTrue(dominado)
        self.assertEqual(sesion.estado, "dominado")
        self.assertEqual(sesion.pistas_usadas, 1)
        self.assertEqual(sesion.mensajes_alumno, 2)
        self.assertNotIn("[[", texto)

    def test_falla_de_ia_devuelve_mensaje_amable(self):
        sesion = self._sesion()
        with patch("tutoria.services._llamar_ia", side_effect=RuntimeError("boom")):
            texto, dominado = services.responder(sesion, "hola")
        self.assertEqual(texto, services.MENSAJE_ERROR)
        self.assertFalse(dominado)
        self.assertEqual(sesion.mensajes.filter(rol="tutor").count(), 0)

    def test_limite_de_mensajes_por_sesion(self):
        sesion = self._sesion()
        sesion.mensajes_alumno = services.MAX_MENSAJES_ALUMNO_POR_SESION
        sesion.save()
        with patch("tutoria.services._llamar_ia") as ia:
            texto, _ = services.responder(sesion, "otra")
        ia.assert_not_called()
        self.assertEqual(texto, services.MENSAJE_LIMITE)

    def test_historial_siempre_empieza_con_mensaje_del_alumno(self):
        sesion = self._sesion()
        sesion.mensajes.create(rol="tutor", contenido="Hola")
        sesion.mensajes.create(rol="alumno", contenido="Hola tutor")
        historial = services._historial_para_ia(sesion)
        self.assertEqual(historial[0]["role"], "user")

    def test_mensaje_se_recorta(self):
        sesion = self._sesion()
        with patch("tutoria.services._llamar_ia", return_value="ok"):
            services.responder(sesion, "x" * 5000)
        self.assertEqual(len(sesion.mensajes.filter(rol="alumno").first().contenido), services.MAX_LARGO_MENSAJE)


class VistasTests(TutoriaBase):
    def test_sin_modulo_activo_da_404(self):
        self.empresa.modulo_tutoria = False
        self.empresa.save()
        self.assertEqual(self.client.get(reverse("tutoria_inicio")).status_code, 404)

    def test_empresa_no_escuela_da_404(self):
        self.empresa.segmento = "comercial"
        self.empresa.save()
        self.assertEqual(self.client.get(reverse("tutoria_inicio")).status_code, 404)

    def test_requiere_login(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("tutoria_inicio")).status_code, 302)

    def test_inicio_lista_solo_alumnos_de_mi_escuela(self):
        r = self.client.get(reverse("tutoria_inicio"))
        self.assertContains(r, "Juanito")
        self.assertNotContains(r, "Otro Alumno")

    def test_crear_sesion_reutiliza_la_abierta(self):
        datos = {"alumno": self.alumno.pk, "tema": self.tema.pk}
        r1 = self.client.post(reverse("tutoria_inicio"), datos)
        r2 = self.client.post(reverse("tutoria_inicio"), datos)
        self.assertEqual(SesionTutoria.objects.count(), 1)
        self.assertEqual(r1.url, r2.url)

    def test_no_puede_abrir_sesion_con_alumno_de_otra_escuela(self):
        r = self.client.post(reverse("tutoria_inicio"), {"alumno": self.ajeno.pk, "tema": self.tema.pk})
        self.assertEqual(r.status_code, 404)

    def test_no_puede_ver_ni_escribir_en_sesion_de_otra_escuela(self):
        ajena = SesionTutoria.objects.create(empresa=self.otra, alumno=self.ajeno, tema=self.tema)
        self.assertEqual(self.client.get(reverse("tutoria_sesion", args=[ajena.pk])).status_code, 404)
        r = self.client.post(
            reverse("tutoria_mensaje", args=[ajena.pk]), json.dumps({"mensaje": "hola"}), content_type="application/json"
        )
        self.assertEqual(r.status_code, 404)

    def test_flujo_de_chat(self):
        sesion = SesionTutoria.objects.create(empresa=self.empresa, alumno=self.alumno, tema=self.tema)
        with patch("tutoria.services._llamar_ia", return_value="¿Cuánto es 2 x 3?"):
            self.assertEqual(self.client.get(reverse("tutoria_sesion", args=[sesion.pk])).status_code, 200)
            r = self.client.post(
                reverse("tutoria_mensaje", args=[sesion.pk]),
                json.dumps({"mensaje": "6"}),
                content_type="application/json",
            )
        self.assertEqual(r.json()["respuesta"], "¿Cuánto es 2 x 3?")

    def test_json_invalido(self):
        sesion = SesionTutoria.objects.create(empresa=self.empresa, alumno=self.alumno, tema=self.tema)
        r = self.client.post(reverse("tutoria_mensaje", args=[sesion.pk]), "no es json", content_type="application/json")
        self.assertEqual(r.status_code, 400)

    def test_panel_y_cerrar(self):
        sesion = SesionTutoria.objects.create(empresa=self.empresa, alumno=self.alumno, tema=self.tema, mensajes_alumno=4, pistas_usadas=2)
        self.assertContains(self.client.get(reverse("tutoria_panel")), "Juanito")
        self.client.post(reverse("tutoria_cerrar", args=[sesion.pk]))
        sesion.refresh_from_db()
        self.assertEqual(sesion.estado, "cerrada")

    def test_html_del_alumno_se_escapa(self):
        sesion = SesionTutoria.objects.create(empresa=self.empresa, alumno=self.alumno, tema=self.tema)
        sesion.mensajes.create(rol="alumno", contenido="<script>alert(1)</script>")
        r = self.client.get(reverse("tutoria_sesion", args=[sesion.pk]))
        self.assertNotContains(r, "<script>alert(1)</script>")


class ComandoTests(TestCase):
    def test_cargar_temas_es_idempotente(self):
        call_command("cargar_temas_tutoria", verbosity=0)
        total = TemaTutoria.objects.count()
        call_command("cargar_temas_tutoria", verbosity=0)
        self.assertEqual(TemaTutoria.objects.count(), total)
        self.assertGreaterEqual(total, 12)

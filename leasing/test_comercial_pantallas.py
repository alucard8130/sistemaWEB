from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse

from principal.models import PerfilUsuario
from empresas.models import Empresa

from .models import ArchivoLocal, Contrato, Documento, FichaLocal, Giro, Inmueble, Oportunidad, Prospecto, Unidad
from .services import comercializacion as com
from .test_comercializacion import _Base

User = get_user_model()
D = Decimal


def usuario(nombre, empresa, grupo=None, perms=()):
    u = User.objects.create(username=nombre)
    PerfilUsuario.objects.update_or_create(usuario=u, defaults={"empresa": empresa})
    if grupo:
        u.groups.add(Group.objects.get(name=grupo))
    if perms:
        u.user_permissions.add(*Permission.objects.filter(content_type__app_label="leasing", codename__in=perms))
    return User.objects.get(pk=u.pk)


@override_settings(MEDIA_ROOT="/tmp/leasing_tests_media")
class PantallasComercialTests(_Base):
    def setUp(self):
        call_command("crear_rol_comercializacion", verbosity=0)
        self.com = usuario("vendedor", self.emp, grupo="Comercialización")
        self.arr = usuario("arrendamientos", self.emp, perms=("view_contrato", "change_contrato"))
        self.client.force_login(self.com)

    def url(self, nombre, *args):
        return reverse(f"leasing:{nombre}", args=args)

    def test_acceso_por_rol(self):
        # comercialización: entra a su área, el inicio lo manda ahí y no ve lo financiero/legal
        self.assertEqual(self.client.get(self.url("comercial")).status_code, 200)
        self.assertRedirects(self.client.get(self.url("inicio")), self.url("comercial"), fetch_redirect_response=False)
        self.assertEqual(self.client.get(self.url("contratos")).status_code, 403)
        self.assertEqual(self.client.get(self.url("calendario")).status_code, 403)
        h = self.client.get(self.url("comercial")).content.decode()
        self.assertIn("Comercialización", h)
        self.assertNotIn(self.url("calendario"), h)
        # arrendamientos sin permisos comerciales: no ve la sección
        self.client.force_login(self.arr)
        self.assertEqual(self.client.get(self.url("comercial")).status_code, 403)
        self.assertEqual(self.client.get(self.url("inicio")).status_code, 200)
        self.assertNotIn("Comercialización", self.client.get(self.url("inicio")).content.decode())

    def test_todas_las_pantallas_responden(self):
        c = self.arrendar("R1", self.local, date.today() - timedelta(days=300), date.today() + timedelta(days=60))
        p = self.prospecto()
        op = com.crear_oportunidad(self.emp, self.com, self.nuevo_local("L9"), p)
        for nombre, args in (("comercial", ()), ("comercial_local", (self.local.pk,)), ("comercial_oportunidades", ()),
                             ("comercial_oportunidad_nueva", ()), ("comercial_oportunidad", (op.pk,)),
                             ("comercial_renovaciones", ()), ("comercial_indicadores", ()),
                             ("comercial_prospectos", ()), ("comercial_prospecto", (p.pk,))):
            with self.subTest(nombre):
                self.assertEqual(self.client.get(self.url(nombre, *args)).status_code, 200)
        self.assertContains(self.client.get(self.url("comercial")), "R1")

    def test_flujo_completo_hasta_contrato_borrador(self):
        l = self.nuevo_local("L7")
        giro = Giro.objects.create(empresa=self.emp, nombre="Cafetería")
        r = self.client.post(self.url("comercial_local", l.pk), {
            "renta_pedida": "30000", "mantenimiento_pedido": "2000", "giros_permitidos": [giro.pk],
            "descripcion": "Frente a pasillo principal", "publicable": "on",
        })
        self.assertEqual(r.status_code, 302)
        self.assertEqual(FichaLocal.objects.get(unidad=l).renta_pedida, D("30000.00"))
        r = self.client.post(self.url("comercial_oportunidad_nueva"), {
            "unidad": l.pk, "nombre_comercial": "Café Luna", "razon_social": "Cafés Luna SA de CV",
            "rfc": "clu010101ab1", "origen": "SPOT2",
        })
        op = Oportunidad.objects.get()
        self.assertRedirects(r, self.url("comercial_oportunidad", op.pk), fetch_redirect_response=False)
        self.assertEqual((op.renta_pedida, op.prospecto.rfc, op.prospecto.origen), (D("30000.00"), "CLU010101AB1", "SPOT2"))
        # no se puede crear contrato desde Prospecto, ni sin datos
        r = self.client.post(self.url("comercial_oportunidad_convertir", op.pk), follow=True)
        self.assertContains(r, "Negociación antes de crear el contrato")
        self.client.post(self.url("comercial_oportunidad_etapa", op.pk), {"etapa": "NEGOCIACION"})
        self.client.post(self.url("comercial_oportunidad_actividad", op.pk), {"tipo": "VISITA", "texto": "Vino con su socio"})
        self.assertTrue(op.actividades.filter(tipo="VISITA").exists())
        r = self.client.post(self.url("comercial_oportunidad", op.pk), {
            "renta_propuesta": "27500", "mantenimiento_propuesto": "2000", "periodos_meses": "24", "duracion": "MULTIANUAL",
            "giro": giro.pk, "fecha_firma_estimada": "2027-02-01",
            "proxima_accion": "Enviar contrato", "proxima_accion_fecha": "2027-01-15",
        })
        self.assertEqual(r.status_code, 302)
        op.refresh_from_db()
        self.assertEqual(op.diferencia_vs_pedida, D("-2500.00"))
        r = self.client.post(self.url("comercial_oportunidad_convertir", op.pk))
        op.refresh_from_db()
        c = Contrato.objects.get(pk=op.contrato_id)
        self.assertRedirects(r, self.url("comercial_oportunidad", op.pk), fetch_redirect_response=False)  # sin permiso de contratos
        self.assertEqual((c.estado, op.etapa, c.duracion), ("BORRADOR", "FIRMA", "MULTIANUAL"))
        # arrendamientos lo ve como borrador y, al activarlo, la oportunidad se gana
        self.client.force_login(self.arr)
        self.arr.user_permissions.add(*Permission.objects.filter(codename__in=("add_contrato",)))
        self.assertContains(self.client.get(self.url("contrato", c.pk)), "Café Luna")
        Documento.objects.create(
            empresa=self.emp, contrato=c, version=c.version_vigente, categoria="CONTRATO_FIRMADO", firmado=True,
            archivo=SimpleUploadedFile("firmado.pdf", b"%PDF-1.4 demo"),
        )
        self.client.post(self.url("contrato_activar", c.pk))
        op.refresh_from_db()
        self.assertEqual((op.etapa, op.fecha_cierre), ("GANADA", date(2027, 2, 1)))

    def test_permisos_finos(self):
        l = self.nuevo_local("L7")
        solo_ver = usuario("lector", self.emp, perms=("view_oportunidad",))
        self.client.force_login(solo_ver)
        self.assertEqual(self.client.get(self.url("comercial")).status_code, 200)
        self.assertEqual(self.client.post(self.url("comercial_oportunidad_nueva"), {"unidad": l.pk, "nombre_comercial": "X"}).status_code, 403)
        op = com.crear_oportunidad(self.emp, self.com, l, self.prospecto())
        self.assertEqual(self.client.post(self.url("comercial_oportunidad_etapa", op.pk), {"etapa": "VISITA"}).status_code, 403)
        self.assertEqual(self.client.post(self.url("comercial_oportunidad_convertir", op.pk)).status_code, 403)
        self.assertEqual(self.client.post(self.url("comercial_oportunidad", op.pk), {}).status_code, 403)

    def test_aislamiento_entre_empresas(self):
        otra = Empresa.objects.create(nombre="Otra", rfc="OTR010101AA1", direccion="x", segmento="arrendamiento")
        inm = Inmueble.objects.create(empresa=otra, clave="X", nombre="Plaza ajena", entidad_federativa="CDMX")
        u = Unidad.objects.create(empresa=otra, inmueble=inm, clave="Z1")
        p = Prospecto.objects.create(empresa=otra, nombre_comercial="Ajeno")
        op = com.crear_oportunidad(otra, self.u1, u, p)
        self.assertNotContains(self.client.get(self.url("comercial")), "Plaza ajena")
        self.assertEqual(self.client.get(self.url("comercial_oportunidad", op.pk)).status_code, 404)
        self.assertEqual(self.client.get(self.url("comercial_local", u.pk)).status_code, 404)
        self.assertEqual(self.client.get(self.url("comercial_prospecto", p.pk)).status_code, 404)

    def test_archivos_de_la_ficha(self):
        l = self.nuevo_local("L8")
        ok = SimpleUploadedFile("frente.jpg", b"\xff\xd8\xff demo", content_type="image/jpeg")
        self.client.post(self.url("comercial_archivo", l.pk), {"tipo": "FOTO", "titulo": "Frente", "archivo": ok})
        a = ArchivoLocal.objects.get()
        self.assertEqual((a.tipo, a.ficha.unidad_id), ("FOTO", l.pk))
        self.assertContains(self.client.get(self.url("comercial_local", l.pk)), "Frente")
        malo = SimpleUploadedFile("virus.exe", b"MZ")
        self.client.post(self.url("comercial_archivo", l.pk), {"tipo": "OTRO", "archivo": malo})
        self.assertEqual(ArchivoLocal.objects.count(), 1)
        self.client.post(self.url("comercial_archivo_borrar", a.pk))
        self.assertEqual(ArchivoLocal.objects.count(), 0)

    def test_renovacion_desde_pantalla(self):
        c = self.arrendar("R1", self.local, date.today() - timedelta(days=300), date.today() + timedelta(days=60))
        self.client.post(self.url("comercial_renovacion_abrir", c.pk))
        op = Oportunidad.objects.get()
        self.assertEqual((op.tipo, op.contrato_origen_id, op.etapa), ("RENOVACION", c.pk, "PROPUESTA"))
        self.assertContains(self.client.get(self.url("comercial_renovaciones")), "PROPUESTA".title())

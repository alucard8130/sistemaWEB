from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.urls import reverse

from principal.models import PerfilUsuario

from .models import Contrato, IndiceValor
from .services.calendario import mas_meses
from .tests import BaseLeasing


class TableroTests(BaseLeasing):
    def setUp(self):
        u = get_user_model().objects.create(username="gerente_t")
        PerfilUsuario.objects.update_or_create(usuario=u, defaults={"empresa": self.emp})
        u.user_permissions.add(Permission.objects.get(codename="view_contrato"))
        self.client.force_login(get_user_model().objects.get(pk=u.pk))

    def ctx(self):
        r = self.client.get(reverse("leasing:inicio"))
        self.assertEqual(r.status_code, 200)
        return r

    def test_vencimientos_por_ventana_y_vencidos_ocupados(self):
        hoy = date.today()
        for folio, dias in (("A", 30), ("B", 120), ("C", 170), ("D", 400)):
            c, _ = self.contrato(folio, "INGRESO", hoy - timedelta(days=300), hoy + timedelta(days=dias))
            c.estado = "ACTIVO"
            c.save()
        c, _ = self.contrato("O", "INGRESO", hoy - timedelta(days=900), hoy - timedelta(days=40))
        c.estado = "VENCIDO_OCUPADO"
        c.save()
        r = self.ctx()
        self.assertEqual(r.context["vencimientos"], {"d90": 1, "d180": 2})
        self.assertEqual(r.context["n_ocupados"], 1)
        self.assertContains(r, "Vencidos-ocupados")

    def test_aviso_inpc(self):
        self.assertIn("No hay valores", self.ctx().context["inpc_aviso"])
        hoy = date.today().replace(day=1)
        IndiceValor.objects.create(indice="INPC", periodo=mas_meses(hoy, -6), valor=140)
        self.assertIn("último INPC", self.ctx().context["inpc_aviso"])
        IndiceValor.objects.create(indice="INPC", periodo=mas_meses(hoy, -2), valor=147)
        self.assertIsNone(self.ctx().context["inpc_aviso"])

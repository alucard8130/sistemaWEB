import csv
import io
from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.urls import reverse

from .models import Contraparte, ConceptoCobro, ContratoParte, PartidaCalendario, SincronizacionExterna, TerminoFinanciero
from .services import oracle_ar
from .services.calendario import generar_calendario
from .tests import BaseLeasing

D = Decimal


class _Base(BaseLeasing):
    def armar(self, folio="C1", rol="INGRESO", monto="10000", rfc="AAA010101AA1", oracle_id="CLI-77"):
        c, v = self.contrato(folio, rol, date(2026, 1, 1), date(2026, 12, 31))
        cli = Contraparte.objects.create(empresa=self.emp, tipo="PM", razon_social=f"Cliente {folio}",
                                         rfc=rfc, oracle_customer_id=oracle_id)
        ContratoParte.objects.create(empresa=self.emp, contrato=c, contraparte=cli, rol_parte="ARRENDATARIO")
        v.unidades.create(empresa=self.emp, unidad=self.local)
        conc, _ = ConceptoCobro.objects.get_or_create(empresa=self.emp, clave="RENTA", defaults={"nombre": "Renta"})
        t = TerminoFinanciero.objects.create(empresa=self.emp, version=v, concepto=conc, monto=D(monto),
                                             frecuencia="MENSUAL", dia_vencimiento=5, fecha_inicio=date(2026, 1, 1))
        generar_calendario(t, date(2026, 12, 31), usuario=self.u1)
        return c, t

    def aprobar_mes(self, mes):
        for p in PartidaCalendario.objects.filter(periodo=mes):
            p.aprobar(self.u2)


class SalidaOracleTests(_Base):

    def test_exporta_solo_aprobadas_del_mes_y_calcula_iva(self):
        self.armar()
        self.assertEqual(oracle_ar.construir(self.emp, date(2026, 3, 1)).filas, [])  # nada aprobado aún
        self.aprobar_mes(date(2026, 3, 1))
        res = oracle_ar.construir(self.emp, date(2026, 3, 1))
        self.assertEqual(len(res.filas), 1)
        f = res.filas[0]
        self.assertEqual((f["IMPORTE"], f["IVA"], f["TOTAL"]), ("10000.00", "1600.00", "11600.00"))
        self.assertEqual((f["FOLIO_CONTRATO"], f["CLIENTE_ORACLE"], f["LOCAL"], f["PERIODO"]),
                         ("C1", "CLI-77", "L1", "2026-03"))
        self.assertEqual(res.advertencias, [])
        self.assertEqual(oracle_ar.construir(self.emp, date(2026, 4, 1)).filas, [])  # otro mes

    def test_egresos_y_ya_facturadas_no_salen(self):
        self.armar("C1")
        self.armar("E1", rol="EGRESO", rfc="BBB010101BB1")
        self.aprobar_mes(date(2026, 3, 1))
        PartidaCalendario.objects.filter(contrato__folio="C1").update(referencia_externa="FAC-1")
        self.assertEqual(oracle_ar.construir(self.emp, date(2026, 3, 1)).filas, [])

    def test_advertencias_y_proyectadas_para_demo(self):
        self.armar(oracle_id="", rfc="XAXX010101000")
        self.assertEqual(len(oracle_ar.construir(self.emp, date(2026, 3, 1), ("APROBADA", "PROYECTADA")).filas), 1)
        res = oracle_ar.construir(self.emp, date(2026, 3, 1), ("PROYECTADA",))
        self.assertEqual(len(res.advertencias), 2)

    def test_csv_y_bitacora(self):
        self.armar()
        self.aprobar_mes(date(2026, 3, 1))
        res = oracle_ar.construir(self.emp, date(2026, 3, 1))
        filas = list(csv.DictReader(io.StringIO(oracle_ar.a_csv(res))))
        self.assertEqual(list(filas[0].keys()), oracle_ar.COLUMNAS)
        self.assertEqual(filas[0]["TOTAL"], "11600.00")
        s = oracle_ar.registrar(self.emp, res, date(2026, 3, 1))
        self.assertEqual((s.estado, s.registros_leidos), ("OK", 1))
        self.assertEqual(SincronizacionExterna.objects.count(), 1)


class SalidaOraclePantallaTests(_Base):
    def test_descarga_requiere_permiso_y_trae_csv(self):
        from principal.models import PerfilUsuario

        self.armar()
        self.aprobar_mes(date(2026, 3, 1))
        User = get_user_model()
        u = User.objects.create(username="gerente")
        PerfilUsuario.objects.update_or_create(usuario=u, defaults={"empresa": self.emp})
        self.client.force_login(u)
        url = reverse("leasing:exportar_oracle") + "?mes=2026-03"
        self.assertEqual(self.client.get(url).status_code, 403)
        u.user_permissions.add(Permission.objects.get(codename="change_partidacalendario"),
                               Permission.objects.get(codename="view_contrato"))
        u = get_user_model().objects.get(pk=u.pk)
        self.client.force_login(u)
        r = self.client.get(url)
        self.assertEqual(r.status_code, 200)
        self.assertIn("text/csv", r["Content-Type"])
        self.assertIn("rentas_2026-03.csv", r["Content-Disposition"])
        self.assertIn("11600.00", r.content.decode("utf-8-sig"))
        self.assertEqual(SincronizacionExterna.objects.filter(entidad="rentas_ar").count(), 1)

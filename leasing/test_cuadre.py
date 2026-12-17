from datetime import date
from decimal import Decimal

from .models import ConceptoCobro, TerminoFinanciero
from .services import cuadre
from .services.calendario import generar_calendario
from .tests import BaseLeasing

D = Decimal


class CuadreTests(BaseLeasing):
    def contrato_con_calendario(self, folio="C1", monto="10000"):
        c, v = self.contrato(folio, "INGRESO", date(2026, 1, 1), date(2026, 12, 31))
        conc, _ = ConceptoCobro.objects.get_or_create(empresa=self.emp, clave="RENTA", defaults={"nombre": "Renta"})
        t = TerminoFinanciero.objects.create(empresa=self.emp, version=v, concepto=conc, monto=D(monto),
                                             frecuencia="MENSUAL", dia_vencimiento=5, fecha_inicio=date(2026, 1, 1))
        generar_calendario(t, date(2026, 12, 31), usuario=self.u1)

    def test_todo_cuadra(self):
        self.contrato_con_calendario()
        txt = "folio,periodo,importe\n" + "".join(f"C1,2026-{m:02d},\"$10,000.00\"\n" for m in range(1, 4))
        res = cuadre.cuadrar(self.emp, cuadre.leer_oracle(txt))
        self.assertEqual((res.comparados, res.coinciden, res.diferencias), (3, 3, []))
        self.assertEqual((res.contratos_sin_diferencia, res.contratos_con_diferencia), (1, 0))

    def test_detecta_diferencias_y_faltantes(self):
        self.contrato_con_calendario()
        txt = ("FOLIO;PERIODO;IMPORTE\nC1;01/02/2026;10500.00\nC1;01/03/2026;10000\n"
               "C1;01/01/2027;10000\nC9;01/03/2026;5000\n")
        res = cuadre.cuadrar(self.emp, cuadre.leer_oracle(txt))
        tipos = {(d.folio, d.periodo.month, d.periodo.year): d.tipo for d in res.diferencias}
        self.assertEqual(tipos[("C1", 2, 2026)], "DIFERENTE")
        self.assertEqual(tipos[("C1", 1, 2027)], "SOLO_ORACLE")
        self.assertEqual(tipos[("C9", 3, 2026)], "SOLO_ORACLE")
        self.assertEqual(res.comparados, 4 + 9)
        self.assertEqual(res.coinciden, 1)
        csv_txt = cuadre.diferencias_csv(res)
        self.assertIn("C1,2026-02,10000.00,10500.00,-500.00,DIFERENTE", csv_txt)

    def test_errores_de_formato(self):
        with self.assertRaises(cuadre.CuadreError):
            cuadre.leer_oracle("a,b\n1,2\n")
        with self.assertRaises(cuadre.CuadreError):
            cuadre.leer_oracle("folio,periodo,importe\nC1,hoy,100\n")
        with self.assertRaises(cuadre.CuadreError):
            cuadre.cuadrar(self.emp, {})

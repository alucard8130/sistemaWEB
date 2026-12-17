import csv
import os
import tempfile
from datetime import date, timedelta
from decimal import Decimal

from django.core.management import CommandError, call_command

from .models import FichaLocal
from .services import comercializacion as com
from .test_comercializacion import _Base

HOY = date.today()


class FichasCargaTests(_Base):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def ruta(self, nombre):
        return os.path.join(self.dir, nombre)

    def prepara(self):
        l2 = self.nuevo_local("L2", 80)
        self.arrendar("T", l2, HOY - timedelta(days=900), HOY - timedelta(days=100), "TERMINADO", renta="18500")

    def test_plantilla_trae_vacios_con_ultima_renta(self):
        self.prepara()
        call_command("plantilla_fichas", empresa=self.emp.pk, salida=self.ruta("p.csv"), stdout=open(os.devnull, "w"))
        filas = list(csv.DictReader(open(self.ruta("p.csv"), encoding="utf-8-sig")))
        self.assertEqual({f["LOCAL"] for f in filas}, {"L1", "L2"})
        l2 = next(f for f in filas if f["LOCAL"] == "L2")
        self.assertEqual((l2["ULTIMA_RENTA"], l2["DIAS_VACIO"], l2["RENTA_PEDIDA"]), ("18500.00", "100", ""))

    def test_carga_simula_y_aplica(self):
        self.prepara()
        csv_ = self.ruta("c.csv")
        with open(csv_, "w", encoding="utf-8-sig") as f:
            f.write("INMUEBLE,LOCAL,RENTA_PEDIDA,MANTENIMIENTO_PEDIDO,DESCRIPCION\n"
                    'CC01,L2,"$20,000.00",1500,Esquina con vitrina\nCC01,L1,,,\n')
        out = open(os.devnull, "w")
        call_command("cargar_fichas", empresa=self.emp.pk, archivo=csv_, stdout=out)
        self.assertEqual(FichaLocal.objects.count(), 0)               # simulación
        call_command("cargar_fichas", empresa=self.emp.pk, archivo=csv_, aplicar=True, stdout=out)
        f = FichaLocal.objects.get()
        self.assertEqual((f.unidad.clave, f.renta_pedida, f.mantenimiento_pedido, f.descripcion),
                         ("L2", Decimal("20000.00"), Decimal("1500.00"), "Esquina con vitrina"))

    def test_errores_no_guardan_nada(self):
        self.prepara()
        csv_ = self.ruta("e.csv")
        with open(csv_, "w", encoding="utf-8-sig") as f:
            f.write("INMUEBLE;LOCAL;RENTA_PEDIDA\nCC01;L2;20000\nCC01;NOEXISTE;5000\nCC01;L1;abc\n")
        with self.assertRaises(CommandError):
            call_command("cargar_fichas", empresa=self.emp.pk, archivo=csv_, aplicar=True, stdout=open(os.devnull, "w"))
        self.assertEqual(FichaLocal.objects.count(), 0)

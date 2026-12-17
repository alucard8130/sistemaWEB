"""Compara las rentas del calendario contra un CSV de Oracle (folio, periodo, importe).

    python manage.py cuadrar_oracle --empresa 1 --archivo rentas_oracle.csv [--salida diferencias.csv]
"""
from django.core.management.base import BaseCommand, CommandError

from empresas.models import Empresa

from ...services import cuadre


class Command(BaseCommand):
    help = "Cuadra el calendario de rentas contra un archivo de Oracle."

    def add_arguments(self, p):
        p.add_argument("--empresa", type=int, required=True)
        p.add_argument("--archivo", required=True)
        p.add_argument("--salida", default="diferencias_cuadre.csv")

    def handle(self, *a, **o):
        try:
            empresa = Empresa.objects.get(pk=o["empresa"])
            with open(o["archivo"], encoding="utf-8-sig") as f:
                oracle = cuadre.leer_oracle(f.read())
            res = cuadre.cuadrar(empresa, oracle)
        except (Empresa.DoesNotExist, OSError, cuadre.CuadreError) as exc:
            raise CommandError(str(exc)) from exc
        with open(o["salida"], "w", encoding="utf-8-sig", newline="") as f:
            f.write(cuadre.diferencias_csv(res))
        w = self.stdout.write
        w(f"Renglones comparados: {res.comparados} · coinciden {res.coinciden} ({res.pct_coincidencia:.1f}%)")
        w(f"Contratos sin diferencia: {res.contratos_sin_diferencia} · con diferencia: {res.contratos_con_diferencia}")
        for d in res.diferencias[:15]:
            w(f"  {d.tipo:<12} {d.folio} {d.periodo:%Y-%m}  sistema={d.sistema}  oracle={d.oracle}  dif={d.diferencia:.2f}")
        if len(res.diferencias) > 15:
            w(f"  … {len(res.diferencias) - 15} más en {o['salida']}")
        w(f"Detalle completo: {o['salida']}")

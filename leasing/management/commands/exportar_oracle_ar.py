"""Genera el CSV de rentas aprobadas del mes para Oracle AR.

    python manage.py exportar_oracle_ar --empresa 1 --mes 2026-12 --salida rentas_2026-12.csv
    (agrega --incluir-proyectadas para una prueba/demo con rentas aún no aprobadas)
"""
from datetime import date

from django.core.management.base import BaseCommand, CommandError

from empresas.models import Empresa

from ...services import oracle_ar


class Command(BaseCommand):
    help = "Exporta a CSV las rentas aprobadas del mes (Oracle AR)."

    def add_arguments(self, p):
        p.add_argument("--empresa", type=int, required=True)
        p.add_argument("--mes", required=True, help="AAAA-MM")
        p.add_argument("--salida", help="Archivo de salida (por defecto: rentas_AAAA-MM.csv)")
        p.add_argument("--incluir-proyectadas", action="store_true")
        p.add_argument("--registrar", action="store_true", help="Anota la exportación en la bitácora.")

    def handle(self, *a, **o):
        try:
            y, m = o["mes"].split("-")
            periodo = date(int(y), int(m), 1)
            empresa = Empresa.objects.get(pk=o["empresa"])
        except (ValueError, Empresa.DoesNotExist) as exc:
            raise CommandError(f"Parámetros inválidos: {exc}") from exc
        estados = ("APROBADA", "PROYECTADA") if o["incluir_proyectadas"] else ("APROBADA",)
        res = oracle_ar.construir(empresa, periodo, estados)
        ruta = o["salida"] or f"rentas_{o['mes']}.csv"
        with open(ruta, "w", encoding="utf-8-sig", newline="") as f:
            f.write(oracle_ar.a_csv(res))
        if o["registrar"]:
            oracle_ar.registrar(empresa, res, periodo)
        self.stdout.write(f"{len(res.filas)} partidas · total ${res.total:,.2f} en {ruta}")
        for adv in res.advertencias[:20]:
            self.stdout.write(self.style.WARNING(f"  ! {adv}"))
        if len(res.advertencias) > 20:
            self.stdout.write(f"  … y {len(res.advertencias) - 20} advertencias más")

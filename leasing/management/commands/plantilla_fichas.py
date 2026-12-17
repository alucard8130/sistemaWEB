"""Genera un CSV con los locales vacíos para capturar su ficha comercial en Excel.

    python manage.py plantilla_fichas --empresa 1 --salida vacios.csv
Llena RENTA_PEDIDA (y lo demás que quieras) y cárgalo con ``cargar_fichas``.
"""
import csv
from datetime import date

from django.core.management.base import BaseCommand, CommandError

from empresas.models import Empresa

from ...services import comercializacion as com

COLUMNAS = ["INMUEBLE", "LOCAL", "M2", "VACIO_DESDE", "DIAS_VACIO", "ULTIMA_RENTA",
            "RENTA_PEDIDA", "MANTENIMIENTO_PEDIDO", "DESCRIPCION"]


class Command(BaseCommand):
    help = "CSV de locales vacíos para capturar renta pedida y descripción."

    def add_arguments(self, p):
        p.add_argument("--empresa", type=int, required=True)
        p.add_argument("--salida", default="locales_vacios.csv")
        p.add_argument("--incluir-por-vencer", action="store_true", help="Agrega los que vencen en 90 días.")

    def handle(self, *a, **o):
        try:
            empresa = Empresa.objects.get(pk=o["empresa"])
        except Empresa.DoesNotExist as exc:
            raise CommandError("Empresa inexistente.") from exc
        r = com.disponibilidad(empresa, date.today())
        items = list(r["vacios"]) + (list(r["vencen_90"]) if o["incluir_por_vencer"] else [])
        ultimas = com.ultima_renta(empresa, [i["unidad"].pk for i in items])
        with open(o["salida"], "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(COLUMNAS)
            for i in items:
                u, ficha = i["unidad"], i["ficha"]
                w.writerow([
                    u.inmueble.clave, u.clave, u.m2_rentables, i.get("vacio_desde") or "", i.get("dias") if i.get("contrato") is None else "",
                    ultimas.get(u.pk, ""), ficha.renta_pedida if ficha and ficha.renta_pedida else "",
                    ficha.mantenimiento_pedido if ficha and ficha.mantenimiento_pedido else "",
                    ficha.descripcion if ficha else "",
                ])
        self.stdout.write(f"{len(items)} locales en {o['salida']}")

"""Genera el enlace público de reporte de cada local (para pegarlo en un QR o enviarlo al locatario).

    python manage.py generar_enlaces_reporte --empresa 1 --base-url https://gesac.ejemplo.com --salida enlaces.csv
Por omisión solo locales con contrato ACTIVO o vencido-ocupado. Con --regenerar se cambia el token
de los enlaces existentes (el enlace anterior deja de funcionar).
"""
import csv

from django.core.management.base import BaseCommand, CommandError
from django.urls import reverse

from empresas.models import Empresa
from leasing.models import Contrato, EnlaceReporte, Unidad


class Command(BaseCommand):
    help = "Crea enlaces de reporte por local y los exporta a CSV."

    def add_arguments(self, p):
        p.add_argument("--empresa", type=int, required=True)
        p.add_argument("--base-url", required=True)
        p.add_argument("--salida", default="enlaces_reporte.csv")
        p.add_argument("--todos", action="store_true", help="Incluir locales sin contrato vigente.")
        p.add_argument("--regenerar", action="store_true")

    def handle(self, *a, **o):
        try:
            emp = Empresa.objects.get(pk=o["empresa"])
        except Empresa.DoesNotExist as exc:
            raise CommandError("Empresa no encontrada.") from exc
        unidades = Unidad.objects.de_empresa(emp).select_related("inmueble").order_by("inmueble__clave", "clave")
        if not o["todos"]:
            ocupadas = Contrato.objects.filter(
                empresa=emp, rol="INGRESO", estado__in=["ACTIVO", "VENCIDO_OCUPADO"],
                versiones__es_vigente=True).values_list("versiones__unidades__unidad_id", flat=True)
            unidades = unidades.filter(pk__in=ocupadas)
        base = o["base_url"].rstrip("/")
        n = 0
        with open(o["salida"], "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            w.writerow(["inmueble", "local", "enlace"])
            for u in unidades:
                enlace, creado = EnlaceReporte.objects.get_or_create(empresa=emp, unidad=u)
                if o["regenerar"] and not creado:
                    enlace.regenerar()
                if not enlace.activo:
                    continue
                w.writerow([u.inmueble.clave, u.clave, base + reverse("leasing:reporte_publico", args=[enlace.token])])
                n += 1
        self.stdout.write(f"{n} enlaces en {o['salida']}.")

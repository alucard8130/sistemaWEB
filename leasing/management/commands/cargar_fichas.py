"""Carga fichas comerciales desde el CSV de ``plantilla_fichas``.

    python manage.py cargar_fichas --empresa 1 --archivo locales_vacios.csv            (simula)
    python manage.py cargar_fichas --empresa 1 --archivo locales_vacios.csv --aplicar
Solo toca los renglones que traen RENTA_PEDIDA; los demás se omiten.
"""
import csv
import re
from decimal import Decimal, InvalidOperation

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from empresas.models import Empresa

from ...models import FichaLocal, Unidad


def _num(txt):
    t = re.sub(r"[\s$,]", "", str(txt or ""))
    if not t:
        return None
    try:
        return Decimal(t)
    except InvalidOperation as exc:
        raise ValueError(f"número inválido: {txt!r}") from exc


class Command(BaseCommand):
    help = "Carga renta pedida, mantenimiento y descripción de los locales."

    def add_arguments(self, p):
        p.add_argument("--empresa", type=int, required=True)
        p.add_argument("--archivo", required=True)
        p.add_argument("--aplicar", action="store_true")

    def handle(self, *a, **o):
        try:
            empresa = Empresa.objects.get(pk=o["empresa"])
            with open(o["archivo"], encoding="utf-8-sig", newline="") as f:
                texto = f.read()
        except (Empresa.DoesNotExist, OSError) as exc:
            raise CommandError(str(exc)) from exc
        delim = ";" if texto[:2048].count(";") > texto[:2048].count(",") else ","
        rd = csv.DictReader(texto.splitlines(), delimiter=delim)
        cols = {(c or "").strip().upper() for c in (rd.fieldnames or [])}
        if not {"INMUEBLE", "LOCAL", "RENTA_PEDIDA"} <= cols:
            raise CommandError("El archivo necesita las columnas INMUEBLE, LOCAL y RENTA_PEDIDA.")
        ok, omitidos, errores = [], 0, []
        with transaction.atomic():
            for n, fila in enumerate(rd, start=2):
                fila = {(k or "").strip().upper(): (v or "").strip() for k, v in fila.items()}
                if not fila.get("RENTA_PEDIDA"):
                    omitidos += 1
                    continue
                try:
                    renta = _num(fila["RENTA_PEDIDA"])
                    mant = _num(fila.get("MANTENIMIENTO_PEDIDO"))
                    u = Unidad.objects.get(empresa=empresa, inmueble__clave=fila["INMUEBLE"], clave=fila["LOCAL"])
                except (ValueError, Unidad.DoesNotExist) as exc:
                    errores.append(f"línea {n} ({fila.get('INMUEBLE')}-{fila.get('LOCAL')}): "
                                   f"{'local no encontrado' if isinstance(exc, Unidad.DoesNotExist) else exc}")
                    continue
                if renta is None or renta < 0 or (mant is not None and mant < 0):
                    errores.append(f"línea {n}: importes inválidos.")
                    continue
                if o["aplicar"]:
                    ficha, _ = FichaLocal.objects.get_or_create(empresa=empresa, unidad=u)
                    ficha.renta_pedida = renta
                    if mant is not None:
                        ficha.mantenimiento_pedido = mant
                    if fila.get("DESCRIPCION"):
                        ficha.descripcion = fila["DESCRIPCION"]
                    ficha.save()
                ok.append((u, renta))
            if errores:
                transaction.set_rollback(True)
        w = self.stdout.write
        for u, renta in ok[:15]:
            w(f"  {u}: renta pedida ${renta:,.2f}")
        if len(ok) > 15:
            w(f"  … {len(ok) - 15} más")
        for e in errores:
            w(self.style.ERROR(f"  ! {e}"))
        if errores:
            raise CommandError(f"Hay {len(errores)} error(es); no se guardó nada. Corrígelos y vuelve a correrlo.")
        w(f"{'APLICADO' if o['aplicar'] else 'SIMULACIÓN'}: {len(ok)} fichas · {omitidos} renglones sin renta pedida omitidos.")

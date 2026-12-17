"""Carga del INPC mensual (INEGI) en el catálogo ``IndiceValor``.

Dos orígenes: la API de indicadores de INEGI (requiere token gratuito) o un CSV ``periodo,valor``.
Los valores de un mismo índice deben ser de UNA sola serie/base: el ajuste divide un mes entre otro.
"""
from __future__ import annotations

import csv
import io
import json
import urllib.error
import urllib.request
from datetime import date
from decimal import Decimal, InvalidOperation

from ..models import IndiceValor

URL_INEGI = (
    "https://www.inegi.org.mx/app/api/indicadores/desarrolladores/jsonxml/INDICATOR/"
    "{indicador}/es/{area}/false/{db}/2.0/{token}?type=json"
)
# Claves candidatas del INPC general mensual (base 2a. quincena de julio 2018 = 100).
INDICADORES_INPC = ("910392",)  # INPC general mensual, serie completa desde 1969 (la 628194 termina en 2024-07)


class ErrorINPC(Exception):
    pass


def _periodo(texto: str) -> date | None:
    """'2021/12' -> 2021-12-01; ignora periodos que no son mensuales."""
    partes = str(texto).strip().split("/")
    if len(partes) != 2 or not (partes[0].isdigit() and partes[1].isdigit()):
        return None
    anio, mes = int(partes[0]), int(partes[1])
    return date(anio, mes, 1) if 1 <= mes <= 12 else None


def parsear_inegi(datos: dict) -> list[tuple[date, Decimal]]:
    if datos.get("ErrorInfo"):
        raise ErrorINPC(f"INEGI respondió con error: {datos['ErrorInfo']}")
    try:
        obs = datos["Series"][0]["OBSERVATIONS"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ErrorINPC("La respuesta de INEGI no trae observaciones.") from exc
    out = {}
    for o in obs:
        p = _periodo(o.get("TIME_PERIOD", ""))
        try:
            v = Decimal(str(o.get("OBS_VALUE", "")).replace(",", ""))
        except InvalidOperation:
            continue
        if p is not None:
            out[p] = v
    return sorted(out.items())


def parsear_csv(texto: str) -> list[tuple[date, Decimal]]:
    """CSV con encabezado ``periodo,valor``; periodo como 2021-12 o 2021/12 o 2021-12-01."""
    out = {}
    for fila in csv.DictReader(io.StringIO(texto)):
        crudo = (fila.get("periodo") or "").strip().replace("/", "-")
        try:
            anio, mes = int(crudo[:4]), int(crudo[5:7])
            out[date(anio, mes, 1)] = Decimal((fila.get("valor") or "").replace(",", "").strip())
        except (ValueError, InvalidOperation) as exc:
            raise ErrorINPC(f"Fila no válida en el CSV: {fila}") from exc
    return sorted(out.items())


def descargar_inegi(token: str, indicador: str | None = None) -> tuple[list[tuple[date, Decimal]], str]:
    """Prueba las claves y bases conocidas del INPC general y devuelve (serie, 'clave/base/área')."""
    claves = [indicador] if indicador else list(INDICADORES_INPC)
    errores: list[str] = []
    for clave in claves:
        for db, area in (("BIE-BISE", "00"), ("BISE", "00"), ("BIE", "0700")):
            url = URL_INEGI.format(indicador=clave, area=area, db=db, token=token)
            try:
                with urllib.request.urlopen(url, timeout=60) as r:  # noqa: S310
                    datos = json.loads(r.read().decode("utf-8"))
                serie = parsear_inegi(datos)
                if serie:
                    return serie, f"{clave}/{db}/{area}"
            except urllib.error.HTTPError as exc:
                cuerpo = exc.read().decode("utf-8", "replace")[:120].replace(token, "***")
                errores.append(f"{clave}/{db}/{area}: HTTP {exc.code} {cuerpo}")
            except (urllib.error.URLError, ValueError, ErrorINPC) as exc:
                errores.append(f"{clave}/{db}/{area}: {str(exc).replace(token, '***')[:120]}")
    raise ErrorINPC("No se pudo leer el INPC de INEGI. Intentos: " + " | ".join(errores))


def huecos(serie: list[tuple[date, Decimal]]) -> list[date]:
    """Meses que faltan entre el primero y el último de la serie."""
    if not serie:
        return []
    presentes = {p for p, _ in serie}
    p, fin, faltan = serie[0][0], serie[-1][0], []
    while p <= fin:
        if p not in presentes:
            faltan.append(p)
        p = date(p.year + (p.month // 12), p.month % 12 + 1, 1)
    return faltan


def guardar(serie, base="2a. quincena jul 2018 = 100", fuente="INEGI") -> tuple[int, int]:
    creados = actualizados = 0
    for periodo, valor in serie:
        _, creado = IndiceValor.objects.update_or_create(
            indice="INPC", periodo=periodo, defaults={"valor": valor, "base": base, "fuente": fuente}
        )
        creados += creado
        actualizados += not creado
    return creados, actualizados

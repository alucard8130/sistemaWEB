"""Cuadre de rentas: calendario de GESAC Leasing contra lo que tiene Oracle.

Entrada: CSV exportado de Oracle con, al menos, folio del contrato, periodo (AAAA-MM o fecha) e importe.
Los nombres de columna se reconocen por alias (ver ``ALIAS``); el importe es la renta base sin IVA.
Salida: una fila por (contrato, periodo) con la diferencia y su tipo.
"""
import csv
import io
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from ..models import PartidaCalendario

ALIAS = {
    "folio": ("folio", "folio_contrato", "contrato", "lease_num", "lease_number", "numero_contrato"),
    "periodo": ("periodo", "mes", "period", "fecha", "fecha_vencimiento", "due_date"),
    "importe": ("importe", "monto", "renta", "amount", "importe_base"),
}
TOLERANCIA = Decimal("0.01")


class CuadreError(ValueError):
    pass


@dataclass
class Diferencia:
    folio: str
    periodo: date
    sistema: Decimal | None
    oracle: Decimal | None
    tipo: str  # DIFERENTE | SOLO_SISTEMA | SOLO_ORACLE

    @property
    def diferencia(self):
        return (self.sistema or Decimal("0")) - (self.oracle or Decimal("0"))


@dataclass
class Resumen:
    comparados: int = 0
    coinciden: int = 0
    diferencias: list = field(default_factory=list)
    contratos_sin_diferencia: int = 0
    contratos_con_diferencia: int = 0

    @property
    def pct_coincidencia(self):
        return (Decimal(self.coinciden) * 100 / self.comparados) if self.comparados else Decimal("0")


def _num(txt):
    t = re.sub(r"[\s$,]", "", str(txt))
    try:
        return Decimal(t)
    except InvalidOperation as exc:
        raise CuadreError(f"Importe inválido: {txt!r}") from exc


def _periodo(txt):
    t = str(txt).strip()
    for fmt in ("%Y-%m", "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%m/%Y", "%d-%b-%Y", "%d-%b-%y"):
        try:
            d = datetime.strptime(t, fmt).date()
            return d.replace(day=1)
        except ValueError:
            continue
    raise CuadreError(f"Periodo no reconocido: {txt!r}")


def leer_oracle(texto: str):
    """Devuelve {(folio, periodo): importe}; suma si Oracle trae varias líneas del mismo mes."""
    muestra = texto[:2048]
    delim = ";" if muestra.count(";") > muestra.count(",") else ","
    rd = csv.DictReader(io.StringIO(texto.lstrip("﻿")), delimiter=delim)
    cols = {(c or "").strip().lower(): c for c in (rd.fieldnames or [])}
    sel = {}
    for k, alias in ALIAS.items():
        hallada = next((cols[a] for a in alias if a in cols), None)
        if hallada is None:
            raise CuadreError(f"Falta la columna de {k} (acepto: {', '.join(alias)}).")
        sel[k] = hallada
    datos = defaultdict(Decimal)
    for n, fila in enumerate(rd, start=2):
        if not (fila.get(sel["folio"]) or "").strip():
            continue
        try:
            datos[(fila[sel["folio"]].strip(), _periodo(fila[sel["periodo"]]))] += _num(fila[sel["importe"]])
        except CuadreError as exc:
            raise CuadreError(f"Línea {n}: {exc}") from exc
    return dict(datos)


def leer_sistema(empresa, folios, desde, hasta):
    qs = (
        PartidaCalendario.objects.de_empresa(empresa)
        .filter(contrato__folio__in=folios, periodo__gte=desde, periodo__lte=hasta,
                termino__concepto__tipo="RENTA")
        .exclude(estado="CANCELADA")
        .select_related("contrato")
    )
    datos = defaultdict(Decimal)
    for p in qs:
        datos[(p.contrato.folio, p.periodo)] += p.monto
    return dict(datos)


def cuadrar(empresa, oracle: dict) -> Resumen:
    if not oracle:
        raise CuadreError("El archivo de Oracle no trae renglones.")
    folios = {f for f, _ in oracle}
    desde = min(p for _, p in oracle)
    hasta = max(p for _, p in oracle)
    sistema = leer_sistema(empresa, folios, desde, hasta)
    res = Resumen()
    con_dif = set()
    for clave in sorted(set(oracle) | set(sistema)):
        s, o = sistema.get(clave), oracle.get(clave)
        res.comparados += 1
        if s is not None and o is not None and abs(s - o) <= TOLERANCIA:
            res.coinciden += 1
            continue
        tipo = "SOLO_ORACLE" if s is None else "SOLO_SISTEMA" if o is None else "DIFERENTE"
        res.diferencias.append(Diferencia(clave[0], clave[1], s, o, tipo))
        con_dif.add(clave[0])
    res.contratos_con_diferencia = len(con_dif)
    res.contratos_sin_diferencia = len(folios - con_dif)
    return res


def diferencias_csv(res: Resumen) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(["FOLIO", "PERIODO", "SISTEMA", "ORACLE", "DIFERENCIA", "TIPO"])
    for d in res.diferencias:
        w.writerow([d.folio, d.periodo.strftime("%Y-%m"),
                    "" if d.sistema is None else f"{d.sistema:.2f}",
                    "" if d.oracle is None else f"{d.oracle:.2f}", f"{d.diferencia:.2f}", d.tipo])
    return buf.getvalue()

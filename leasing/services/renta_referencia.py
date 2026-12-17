"""Renta de referencia de un local a partir de lo que hoy pagan locales comparables. Sin IA.

Se compara renta por m² de contratos de ingreso vigentes del mismo tipo de local: primero los del mismo
inmueble y, si son pocos, los de toda la empresa. Es una referencia para negociar, no un precio fijo.
"""
from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from ..models import ContratoUnidad

D = Decimal
MINIMO_COMPARABLES = 3
ESTADOS = ("ACTIVO", "EN_RENOVACION", "VENCIDO_OCUPADO")
CENT = D("0.01")


def _renta_vigente(version, hoy):
    ts = [t for t in version.terminos.all() if t.concepto.clave == "RENTA" and t.frecuencia == "MENSUAL"]
    if not ts:
        return None
    vig = [t for t in ts if t.fecha_inicio <= hoy and (t.fecha_fin is None or t.fecha_fin >= hoy)]
    return max(vig or ts, key=lambda t: t.fecha_inicio).monto


def _percentil(valores, p):
    v = sorted(valores)
    if len(v) == 1:
        return v[0]
    pos = (len(v) - 1) * p
    i = int(pos)
    frac = D(str(pos - i))
    return v[i] if i + 1 >= len(v) else v[i] + (v[i + 1] - v[i]) * frac


def _q(x):
    return D(x).quantize(CENT, rounding=ROUND_HALF_UP)


def _comparables(empresa, unidad, hoy):
    """Un registro por contrato vigente: renta mensual entre los m² de todos sus locales (solo si son del mismo tipo)."""
    qs = (
        ContratoUnidad.objects.filter(
            empresa=empresa, version__es_vigente=True, version__contrato__rol="INGRESO",
            version__contrato__estado__in=ESTADOS, unidad__tipo=unidad.tipo,
        ).exclude(unidad=unidad).select_related("unidad__inmueble", "version__contrato")
        .prefetch_related("version__terminos__concepto", "version__unidades__unidad")
    )
    vistos, res = set(), []
    for cu in qs:
        v = cu.version
        if v.pk in vistos:
            continue
        vistos.add(v.pk)
        locales = [x.unidad for x in v.unidades.all()]
        if len(locales) != 1 or locales[0].tipo != unidad.tipo:  # contratos multilocal no se prorratean
            continue
        m2 = locales[0].m2_rentables
        renta = _renta_vigente(v, hoy)
        if not m2 or m2 <= 0 or not renta or renta <= 0:
            continue
        res.append({"unidad": locales[0], "inmueble_id": locales[0].inmueble_id, "m2": m2, "renta": renta,
                    "renta_m2": renta / m2})
    return res


def referencia(empresa, unidad, renta_pedida=None, hoy: date | None = None) -> dict:
    """{'ok', 'nivel', 'n', 'mediana_m2', 'sugerida', 'bajo', 'alto', 'comparables', 'vs_pedida_pct', 'aviso'}"""
    hoy = hoy or date.today()
    r = {"ok": False, "aviso": "", "n": 0, "comparables": []}
    if not unidad.m2_rentables or unidad.m2_rentables <= 0:
        r["aviso"] = "El local no tiene m² rentables capturados."
        return r
    todos = _comparables(empresa, unidad, hoy)
    mismo = [c for c in todos if c["inmueble_id"] == unidad.inmueble_id]
    if len(mismo) >= MINIMO_COMPARABLES:
        nivel, usados = "inmueble", mismo
    elif len(todos) >= MINIMO_COMPARABLES:
        nivel, usados = "empresa", todos
    else:
        r["aviso"] = (f"Hay {len(todos)} local(es) comparable(s); se necesitan al menos {MINIMO_COMPARABLES} "
                      "contratos vigentes del mismo tipo para dar una referencia.")
        r["n"] = len(todos)
        return r
    por_m2 = [c["renta_m2"] for c in usados]
    m2 = unidad.m2_rentables
    mediana, p25, p75 = _percentil(por_m2, D("0.5")), _percentil(por_m2, D("0.25")), _percentil(por_m2, D("0.75"))
    r.update(
        ok=True, nivel=nivel, n=len(usados), m2=m2, mediana_m2=_q(mediana), sugerida=_q(mediana * m2),
        bajo=_q(p25 * m2), alto=_q(p75 * m2),
        comparables=sorted(usados, key=lambda c: c["renta_m2"], reverse=True)[:8],
    )
    if renta_pedida:
        r["vs_pedida_pct"] = ((D(renta_pedida) - r["sugerida"]) / r["sugerida"] * 100).quantize(D("0.1"))
    return r

"""Archivo de salida hacia Oracle (cuentas por cobrar).

La facturación y la cobranza se quedan en Oracle: este módulo entrega, mes a mes, las rentas ya
APROBADAS que Oracle debe facturar. Es un CSV plano (una línea por partida) con una llave única
(`REFERENCIA`) para que Oracle no duplique si el archivo se vuelve a cargar.

Las columnas son una propuesta y se ajustan en ``COLUMNAS`` al layout que pida el equipo de Oracle.
Exportar NO cambia el estado de las partidas; cuando Oracle devuelva el folio de factura se guarda
en ``PartidaCalendario.referencia_externa`` y la partida deja de exportarse.
"""
import csv
import io
from datetime import timedelta
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from django.utils import timezone

from ..models import PartidaCalendario, SincronizacionExterna

ROLES_FACTURABLES = ("INGRESO", "SUBARRIENDO")
CENT = Decimal("0.01")

COLUMNAS = [
    "REFERENCIA", "FOLIO_CONTRATO", "CLIENTE_ORACLE", "RFC", "RAZON_SOCIAL", "SUCURSAL_FACTURACION",
    "INMUEBLE", "LOCAL", "CONCEPTO", "PERIODO", "FECHA_VENCIMIENTO", "MONEDA",
    "IMPORTE", "TASA_IVA", "IVA", "TOTAL", "METODO_PAGO", "CLAVE_SAT", "UNIDAD_SAT",
]


@dataclass
class Resultado:
    filas: list = field(default_factory=list)
    advertencias: list = field(default_factory=list)

    @property
    def total(self):
        return sum((Decimal(f["TOTAL"]) for f in self.filas), Decimal("0"))


def _q(x):
    return Decimal(x).quantize(CENT, rounding=ROUND_HALF_UP)


def referencia(partida):
    return f"GL-{partida.empresa_id}-{partida.pk}"


def partidas_a_exportar(empresa, periodo, estados=("APROBADA",)):
    """Partidas de ingreso del mes `periodo` (primer día) todavía no facturadas en Oracle."""
    ini = periodo.replace(day=1)
    fin = (ini.replace(day=28) + timedelta(days=4)).replace(day=1)
    return (
        PartidaCalendario.objects.de_empresa(empresa)
        .filter(periodo__gte=ini, periodo__lt=fin, estado__in=estados,
                contrato__rol__in=ROLES_FACTURABLES, referencia_externa="")
        .select_related("contrato", "termino__concepto")
        .order_by("contrato__folio", "periodo", "pk")
    )


def _cliente(contrato):
    for p in contrato.partes.all():
        if p.rol_parte == "ARRENDATARIO":
            return p.contraparte
    return None


def _unidad(contrato):
    v = next((v for v in contrato.versiones.all() if v.es_vigente), None)
    if v is None:
        return None
    u = next(iter(v.unidades.all()), None)
    return u.unidad if u else None


def construir(empresa, periodo, estados=("APROBADA",)) -> Resultado:
    qs = partidas_a_exportar(empresa, periodo, estados).prefetch_related(
        "contrato__partes__contraparte", "contrato__versiones__unidades__unidad__inmueble"
    )
    res = Resultado()
    for p in qs:
        c = p.contrato
        cli, uni = _cliente(c), _unidad(c)
        folio = c.folio
        if cli is None:
            res.advertencias.append(f"{folio}: sin arrendatario; se exporta sin cliente.")
        elif not cli.oracle_customer_id:
            res.advertencias.append(f"{folio}: el cliente {cli.razon_social} no tiene ID de cliente en Oracle.")
        if cli is not None and cli.rfc in ("XAXX010101000", "XEXX010101000"):
            res.advertencias.append(f"{folio}: RFC genérico ({cli.rfc}).")
        con = p.termino.concepto
        base = _q(p.monto)
        iva = _q(base * con.tasa_iva)
        res.filas.append({
            "REFERENCIA": referencia(p),
            "FOLIO_CONTRATO": folio,
            "CLIENTE_ORACLE": cli.oracle_customer_id if cli else "",
            "RFC": cli.rfc if cli else "",
            "RAZON_SOCIAL": cli.razon_social if cli else "",
            "SUCURSAL_FACTURACION": c.sucursal_facturacion,
            "INMUEBLE": uni.inmueble.clave if uni else "",
            "LOCAL": uni.clave if uni else "",
            "CONCEPTO": con.clave,
            "PERIODO": p.periodo.strftime("%Y-%m"),
            "FECHA_VENCIMIENTO": p.fecha_vencimiento.isoformat(),
            "MONEDA": c.moneda,
            "IMPORTE": f"{base:.2f}",
            "TASA_IVA": f"{con.tasa_iva:.4f}",
            "IVA": f"{iva:.2f}",
            "TOTAL": f"{base + iva:.2f}",
            "METODO_PAGO": p.termino.metodo_pago,
            "CLAVE_SAT": con.clave_sat,
            "UNIDAD_SAT": con.unidad_sat,
        })
    return res


def a_csv(res: Resultado) -> str:
    """CSV listo para Excel/Oracle (se escribe con BOM al guardar: encoding utf-8-sig)."""
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=COLUMNAS, lineterminator="\r\n")
    w.writeheader()
    w.writerows(res.filas)
    return buf.getvalue()


def registrar(empresa, res: Resultado, periodo):
    """Deja constancia en la bitácora de sincronizaciones."""
    return SincronizacionExterna.objects.create(
        empresa=empresa, sistema="ORACLE_EBS", entidad="rentas_ar",
        estado="PARCIAL" if res.advertencias else "OK",
        registros_leidos=len(res.filas), registros_creados=len(res.filas),
        detalle={"periodo": periodo.strftime("%Y-%m"), "total": str(res.total),
                 "advertencias": res.advertencias[:50]},
        terminado_en=timezone.now(),
    )

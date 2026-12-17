"""Carga inicial desde el reporte "rent roll" (.xls) de Oracle.

Solo sirve para sembrar la base de pruebas: la captura real se hace en GESAC Leasing.
Dos pasos: ``analizar`` (no escribe nada, devuelve vista previa con errores y advertencias) y
``cargar`` (escribe todo en una transacción; es idempotente: lo que ya existe se omite o se actualiza).
No se importa el adeudo (la cobranza sigue en Oracle).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from django.db import transaction

from ..models import Contraparte, Contrato, Giro, Inmueble, Unidad
from .calendario import mas_meses
from .contratos import RFC_GENERICO, DatosContrato, guardar_contrato, meses_entre

COLUMNAS = {
    "compania": "Compañía:", "sucursal": "Sucursal", "local": "L o c a l", "cliente_id": "Cliente",
    "cliente": "N o m b r e", "giro": "G i r o d e l L o c a l", "num_locales": "Num. Locales",
    "m2": "Superficie", "renta": "R e n t a", "mantenimiento": "Manto.", "inicio": "F.Inicio",
    "fin": "F.Vigencia", "contrato": "Contrato", "duracion": "Duración", "estado": "Estado",
}
# Fecha en que se bajó el reporte de Oracle (la renta del reporte ya incluye los ajustes anteriores).
FECHA_REPORTE = date(2021, 12, 1)
ESTADOS_RR = {"ACTIVO", "DISPONIBLE", "VENCIDO-OCUPADO", "PROVISORIO", "RETENIDO", "FINALIZADO"}
_SOCIEDAD = re.compile(r"\b(S\.?\s?A\.?|S\.?\s?DE\s?R\.?\s?L|S\.?\s?C\.?|A\.?\s?C\.?|SAPI|SOFOM|S\.?A\.?B)", re.I)


class ArchivoInvalido(Exception):
    pass


@dataclass
class Analisis:
    filas: list[dict] = field(default_factory=list)          # filas válidas (serializables)
    errores: list[str] = field(default_factory=list)          # impiden cargar esa fila
    advertencias: list[str] = field(default_factory=list)     # se cargan, pero conviene revisarlas
    resumen: dict = field(default_factory=dict)

    @property
    def puede_cargar(self) -> bool:
        return bool(self.filas)


def _fecha(celda, libro):
    import xlrd

    if celda.ctype == xlrd.XL_CELL_DATE or (celda.ctype == xlrd.XL_CELL_NUMBER and celda.value > 20000):
        return xlrd.xldate_as_datetime(celda.value, libro.datemode).date()
    return None


def _num(v) -> Decimal | None:
    if v in ("", None):
        return None
    try:
        return Decimal(str(v)).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None


def normalizar_local(codigo: str) -> tuple[str, str]:
    """('TT006-L1' → 'T006-L1', 'TIENDA'); 'CC…' → CENTRO_COMERCIAL. 'TT' era un error de captura."""
    c = re.sub(r"\s+", "", codigo.strip().upper())
    c = re.sub(r"^TT(?=\d)", "T", c)
    if c.startswith("CC"):
        return c, Unidad.Ubicacion.CENTRO_COMERCIAL
    if c.startswith("T"):
        return c, Unidad.Ubicacion.TIENDA
    return c, ""


def leer_xls(contenido: bytes) -> list[dict]:
    """Lee el reporte y devuelve filas crudas (con número de fila de Excel). Descarta encabezado y totales."""
    import xlrd

    try:
        libro = xlrd.open_workbook(file_contents=contenido)
        hoja = libro.sheet_by_index(0)
    except Exception as exc:  # xlrd lanza varios tipos
        raise ArchivoInvalido("No se pudo abrir el archivo. Debe ser el .xls del rent roll.") from exc
    if hoja.nrows < 2:
        raise ArchivoInvalido("El archivo no trae filas.")
    encabezado = [str(c.value).strip() for c in hoja.row(0)]
    idx = {}
    for clave, titulo in COLUMNAS.items():
        if titulo not in encabezado:
            raise ArchivoInvalido(f"Falta la columna «{titulo.strip()}». ¿Es el reporte correcto?")
        idx[clave] = encabezado.index(titulo)
    filas = []
    for r in range(1, hoja.nrows):
        fila = hoja.row(r)
        local = str(fila[idx["local"]].value).strip()
        if not local:      # fila de totales o vacía
            continue
        filas.append({
            "fila": r + 1,
            "compania": str(fila[idx["compania"]].value).strip(),
            "sucursal": str(fila[idx["sucursal"]].value).strip(),
            "local": local,
            "cliente_id": str(int(fila[idx["cliente_id"]].value)) if fila[idx["cliente_id"]].ctype == xlrd.XL_CELL_NUMBER else str(fila[idx["cliente_id"]].value).strip(),
            "cliente": str(fila[idx["cliente"]].value).strip(),
            "giro": str(fila[idx["giro"]].value).strip(),
            "num_locales": fila[idx["num_locales"]].value,
            "m2": fila[idx["m2"]].value,
            "renta": fila[idx["renta"]].value,
            "mantenimiento": fila[idx["mantenimiento"]].value,
            "inicio": _fecha(fila[idx["inicio"]], libro),
            "fin": _fecha(fila[idx["fin"]], libro),
            "contrato": str(int(fila[idx["contrato"]].value)) if fila[idx["contrato"]].ctype == xlrd.XL_CELL_NUMBER else str(fila[idx["contrato"]].value).strip(),
            "duracion": str(fila[idx["duracion"]].value).strip().upper(),
            "estado": str(fila[idx["estado"]].value).strip().upper(),
        })
    return filas


def analizar(crudas: list[dict], empresa, hoy: date | None = None) -> Analisis:
    hoy = hoy or date.today()
    a = Analisis()
    locales_vistos: dict[tuple, int] = {}
    contratos_vistos: dict[str, int] = {}
    existentes = set(Contrato.objects.de_empresa(empresa).values_list("folio", flat=True))
    por_estado: dict[str, int] = {}
    activos_vencidos = 0

    for f in crudas:
        n = f["fila"]
        pref = f"Fila {n} ({f['local']})"
        suc_cod = f["sucursal"].split(" ", 1)[0] if f["sucursal"] else ""
        if not suc_cod or not f["local"]:
            a.errores.append(f"{pref}: sin sucursal o local.")
            continue
        if f["estado"] not in ESTADOS_RR:
            a.errores.append(f"{pref}: estado desconocido «{f['estado']}».")
            continue
        codigo, ubic = normalizar_local(f["local"])
        if codigo != re.sub(r"\s+", "", f["local"].upper()):
            a.advertencias.append(f"{pref}: el código se corrigió a {codigo} (la doble T es un error de captura).")
        es_oficina = codigo.startswith("ED")
        if not ubic and not es_oficina:
            a.advertencias.append(f"{pref}: el código no empieza con T ni CC; ubicación sin definir.")
        m2 = _num(f["m2"]) or Decimal("0")
        clave_local = (suc_cod, codigo)
        if clave_local in locales_vistos:
            a.errores.append(f"{pref}: el local ya aparece en la fila {locales_vistos[clave_local]}.")
            continue
        locales_vistos[clave_local] = n

        fila = {
            "fila": n, "compania": f["compania"], "sucursal_cod": suc_cod,
            "sucursal_nombre": f["sucursal"].split(" ", 1)[1].strip() if " " in f["sucursal"] else f["sucursal"],
            "local": codigo, "ubicacion": ubic, "tipo": "OFICINA" if es_oficina else "LOCAL", "m2": str(m2), "estado_rr": f["estado"],
            "num_locales": int(f["num_locales"] or 1),
        }
        por_estado[f["estado"]] = por_estado.get(f["estado"], 0) + 1

        if f["estado"] == "DISPONIBLE":
            a.filas.append(fila | {"contrato": ""})
            continue

        renta, mant = _num(f["renta"]), _num(f["mantenimiento"]) or Decimal("0")
        if f["inicio"] is None or f["fin"] is None:
            a.errores.append(f"{pref}: sin fechas de vigencia.")
            continue
        if f["fin"] < f["inicio"]:
            a.errores.append(f"{pref}: la vigencia termina antes de empezar.")
            continue
        meses = meses_entre(f["inicio"], f["fin"])
        if meses < 1:
            a.errores.append(f"{pref}: vigencia menor a un mes.")
            continue
        if not f["cliente_id"] or not f["cliente"]:
            a.errores.append(f"{pref}: sin cliente.")
            continue
        if f["duracion"] not in ("ANUAL", "MULTIANUAL"):
            a.errores.append(f"{pref}: duración «{f['duracion']}» no reconocida (ANUAL o MULTIANUAL).")
            continue
        if not f["contrato"]:
            a.errores.append(f"{pref}: sin número de contrato.")
            continue
        if f["contrato"] in contratos_vistos:
            a.errores.append(f"{pref}: el contrato {f['contrato']} ya aparece en la fila {contratos_vistos[f['contrato']]}.")
            continue
        contratos_vistos[f["contrato"]] = n
        if not renta:
            a.advertencias.append(f"{pref}: renta en cero con estado {f['estado']}; revisar.")
        if f["estado"] == "PROVISORIO" and f["fin"] < hoy:
            a.advertencias.append(f"{pref}: provisorio con vigencia ya vencida ({f['fin']:%d/%m/%Y}).")
        if f["estado"] == "ACTIVO" and f["fin"] < hoy:
            activos_vencidos += 1
        a.filas.append(fila | {
            "contrato": f["contrato"], "cliente_id": f["cliente_id"], "cliente": f["cliente"], "giro": f["giro"],
            "renta": str(renta or Decimal("0")), "mantenimiento": str(mant), "inicio": f["inicio"].isoformat(),
            "fin": f["fin"].isoformat(), "meses": meses, "duracion": f["duracion"],
            "existe": f["contrato"] in existentes,
        })

    if activos_vencidos:
        a.advertencias.append(
            f"{activos_vencidos} contratos marcados ACTIVO ya tienen la vigencia terminada a la fecha de hoy "
            "(el reporte es de una fecha anterior); entran en borrador con sus fechas originales."
        )
    cont = [x for x in a.filas if x["contrato"]]
    a.resumen = {
        "leidas": len(crudas), "validas": len(a.filas), "con_error": len(a.errores),
        "contratos_nuevos": sum(1 for x in cont if not x["existe"]), "contratos_existentes": sum(1 for x in cont if x["existe"]),
        "disponibles": sum(1 for x in a.filas if not x["contrato"]),
        "clientes": len({x["cliente_id"] for x in cont}), "sucursales": len({x["sucursal_cod"] for x in a.filas}),
        "por_estado": por_estado,
    }
    return a


def primer_ajuste_posterior(inicio: date, reporte: date) -> date:
    """Primer aniversario (inicio + 12k meses) posterior al mes del reporte."""
    k = 12
    while mas_meses(inicio, k) <= reporte.replace(day=1):
        k += 12
    return mas_meses(inicio, k)


def _tipo_persona(nombre: str) -> str:
    return Contraparte.Tipo.PM if _SOCIEDAD.search(nombre) else Contraparte.Tipo.PF


@transaction.atomic
def cargar(empresa, usuario, filas: list[dict], fecha_reporte: date = FECHA_REPORTE) -> dict:
    """Escribe las filas ya analizadas. Los contratos entran en BORRADOR con la renta vigente como término inicial."""
    r = {"inmuebles": 0, "unidades": 0, "clientes": 0, "giros": 0, "contratos": 0, "omitidos": 0}
    inmuebles: dict[str, Inmueble] = {}
    for f in filas:
        inm = inmuebles.get(f["sucursal_cod"])
        if inm is None:
            inm, creado = Inmueble.objects.get_or_create(
                empresa=empresa, clave=f["sucursal_cod"],
                defaults={"nombre": f["sucursal_nombre"], "entidad_federativa": "Por definir"},
            )
            r["inmuebles"] += creado
            inmuebles[f["sucursal_cod"]] = inm
        estatus = Unidad.Estatus.DISPONIBLE if not f["contrato"] else Unidad.Estatus.RENTADA
        unidad, creada = Unidad.objects.get_or_create(
            empresa=empresa, inmueble=inm, clave=f["local"],
            defaults={"tipo": f.get("tipo", Unidad.Tipo.LOCAL), "ubicacion": f["ubicacion"], "m2_rentables": Decimal(f["m2"]), "estatus": estatus},
        )
        r["unidades"] += creada
        if not f["contrato"]:
            continue
        if Contrato.objects.de_empresa(empresa).filter(folio=f["contrato"]).exists():
            r["omitidos"] += 1
            continue
        cliente, creado = Contraparte.objects.get_or_create(
            empresa=empresa, oracle_customer_id=f["cliente_id"],
            defaults={"tipo": _tipo_persona(f["cliente"]), "razon_social": f["cliente"], "rfc": RFC_GENERICO},
        )
        r["clientes"] += creado
        giro = None
        if f["giro"]:
            giro, creado = Giro.objects.get_or_create(empresa=empresa, nombre=f["giro"])
            r["giros"] += creado
        inicio = date.fromisoformat(f["inicio"])
        guardar_contrato(
            empresa, usuario,
            DatosContrato(
                rol="INGRESO", duracion=f["duracion"], unidad=unidad, cliente=cliente, fecha_firma=inicio,
                periodos_meses=f["meses"], renta=Decimal(f["renta"]), mantenimiento=Decimal(f["mantenimiento"]),
                giro=giro, sucursal_facturacion=f["sucursal_cod"],
                primer_ajuste=primer_ajuste_posterior(inicio, fecha_reporte),
                notas=f"Carga inicial del rent roll. Estado en Oracle: {f['estado_rr']}. Compañía: {f['compania']}.",
            ),
            folio=f["contrato"], verificar_ocupacion=False,
        )
        r["contratos"] += 1
    return r

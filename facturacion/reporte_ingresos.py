"""Reporte unico de ingresos para conciliar contra el estado de cuenta.

Junta en una sola lista (y un solo Excel) lo que hoy se baja por separado:
  - Cobros de cuotas (Pago ligado a factura, sin notas de credito ni saldo a favor)
  - Cobros de otros ingresos (CobroOtrosIngresos, sin notas de credito)
  - Depositos por identificar (Pago sin factura y sin identificar)
Es de solo lectura: no modifica ningun dato.
"""

import io
from collections import OrderedDict
from datetime import date, datetime
from decimal import Decimal

import openpyxl
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import render
from openpyxl.styles import Font, PatternFill

from empresas.models import CuentaBancaria
from gastos.views import _empresa_del_usuario

from .models import FORMAS_PAGO_NO_INGRESO, CobroOtrosIngresos, Pago

TIPO_CUOTA = "Cuota"
TIPO_OTRO = "Otro ingreso"
TIPO_DNI = "Depósito por identificar"


def _parse_fecha(valor):
    try:
        return datetime.strptime(valor, "%Y-%m-%d").date()  # noqa: DTZ007
    except (TypeError, ValueError):
        return None


def _filtros(request):
    hoy = date.today()  # noqa: DTZ011
    fi = _parse_fecha(request.GET.get("fecha_inicio")) or hoy.replace(day=1)
    ff = _parse_fecha(request.GET.get("fecha_fin")) or hoy
    cuenta = request.GET.get("cuenta_bancaria")
    cuenta_id = int(cuenta) if cuenta and cuenta.isdigit() else None
    return fi, ff, cuenta_id


def _unidad(factura):
    if factura.local:
        return factura.local.numero
    if factura.area_comun:
        return factura.area_comun.numero
    locales = list(factura.locales_incluidos.all())
    if locales:
        return "Grupo: " + ", ".join(loc.numero for loc in locales)
    return "-"


def _cuenta_txt(cuenta):
    if not cuenta:
        return "", ""
    return cuenta.get_banco_display(), cuenta.numero_cuenta


def _movimientos(empresa, fi, ff, cuenta_id):
    filas = []

    pagos = (
        Pago.objects.filter(factura__empresa=empresa, fecha_pago__range=[fi, ff])
        .exclude(forma_pago__in=FORMAS_PAGO_NO_INGRESO)
        .select_related("factura", "factura__local", "factura__area_comun", "factura__cliente", "cuenta_bancaria")
        .prefetch_related("factura__locales_incluidos")
    )
    if cuenta_id:
        pagos = pagos.filter(cuenta_bancaria_id=cuenta_id)
    for p in pagos:
        banco, num = _cuenta_txt(p.cuenta_bancaria)
        f = p.factura
        filas.append({
            "fecha": p.fecha_pago, "tipo": TIPO_CUOTA, "unidad": _unidad(f),
            "cliente": f.cliente.nombre if f.cliente else "",
            "concepto": f.get_tipo_cuota_display(), "monto": p.monto,
            "banco": banco, "cuenta": num, "forma": p.get_forma_pago_display(),
            "folio": f.folio, "observaciones": p.observaciones or "",
        })

    cobros = (
        CobroOtrosIngresos.objects.filter(factura__empresa=empresa, fecha_cobro__range=[fi, ff])
        .exclude(forma_cobro__in=FORMAS_PAGO_NO_INGRESO)
        .select_related("factura", "factura__cliente", "factura__tipo_ingreso", "cuenta_bancaria")
    )
    if cuenta_id:
        cobros = cobros.filter(cuenta_bancaria_id=cuenta_id)
    for c in cobros:
        banco, num = _cuenta_txt(c.cuenta_bancaria)
        f = c.factura
        filas.append({
            "fecha": c.fecha_cobro, "tipo": TIPO_OTRO, "unidad": "-",
            "cliente": f.cliente.nombre if f.cliente else "",
            "concepto": f.tipo_ingreso.nombre if f.tipo_ingreso else "", "monto": c.monto,
            "banco": banco, "cuenta": num, "forma": c.get_forma_cobro_display(),
            "folio": f.folio, "observaciones": c.observaciones or "",
        })

    dni = Pago.objects.filter(
        identificado=False, factura__isnull=True, empresa=empresa, fecha_pago__range=[fi, ff]
    ).select_related("cuenta_bancaria")
    if cuenta_id:
        dni = dni.filter(cuenta_bancaria_id=cuenta_id)
    for p in dni:
        banco, num = _cuenta_txt(p.cuenta_bancaria)
        filas.append({
            "fecha": p.fecha_pago, "tipo": TIPO_DNI, "unidad": "-", "cliente": "",
            "concepto": "Pendiente de identificar", "monto": p.monto,
            "banco": banco, "cuenta": num, "forma": p.get_forma_pago_display(),
            "folio": "", "observaciones": p.observaciones or "",
        })

    filas.sort(key=lambda x: (x["fecha"], x["tipo"]))
    return filas


def _totales(filas):
    por_tipo = OrderedDict((t, Decimal("0")) for t in (TIPO_CUOTA, TIPO_OTRO, TIPO_DNI))
    por_cuenta = OrderedDict()
    for r in filas:
        por_tipo[r["tipo"]] += r["monto"]
        clave = f"{r['banco']} {r['cuenta']}".strip() or "Sin cuenta"
        por_cuenta[clave] = por_cuenta.get(clave, Decimal("0")) + r["monto"]
    total = sum(por_tipo.values(), Decimal("0"))
    return por_tipo, por_cuenta, total


@login_required
def reporte_ingresos_unificado(request):
    empresa = _empresa_del_usuario(request)
    fi, ff, cuenta_id = _filtros(request)
    filas = _movimientos(empresa, fi, ff, cuenta_id) if empresa else []
    por_tipo, por_cuenta, total = _totales(filas)
    cuentas = CuentaBancaria.objects.filter(empresa=empresa) if empresa else CuentaBancaria.objects.none()
    return render(request, "facturacion/reporte_ingresos_unificado.html", {
        "filas": filas, "por_tipo": por_tipo.items(), "por_cuenta": por_cuenta.items(),
        "total": total, "cuentas": cuentas, "cuenta_id": cuenta_id,
        "fecha_inicio": fi.strftime("%Y-%m-%d"), "fecha_fin": ff.strftime("%Y-%m-%d"),
    })


@login_required
def exportar_ingresos_unificado_excel(request):
    empresa = _empresa_del_usuario(request)
    fi, ff, cuenta_id = _filtros(request)
    filas = _movimientos(empresa, fi, ff, cuenta_id) if empresa else []
    por_tipo, por_cuenta, total = _totales(filas)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Ingresos"
    ws.append([
        "Fecha", "Tipo", "Local/Área", "Cliente", "Concepto", "Monto", "Banco",
        "Número de Cuenta", "Forma de Cobro", "Folio Factura", "Observaciones",
    ])
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill(start_color="1F4E79", end_color="1F4E79", fill_type="solid")
    for r in filas:
        ws.append([
            r["fecha"].strftime("%d/%m/%Y"), r["tipo"], r["unidad"], r["cliente"], r["concepto"],
            float(r["monto"]), r["banco"], r["cuenta"], r["forma"], r["folio"], r["observaciones"],
        ])
    ws.append(["", "", "", "", "TOTAL:", float(total)])
    for cell in ws[ws.max_row]:
        cell.font = Font(bold=True)
    for col, ancho in zip("ABCDEFGHIJK", [12, 24, 16, 30, 28, 14, 16, 20, 18, 14, 34]):
        ws.column_dimensions[col].width = ancho

    rs = wb.create_sheet("Resumen")
    rs.append(["Periodo", f"{fi.strftime('%d/%m/%Y')} al {ff.strftime('%d/%m/%Y')}"])
    rs.append([])
    rs.append(["Por tipo de ingreso", "Monto"])
    for cell in rs[rs.max_row]:
        cell.font = Font(bold=True)
    for t, m in por_tipo.items():
        rs.append([t, float(m)])
    rs.append([])
    rs.append(["Por cuenta bancaria (compara con tu estado de cuenta)", "Monto"])
    for cell in rs[rs.max_row]:
        cell.font = Font(bold=True)
    for c, m in por_cuenta.items():
        rs.append([c, float(m)])
    rs.append([])
    rs.append(["TOTAL", float(total)])
    rs[rs.max_row][0].font = Font(bold=True)
    rs.column_dimensions["A"].width = 52
    rs.column_dimensions["B"].width = 18

    salida = io.BytesIO()
    wb.save(salida)
    salida.seek(0)
    resp = HttpResponse(
        salida.read(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    resp["Content-Disposition"] = 'attachment; filename="ingresos_conciliacion.xlsx"'
    return resp

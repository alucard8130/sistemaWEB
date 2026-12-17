"""Cálculo del perfil financiero de un condominio con los datos que GESAC ya
tiene (cuotas y otros ingresos facturados y cobrados, pagos de gastos y caja chica) y evaluación de una solicitud.

Todo es de solo lectura sobre las tablas existentes."""
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db.models import Q, Sum
from django.utils import timezone

from facturacion.models import CobroOtrosIngresos, Factura, FacturaOtrosIngresos, Pago
from caja_chica.models import GastoCajaChica, ValeCaja
from gastos.models import PagoGasto

CERO = Decimal("0")
DOS = Decimal("0.01")
# Pagos que no son dinero nuevo: ya se contaron al registrarse el saldo/nota.
FORMAS_PAGO_EXCLUIDAS = ("saldo_a_favor", "nota_credito")


def _d(valor):
    return Decimal(str(valor or 0))


def _q(valor):
    return Decimal(valor).quantize(DOS, rounding=ROUND_HALF_UP)


def pago_mensual(monto, tasa_anual_pct, plazo_meses):
    """Pago mensual de capital + interés (fórmula PMT, tasa nominal anual)."""
    monto = _d(monto)
    n = int(plazo_meses)
    if n <= 0:
        return CERO
    r = _d(tasa_anual_pct) / Decimal("100") / Decimal("12")
    if r == 0:
        return _q(monto / n)
    factor = (Decimal("1") + r) ** n
    return _q(monto * r * factor / (factor - 1))


def calendario(monto, tasa_anual_pct, plazo_meses, iva_pct):
    """Lista de pagos mes a mes: saldo inicial, interés, IVA, capital, pago total, saldo final."""
    monto = _d(monto)
    r = _d(tasa_anual_pct) / Decimal("100") / Decimal("12")
    pago = pago_mensual(monto, tasa_anual_pct, plazo_meses)
    saldo = monto
    filas = []
    for mes in range(1, int(plazo_meses) + 1):
        interes = _q(saldo * r)
        iva = _q(interes * _d(iva_pct) / Decimal("100"))
        capital = _q(pago - interes)
        if mes == int(plazo_meses):  # el último mes liquida el saldo exacto
            capital = saldo
            pago_mes = _q(capital + interes)
        else:
            pago_mes = pago
        filas.append({
            "mes": mes, "saldo_inicial": saldo, "interes": interes, "iva": iva,
            "capital": capital, "pago_total": _q(pago_mes + iva), "saldo_final": _q(saldo - capital),
        })
        saldo = _q(saldo - capital)
    return filas


def perfil_financiero(empresa, hoy=None):
    """Foto financiera de la empresa con sus datos de GESAC (últimos 12 meses)."""
    hoy = hoy or timezone.localdate()
    desde = hoy - timedelta(days=365)

    # --- Facturado: cuotas (Factura) + otros ingresos (FacturaOtrosIngresos) ---
    facturas = Factura.objects.filter(empresa=empresa, activo=True).exclude(estatus="cancelada")
    facturas_oi = FacturaOtrosIngresos.objects.filter(empresa=empresa, activo=True).exclude(estatus="cancelada")
    facturado_cuotas = _d(facturas.filter(fecha_emision__gte=desde).aggregate(t=Sum("monto"))["t"])
    facturado_oi = _d(facturas_oi.filter(fecha_emision__gte=desde).aggregate(t=Sum("monto"))["t"])
    facturado = facturado_cuotas + facturado_oi

    # --- Cobrado: igual que el reporte de flujo de efectivo de GESAC ---
    # Pagos de cuotas (incluye depósitos identificados sin factura, como anticipos
    # o rendimientos, y los depósitos por identificar) + cobros de otros ingresos.
    pagos = (
        Pago.objects.filter(fecha_pago__gte=desde, fecha_pago__lte=hoy)
        .exclude(forma_pago__in=FORMAS_PAGO_EXCLUIDAS)
        .filter(
            Q(factura__empresa=empresa)
            | Q(factura__isnull=True, empresa=empresa)  # identificados o por identificar
        )
    )
    cobrado_cuotas = _d(pagos.aggregate(t=Sum("monto"))["t"])
    cobrado_oi = _d(
        CobroOtrosIngresos.objects.filter(
            factura__empresa=empresa, fecha_cobro__gte=desde, fecha_cobro__lte=hoy)
        .exclude(forma_cobro__in=FORMAS_PAGO_EXCLUIDAS)
        .aggregate(t=Sum("monto"))["t"]
    )
    cobrado = cobrado_cuotas + cobrado_oi

    # --- Gastos: solo lo realmente pagado, como el flujo de efectivo de GESAC ---
    # Pagos de gastos (PagoGasto, no las solicitudes) + gastos y vales de caja chica.
    gastos_pagados = _d(
        PagoGasto.objects.filter(gasto__empresa=empresa, fecha_pago__gte=desde, fecha_pago__lte=hoy)
        .aggregate(t=Sum("monto"))["t"]
    )
    gastos_caja_chica = _d(
        GastoCajaChica.objects.filter(fondeo__empresa=empresa, fecha__gte=desde, fecha__lte=hoy)
        .aggregate(t=Sum("importe"))["t"]
    ) + _d(
        ValeCaja.objects.filter(fondeo__empresa=empresa, fecha__gte=desde, fecha__lte=hoy)
        .aggregate(t=Sum("importe"))["t"]
    )
    gastos = gastos_pagados + gastos_caja_chica

    # --- Cartera vencida: cuotas y otros ingresos pendientes ya vencidos, menos sus abonos ---
    vencidas = facturas.filter(estatus="pendiente", fecha_vencimiento__lt=hoy)
    vencidas_oi = facturas_oi.filter(estatus="pendiente", fecha_vencimiento__lt=hoy)
    vencido_bruto = _d(vencidas.aggregate(t=Sum("monto"))["t"]) + _d(vencidas_oi.aggregate(t=Sum("monto"))["t"])
    abonado_a_vencidas = _d(
        Pago.objects.filter(factura__in=vencidas).aggregate(t=Sum("monto"))["t"]
    ) + _d(
        CobroOtrosIngresos.objects.filter(factura__in=vencidas_oi).aggregate(t=Sum("monto"))["t"]
    )
    cartera_vencida = max(vencido_bruto - abonado_a_vencidas, CERO)

    morosidad_pct = _q(cartera_vencida / facturado * 100) if facturado > 0 else CERO
    cobranza_pct = _q(min(cobrado / facturado * 100, Decimal("999"))) if facturado > 0 else CERO
    flujo_mensual = _q((cobrado - gastos) / Decimal("12"))

    return {
        "desde": desde.isoformat(), "hasta": hoy.isoformat(),
        "facturado_12m": str(_q(facturado)), "cobrado_12m": str(_q(cobrado)),
        "facturado_otros_ingresos_12m": str(_q(facturado_oi)), "cobrado_otros_ingresos_12m": str(_q(cobrado_oi)),
        "gastos_12m": str(_q(gastos)), "gastos_caja_chica_12m": str(_q(gastos_caja_chica)),
        "cartera_vencida": str(_q(cartera_vencida)),
        "morosidad_pct": str(morosidad_pct), "cobranza_pct": str(cobranza_pct),
        "flujo_mensual": str(flujo_mensual),
        "meses_con_datos": _meses_con_datos(empresa, desde),
    }


def _meses_con_datos(empresa, desde):
    fechas = set(Factura.objects.filter(empresa=empresa, fecha_emision__gte=desde).dates("fecha_emision", "month"))
    fechas |= set(FacturaOtrosIngresos.objects.filter(empresa=empresa, fecha_emision__gte=desde).dates("fecha_emision", "month"))
    return len(fechas)


def evaluar(perfil, parametros, monto, plazo_meses, ahorro_mensual, tiene_acta):
    """Regresa el pago mensual, las coberturas, la recomendación y los motivos.

    La recomendación es una propuesta para el prestamista; la decisión final
    siempre la toma una persona."""
    pago = pago_mensual(monto, parametros.tasa_anual, plazo_meses)
    calendario_pagos = calendario(monto, parametros.tasa_anual, plazo_meses, parametros.iva_pct)
    pago_con_iva_max = max((f["pago_total"] for f in calendario_pagos), default=pago)

    ahorro = _d(ahorro_mensual)
    flujo = _d(perfil["flujo_mensual"])
    morosidad = _d(perfil["morosidad_pct"])
    cobrado = _d(perfil["cobrado_12m"])
    minima = _d(parametros.cobertura_minima)

    cob_proyecto = _q(ahorro / pago_con_iva_max) if pago_con_iva_max > 0 else CERO
    cob_total = _q((max(flujo, CERO) + ahorro) / pago_con_iva_max) if pago_con_iva_max > 0 else CERO

    motivos = []
    bloqueos = []
    if plazo_meses > parametros.plazo_max_meses:
        bloqueos.append(f"El plazo pasa del máximo de {parametros.plazo_max_meses} meses.")
    if cob_proyecto < minima:
        motivos.append(f"El proyecto cubre el pago {cob_proyecto}x; se pide al menos {minima}x.")
    if morosidad > _d(parametros.morosidad_maxima_pct):
        motivos.append(f"Morosidad de {morosidad}%; el máximo es {parametros.morosidad_maxima_pct}%.")
    tope = _q(cobrado * _d(parametros.monto_max_pct_ingreso_anual) / 100)
    if _d(monto) > tope:
        motivos.append(f"El monto pasa de {parametros.monto_max_pct_ingreso_anual}% del ingreso cobrado en 12 meses (${tope:,.2f}).")
    if not tiene_acta:
        motivos.append("Falta el acta de asamblea que autoriza el crédito.")
    if perfil.get("meses_con_datos", 0) < 6:
        motivos.append("Hay menos de 6 meses de facturación registrada en GESAC.")

    if bloqueos or cob_total < Decimal("1"):
        if cob_total < Decimal("1"):
            motivos.insert(0, f"Con el flujo actual más el ahorro del proyecto solo se cubre el pago {cob_total}x.")
        recomendacion = "rechazar"
        motivos = bloqueos + motivos
    elif motivos:
        recomendacion = "revisar"
    else:
        recomendacion = "aprobar"

    return {
        "pago_mensual": pago, "pago_con_iva_max": pago_con_iva_max,
        "cobertura_proyecto": cob_proyecto, "cobertura_total": cob_total,
        "recomendacion": recomendacion, "motivos": motivos,
        "calendario": calendario_pagos,
    }

"""Convenios modificatorios y prórrogas: la única forma de cambiar un contrato que ya no está en borrador.

Cada convenio crea una versión nueva del contrato (la anterior queda como histórico) con:
- los importes nuevos desde el mes de la fecha efectiva (lo que no se cambia conserva el importe vigente
  a esa fecha, ya con los ajustes de INPC que le correspondan);
- la vigencia nueva, si es una prórroga;
- el documento firmado del convenio, obligatorio.
Las rentas proyectadas desde la fecha efectiva se cancelan y se vuelven a generar con la versión nueva.
No se permite si ya hay rentas aprobadas o facturadas desde esa fecha: eso es un ajuste retroactivo.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction

from ..models import (
    BitacoraAuditoria,
    Contrato,
    ContratoUnidad,
    ContratoVersion,
    Documento,
    Escalador,
    PartidaCalendario,
    TerminoFinanciero,
)
from .calendario import calcular_montos, generar_calendario_contrato
from .contratos import cambiar_estado

ESTADOS_CON_CONVENIO = ("ACTIVO", "VENCIDO_OCUPADO", "RETENIDO", "PROVISORIO")


@dataclass
class DatosConvenio:
    tipo_evento: str                 # CONVENIO | PRORROGA
    fecha_efectiva: date
    motivo: str
    renta: Decimal | None = None     # None = conserva la vigente a la fecha efectiva
    mantenimiento: Decimal | None = None
    fecha_fin: date | None = None    # None = conserva la vigencia


def monto_vigente_en(termino: TerminoFinanciero, mes: date) -> Decimal:
    """Importe del término en ``mes`` (con ajustes INPC). Si no se puede calcular, avisa."""
    mes = mes.replace(day=1)
    montos, pendientes = calcular_montos(termino, mes)
    exacto = [m for p, m in montos if p == mes]
    if exacto:
        return exacto[0]
    if pendientes:
        raise ValidationError(
            f"No se puede calcular el importe vigente a {mes:%m/%Y}: {pendientes[0]}. "
            "Carga el INPC o captura el importe nuevo."
        )
    return montos[-1][1] if montos else termino.monto


def montos_vigentes(contrato: Contrato, hoy: date | None = None) -> dict[str, Decimal | None]:
    """{'RENTA': monto, 'MANTENIMIENTO': monto} vigentes hoy; None si no se puede calcular."""
    hoy = hoy or date.today()
    v = contrato.version_vigente
    out: dict[str, Decimal | None] = {}
    if v is None:
        return out
    for t in v.terminos.select_related("concepto"):
        if t.frecuencia == "UNICA":
            continue
        try:
            out[t.concepto.clave] = monto_vigente_en(t, hoy)
        except ValidationError:
            out[t.concepto.clave] = None
    return out


def _validar(contrato: Contrato, v: ContratoVersion | None, d: DatosConvenio, archivo, efectiva: date):
    errores: dict[str, str] = {}
    if contrato.tipo != Contrato.Tipo.LOCAL or contrato.estado not in ESTADOS_CON_CONVENIO:
        raise ValidationError("Solo los contratos de local activos, vencidos-ocupados, retenidos o provisorios "
                              "admiten convenio. Un borrador se edita directamente.")
    if v is None:
        raise ValidationError("El contrato no tiene versión vigente.")
    if d.tipo_evento not in (ContratoVersion.TipoEvento.CONVENIO, ContratoVersion.TipoEvento.PRORROGA):
        errores["tipo_evento"] = "Elige convenio o prórroga."
    if not (d.motivo or "").strip():
        errores["motivo"] = "Describe el motivo del convenio."
    if archivo is None:
        errores["archivo"] = "Adjunta el convenio firmado."
    if efectiva < v.fecha_inicio.replace(day=1):
        errores["fecha_efectiva"] = "No puede ser anterior al inicio del contrato."
    nueva_fin = d.fecha_fin or v.fecha_fin
    if nueva_fin and nueva_fin < efectiva:
        errores["fecha_fin"] = "La vigencia no puede terminar antes de la fecha efectiva."
    if d.tipo_evento == ContratoVersion.TipoEvento.PRORROGA:
        if d.fecha_fin is None or (v.fecha_fin and d.fecha_fin <= v.fecha_fin):
            errores["fecha_fin"] = "La prórroga requiere una fecha de fin posterior a la vigente."
    if d.renta is not None and d.renta < 0:
        errores["renta"] = "La renta no puede ser negativa."
    if d.mantenimiento is not None and d.mantenimiento < 0:
        errores["mantenimiento"] = "El mantenimiento no puede ser negativo."
    if d.renta is None and d.mantenimiento is None and d.fecha_fin is None:
        errores["motivo"] = "El convenio no cambia nada: captura una renta, un mantenimiento o una fecha de fin."
    if errores:
        raise ValidationError(errores)
    if PartidaCalendario.objects.filter(contrato=contrato, periodo__gte=efectiva).exclude(
        estado__in=("PROYECTADA", "CANCELADA")
    ).exists():
        raise ValidationError(
            {"fecha_efectiva": "Ya hay rentas aprobadas o facturadas desde esa fecha. Elige una fecha posterior; "
                               "corregir periodos ya aprobados es un ajuste retroactivo."}
        )


@transaction.atomic
def crear_convenio(contrato: Contrato, usuario, d: DatosConvenio, archivo, hoy: date | None = None) -> ContratoVersion:
    hoy = hoy or date.today()
    v = contrato.version_vigente
    efectiva = d.fecha_efectiva.replace(day=1)
    _validar(contrato, v, d, archivo, efectiva)
    nueva_fin = d.fecha_fin or v.fecha_fin

    # Importes nuevos (se calculan antes de tocar nada)
    terminos = [t for t in v.terminos.select_related("concepto").prefetch_related("escaladores")
                if t.frecuencia != "UNICA"]
    montos = {}
    for t in terminos:
        clave = t.concepto.clave
        if clave == "RENTA" and d.renta is not None:
            montos[t.pk] = d.renta
        elif clave == "MANTENIMIENTO" and d.mantenimiento is not None:
            montos[t.pk] = d.mantenimiento
        else:
            montos[t.pk] = monto_vigente_en(t, efectiva)
    antes = {}
    for t in terminos:
        try:
            antes[t.concepto.clave] = str(monto_vigente_en(t, efectiva))
        except ValidationError:
            antes[t.concepto.clave] = None

    # Versión nueva
    ultimo = contrato.versiones.order_by("-numero").first().numero
    nv = ContratoVersion(
        empresa=contrato.empresa, contrato=contrato, numero=ultimo + 1, tipo_evento=d.tipo_evento,
        fecha_efectiva=efectiva, fecha_firma=v.fecha_firma, fecha_inicio=v.fecha_inicio, fecha_fin=nueva_fin,
        tipo_vigencia=v.tipo_vigencia, subarriendo_permitido=v.subarriendo_permitido,
        anticipo_rentas_meses=v.anticipo_rentas_meses, fecha_inicio_renta=v.fecha_inicio_renta, giro=v.giro,
        tipo_pago=v.tipo_pago, plazo_apertura_dias=v.plazo_apertura_dias,
        tasa_moratoria_mensual_pct=v.tasa_moratoria_mensual_pct, motivo=d.motivo.strip()[:255],
    )
    nv.full_clean()
    nv.save()
    nv.marcar_vigente()
    for cu in v.unidades.all():
        ContratoUnidad.objects.create(empresa=contrato.empresa, version=nv, unidad=cu.unidad,
                                      m2_asignados=cu.m2_asignados)
    for t in terminos:
        nt = TerminoFinanciero.objects.create(
            empresa=contrato.empresa, version=nv, concepto=t.concepto, monto=montos[t.pk],
            frecuencia=t.frecuencia, dia_vencimiento=t.dia_vencimiento, fecha_inicio=efectiva,
            fecha_fin=nueva_fin if t.fecha_fin else None, metodo_pago=t.metodo_pago,
        )
        for e in t.escaladores.all():
            Escalador.objects.create(
                empresa=contrato.empresa, termino=nt, tipo=e.tipo, periodicidad_meses=e.periodicidad_meses,
                aplicar_desde=e.aplicar_desde, rezago_meses=e.rezago_meses, porcentaje_fijo=e.porcentaje_fijo,
                piso_pct=e.piso_pct, tope_pct=e.tope_pct,
            )
        # El término anterior ya no rige desde la fecha efectiva
        if t.fecha_fin is None or t.fecha_fin >= efectiva:
            t.fecha_fin = efectiva - timedelta(days=1)
            t.save(update_fields=["fecha_fin", "actualizado_en"])
    PartidaCalendario.objects.filter(
        contrato=contrato, estado=PartidaCalendario.Estado.PROYECTADA, periodo__gte=efectiva
    ).update(estado=PartidaCalendario.Estado.CANCELADA)

    doc = Documento.objects.create(
        empresa=contrato.empresa, contrato=contrato, version=nv, categoria=Documento.Categoria.CONVENIO,
        titulo=f"{nv.get_tipo_evento_display()} v{nv.numero}", archivo=archivo, firmado=True, subido_por=usuario,
    )
    # Una prórroga que alcanza el presente saca al contrato de vencido-ocupado
    if contrato.estado == Contrato.Estado.VENCIDO_OCUPADO and nueva_fin and nueva_fin >= hoy:
        cambiar_estado(contrato, Contrato.Estado.ACTIVO, usuario, motivo=f"Prórroga (versión {nv.numero})")
    calendario = generar_calendario_contrato(contrato, usuario=usuario, hoy=hoy)
    BitacoraAuditoria.objects.create(
        empresa=contrato.empresa, usuario=usuario, accion="CREAR_CONVENIO", entidad="Contrato",
        entidad_id=str(contrato.pk),
        valor_anterior={"version": v.numero, "fin": v.fecha_fin.isoformat() if v.fecha_fin else None,
                        "importes": antes},
        valor_nuevo={"version": nv.numero, "tipo": nv.tipo_evento, "efectiva": efectiva.isoformat(),
                     "fin": nueva_fin.isoformat() if nueva_fin else None,
                     "importes": {t.concepto.clave: str(montos[t.pk]) for t in terminos},
                     "documento": doc.pk, "partidas_nuevas": calendario["creadas"],
                     "pendientes": calendario["pendientes"]},
        motivo=nv.motivo,
    )
    return nv

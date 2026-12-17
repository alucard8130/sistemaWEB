"""Lógica de comercialización: disponibilidad, oportunidades, conversión a contrato e indicadores."""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from ..models import (
    Actividad,
    BitacoraAuditoria,
    Contraparte,
    Contrato,
    ContratoUnidad,
    FichaLocal,
    Oportunidad,
    Unidad,
)
from .contratos import DatosContrato, guardar_contrato
from .calendario import mas_meses

ROLES_INGRESO = ("INGRESO", "SUBARRIENDO")
ESTADOS_OCUPAN = ("ACTIVO", "EN_RENOVACION", "VENCIDO_OCUPADO", "RETENIDO", "PROVISORIO")
RFC_GENERICO = "XAXX010101000"
CENT = Decimal("0.01")


# --------------------------------------------------------------------------
# Disponibilidad
# --------------------------------------------------------------------------
def _ocupacion(empresa):
    """{unidad_id: (contrato, version)} de los contratos de ingreso que hoy ocupan cada local."""
    r = {}
    qs = (
        ContratoUnidad.objects.filter(
            empresa=empresa, version__es_vigente=True,
            version__contrato__rol__in=ROLES_INGRESO, version__contrato__estado__in=ESTADOS_OCUPAN,
        ).select_related("version__contrato")
    )
    for cu in qs:
        r[cu.unidad_id] = (cu.version.contrato, cu.version)
    return r


def _vacio_desde(empresa, unidad_ids):
    """Fecha en que quedó libre cada local: fin o cancelación del último contrato terminado."""
    ult = {}
    qs = ContratoUnidad.objects.filter(
        empresa=empresa, unidad_id__in=unidad_ids, version__es_vigente=True,
        version__contrato__rol__in=ROLES_INGRESO, version__contrato__estado="TERMINADO",
    ).select_related("version__contrato")
    for cu in qs:
        f = cu.version.contrato.fecha_cancelacion or cu.version.fecha_fin
        if f and (cu.unidad_id not in ult or f > ult[cu.unidad_id]):
            ult[cu.unidad_id] = f
    return ult


def ultima_renta(empresa, unidad_ids):
    """{unidad_id: renta mensual que pagaba el último inquilino (contrato terminado más reciente)}."""
    ult = {}
    qs = ContratoUnidad.objects.filter(
        empresa=empresa, unidad_id__in=unidad_ids, version__es_vigente=True,
        version__contrato__rol__in=ROLES_INGRESO, version__contrato__estado="TERMINADO",
    ).select_related("version__contrato").prefetch_related("version__terminos__concepto")
    for cu in qs:
        c, v = cu.version.contrato, cu.version
        f = c.fecha_cancelacion or v.fecha_fin
        monto = next((t.monto for t in v.terminos.all() if t.concepto.clave == "RENTA"), None)
        if monto is not None and (cu.unidad_id not in ult or (f and f > ult[cu.unidad_id][0])):
            ult[cu.unidad_id] = (f, monto)
    return {k: v[1] for k, v in ult.items()}


def disponibilidad(empresa, hoy=None, dias=180):
    """Locales por ocupar: vacíos, que vencen en ≤90 días, en 91..`dias` días, y vencidos-ocupados."""
    hoy = hoy or date.today()
    unidades = list(
        Unidad.objects.de_empresa(empresa).exclude(tipo="ESTACIONAMIENTO").exclude(estatus="MANTENIMIENTO")
        .select_related("inmueble", "ficha").order_by("inmueble__clave", "clave")
    )
    ocup = _ocupacion(empresa)
    abiertas = defaultdict(int)
    for o in Oportunidad.objects.de_empresa(empresa).filter(etapa__in=Oportunidad.ABIERTAS):
        abiertas[o.unidad_id] += 1
    libres = [u.pk for u in unidades if u.pk not in ocup]
    desde = _vacio_desde(empresa, libres)

    res = {"vacios": [], "vencen_90": [], "vencen_180": [], "vencidos_ocupados": [], "total_unidades": len(unidades)}
    for u in unidades:
        ficha = getattr(u, "ficha", None)
        item = {
            "unidad": u, "ficha": ficha, "oportunidades": abiertas.get(u.pk, 0),
            "renta_pedida": ficha.renta_pedida if ficha else None,
        }
        if u.pk not in ocup:
            vd = desde.get(u.pk) or (ficha.disponible_desde if ficha else None)
            item.update(contrato=None, fecha_fin=None, vacio_desde=vd, dias=(hoy - vd).days if vd else None)
            res["vacios"].append(item)
            continue
        c, v = ocup[u.pk]
        item.update(contrato=c, version=v, fecha_fin=v.fecha_fin, vacio_desde=None)
        if c.estado == "VENCIDO_OCUPADO" or (v.fecha_fin and v.fecha_fin < hoy):
            item["dias"] = (hoy - v.fecha_fin).days if v.fecha_fin else None
            res["vencidos_ocupados"].append(item)
        elif v.fecha_fin and v.fecha_fin <= hoy + timedelta(days=90):
            item["dias"] = (v.fecha_fin - hoy).days
            res["vencen_90"].append(item)
        elif v.fecha_fin and v.fecha_fin <= hoy + timedelta(days=dias):
            item["dias"] = (v.fecha_fin - hoy).days
            res["vencen_180"].append(item)
    res["vencen_90"].sort(key=lambda i: i["fecha_fin"])
    res["vencen_180"].sort(key=lambda i: i["fecha_fin"])
    return res


# --------------------------------------------------------------------------
# Oportunidades
# --------------------------------------------------------------------------
def _bitacora(empresa, usuario, accion, op, anterior=None, nuevo=None, motivo=""):
    BitacoraAuditoria.objects.create(
        empresa=empresa, usuario=usuario, accion=accion, entidad="Oportunidad", entidad_id=str(op.pk),
        valor_anterior=anterior, valor_nuevo=nuevo, motivo=motivo,
    )


def registrar_actividad(op, usuario, tipo, texto="", fecha=None):
    return Actividad.objects.create(
        empresa=op.empresa, oportunidad=op, tipo=tipo, texto=texto, usuario=usuario, fecha=fecha or timezone.now()
    )


@transaction.atomic
def crear_oportunidad(empresa, usuario, unidad, prospecto=None, tipo="NUEVA", contrato_origen=None,
                      responsable=None, etapa=None):
    if unidad.empresa_id != empresa.pk:
        raise ValidationError("El local no pertenece a la empresa.")
    if tipo == "NUEVA":
        if prospecto is None:
            raise ValidationError({"prospecto": "Indica el prospecto."})
        if Oportunidad.objects.filter(
            empresa=empresa, tipo="NUEVA", unidad=unidad, prospecto=prospecto, etapa__in=Oportunidad.ABIERTAS
        ).exists():
            raise ValidationError("Ya hay una oportunidad abierta de este prospecto para ese local.")
    else:
        if contrato_origen is None:
            raise ValidationError({"contrato_origen": "La renovación requiere el contrato que se renueva."})
        if Oportunidad.objects.filter(
            empresa=empresa, tipo="RENOVACION", contrato_origen=contrato_origen, etapa__in=Oportunidad.ABIERTAS
        ).exists():
            raise ValidationError("Ese contrato ya tiene una renovación en seguimiento.")
    ficha = FichaLocal.objects.filter(unidad=unidad).first()
    op = Oportunidad(
        empresa=empresa, tipo=tipo, unidad=unidad, prospecto=prospecto, contrato_origen=contrato_origen,
        responsable=responsable or usuario,
        etapa=etapa or ("PROPUESTA" if tipo == "RENOVACION" else "PROSPECTO"),
        renta_pedida=ficha.renta_pedida if ficha else None,
        mantenimiento_propuesto=ficha.mantenimiento_pedido if ficha else Decimal("0"),
    )
    if tipo == "NUEVA":
        op.vacio_desde = _vacio_desde(empresa, [unidad.pk]).get(unidad.pk) or (ficha.disponible_desde if ficha else None)
        op.giro = prospecto.giro
    else:
        v = contrato_origen.version_vigente
        from .convenios import montos_vigentes  # evita ciclo de importación

        op.renta_actual = (montos_vigentes(contrato_origen, timezone.localdate()) or {}).get("RENTA")
        op.giro = v.giro if v else None
        op.periodos_meses = 12
        op.duracion = contrato_origen.duracion
    op.full_clean(exclude=["renta_pedida", "renta_actual", "renta_propuesta", "giro"])
    op.save()
    registrar_actividad(op, usuario, "ETAPA", f"Oportunidad abierta en {op.get_etapa_display()}.")
    _bitacora(empresa, usuario, "CREAR_OPORTUNIDAD", op, nuevo={"tipo": tipo, "unidad": str(unidad)})
    return op


@transaction.atomic
def mover_etapa(op, etapa, usuario, motivo=""):
    if not op.abierta:
        raise ValidationError("La oportunidad ya está cerrada.")
    if etapa not in Oportunidad.ABIERTAS + ("PERDIDA",):
        raise ValidationError("Una oportunidad se marca como ganada al activarse su contrato.")
    if etapa == op.etapa:
        return op
    if etapa == "PERDIDA":
        if not motivo.strip():
            raise ValidationError({"motivo": "Indica por qué se perdió."})
        op.motivo_perdida = motivo.strip()
        op.fecha_cierre = timezone.localdate()
    if etapa == "FIRMA" and op.contrato_id is None and op.tipo == "NUEVA":
        # Puede pasarse a mano (p. ej. contrato en papel), pero normalmente lo hace "crear contrato".
        pass
    anterior = op.etapa
    op.etapa = etapa
    op.etapa_desde = timezone.now()
    op.save()
    registrar_actividad(op, usuario, "ETAPA", f"{Oportunidad.Etapa(anterior).label} → {Oportunidad.Etapa(etapa).label}"
                        + (f". {motivo.strip()}" if motivo.strip() else ""))
    _bitacora(op.empresa, usuario, "ETAPA_OPORTUNIDAD", op, {"etapa": anterior}, {"etapa": etapa}, motivo)
    return op


# --------------------------------------------------------------------------
# De oportunidad a contrato en borrador
# --------------------------------------------------------------------------
def _cliente_de(prospecto) -> Contraparte:
    empresa = prospecto.empresa
    rfc = (prospecto.rfc or "").strip().upper()
    nombre = (prospecto.razon_social or prospecto.nombre_comercial).strip()
    if rfc and rfc != RFC_GENERICO:
        c = Contraparte.objects.filter(empresa=empresa, rfc=rfc).first()
        if c:
            return c
        return Contraparte.objects.create(
            empresa=empresa, tipo="PF" if len(rfc) == 13 else "PM", razon_social=nombre, rfc=rfc,
            email=prospecto.email, telefono=prospecto.telefono, representante_legal=prospecto.contacto,
        )
    c = Contraparte.objects.filter(empresa=empresa, rfc=RFC_GENERICO, razon_social__iexact=nombre).first()
    return c or Contraparte.objects.create(
        empresa=empresa, tipo="PM", razon_social=nombre, rfc=RFC_GENERICO,
        email=prospecto.email, telefono=prospecto.telefono, representante_legal=prospecto.contacto,
    )


@transaction.atomic
def convertir_a_contrato(op, usuario):
    """Crea el contrato en BORRADOR de una oportunidad de local vacío, sin recapturar datos."""
    if op.tipo != "NUEVA":
        raise ValidationError("Esta oportunidad es una renovación; usa «crear renovación».")
    if not op.abierta:
        raise ValidationError("La oportunidad ya está cerrada.")
    if op.contrato_id:
        raise ValidationError(f"Ya tiene el contrato {op.contrato.folio}.")
    if op.etapa not in ("NEGOCIACION", "FIRMA"):
        raise ValidationError("Pasa la oportunidad a Negociación antes de crear el contrato.")
    faltan = {}
    if op.renta_propuesta is None:
        faltan["renta_propuesta"] = "Captura la renta propuesta."
    if op.fecha_firma_estimada is None:
        faltan["fecha_firma_estimada"] = "Captura la fecha de firma estimada."
    if faltan:
        raise ValidationError(faltan)
    d = DatosContrato(
        rol="INGRESO", duracion=op.duracion, unidad=op.unidad, cliente=_cliente_de(op.prospecto),
        fecha_firma=op.fecha_firma_estimada, periodos_meses=op.periodos_meses, renta=op.renta_propuesta,
        mantenimiento=op.mantenimiento_propuesto or Decimal("0"), giro=op.giro or op.prospecto.giro,
        notas=f"Origen: oportunidad #{op.pk} ({op.prospecto.nombre_comercial}).",
    )
    contrato = guardar_contrato(op.empresa, usuario, d)
    op.contrato = contrato
    op.save(update_fields=["contrato", "actualizado_en"])
    if op.etapa != "FIRMA":
        mover_etapa(op, "FIRMA", usuario, f"Contrato {contrato.folio} en borrador.")
    registrar_actividad(op, usuario, "NOTA", f"Contrato {contrato.folio} creado en borrador.")
    _bitacora(op.empresa, usuario, "CONVERTIR_OPORTUNIDAD", op, nuevo={"contrato": contrato.folio})
    return contrato


@transaction.atomic
def convertir_renovacion(op, usuario, hoy=None):
    """Crea la renovación en BORRADOR con la renta propuesta (por omisión, la renta ya ajustada)."""
    from ..forms import datos_desde_contrato_borrador  # evita ciclo de importación
    from .contratos import copiar_contrato

    if op.tipo != "RENOVACION":
        raise ValidationError("Esta oportunidad es de un local vacío; usa «crear contrato».")
    if not op.abierta:
        raise ValidationError("La oportunidad ya está cerrada.")
    if op.contrato_id:
        raise ValidationError(f"Ya tiene el contrato {op.contrato.folio}.")
    if op.renta_propuesta is None:
        raise ValidationError({"renta_propuesta": "Captura la renta propuesta."})
    nuevo = copiar_contrato(op.contrato_origen, "RENOVACION", usuario, hoy)
    d = datos_desde_contrato_borrador(nuevo)
    d.renta = op.renta_propuesta
    d.mantenimiento = op.mantenimiento_propuesto or d.mantenimiento
    d.periodos_meses = op.periodos_meses
    d.duracion = op.duracion
    d.giro = op.giro or d.giro
    nuevo = guardar_contrato(op.empresa, usuario, d, contrato=nuevo)
    op.contrato = nuevo
    op.save(update_fields=["contrato", "actualizado_en"])
    if op.etapa != "FIRMA":
        mover_etapa(op, "FIRMA", usuario, f"Renovación {nuevo.folio} en borrador.")
    _bitacora(op.empresa, usuario, "CONVERTIR_OPORTUNIDAD", op, nuevo={"contrato": nuevo.folio})
    return nuevo


def cerrar_por_contrato(contrato, usuario=None):
    """Al activarse el contrato, la oportunidad que lo originó queda ganada."""
    ops = Oportunidad.objects.filter(contrato=contrato, etapa__in=Oportunidad.ABIERTAS)
    for op in ops:
        v = contrato.version_vigente
        op.etapa = "GANADA"
        op.etapa_desde = timezone.now()
        op.fecha_cierre = (v.fecha_firma or v.fecha_inicio) if v else timezone.localdate()
        op.save()
        registrar_actividad(op, usuario, "ETAPA", f"Ganada: contrato {contrato.folio} activado.")
    return ops.count()


# --------------------------------------------------------------------------
# Renovaciones
# --------------------------------------------------------------------------
def renovaciones(empresa, hoy=None, dias=180):
    """Contratos que vencen en `dias` (o ya vencidos-ocupados) con su seguimiento, si lo hay."""
    hoy = hoy or date.today()
    from ..models import ContratoVersion

    vs = (
        ContratoVersion.objects.filter(empresa=empresa, es_vigente=True, contrato__rol__in=ROLES_INGRESO)
        .filter(contrato__estado__in=("ACTIVO", "EN_RENOVACION", "VENCIDO_OCUPADO"))
        .filter(fecha_fin__isnull=False, fecha_fin__lte=hoy + timedelta(days=dias))
        .select_related("contrato").prefetch_related("unidades__unidad__inmueble").order_by("fecha_fin")
    )
    ops = {
        o.contrato_origen_id: o
        for o in Oportunidad.objects.filter(empresa=empresa, tipo="RENOVACION", etapa__in=Oportunidad.ABIERTAS + ("GANADA",))
        .select_related("contrato")
    }
    filas = []
    for v in vs:
        cu = next(iter(v.unidades.all()), None)
        filas.append({
            "contrato": v.contrato, "version": v, "unidad": cu.unidad if cu else None, "fecha_fin": v.fecha_fin,
            "dias": (v.fecha_fin - hoy).days, "oportunidad": ops.get(v.contrato_id),
        })
    return filas


# --------------------------------------------------------------------------
# Indicadores
# --------------------------------------------------------------------------
def _prom(valores):
    valores = [v for v in valores if v is not None]
    return (sum(valores) / len(valores)) if valores else None


def indicadores(empresa, hoy=None, desde=None):
    hoy = hoy or date.today()
    desde = desde or mas_meses(hoy.replace(day=1), -12)
    disp = disponibilidad(empresa, hoy)
    # Vacancia actual por inmueble
    por_inm = {}
    for u in Unidad.objects.de_empresa(empresa).exclude(tipo="ESTACIONAMIENTO").exclude(estatus="MANTENIMIENTO").select_related("inmueble"):
        r = por_inm.setdefault(u.inmueble_id, {"inmueble": u.inmueble, "unidades": 0, "vacias": 0, "m2": Decimal("0"), "m2_vacios": Decimal("0")})
        r["unidades"] += 1
        r["m2"] += u.m2_rentables or 0
    for i in disp["vacios"]:
        r = por_inm[i["unidad"].inmueble_id]
        r["vacias"] += 1
        r["m2_vacios"] += i["unidad"].m2_rentables or 0
    for r in por_inm.values():
        r["pct"] = (Decimal(r["vacias"]) * 100 / r["unidades"]).quantize(Decimal("0.1")) if r["unidades"] else Decimal("0")
    total_u = sum(r["unidades"] for r in por_inm.values())
    total_v = sum(r["vacias"] for r in por_inm.values())

    ops = Oportunidad.objects.filter(empresa=empresa, creado_en__date__gte=desde)
    ganadas = list(ops.filter(etapa="GANADA", tipo="NUEVA"))
    perdidas = ops.filter(etapa="PERDIDA").count()
    todas_ganadas = ops.filter(etapa="GANADA").count()
    ciclo = _prom([(o.fecha_cierre - o.creado_en.date()).days for o in ganadas if o.fecha_cierre])
    vacancia = _prom([(o.fecha_cierre - o.vacio_desde).days for o in ganadas if o.fecha_cierre and o.vacio_desde])
    con_pedida = [o for o in ganadas if o.renta_pedida and o.renta_propuesta]
    pedida = sum((o.renta_pedida for o in con_pedida), Decimal("0"))
    cerrada = sum((o.renta_propuesta for o in con_pedida), Decimal("0"))
    embudo = {e: 0 for e in Oportunidad.ABIERTAS}
    for o in Oportunidad.objects.filter(empresa=empresa, etapa__in=Oportunidad.ABIERTAS):
        embudo[o.etapa] += 1
    return {
        "desde": desde,
        "vacancia": {"inmuebles": sorted(por_inm.values(), key=lambda r: -r["pct"]), "unidades": total_u, "vacias": total_v,
                     "pct": (Decimal(total_v) * 100 / total_u).quantize(Decimal("0.1")) if total_u else Decimal("0")},
        "ciclo_dias": round(ciclo) if ciclo is not None else None,
        "dias_vacancia_prom": round(vacancia) if vacancia is not None else None,
        "ganadas": todas_ganadas, "perdidas": perdidas,
        "conversion_pct": (Decimal(todas_ganadas) * 100 / (todas_ganadas + perdidas)).quantize(Decimal("0.1"))
        if (todas_ganadas + perdidas) else None,
        "renta_pedida": pedida, "renta_cerrada": cerrada,
        "cerrada_vs_pedida_pct": (cerrada * 100 / pedida).quantize(Decimal("0.1")) if pedida else None,
        "embudo": embudo,
    }

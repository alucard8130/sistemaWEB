"""Captura, copia, renovación y cancelación de contratos de locales (arrendamiento / subarrendamiento).

Sustituye la pantalla única de Locales Comerciales de Property Manager. Reglas tomadas del
diseño funcional (MD.050) y de los machotes de contrato:

- Folio automático: prefijo del tipo (01 maestro, 02 arrendamiento, 03 subarrendamiento) + 6 dígitos.
- Vigencia = firma + N meses; la fecha de fin es el día anterior al aniversario.
- La renta se causa desde ``fecha_inicio_renta`` (después del plazo de gracia) y el primer mes se
  cobra completo (cláusula cuarta del machote; confirmar con el asesor legal).
- Duración MULTIANUAL: ajuste anual por INPC (100 % de la inflación de los 12 meses anteriores)
  a partir del mes 13, a renta y mantenimiento. ANUAL: importes fijos, sin escalador.
- Un contrato solo se edita en BORRADOR. Después, los cambios son un convenio (nueva versión).
- La facturación y la contabilidad siguen en Oracle: aquí solo se captura y se calcula la renta esperada.
"""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.core.exceptions import ValidationError
from django.db import transaction

from ..models import (
    BitacoraAuditoria,
    ConceptoCobro,
    ConfiguracionArrendamiento,
    Contraparte,
    Contrato,
    ContratoParte,
    ContratoUnidad,
    ContratoVersion,
    Escalador,
    PartidaCalendario,
    RelacionMaestroSub,
    TerminoFinanciero,
)
from .calendario import generar_calendario_contrato, mas_meses

CENTAVOS = Decimal("0.01")
PREFIJO_FOLIO = {
    Contrato.Rol.EGRESO: "01",
    Contrato.Rol.INGRESO: "02",
    Contrato.Rol.SUBARRIENDO: "03",
}
RFC_GENERICO = "XAXX010101000"


# --------------------------------------------------------------------------
# Cálculos puros
# --------------------------------------------------------------------------
def sumar_meses(d: date, n: int) -> date:
    """Suma n meses conservando el día (ajusta a fin de mes si no existe)."""
    m = d.month - 1 + n
    anio, mes = d.year + m // 12, m % 12 + 1
    return date(anio, mes, min(d.day, calendar.monthrange(anio, mes)[1]))


def fecha_fin_vigencia(inicio: date, meses: int) -> date:
    """Día anterior al aniversario: 2020-11-01 + 12 meses -> 2021-10-31."""
    return sumar_meses(inicio, meses) - timedelta(days=1)


def meses_entre(inicio: date, fin: date) -> int:
    """Meses de la vigencia: 2020-11-01..2021-10-31 -> 12; 2020-11-15..2021-11-14 -> 12."""
    e = fin + timedelta(days=1)
    return (e.year - inicio.year) * 12 + (e.month - inicio.month)


def duracion_texto(inicio: date, fin: date) -> str:
    """'X meses' / '1 año' / 'X años y X meses' (formato del contrato impreso)."""
    meses = meses_entre(inicio, fin)
    anios, resto = divmod(meses, 12)
    if anios == 0:
        return f"{resto} {'mes' if resto == 1 else 'meses'}"
    a = f"{anios} {'año' if anios == 1 else 'años'}"
    if resto == 0:
        return a
    return f"{a} y {resto} {'mes' if resto == 1 else 'meses'}"


def totales(renta: Decimal, mantenimiento: Decimal, tasa_iva: Decimal = Decimal("0.16")) -> dict:
    """Subtotal, IVA y total mensual (renta + mantenimiento), a centavos."""
    sub = (Decimal(renta) + Decimal(mantenimiento)).quantize(CENTAVOS, rounding=ROUND_HALF_UP)
    iva = (sub * Decimal(tasa_iva)).quantize(CENTAVOS, rounding=ROUND_HALF_UP)
    return {"subtotal": sub, "iva": iva, "total": sub + iva}


# --------------------------------------------------------------------------
# Folios
# --------------------------------------------------------------------------
def siguiente_folio(empresa, rol: str) -> str:
    """Folio consecutivo por empresa y tipo, a salvo de capturas simultáneas."""
    prefijo = PREFIJO_FOLIO[rol]
    with transaction.atomic():
        cfg, _ = ConfiguracionArrendamiento.objects.get_or_create(empresa=empresa)
        ConfiguracionArrendamiento.objects.select_for_update().get(pk=cfg.pk)  # candado
        folios = Contrato.objects.de_empresa(empresa).filter(
            folio__startswith=prefijo, folio__regex=r"^\d{8}$"
        ).values_list("folio", flat=True)
        ultimo = max((int(f[2:]) for f in folios), default=0)
        return f"{prefijo}{ultimo + 1:06d}"


def folio_base(folio: str) -> str:
    return folio.split("-")[0]


# --------------------------------------------------------------------------
# Catálogo de conceptos
# --------------------------------------------------------------------------
def conceptos_base(empresa) -> dict[str, ConceptoCobro]:
    defs = {
        "RENTA": dict(nombre="Renta", tipo=ConceptoCobro.Tipo.RENTA, es_componente_arrendamiento=True),
        "MANTENIMIENTO": dict(
            nombre="Mantenimiento áreas comunes", tipo=ConceptoCobro.Tipo.MANTENIMIENTO,
            es_componente_arrendamiento=False,
        ),
        "DEPOSITO": dict(
            nombre="Depósito en garantía", tipo=ConceptoCobro.Tipo.DEPOSITO,
            es_componente_arrendamiento=False, tasa_iva=Decimal("0"),
        ),
    }
    out = {}
    for clave, extra in defs.items():
        out[clave], _ = ConceptoCobro.objects.get_or_create(empresa=empresa, clave=clave, defaults=extra)
    return out


# --------------------------------------------------------------------------
# Datos de entrada
# --------------------------------------------------------------------------
@dataclass
class DatosContrato:
    rol: str                      # INGRESO (arrendamiento) | SUBARRIENDO
    duracion: str                 # ANUAL | MULTIANUAL
    unidad: object                # Unidad
    cliente: Contraparte
    fecha_firma: date
    periodos_meses: int
    renta: Decimal
    mantenimiento: Decimal = Decimal("0")
    fecha_inicio_renta: date | None = None
    deposito: Decimal = Decimal("0")
    deposito_fecha_limite: date | None = None
    apoderado: object | None = None
    giro: object | None = None
    tipo_pago: str = ""
    sucursal_facturacion: str = ""
    plazo_apertura_dias: int | None = None
    tasa_moratoria_pct: Decimal = Decimal("6.00")
    notas: str = ""
    fiador_nombre: str = ""
    fiador_direccion: str = ""
    inmueble_garantia: str = ""
    registro_publico: str = ""
    maestro: Contrato | None = None
    m2_subarrendados: Decimal | None = None
    consentimiento: str = RelacionMaestroSub.Consentimiento.GENERAL
    # Solo para cargas iniciales: primer ajuste INPC cuando la renta capturada ya es la vigente
    # (por omisión, 12 meses después de la firma).
    primer_ajuste: date | None = None


def _validar(d: DatosContrato):
    errores = {}
    if d.rol not in (Contrato.Rol.INGRESO, Contrato.Rol.SUBARRIENDO):
        errores["rol"] = "El contrato de local es arrendamiento o subarrendamiento."
    if d.periodos_meses < 1:
        errores["periodos_meses"] = "Captura al menos un periodo."
    if d.renta is None or Decimal(d.renta) < 0:
        errores["renta"] = "La renta no puede ser negativa."
    if d.mantenimiento is not None and Decimal(d.mantenimiento) < 0:
        errores["mantenimiento"] = "El mantenimiento no puede ser negativo."
    if d.fecha_inicio_renta and d.fecha_inicio_renta < d.fecha_firma:
        errores["fecha_inicio_renta"] = "La renta no puede causarse antes de la firma."
    if d.rol == Contrato.Rol.SUBARRIENDO and d.maestro is None:
        errores["maestro"] = "El subarrendamiento requiere el contrato maestro."
    if d.rol == Contrato.Rol.INGRESO and d.maestro is not None:
        errores["maestro"] = "Un arrendamiento directo no se liga a un maestro."
    if d.cliente is None:
        errores["cliente"] = "Selecciona al cliente."
    if d.unidad is None:
        errores["unidad"] = "Selecciona el local."
    if errores:
        raise ValidationError(errores)


def _local_ocupado(d: DatosContrato, excluir_contrato=None):
    """El local no puede tener otro contrato (no terminado) que se traslape con la vigencia."""
    fin = fecha_fin_vigencia(d.fecha_firma, d.periodos_meses)
    qs = ContratoUnidad.objects.filter(
        unidad=d.unidad, version__es_vigente=True, version__contrato__rol__in=("INGRESO", "SUBARRIENDO")
    ).exclude(version__contrato__estado__in=("TERMINADO",))
    if excluir_contrato is not None:
        qs = qs.exclude(version__contrato=excluir_contrato)
    for cu in qs.select_related("version__contrato"):
        v = cu.version
        v_fin = v.fecha_fin or date.max
        if v.fecha_inicio <= fin and d.fecha_firma <= v_fin:
            raise ValidationError(
                {"unidad": f"El local ya tiene el contrato {v.contrato.folio} vigente en esas fechas."}
            )


# --------------------------------------------------------------------------
# Guardar (alta y edición en borrador)
# --------------------------------------------------------------------------
@transaction.atomic
def guardar_contrato(
    empresa, usuario, d: DatosContrato, contrato: Contrato | None = None, *,
    folio: str | None = None, padre: Contrato | None = None, numero_renovacion: int = 1,
    verificar_ocupacion: bool = True,
) -> Contrato:
    _validar(d)
    if contrato is not None and contrato.estado != Contrato.Estado.BORRADOR:
        raise ValidationError(
            "Solo se edita un contrato en borrador. Los cambios a un contrato activo se hacen como convenio."
        )
    if verificar_ocupacion:
        _local_ocupado(d, excluir_contrato=contrato)
    anterior = None
    if contrato is None:
        contrato = Contrato.objects.create(
            empresa=empresa, folio=folio or siguiente_folio(empresa, d.rol), rol=d.rol,
            tipo=Contrato.Tipo.LOCAL, capturado_por=usuario, contrato_padre=padre,
            numero_renovacion=numero_renovacion,
        )
        accion = "CREAR_CONTRATO"
    else:
        accion = "EDITAR_CONTRATO"
        anterior = _resumen(contrato)
        if contrato.rol != d.rol:
            raise ValidationError({"rol": "No se puede cambiar el tipo de contrato; crea uno nuevo."})
    contrato.duracion = d.duracion
    contrato.apoderado = d.apoderado
    contrato.sucursal_facturacion = d.sucursal_facturacion
    contrato.notas = d.notas
    contrato.entidad_federativa = d.unidad.inmueble.entidad_federativa
    contrato.save()

    fin = fecha_fin_vigencia(d.fecha_firma, d.periodos_meses)
    version = contrato.versiones.filter(es_vigente=True).first()
    if version is None:
        version = ContratoVersion(empresa=empresa, contrato=contrato, numero=1)
    version.fecha_efectiva = d.fecha_firma
    version.fecha_firma = d.fecha_firma
    version.fecha_inicio = d.fecha_firma
    version.fecha_fin = fin
    version.fecha_inicio_renta = d.fecha_inicio_renta
    version.giro = d.giro
    version.tipo_pago = d.tipo_pago
    version.plazo_apertura_dias = d.plazo_apertura_dias
    version.tasa_moratoria_mensual_pct = d.tasa_moratoria_pct
    if d.rol == Contrato.Rol.INGRESO:
        version.subarriendo_permitido = version.subarriendo_permitido or ContratoVersion.Subarriendo.NO
    version.full_clean()
    version.save()
    version.marcar_vigente()

    # Local
    ContratoUnidad.objects.filter(version=version).exclude(unidad=d.unidad).delete()
    ContratoUnidad.objects.update_or_create(
        version=version, unidad=d.unidad,
        defaults={"empresa": empresa, "m2_asignados": d.m2_subarrendados or d.unidad.m2_rentables},
    )

    # Partes: arrendatario y fiador
    ContratoParte.objects.filter(contrato=contrato).delete()
    ContratoParte.objects.create(
        empresa=empresa, contrato=contrato, contraparte=d.cliente,
        rol_parte=ContratoParte.RolParte.ARRENDATARIO,
    )
    if d.fiador_nombre.strip():
        fiador = Contraparte.objects.filter(
            empresa=empresa, razon_social__iexact=d.fiador_nombre.strip(), rfc=RFC_GENERICO
        ).first() or Contraparte.objects.create(
            empresa=empresa, tipo=Contraparte.Tipo.PF, razon_social=d.fiador_nombre.strip(), rfc=RFC_GENERICO
        )
        ContratoParte.objects.create(
            empresa=empresa, contrato=contrato, contraparte=fiador, rol_parte=ContratoParte.RolParte.FIADOR,
            direccion=d.fiador_direccion, inmueble_garantia=d.inmueble_garantia,
            registro_publico=d.registro_publico,
        )

    # Términos financieros (se reconstruyen: en borrador aún no hay partidas aprobadas)
    if PartidaCalendario.objects.filter(contrato=contrato).exclude(estado="PROYECTADA").exists():
        raise ValidationError("El contrato ya tiene partidas aprobadas o facturadas; no se puede editar.")
    PartidaCalendario.objects.filter(contrato=contrato).delete()
    version.terminos.all().delete()
    conceptos = conceptos_base(empresa)
    inicio_renta = d.fecha_inicio_renta or d.fecha_firma
    renta_t = TerminoFinanciero.objects.create(
        empresa=empresa, version=version, concepto=conceptos["RENTA"], monto=d.renta,
        fecha_inicio=inicio_renta, fecha_fin=fin,
    )
    terminos_ajustables = [renta_t]
    if d.mantenimiento and Decimal(d.mantenimiento) > 0:
        terminos_ajustables.append(TerminoFinanciero.objects.create(
            empresa=empresa, version=version, concepto=conceptos["MANTENIMIENTO"], monto=d.mantenimiento,
            fecha_inicio=inicio_renta, fecha_fin=fin,
        ))
    if d.deposito and Decimal(d.deposito) > 0:
        TerminoFinanciero.objects.create(
            empresa=empresa, version=version, concepto=conceptos["DEPOSITO"], monto=d.deposito,
            frecuencia=TerminoFinanciero.Frecuencia.UNICA,
            fecha_inicio=d.deposito_fecha_limite or d.fecha_firma, dia_vencimiento=(d.deposito_fecha_limite or d.fecha_firma).day,
        )
    if d.duracion == Contrato.Duracion.MULTIANUAL:
        for t in terminos_ajustables:
            Escalador.objects.create(
                empresa=empresa, termino=t, tipo=Escalador.Tipo.INPC, periodicidad_meses=12,
                aplicar_desde=d.primer_ajuste or mas_meses(d.fecha_firma, 12), rezago_meses=1,
            )

    # Subarrendamiento: liga al maestro (valida vigencia, m² y consentimiento)
    RelacionMaestroSub.objects.filter(sub=contrato).delete()
    if d.rol == Contrato.Rol.SUBARRIENDO:
        RelacionMaestroSub.objects.create(
            empresa=empresa, sub=contrato, maestro=d.maestro,
            m2_asignados=d.m2_subarrendados or d.unidad.m2_rentables,
            tipo_consentimiento=d.consentimiento,
        )

    BitacoraAuditoria.objects.create(
        empresa=empresa, usuario=usuario, accion=accion, entidad="Contrato", entidad_id=str(contrato.pk),
        valor_anterior=anterior, valor_nuevo=_resumen(contrato),
        motivo="Captura en pantalla única" if anterior is None else "Edición en borrador",
    )
    return contrato


def _resumen(c: Contrato) -> dict:
    v = c.versiones.filter(es_vigente=True).first()
    return {
        "folio": c.folio, "rol": c.rol, "estado": c.estado, "duracion": c.duracion,
        "inicio": v.fecha_inicio.isoformat() if v else None,
        "fin": v.fecha_fin.isoformat() if v and v.fecha_fin else None,
        "terminos": {t.concepto.clave: str(t.monto) for t in v.terminos.select_related("concepto")} if v else {},
    }


# --------------------------------------------------------------------------
# Estados, cancelación, copia y renovación
# --------------------------------------------------------------------------
TRANSICIONES = {
    Contrato.Estado.BORRADOR: {Contrato.Estado.TERMINADO},
    Contrato.Estado.ACTIVO: {
        Contrato.Estado.VENCIDO_OCUPADO, Contrato.Estado.RETENIDO,
        Contrato.Estado.PROVISORIO, Contrato.Estado.TERMINADO,
    },
    Contrato.Estado.VENCIDO_OCUPADO: {Contrato.Estado.ACTIVO, Contrato.Estado.RETENIDO, Contrato.Estado.TERMINADO},
    Contrato.Estado.RETENIDO: {Contrato.Estado.ACTIVO, Contrato.Estado.VENCIDO_OCUPADO, Contrato.Estado.TERMINADO},
    Contrato.Estado.PROVISORIO: {Contrato.Estado.ACTIVO, Contrato.Estado.TERMINADO},
    Contrato.Estado.EN_RENOVACION: {Contrato.Estado.ACTIVO, Contrato.Estado.TERMINADO},
    Contrato.Estado.TERMINADO: set(),
}


@transaction.atomic
def cambiar_estado(contrato: Contrato, nuevo: str, usuario, fecha_cancelacion: date | None = None, motivo: str = ""):
    if nuevo not in Contrato.Estado.values:
        raise ValidationError("Estado inválido.")
    if nuevo not in TRANSICIONES.get(contrato.estado, set()):
        raise ValidationError(
            f"No se puede pasar de {contrato.get_estado_display()} a "
            f"{Contrato.Estado(nuevo).label}."
        )
    anterior = contrato.estado
    if nuevo == Contrato.Estado.TERMINADO:
        if fecha_cancelacion is None:
            raise ValidationError({"fecha_cancelacion": "La cancelación requiere fecha."})
        contrato.fecha_cancelacion = fecha_cancelacion
        # Las rentas esperadas posteriores a la cancelación ya no se esperan.
        PartidaCalendario.objects.filter(
            contrato=contrato, estado=PartidaCalendario.Estado.PROYECTADA, periodo__gt=fecha_cancelacion
        ).update(estado=PartidaCalendario.Estado.CANCELADA)
    contrato.estado = nuevo
    contrato.save(update_fields=["estado", "fecha_cancelacion", "actualizado_en"])
    BitacoraAuditoria.objects.create(
        empresa=contrato.empresa, usuario=usuario, accion="CAMBIAR_ESTADO", entidad="Contrato",
        entidad_id=str(contrato.pk), valor_anterior={"estado": anterior}, valor_nuevo={"estado": nuevo},
        motivo=motivo or "Cambio de estado",
    )
    return contrato


def _monto_vigente(termino: TerminoFinanciero) -> Decimal:
    """Importe vigente al cierre del contrato (último calculado), para renovar sobre la renta ya ajustada."""
    ultima = termino.partidas.exclude(estado="CANCELADA").order_by("-periodo").first()
    return ultima.monto if ultima else termino.monto


def datos_desde_contrato(contrato: Contrato, modo: str, hoy: date | None = None) -> DatosContrato:
    """Prepara la captura de una copia. modo: 'NUEVO' o 'RENOVACION'."""
    if modo not in ("NUEVO", "RENOVACION"):
        raise ValidationError("El modo de copia debe ser NUEVO o RENOVACION.")
    if contrato.estado not in (
        Contrato.Estado.ACTIVO, Contrato.Estado.VENCIDO_OCUPADO, Contrato.Estado.RETENIDO,
        Contrato.Estado.TERMINADO, Contrato.Estado.EN_RENOVACION,
    ):
        raise ValidationError("Solo se copian contratos activos, vencidos-ocupados, retenidos o terminados.")
    hoy = hoy or date.today()
    v = contrato.version_vigente
    cu = v.unidades.select_related("unidad__inmueble").first()
    arr = contrato.partes.filter(rol_parte=ContratoParte.RolParte.ARRENDATARIO).select_related("contraparte").first()
    fia = contrato.partes.filter(rol_parte=ContratoParte.RolParte.FIADOR).select_related("contraparte").first()
    renta = mant = dep = Decimal("0")
    for t in v.terminos.select_related("concepto"):
        clave = t.concepto.clave
        monto = _monto_vigente(t) if modo == "RENOVACION" else t.monto
        if clave == "RENTA":
            renta = monto
        elif clave == "MANTENIMIENTO":
            mant = monto
        elif clave == "DEPOSITO":
            dep = t.monto
    if modo == "NUEVO":
        firma = hoy.replace(day=1)
    else:
        firma = (v.fecha_fin or hoy) + timedelta(days=1)
    return DatosContrato(
        rol=contrato.rol, duracion=contrato.duracion, unidad=cu.unidad, cliente=arr.contraparte,
        fecha_firma=firma, periodos_meses=meses_entre(v.fecha_inicio, v.fecha_fin) if v.fecha_fin else 12,
        renta=renta, mantenimiento=mant, deposito=dep, apoderado=contrato.apoderado, giro=v.giro,
        tipo_pago=v.tipo_pago, sucursal_facturacion=contrato.sucursal_facturacion,
        plazo_apertura_dias=v.plazo_apertura_dias, tasa_moratoria_pct=v.tasa_moratoria_mensual_pct,
        fiador_nombre=fia.contraparte.razon_social if fia else "",
        fiador_direccion=fia.direccion if fia else "", inmueble_garantia=fia.inmueble_garantia if fia else "",
        registro_publico=fia.registro_publico if fia else "",
        maestro=contrato.maestro,
        m2_subarrendados=contrato.relacion_maestro.m2_asignados if contrato.maestro else None,
        consentimiento=contrato.relacion_maestro.tipo_consentimiento if contrato.maestro else "GENERAL",
    )


@transaction.atomic
def copiar_contrato(contrato: Contrato, modo: str, usuario, hoy: date | None = None) -> Contrato:
    """Crea la copia en BORRADOR para que el usuario la revise.

    NUEVO: folio consecutivo nuevo, firma el primer día del mes en curso.
    RENOVACION: conserva el folio base con número de renovación +1, empieza al día siguiente del
    vencimiento y parte de la renta ya ajustada.
    """
    d = datos_desde_contrato(contrato, modo, hoy)
    d.notas = ""  # los comentarios no se copian
    if modo == "RENOVACION":
        raiz = contrato.contrato_padre or contrato
        n = contrato.numero_renovacion + 1
        folio = f"{folio_base(raiz.folio)}-{n:04d}"
        if Contrato.objects.de_empresa(contrato.empresa).filter(folio=folio).exists():
            raise ValidationError(f"Ya existe la renovación {folio}.")
        nuevo = guardar_contrato(
            contrato.empresa, usuario, d, folio=folio, padre=contrato, numero_renovacion=n,
        )
    else:
        # Copia para otro cliente o local: la ocupación se valida al editar y al activar.
        nuevo = guardar_contrato(contrato.empresa, usuario, d, verificar_ocupacion=False)
    BitacoraAuditoria.objects.create(
        empresa=contrato.empresa, usuario=usuario, accion="COPIAR_CONTRATO", entidad="Contrato",
        entidad_id=str(nuevo.pk), valor_anterior={"origen": contrato.folio}, valor_nuevo={"folio": nuevo.folio},
        motivo=f"Copia como {modo.lower()}",
    )
    return nuevo


# --------------------------------------------------------------------------
# Activación de los contratos de la carga inicial (sin documento firmado)
# --------------------------------------------------------------------------
ESTADO_DESDE_ORACLE = {
    "ACTIVO": Contrato.Estado.ACTIVO,
    "VENCIDO-OCUPADO": Contrato.Estado.VENCIDO_OCUPADO,
    "PROVISORIO": Contrato.Estado.PROVISORIO,
    "RETENIDO": Contrato.Estado.RETENIDO,
    "FINALIZADO": Contrato.Estado.TERMINADO,
}


def estado_oracle_de(contrato: Contrato) -> str | None:
    """Lee el estado de Oracle que la carga inicial dejó en las notas."""
    m = re.search(r"Estado en Oracle: ([A-ZÁÉÍÓÚÑ-]+)", contrato.notas or "")
    return m.group(1) if m else None


@transaction.atomic
def activar_carga_inicial(contrato: Contrato, usuario) -> Contrato:
    """Pasa un borrador de la carga inicial al estado que tenía en Oracle, sin exigir el documento firmado.

    Queda marcado ``activado_sin_documento`` para localizar los que aún no tienen su expediente.
    """
    if contrato.estado != Contrato.Estado.BORRADOR:
        raise ValidationError("Solo se activa un contrato en borrador.")
    if not contrato.es_carga_inicial:
        raise ValidationError("Este contrato no viene de la carga inicial; necesita su documento firmado.")
    nuevo = ESTADO_DESDE_ORACLE.get(estado_oracle_de(contrato) or "")
    if nuevo is None:
        raise ValidationError("No se pudo leer el estado de Oracle en las notas del contrato.")
    anterior = contrato.estado
    contrato.estado = nuevo
    campos = ["estado", "activado_sin_documento", "actualizado_en"]
    if nuevo == Contrato.Estado.TERMINADO:
        v = contrato.version_vigente
        contrato.fecha_cancelacion = (v.fecha_fin if v and v.fecha_fin else date.today())
        campos.append("fecha_cancelacion")
    contrato.activado_sin_documento = True
    contrato.save(update_fields=campos)
    BitacoraAuditoria.objects.create(
        empresa=contrato.empresa, usuario=usuario, accion="ACTIVAR_CARGA_INICIAL", entidad="Contrato",
        entidad_id=str(contrato.pk), valor_anterior={"estado": anterior}, valor_nuevo={"estado": nuevo},
        motivo="Activación de la carga inicial, sin documento firmado",
    )
    return contrato


# --------------------------------------------------------------------------
# Vencido-ocupado: contratos activos cuya vigencia ya terminó
# --------------------------------------------------------------------------
@transaction.atomic
def marcar_vencidos(empresa=None, hoy: date | None = None, dry_run: bool = False) -> dict:
    """Pasa a VENCIDO_OCUPADO los contratos ACTIVO con la vigencia terminada.

    No toca los que ya tienen una renovación activa o en revisión (esos los resuelve la renovación).
    Devuelve {"marcados": [folios], "con_renovacion": [folios]}.
    """
    hoy = hoy or date.today()
    qs = Contrato.objects.filter(
        estado=Contrato.Estado.ACTIVO, tipo=Contrato.Tipo.LOCAL,
        rol__in=(Contrato.Rol.INGRESO, Contrato.Rol.SUBARRIENDO),
        versiones__es_vigente=True, versiones__fecha_fin__lt=hoy,
    ).distinct()
    if empresa is not None:
        qs = qs.filter(empresa=empresa)
    out = {"marcados": [], "con_renovacion": []}
    for c in qs.select_related("empresa"):
        if c.renovaciones.exclude(estado=Contrato.Estado.TERMINADO).exists():
            out["con_renovacion"].append(c.folio)
            continue
        out["marcados"].append(c.folio)
        if dry_run:
            continue
        c.estado = Contrato.Estado.VENCIDO_OCUPADO
        c.save(update_fields=["estado", "actualizado_en"])
        generar_calendario_contrato(c)  # sigue generando rentas mientras ocupe el local
        BitacoraAuditoria.objects.create(
            empresa=c.empresa, usuario=None, accion="MARCAR_VENCIDO_OCUPADO", entidad="Contrato",
            entidad_id=str(c.pk), valor_anterior={"estado": "ACTIVO"}, valor_nuevo={"estado": "VENCIDO_OCUPADO"},
            motivo=f"Vigencia terminada sin renovación (al {hoy:%d/%m/%Y})",
        )
    return out


@transaction.atomic
def cerrar_padre_al_renovar(contrato: Contrato, usuario) -> Contrato | None:
    """Al activar una renovación, el contrato anterior termina el día antes y sus rentas posteriores se cancelan."""
    padre = contrato.contrato_padre
    if padre is None or padre.estado == Contrato.Estado.TERMINADO:
        return None
    v = contrato.version_vigente
    if v is None:
        return None
    cambiar_estado(
        padre, Contrato.Estado.TERMINADO, usuario, fecha_cancelacion=v.fecha_inicio - timedelta(days=1),
        motivo=f"Renovado por el contrato {contrato.folio}",
    )
    return padre

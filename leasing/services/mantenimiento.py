"""Reglas de mantenimiento: reportar, atender, cerrar y cobrar al locatario lo que le toca."""
from datetime import date, timedelta
from decimal import Decimal

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone

from ..models import (
    AccesoInmueble, BitacoraAuditoria, ConceptoCobro, Contrato, FotoIncidencia, Incidencia, Inmueble,
    PartidaCalendario, TerminoFinanciero,
)

D = Decimal
# Días para atender según prioridad (se cuentan desde la fecha del reporte).
SLA_DIAS = {"URGENTE": 1, "ALTA": 3, "MEDIA": 7, "BAJA": 15}
ABIERTAS = ("ABIERTA", "EN_PROCESO")


# --------------------------------------------------------------------------
# Quién ve qué
# --------------------------------------------------------------------------
def es_gestor(usuario) -> bool:
    return usuario.has_perm("leasing.change_incidencia")


def inmuebles_permitidos(usuario, empresa):
    qs = Inmueble.objects.de_empresa(empresa)
    if es_gestor(usuario) or usuario.has_perm("leasing.view_contrato"):
        return qs
    return qs.filter(accesos__usuario=usuario)


def incidencias_visibles(usuario, empresa):
    qs = Incidencia.objects.de_empresa(empresa)
    if es_gestor(usuario) or usuario.has_perm("leasing.view_contrato"):
        return qs
    return qs.filter(inmueble__accesos__usuario=usuario)


# --------------------------------------------------------------------------
# SLA
# --------------------------------------------------------------------------
def fecha_limite(inc: Incidencia) -> date:
    return inc.fecha_compromiso or inc.fecha_reporte + timedelta(days=SLA_DIAS.get(inc.prioridad, 7))


def vencida(inc: Incidencia, hoy: date | None = None) -> bool:
    hoy = hoy or date.today()
    return inc.estado in ABIERTAS and fecha_limite(inc) < hoy


# --------------------------------------------------------------------------
# Bitácora y avisos
# --------------------------------------------------------------------------
def _bitacora(inc, usuario, accion, anterior=None, nuevo=None, motivo=""):
    BitacoraAuditoria.objects.create(
        empresa=inc.empresa, usuario=usuario, accion=accion, entidad="Incidencia", entidad_id=str(inc.pk),
        valor_anterior=anterior, valor_nuevo=nuevo, motivo=motivo,
    )


def _destinatarios(empresa):
    """Correos de quienes tienen el grupo «Mantenimiento» en la empresa."""
    User = get_user_model()
    ids = None
    for app in ("principal", "cuentas"):
        try:
            Perfil = apps.get_model(app, "PerfilUsuario")
        except LookupError:
            continue
        ids = list(Perfil.objects.filter(empresa=empresa).values_list("usuario_id", flat=True))
        break
    qs = User.objects.filter(groups__name="Mantenimiento", is_active=True).exclude(email="")
    if ids is not None:
        qs = qs.filter(pk__in=ids)
    return sorted(set(qs.values_list("email", flat=True)))


def _avisar(inc):
    para = _destinatarios(inc.empresa)
    if not para:
        return
    lugar = f"{inc.inmueble.nombre}" + (f" · {inc.unidad.clave}" if inc.unidad_id else "")
    send_mail(
        f"[Mantenimiento] {inc.get_prioridad_display()}: {lugar}",
        f"Nuevo reporte #{inc.pk} ({inc.get_tipo_display()}) en {lugar}.\n\n{inc.descripcion}\n\n"
        f"Reportó: {inc.reportante_nombre or 'sin nombre'} ({inc.get_origen_display()}) {inc.reportante_contacto}",
        None, para, fail_silently=True,
    )


# --------------------------------------------------------------------------
# Fotos
# --------------------------------------------------------------------------
def validar_foto(archivo):
    if not archivo.name.lower().endswith(FotoIncidencia.EXTENSIONES):
        raise ValidationError("Solo se aceptan fotos JPG, PNG o WEBP.")
    if archivo.size > FotoIncidencia.MAX_MB * 1024 * 1024:
        raise ValidationError(f"La foto pesa más de {FotoIncidencia.MAX_MB} MB.")


def agregar_foto(inc, archivo, usuario=None, momento="REPORTE"):
    validar_foto(archivo)
    return FotoIncidencia.objects.create(
        empresa=inc.empresa, incidencia=inc, archivo=archivo, momento=momento, subido_por=usuario
    )


# --------------------------------------------------------------------------
# Flujo
# --------------------------------------------------------------------------
def contrato_del_local(unidad, hoy=None):
    """Contrato de ingreso que ocupa el local hoy (ACTIVO o vencido-ocupado), si lo hay."""
    hoy = hoy or date.today()
    return (
        Contrato.objects.filter(
            empresa=unidad.empresa, rol="INGRESO", estado__in=["ACTIVO", "VENCIDO_OCUPADO"],
            versiones__es_vigente=True, versiones__unidades__unidad=unidad,
        ).distinct().first()
    )


@transaction.atomic
def reportar(empresa, usuario, *, inmueble=None, unidad=None, tipo="OTRO", prioridad="MEDIA", descripcion,
             origen="ARRENDAMIENTOS", nombre="", contacto="", fotos=(), hoy=None):
    if unidad is not None:
        inmueble = unidad.inmueble
    if inmueble is None:
        raise ValidationError("Indica el inmueble o el local.")
    if inmueble.empresa_id != empresa.pk or (unidad is not None and unidad.empresa_id != empresa.pk):
        raise ValidationError("El local no pertenece a la empresa.")
    descripcion = (descripcion or "").strip()
    if len(descripcion) < 5:
        raise ValidationError("Describe la falla (mínimo 5 caracteres).")
    if tipo not in Incidencia.Tipo.values or prioridad not in Incidencia.Prioridad.values:
        raise ValidationError("Tipo o prioridad inválidos.")
    if origen not in Incidencia.Origen.values:
        raise ValidationError("Origen inválido.")
    for f in fotos:
        validar_foto(f)
    inc = Incidencia.objects.create(
        empresa=empresa, inmueble=inmueble, unidad=unidad,
        contrato=contrato_del_local(unidad) if unidad else None,
        tipo=tipo, prioridad=prioridad, descripcion=descripcion, origen=origen,
        reportada_por=usuario if usuario and usuario.is_authenticated else None,
        reportante_nombre=nombre[:120], reportante_contacto=contacto[:120],
        fecha_reporte=hoy or date.today(),
    )
    for f in fotos:
        agregar_foto(inc, f, usuario if usuario and usuario.is_authenticated else None)
    _bitacora(inc, inc.reportada_por, "REPORTAR_INCIDENCIA",
              nuevo={"origen": origen, "tipo": tipo, "prioridad": prioridad})
    transaction.on_commit(lambda: _avisar(inc))
    return inc


@transaction.atomic
def atender(inc, usuario, *, prioridad=None, ejecutor="INTERNO", proveedor=None, naturaleza="OPEX",
            responsable_costo="ARRENDADOR", costo_estimado=D("0"), fecha_compromiso=None):
    if inc.estado not in ABIERTAS:
        raise ValidationError("Solo se atienden incidencias abiertas o en proceso.")
    if ejecutor == "PROVEEDOR" and proveedor is None:
        raise ValidationError("Elige el proveedor que la atiende.")
    anterior = {"estado": inc.estado, "responsable_costo": inc.responsable_costo}
    inc.estado = "EN_PROCESO"
    if prioridad:
        inc.prioridad = prioridad
    inc.ejecutor, inc.proveedor = ejecutor, proveedor if ejecutor == "PROVEEDOR" else None
    inc.naturaleza_gasto, inc.responsable_costo = naturaleza, responsable_costo
    inc.recuperable = responsable_costo in ("ARRENDATARIO", "COMPARTIDO")
    inc.costo_estimado, inc.fecha_compromiso = costo_estimado or D("0"), fecha_compromiso
    inc.full_clean()
    inc.save()
    _bitacora(inc, usuario, "ATENDER_INCIDENCIA", anterior,
              {"estado": inc.estado, "responsable_costo": inc.responsable_costo, "ejecutor": ejecutor})
    return inc


@transaction.atomic
def cerrar(inc, usuario, *, resolucion, costo_real=D("0"), responsable_costo=None, fotos=(), hoy=None):
    if inc.estado not in ABIERTAS:
        raise ValidationError("La incidencia ya está cerrada o cancelada.")
    resolucion = (resolucion or "").strip()
    if len(resolucion) < 5:
        raise ValidationError("Explica qué se hizo para resolverla.")
    if costo_real is None or costo_real < 0:
        raise ValidationError("El costo real no puede ser negativo.")
    for f in fotos:
        validar_foto(f)
    anterior = {"estado": inc.estado}
    inc.estado, inc.fecha_cierre = "CERRADA", hoy or date.today()
    inc.resolucion, inc.costo_real = resolucion, costo_real
    if responsable_costo:
        inc.responsable_costo = responsable_costo
        inc.recuperable = responsable_costo in ("ARRENDATARIO", "COMPARTIDO")
    inc.save()
    for f in fotos:
        agregar_foto(inc, f, usuario, "CIERRE")
    _bitacora(inc, usuario, "CERRAR_INCIDENCIA", anterior,
              {"estado": "CERRADA", "costo_real": str(costo_real), "responsable_costo": inc.responsable_costo})
    return inc


@transaction.atomic
def cancelar(inc, usuario, motivo):
    if inc.estado not in ABIERTAS:
        raise ValidationError("Solo se cancelan incidencias abiertas o en proceso.")
    if not (motivo or "").strip():
        raise ValidationError("Indica el motivo de la cancelación.")
    anterior = {"estado": inc.estado}
    inc.estado, inc.fecha_cierre, inc.resolucion = "CANCELADA", date.today(), motivo.strip()
    inc.save()
    _bitacora(inc, usuario, "CANCELAR_INCIDENCIA", anterior, {"estado": "CANCELADA"}, motivo.strip())
    return inc


@transaction.atomic
def cobrar_recuperacion(inc, usuario, monto=None, hoy=None):
    """Genera la partida de ingreso «recuperación de reparaciones» en el calendario del contrato.

    Nace PROYECTADA: arrendamientos la aprueba como cualquier otra y sale en el archivo para Oracle AR.
    """
    hoy = hoy or date.today()
    inc = Incidencia.objects.select_for_update().get(pk=inc.pk)
    if inc.estado != "CERRADA":
        raise ValidationError("Cierra la incidencia antes de cobrarla.")
    if inc.responsable_costo not in ("ARRENDATARIO", "COMPARTIDO"):
        raise ValidationError("La reparación no está marcada como responsabilidad del locatario.")
    if inc.partida_recuperacion_id:
        raise ValidationError("Esta reparación ya se cobró.")
    monto = D(monto) if monto is not None else inc.costo_real
    if monto <= 0:
        raise ValidationError("El monto a cobrar debe ser mayor a cero.")
    contrato = inc.contrato or (contrato_del_local(inc.unidad) if inc.unidad_id else None)
    if contrato is None or contrato.estado not in ("ACTIVO", "VENCIDO_OCUPADO"):
        raise ValidationError("El local no tiene un contrato vigente al que cobrarle.")
    version = contrato.version_vigente
    if version is None:
        raise ValidationError("El contrato no tiene versión vigente.")
    concepto, _ = ConceptoCobro.objects.get_or_create(
        empresa=inc.empresa, clave="RECUPERACION",
        defaults=dict(nombre="Recuperación de reparaciones", tipo=ConceptoCobro.Tipo.OTRO,
                      es_componente_arrendamiento=False),
    )
    periodo = hoy.replace(day=1)
    termino = TerminoFinanciero.objects.create(
        empresa=inc.empresa, version=version, concepto=concepto, monto=monto, frecuencia="UNICA",
        dia_vencimiento=hoy.day, fecha_inicio=periodo, fecha_fin=None,
    )
    partida = PartidaCalendario.objects.create(
        empresa=inc.empresa, contrato=contrato, termino=termino, periodo=periodo,
        fecha_vencimiento=hoy, monto=monto, creado_por=usuario,
    )
    inc.contrato, inc.partida_recuperacion = contrato, partida
    inc.save(update_fields=["contrato", "partida_recuperacion", "actualizado_en"])
    _bitacora(inc, usuario, "COBRAR_REPARACION", None,
              {"partida": partida.pk, "monto": str(monto), "contrato": contrato.folio},
              "Recuperación de reparaciones al locatario")
    return partida

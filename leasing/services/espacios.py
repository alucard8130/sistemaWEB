"""Reglas de los contratos de espacios comerciales y promocionales."""
import calendar
import csv
import io
import re
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.core.exceptions import ValidationError
from django.db import transaction

from ..models import (
    BitacoraAuditoria, Contraparte, ContratoEspacio, Inmueble, LineaEspacio,
)

D = Decimal
CENT = D("0.01")
E = ContratoEspacio.Estatus
EN_FIRME = (E.INCOMPLETO, E.AUTORIZADO)  # ocupan la exhibición


# --------------------------------------------------------------------------
# Fechas, folio y totales
# --------------------------------------------------------------------------
def suma_meses(d: date, n: int) -> date:
    m = d.month - 1 + n
    y, mes = d.year + m // 12, m % 12 + 1
    return date(y, mes, min(d.day, calendar.monthrange(y, mes)[1]))


def calcular_termino(inicio, tipo_periodo, periodos):
    """Fecha de terminación = alta + periodos (meses o días). None si falta algún dato."""
    if not inicio or not periodos:
        return None
    if tipo_periodo == ContratoEspacio.Periodo.DIAS:
        return inicio + timedelta(days=periodos)
    return suma_meses(inicio, periodos)


def siguiente_folio(empresa) -> str:
    """Folio consecutivo de 7 dígitos que continúa la secuencia existente (p. ej. 0006716 → 0006717)."""
    numeros = [int(f) for f in ContratoEspacio.objects.de_empresa(empresa).values_list("folio", flat=True)
               if re.fullmatch(r"\d+", f)]
    return f"{(max(numeros) if numeros else 0) + 1:07d}"


def _bitacora(c, usuario, accion, anterior=None, nuevo=None, motivo=""):
    BitacoraAuditoria.objects.create(
        empresa=c.empresa, usuario=usuario, accion=accion, entidad="ContratoEspacio", entidad_id=str(c.pk),
        valor_anterior=anterior, valor_nuevo=nuevo, motivo=motivo,
    )


# --------------------------------------------------------------------------
# Disponibilidad de exhibiciones
# --------------------------------------------------------------------------
def conflictos(empresa, sucursal, exhibicion, inicio, termino, excluir_contrato=None):
    """Contratos que ya tienen esa exhibición en esa sucursal dentro de las fechas pedidas.

    Se traslapa cuando el otro termina después de la alta de este y empieza antes de su terminación.
    Si el contrato nuevo no tiene fechas completas no se puede validar (se valida al capturarlas).
    """
    if not inicio or not termino:
        return []
    qs = (
        LineaEspacio.objects.de_empresa(empresa)
        .filter(sucursal=sucursal, exhibicion=exhibicion, contrato__estatus__in=EN_FIRME,
                contrato__fecha_termino__gt=inicio, contrato__fecha_inicio__lt=termino)
        .select_related("contrato")
    )
    if excluir_contrato is not None:
        qs = qs.exclude(contrato=excluir_contrato)
    return [ln.contrato for ln in qs]


def _validar_disponibilidad(c, lineas):
    errores = []
    for ln in lineas:
        for otro in conflictos(c.empresa, ln.sucursal, ln.exhibicion, c.fecha_inicio, c.fecha_termino, c):
            errores.append(f"{ln.sucursal.nombre} · {ln.exhibicion.codigo} ya está en el contrato {otro.folio} "
                           f"hasta el {otro.fecha_termino:%d/%m/%Y}.")
    if errores:
        raise ValidationError(errores)


# --------------------------------------------------------------------------
# Alta y edición
# --------------------------------------------------------------------------
CAMPOS = ("linea_negocio", "tipo", "telefono", "email", "apoderado_legal", "seccion", "categoria", "subcategoria",
          "marca_giro", "caracteristicas", "comentarios", "tipo_facturacion", "tipo_periodo", "periodos",
          "fecha_firma", "fecha_inicio")


def _validar_cabecera(c):
    if c.tipo not in ContratoEspacio.TIPOS_POR_LINEA.get(c.linea_negocio, ()):
        raise ValidationError("El tipo de contrato no corresponde a la línea de negocio.")
    if c.fecha_firma and c.fecha_inicio and c.fecha_inicio < c.fecha_firma - timedelta(days=366):
        raise ValidationError("La fecha de alta no puede ser un año anterior a la firma.")
    if c.periodos is not None and c.periodos < 1:
        raise ValidationError("Los periodos deben ser al menos 1.")


@transaction.atomic
def guardar(empresa, usuario, datos: dict, cliente: Contraparte, contrato: ContratoEspacio | None = None):
    if cliente.empresa_id != empresa.pk:
        raise ValidationError("El cliente no pertenece a la empresa.")
    nuevo = contrato is None
    if nuevo:
        c = ContratoEspacio(empresa=empresa, folio=siguiente_folio(empresa), creado_por=usuario)
    else:
        c = contrato
        if not c.editable:
            raise ValidationError("Un contrato cancelado ya no se modifica.")
    anterior = {} if nuevo else {k: str(getattr(c, k)) for k in CAMPOS if k in datos}
    for k in CAMPOS:
        if k in datos:
            setattr(c, k, datos[k])
    c.cliente = cliente
    _validar_cabecera(c)
    c.fecha_termino = calcular_termino(c.fecha_inicio, c.tipo_periodo, c.periodos)
    if not nuevo:
        _validar_disponibilidad(c, c.lineas.select_related("sucursal", "exhibicion"))
    c.save()
    _bitacora(c, usuario, "CREAR_CONTRATO_ESPACIO" if nuevo else "EDITAR_CONTRATO_ESPACIO", anterior or None,
              {k: str(getattr(c, k)) for k in CAMPOS if k in datos})
    return c


def _sucursales_por_numero(empresa, texto, todas):
    qs = Inmueble.objects.de_empresa(empresa).filter(activo=True)
    if todas:
        return list(qs.order_by("clave")), []
    numeros = [n.strip() for n in re.split(r"[,\s;]+", texto or "") if n.strip()]
    if not numeros:
        raise ValidationError("Escribe los números de sucursal separados por coma, o elige «todas».")
    por_clave = {i.clave: i for i in qs}
    # tolera ceros a la izquierda perdidos (008 → 8)
    sin_ceros = {i.clave.lstrip("0") or "0": i for i in qs}
    ok, faltan = [], []
    for n in numeros:
        i = por_clave.get(n) or sin_ceros.get(n.lstrip("0") or "0")
        (ok if i else faltan).append(i or n)
    return ok, faltan


@transaction.atomic
def crear_lineas(contrato, usuario, *, sucursales_texto="", todas=False, exhibicion, precio, cantidad=D("1")):
    """Botón «Crear líneas»: una línea por sucursal con la exhibición, precio y cantidad indicados."""
    if not contrato.editable:
        raise ValidationError("Un contrato cancelado ya no se modifica.")
    if exhibicion.empresa_id != contrato.empresa_id or not exhibicion.activo:
        raise ValidationError("Elige una exhibición activa.")
    if exhibicion.linea_negocio != contrato.linea_negocio:
        raise ValidationError("La exhibición no es de esta línea de negocio.")
    if precio is None or precio < 0 or cantidad is None or cantidad <= 0:
        raise ValidationError("Captura un precio y una cantidad válidos.")
    sucursales, faltan = _sucursales_por_numero(contrato.empresa, sucursales_texto, todas)
    if faltan:
        raise ValidationError(f"Sucursales inexistentes o inactivas: {', '.join(faltan)}.")
    existentes = set(contrato.lineas.values_list("sucursal_id", "exhibicion_id"))
    nuevas = [LineaEspacio(empresa=contrato.empresa, contrato=contrato, sucursal=s, exhibicion=exhibicion,
                           precio=precio, cantidad=cantidad)
              for s in sucursales if (s.pk, exhibicion.pk) not in existentes]
    if not nuevas:
        raise ValidationError("Todas esas líneas ya estaban en el contrato.")
    _validar_disponibilidad(contrato, nuevas)
    LineaEspacio.objects.bulk_create(nuevas)
    _bitacora(contrato, usuario, "AGREGAR_LINEAS_ESPACIO", None,
              {"exhibicion": exhibicion.codigo, "sucursales": len(nuevas), "precio": str(precio)})
    return len(nuevas)


@transaction.atomic
def actualizar_linea(linea, usuario, precio, cantidad):
    c = linea.contrato
    if not c.editable:
        raise ValidationError("Un contrato cancelado ya no se modifica.")
    if precio < 0 or cantidad <= 0:
        raise ValidationError("Captura un precio y una cantidad válidos.")
    anterior = {"precio": str(linea.precio), "cantidad": str(linea.cantidad)}
    linea.precio, linea.cantidad = precio, cantidad
    linea.save(update_fields=["precio", "cantidad", "actualizado_en"])
    _bitacora(c, usuario, "EDITAR_LINEA_ESPACIO", anterior,
              {"precio": str(precio), "cantidad": str(cantidad), "sucursal": linea.sucursal.clave})


@transaction.atomic
def borrar_linea(linea, usuario):
    c = linea.contrato
    if not c.editable:
        raise ValidationError("Un contrato cancelado ya no se modifica.")
    _bitacora(c, usuario, "BORRAR_LINEA_ESPACIO", {"sucursal": linea.sucursal.clave, "exhibicion": linea.exhibicion.codigo,
                                                    "precio": str(linea.precio)})
    linea.delete()


# --------------------------------------------------------------------------
# Estatus, cancelación, copia
# --------------------------------------------------------------------------
def _requisitos_para_autorizar(c):
    falt = []
    if not c.fecha_firma:
        falt.append("fecha de firma")
    if not c.fecha_inicio:
        falt.append("fecha de alta")
    if not c.periodos:
        falt.append("periodos")
    if not c.apoderado_legal.strip():
        falt.append("apoderado legal")
    if not c.lineas.exists():
        falt.append("al menos una línea")
    elif c.subtotal <= 0:
        falt.append("importes mayores a cero")
    if falt:
        raise ValidationError("Para autorizar falta: " + ", ".join(falt) + ".")


@transaction.atomic
def autorizar(c, usuario):
    if c.estatus != E.INCOMPLETO:
        raise ValidationError("Solo se autorizan contratos incompletos.")
    _requisitos_para_autorizar(c)
    _validar_disponibilidad(c, c.lineas.select_related("sucursal", "exhibicion"))
    c.estatus = E.AUTORIZADO
    c.save(update_fields=["estatus", "actualizado_en"])
    _bitacora(c, usuario, "AUTORIZAR_CONTRATO_ESPACIO", {"estatus": "INCOMPLETO"}, {"estatus": "AUTORIZADO"})
    return c


@transaction.atomic
def regresar_a_incompleto(c, usuario):
    if c.estatus != E.AUTORIZADO:
        raise ValidationError("Solo se regresa a incompleto un contrato autorizado.")
    c.estatus = E.INCOMPLETO
    c.save(update_fields=["estatus", "actualizado_en"])
    _bitacora(c, usuario, "REABRIR_CONTRATO_ESPACIO", {"estatus": "AUTORIZADO"}, {"estatus": "INCOMPLETO"})
    return c


@transaction.atomic
def cancelar(c, usuario, fecha=None, motivo=""):
    if c.estatus == E.CANCELADO:
        raise ValidationError("El contrato ya está cancelado.")
    if not (motivo or "").strip():
        raise ValidationError("Indica el motivo de la cancelación.")
    fecha = fecha or date.today()
    anterior = {"estatus": c.estatus}
    c.estatus, c.fecha_cancelacion, c.motivo_cancelacion = E.CANCELADO, fecha, motivo.strip()
    c.save(update_fields=["estatus", "fecha_cancelacion", "motivo_cancelacion", "actualizado_en"])
    _bitacora(c, usuario, "CANCELAR_CONTRATO_ESPACIO", anterior, {"estatus": "CANCELADO", "fecha": fecha.isoformat()}, motivo.strip())
    return c


@transaction.atomic
def copiar(c, usuario, hoy=None):
    """Copia un contrato cancelado, autorizado, incompleto (promocionales) o vencido.

    Nuevo folio, estatus incompleto, alta y firma de hoy; periodos y terminación en blanco; comentarios vacíos.
    En promocionales solo se copian las exhibiciones con importe distinto de cero.
    """
    hoy = hoy or date.today()
    permitidos = {E.CANCELADO, E.AUTORIZADO, E.VENCIDO}
    if c.linea_negocio == ContratoEspacio.Linea.PROMOCIONAL:
        permitidos.add(E.INCOMPLETO)
    if c.estatus not in permitidos and estatus_efectivo(c, hoy) not in permitidos:
        raise ValidationError("Este contrato no se puede copiar en su estatus actual.")
    n = ContratoEspacio(
        empresa=c.empresa, folio=siguiente_folio(c.empresa), cliente=c.cliente, copiado_de=c, creado_por=usuario,
        estatus=E.INCOMPLETO, fecha_firma=hoy, fecha_inicio=hoy, periodos=None, fecha_termino=None, comentarios="",
        **{k: getattr(c, k) for k in ("linea_negocio", "tipo", "telefono", "email", "apoderado_legal", "seccion",
                                      "categoria", "subcategoria", "marca_giro", "caracteristicas",
                                      "tipo_facturacion", "tipo_periodo", "tasa_iva")},
    )
    n.save()
    for ln in c.lineas.select_related("sucursal", "exhibicion"):
        if c.linea_negocio == ContratoEspacio.Linea.PROMOCIONAL and ln.importe == 0:
            continue
        LineaEspacio.objects.create(empresa=c.empresa, contrato=n, sucursal=ln.sucursal, exhibicion=ln.exhibicion,
                                    precio=ln.precio, cantidad=ln.cantidad)
    _bitacora(n, usuario, "COPIAR_CONTRATO_ESPACIO", None, {"origen": c.folio})
    return n


def estatus_efectivo(c, hoy=None):
    """Un contrato autorizado cuya terminación ya pasó se considera vencido."""
    hoy = hoy or date.today()
    if c.estatus == E.AUTORIZADO and c.fecha_termino and c.fecha_termino <= hoy:
        return E.VENCIDO
    return c.estatus


def marcar_vencidos(empresa=None, hoy=None, dry_run=True):
    hoy = hoy or date.today()
    qs = ContratoEspacio.objects.filter(estatus=E.AUTORIZADO, fecha_termino__lte=hoy)
    if empresa is not None:
        qs = qs.filter(empresa=empresa)
    folios = list(qs.values_list("folio", flat=True))
    if not dry_run:
        qs.update(estatus=E.VENCIDO)
    return folios


# --------------------------------------------------------------------------
# Relación de pagos y archivo para Oracle AR
# --------------------------------------------------------------------------
def _q(x):
    return D(x).quantize(CENT, rounding=ROUND_HALF_UP)


def cobros(c):
    """Calendario de cobros del contrato (no se guarda: se calcula con los datos vigentes).

    Mensual: un cobro por cada mes (o por cada mes que toque, si la renta es por días) por el total de las líneas.
    Una sola factura: un único cobro en la fecha de alta. Si se canceló, solo los cobros anteriores a la cancelación.
    """
    if not c.fecha_inicio or not c.fecha_termino or not c.periodos:
        return []
    sub = c.subtotal
    if c.tipo_facturacion == ContratoEspacio.Facturacion.UNICA:
        fechas = [c.fecha_inicio]
    else:
        fechas, i = [], 0
        while True:
            f = suma_meses(c.fecha_inicio, i)
            if f >= c.fecha_termino:
                break
            fechas.append(f)
            i += 1
        if not fechas:
            fechas = [c.fecha_inicio]
    if c.estatus == E.CANCELADO and c.fecha_cancelacion:
        fechas = [f for f in fechas if f < c.fecha_cancelacion]
    iva = _q(sub * c.tasa_iva)
    return [{"n": i + 1, "fecha": f, "importe": _q(sub), "iva": iva, "total": _q(sub) + iva,
             "referencia": f"{c.folio}{i + 1:02d}"} for i, f in enumerate(fechas)]


COLUMNAS = ["REFERENCIA", "FOLIO_CONTRATO", "TIPO_CONTRATO", "CLIENTE_ORACLE", "RFC", "RAZON_SOCIAL", "SECCION",
            "PERIODO", "FECHA_FACTURA", "MONEDA", "IMPORTE", "TASA_IVA", "IVA", "TOTAL", "SUCURSALES", "DESCRIPCION"]


def filas_para_oracle(empresa, periodo: date):
    """Cobros de contratos autorizados que caen en el mes `periodo`."""
    ini = periodo.replace(day=1)
    fin = suma_meses(ini, 1)
    filas, avisos = [], []
    qs = (ContratoEspacio.objects.de_empresa(empresa).filter(estatus=E.AUTORIZADO)
          .select_related("cliente").prefetch_related("lineas__sucursal", "lineas__exhibicion"))
    for c in qs:
        for p in cobros(c):
            if not (ini <= p["fecha"] < fin):
                continue
            if not c.cliente.oracle_customer_id:
                avisos.append(f"{c.folio}: el cliente {c.cliente.razon_social} no tiene número de cliente de Oracle.")
            if c.cliente.rfc.startswith(("XAXX", "XEXX")):
                avisos.append(f"{c.folio}: el cliente tiene RFC genérico.")
            filas.append({
                "REFERENCIA": f"GE-{empresa.pk}-{c.pk}-{p['n']}", "FOLIO_CONTRATO": c.folio,
                "TIPO_CONTRATO": c.get_tipo_display(), "CLIENTE_ORACLE": c.cliente.oracle_customer_id,
                "RFC": c.cliente.rfc, "RAZON_SOCIAL": c.cliente.razon_social, "SECCION": c.seccion,
                "PERIODO": f"{p['fecha']:%Y-%m}", "FECHA_FACTURA": p["fecha"].isoformat(), "MONEDA": "MXN",
                "IMPORTE": f"{p['importe']:.2f}", "TASA_IVA": f"{c.tasa_iva:.4f}", "IVA": f"{p['iva']:.2f}",
                "TOTAL": f"{p['total']:.2f}", "SUCURSALES": ",".join(ln.sucursal.clave for ln in c.lineas.all()),
                "DESCRIPCION": ", ".join(sorted({ln.exhibicion.descripcion for ln in c.lineas.all()}))[:150],
            })
    return filas, sorted(set(avisos))


def a_csv(filas) -> str:
    out = io.StringIO()
    w = csv.DictWriter(out, fieldnames=COLUMNAS, lineterminator="\r\n")
    w.writeheader()
    w.writerows(filas)
    return out.getvalue()

"""Facturación (CFDI 4.0 vía Facturama) de los pagos de membresía GESAC.

El EMISOR es el dueño de GESAC (variables FACTURAMA_EMISOR_*), el RECEPTOR es
la empresa cliente (datos guardados en el propio pago: cfdi_*).
El timbrado nunca debe romper la confirmación del pago: todo error se guarda
en `cfdi_error` y el cliente (o el superusuario) puede reintentar.
"""

import base64
import logging
import re
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

import pytz
import requests
from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

logger = logging.getLogger(__name__)

TASA_IVA = Decimal("0.16")
CENT = Decimal("0.01")
RFC_RE = re.compile(r"^[A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3}$")
REGIMENES_VALIDOS = {
    "601", "603", "605", "606", "607", "608", "610", "611", "612", "614",
    "615", "616", "620", "621", "622", "623", "624", "625", "626",
}
USOS_CFDI = [
    ("G01", "Adquisición de mercancías"),
    ("G03", "Gastos en general"),
    ("P01", "Por definir"),
    ("S01", "Sin efectos fiscales"),
    ("CP01", "Pagos"),
]
REGIMENES = [
    ("601", "General de Ley Personas Morales"),
    ("603", "Personas Morales con Fines no Lucrativos"),
    ("605", "Sueldos y Salarios"),
    ("606", "Arrendamiento"),
    ("612", "Personas Físicas con Actividades Empresariales y Profesionales"),
    ("616", "Sin obligaciones fiscales"),
    ("621", "Incorporación Fiscal"),
    ("626", "Régimen Simplificado de Confianza"),
]


class FacturamaError(Exception):
    pass


# ------------------------------------------------------------------ datos
def datos_fiscales_iniciales(pago):
    """Datos que se muestran prellenados: lo ya guardado en el pago y, si no
    hay nada, lo que tenga la Empresa del cliente."""
    empresa = pago.perfil_usuario.empresa
    return {
        "rfc": pago.cfdi_rfc or (empresa.rfc if empresa else ""),
        "razon_social": pago.cfdi_razon_social or (empresa.nombre if empresa else ""),
        "regimen": pago.cfdi_regimen or (empresa.regimen_fiscal if empresa and empresa.regimen_fiscal else ""),
        "cp": pago.cfdi_cp or (empresa.codigo_postal if empresa and empresa.codigo_postal else ""),
        "uso": pago.cfdi_uso or "G03",
    }


def validar_datos_fiscales(rfc, razon_social, regimen, cp, uso):
    """Regresa (datos_normalizados, [errores])."""
    rfc = (rfc or "").strip().upper()
    razon_social = " ".join((razon_social or "").split()).upper()
    regimen = (regimen or "").strip()
    cp = (cp or "").strip()
    uso = (uso or "G03").strip().upper()
    errores = []
    if not RFC_RE.match(rfc):
        errores.append("El RFC no tiene un formato válido.")
    if not razon_social:
        errores.append("Captura la razón social tal como aparece en tu constancia fiscal.")
    if regimen not in REGIMENES_VALIDOS:
        errores.append("Selecciona un régimen fiscal válido.")
    if not re.fullmatch(r"\d{5}", cp):
        errores.append("El código postal fiscal debe tener 5 dígitos.")
    if uso not in dict(USOS_CFDI):
        errores.append("Selecciona un uso de CFDI válido.")
    return {"rfc": rfc, "razon_social": razon_social, "regimen": regimen, "cp": cp, "uso": uso}, errores


def guardar_datos_fiscales(pago, datos):
    pago.cfdi_rfc = datos["rfc"]
    pago.cfdi_razon_social = datos["razon_social"]
    pago.cfdi_regimen = datos["regimen"]
    pago.cfdi_cp = datos["cp"]
    pago.cfdi_uso = datos["uso"]
    if pago.cfdi_estatus == "sin_datos":
        pago.cfdi_estatus = "pendiente"
    pago.save(update_fields=[
        "cfdi_rfc", "cfdi_razon_social", "cfdi_regimen", "cfdi_cp", "cfdi_uso", "cfdi_estatus",
    ])


def _datos_completos(pago):
    _, errores = validar_datos_fiscales(
        pago.cfdi_rfc, pago.cfdi_razon_social, pago.cfdi_regimen, pago.cfdi_cp, pago.cfdi_uso
    )
    return not errores


def emisor_configurado():
    return all([
        settings.FACTURAMA_USER, settings.FACTURAMA_PASSWORD,
        settings.FACTURAMA_EMISOR_RFC, settings.FACTURAMA_EMISOR_NOMBRE,
        settings.FACTURAMA_EMISOR_REGIMEN, settings.FACTURAMA_EMISOR_CP,
    ])


# ------------------------------------------------------------------ montos
def desglosar_iva(monto):
    """El monto pagado YA incluye IVA. Regresa (subtotal, iva, total) de forma
    que iva == round(subtotal * 16%) (el SAT lo valida) y total == monto
    siempre que sea posible."""
    monto = Decimal(monto).quantize(CENT, rounding=ROUND_HALF_UP)
    base = (monto / (1 + TASA_IVA)).quantize(CENT, rounding=ROUND_HALF_UP)
    for delta in (0, -1, 1, -2, 2):
        subtotal = base + CENT * delta
        iva = (subtotal * TASA_IVA).quantize(CENT, rounding=ROUND_HALF_UP)
        if subtotal + iva == monto:
            return subtotal, iva, monto
    iva = (base * TASA_IVA).quantize(CENT, rounding=ROUND_HALF_UP)
    return base, iva, base + iva


def _descripcion(pago):
    empresa = pago.perfil_usuario.empresa
    producto = "GESAC Campus" if empresa and empresa.segmento == "escuela" else "GESAC"
    meses = pago.meses_cubiertos or 1
    periodo = "1 mes" if meses == 1 else f"{meses} meses"
    return f"Suscripción {producto} plan {pago.get_plan_solicitado_display()} - {periodo}"


def construir_payload(pago):
    subtotal, iva, total = desglosar_iva(pago.monto)
    ahora = timezone.now().astimezone(pytz.timezone("America/Mexico_City"))
    # 2 min atrás: el SAT rechaza fechas "en el futuro" por diferencia de reloj.
    fecha = (ahora - timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%S")
    return {
        "Serie": settings.FACTURAMA_MEMBRESIA_SERIE,
        "Folio": str(pago.pk),
        "CfdiType": "I",
        "Currency": "MXN",
        "PaymentForm": "03",
        "PaymentMethod": "PUE",
        "Exportation": "01",
        "ExpeditionPlace": settings.FACTURAMA_EMISOR_CP,
        "Date": fecha,
        "Issuer": {
            "FiscalRegime": settings.FACTURAMA_EMISOR_REGIMEN,
            "Rfc": settings.FACTURAMA_EMISOR_RFC,
            "Name": settings.FACTURAMA_EMISOR_NOMBRE,
        },
        "Receiver": {
            "Rfc": pago.cfdi_rfc,
            "Name": pago.cfdi_razon_social,
            "CfdiUse": pago.cfdi_uso or "G03",
            "FiscalRegime": pago.cfdi_regimen,
            "TaxZipCode": pago.cfdi_cp,
        },
        "Items": [{
            "ProductCode": settings.FACTURAMA_MEMBRESIA_PRODUCTO,
            "Description": _descripcion(pago),
            "UnitCode": settings.FACTURAMA_MEMBRESIA_UNIDAD,
            "Unit": "Servicio",
            "Quantity": 1.0,
            "UnitPrice": float(subtotal),
            "Subtotal": float(subtotal),
            "TaxObject": "02",
            "Taxes": [{
                "Total": float(iva),
                "Name": "IVA",
                "Base": float(subtotal),
                "Rate": float(TASA_IVA),
                "IsRetention": False,
            }],
            "Total": float(total),
        }],
    }


# ------------------------------------------------------------------ HTTP
def _auth():
    return (settings.FACTURAMA_USER, settings.FACTURAMA_PASSWORD)


def _mensaje_error(resp):
    try:
        data = resp.json()
    except ValueError:
        return f"HTTP {resp.status_code}: {resp.text[:300]}"
    partes = [str(data.get("Message") or data.get("message") or "")]
    detalle = data.get("ModelState")
    if isinstance(detalle, dict):
        for campo, msgs in detalle.items():
            partes.append(f"{campo}: {'; '.join(map(str, msgs))}")
    texto = " | ".join(p for p in partes if p) or str(data)[:300]
    return f"HTTP {resp.status_code}: {texto}"

def _notificar_factura_emitida(pago_id):
    """Avisa por correo que la factura ya esta lista, con el enlace a Mis facturas.
    Nunca lanza excepcion (el correo es secundario)."""
    from principal.models import PagoMembresiaTransferencia

    try:
        pago = PagoMembresiaTransferencia.objects.select_related(
            "perfil_usuario__empresa", "perfil_usuario__usuario"
        ).get(pk=pago_id)
        empresa = pago.perfil_usuario.empresa
        email = (empresa.email if empresa else None) or pago.perfil_usuario.usuario.email
        if not email:
            return
        base = getattr(settings, "SITIO_URL", "https://www.gesac.com.mx").rstrip("/")
        enlace = base + reverse("mis_facturas_membresia")
        send_mail(
            "Tu factura de membresía ya está lista — GESAC",
            f"Hola {pago.perfil_usuario.usuario.username},\n\n"
            f"Emitimos la factura (CFDI) de tu pago de membresía por ${pago.monto:,.2f}.\n"
            f"UUID: {pago.cfdi_uuid}\n\n"
            f"Descarga el PDF y el XML en: {enlace}\n"
            f"(Inicia sesión en GESAC y entra a Mi cuenta > Mis facturas de membresía.)",
            None, [email], fail_silently=True,
        )
    except Exception: 
        logger.exception("No se pudo enviar el correo de factura del pago %s", pago_id)

def emitir_cfdi_membresia(pago_id):
    """Timbra el CFDI del pago. Idempotente: si ya está timbrada no hace nada.
    Regresa (ok, mensaje). Nunca lanza excepción."""
    from principal.models import PagoMembresiaTransferencia

    try:
        with transaction.atomic():
            pago = PagoMembresiaTransferencia.objects.select_for_update(of=("self",)).select_related(
                "perfil_usuario__empresa", "perfil_usuario__usuario"
            ).get(pk=pago_id)
            if pago.cfdi_estatus == "externa":
                return False, "Este pago ya fue facturado fuera del sistema."
            if pago.cfdi_estatus == "timbrada" and pago.cfdi_facturama_id:
                return True, "Este pago ya está facturado."
            if pago.estatus != "confirmado":
                return False, "Solo se factura un pago ya confirmado."
            if not _datos_completos(pago):
                pago.cfdi_estatus = "sin_datos"
                pago.save(update_fields=["cfdi_estatus"])
                return False, "Faltan datos fiscales para facturar."
            if not emisor_configurado():
                pago.cfdi_estatus = "error"
                pago.cfdi_error = "Facturama o los datos del emisor no están configurados."
                pago.save(update_fields=["cfdi_estatus", "cfdi_error"])
                return False, pago.cfdi_error

            url = f"{settings.FACTURAMA_HOST}{settings.FACTURAMA_CFDI_PATH}"
            try:
                resp = requests.post(
                    url, json=construir_payload(pago), auth=_auth(),
                    timeout=settings.FACTURAMA_TIMEOUT,
                )
            except requests.RequestException as exc:
                logger.warning("Facturama no respondió (pago %s): %s", pago_id, exc)
                pago.cfdi_estatus = "error"
                pago.cfdi_error = f"No se pudo conectar con Facturama: {exc}"[:500]
                pago.save(update_fields=["cfdi_estatus", "cfdi_error"])
                return False, pago.cfdi_error

            if resp.status_code not in (200, 201):
                pago.cfdi_estatus = "error"
                pago.cfdi_error = _mensaje_error(resp)[:1000]
                pago.save(update_fields=["cfdi_estatus", "cfdi_error"])
                logger.warning("Facturama rechazó el pago %s: %s", pago_id, pago.cfdi_error)
                return False, pago.cfdi_error

            data = resp.json()
            facturama_id = data.get("Id")
            uuid = data.get("Uuid") or (
                (data.get("Complement") or {}).get("TaxStamp") or {}
            ).get("Uuid")
            if not facturama_id or not uuid:
                pago.cfdi_estatus = "error"
                pago.cfdi_error = f"Respuesta inesperada de Facturama: {str(data)[:400]}"
                pago.save(update_fields=["cfdi_estatus", "cfdi_error"])
                return False, pago.cfdi_error

            pago.cfdi_facturama_id = facturama_id
            pago.cfdi_uuid = uuid
            pago.cfdi_fecha = timezone.now()
            pago.cfdi_estatus = "timbrada"
            pago.cfdi_error = ""
            pago.save(update_fields=[
                "cfdi_facturama_id", "cfdi_uuid", "cfdi_fecha", "cfdi_estatus", "cfdi_error",
            ])
            transaction.on_commit(lambda: _notificar_factura_emitida(pago_id))
            return True, "Factura timbrada correctamente."
    except Exception as exc:  #  - nunca romper la confirmación del pago
        logger.exception("Error inesperado facturando pago %s", pago_id)
        return False, f"Error inesperado al facturar: {exc}"


def descargar_cfdi(pago, formato):
    """Regresa (bytes, content_type, nombre_archivo) o lanza FacturamaError."""
    if formato not in ("pdf", "xml"):
        raise FacturamaError("Formato no válido.")
    if pago.cfdi_estatus != "timbrada" or not pago.cfdi_facturama_id:
        raise FacturamaError("Este pago todavía no tiene factura.")
    # El CFDI se timbra con api-lite; Facturama documenta la descarga de esos
    # comprobantes como "issuedLite" (API Web) y, solo para XML, una ruta api-lite.
    # Se prueban en orden hasta que una responda 200.
    fid = pago.cfdi_facturama_id
    rutas = [
        f"/cfdi/{formato}/issuedLite/{fid}",
        f"/api-lite/4/cfdis/{formato}/{fid}",
        f"{settings.FACTURAMA_CFDI_PATH}/{fid}/{formato}",
    ]
    resp = None
    ultimo_error = ""
    for ruta in rutas:
        try:
            r = requests.get(
                f"{settings.FACTURAMA_HOST}{ruta}", auth=_auth(), timeout=settings.FACTURAMA_TIMEOUT
            )
        except requests.RequestException as exc:
            raise FacturamaError(f"No se pudo conectar con Facturama: {exc}") from exc
        if r.status_code == 200:
            resp = r
            break
        ultimo_error = _mensaje_error(r)
    if resp is None:
        raise FacturamaError(ultimo_error or "Facturama no regresó el archivo.")

    contenido = resp.content
    if "json" in resp.headers.get("Content-Type", "").lower():
        # Algunas rutas de Facturama regresan {"Content": "<base64>"}.
        try:
            contenido = base64.b64decode(resp.json()["Content"])
        except (ValueError, KeyError, TypeError) as exc:
            raise FacturamaError("Facturama regresó el archivo en un formato inesperado.") from exc
    tipo = "application/pdf" if formato == "pdf" else "application/xml"
    return contenido, tipo, f"factura_{settings.FACTURAMA_MEMBRESIA_SERIE}{pago.pk}.{formato}"

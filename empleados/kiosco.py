"""Logica del modo kiosco: PIN de los empleados y bloqueo por intentos fallidos.

El PIN nunca se guarda. Se guarda una huella HMAC-SHA256 con la SECRET_KEY y la empresa, para poder
buscar al empleado por su PIN (unico dentro de la empresa) sin poder recuperarlo. Si cambia la
SECRET_KEY hay que regenerar los PIN."""
import base64
import hashlib
import hmac
import io
import secrets
from datetime import timedelta

from django.conf import settings
from django.db.models import F
from django.utils import timezone

from .models import Empleado, FotoMarca, Kiosco

LONGITUD_PIN = 6
DIAS_RETENCION_FOTOS = 30
MAX_FOTO_BASE64 = 300_000  # caracteres del data URL que manda el kiosco
LADO_MAX_FOTO = 320


def huella_pin(empresa_id, pin):
    clave = settings.SECRET_KEY.encode('utf-8')
    return hmac.new(clave, f"kiosco:{empresa_id}:{pin}".encode(), hashlib.sha256).hexdigest()


def _pin_debil(pin):
    """Evita PIN triviales: todos iguales o secuencias (123456, 654321)."""
    if len(set(pin)) == 1:
        return True
    pasos = {int(b) - int(a) for a, b in zip(pin, pin[1:], strict=False)}
    return pasos in ({1}, {-1})


def generar_pin(empleado):
    """Asigna al empleado un PIN nuevo de 6 digitos, unico en su empresa, y lo devuelve (solo se
    puede ver en este momento). Reemplaza el anterior."""
    usados = set(
        Empleado.objects.filter(empresa_id=empleado.empresa_id).exclude(pk=empleado.pk)
        .exclude(pin_kiosco_hash='').values_list('pin_kiosco_hash', flat=True)
    )
    for _ in range(200):
        pin = f"{secrets.randbelow(10 ** LONGITUD_PIN):0{LONGITUD_PIN}d}"
        huella = huella_pin(empleado.empresa_id, pin)
        if not _pin_debil(pin) and huella not in usados:
            empleado.pin_kiosco_hash = huella
            empleado.pin_kiosco_actualizado = timezone.now()
            empleado.save(update_fields=['pin_kiosco_hash', 'pin_kiosco_actualizado'])
            return pin
    raise RuntimeError("No se pudo generar un PIN unico")


def empleado_por_pin(empresa_id, pin):
    pin = (pin or '').strip()
    if not (pin.isdigit() and len(pin) == LONGITUD_PIN):
        return None
    return Empleado.objects.filter(
        empresa_id=empresa_id, activo=True, pin_kiosco_hash=huella_pin(empresa_id, pin)).first()


def registrar_fallo(kiosco):
    """Cuenta un PIN incorrecto; al llegar al maximo bloquea el kiosco unos minutos."""
    Kiosco.objects.filter(pk=kiosco.pk).update(intentos_fallidos=F('intentos_fallidos') + 1)
    kiosco.refresh_from_db(fields=['intentos_fallidos'])
    if kiosco.intentos_fallidos >= Kiosco.MAX_INTENTOS:
        Kiosco.objects.filter(pk=kiosco.pk).update(
            intentos_fallidos=0, bloqueado_hasta=timezone.now() + timedelta(minutes=Kiosco.MINUTOS_BLOQUEO))
        kiosco.refresh_from_db(fields=['intentos_fallidos', 'bloqueado_hasta'])


def registrar_acierto(kiosco):
    if kiosco.intentos_fallidos:
        Kiosco.objects.filter(pk=kiosco.pk).update(intentos_fallidos=0)


def borrar_fotos_vencidas():
    """Borra las fotos de mas de DIAS_RETENCION_FOTOS dias. Devuelve cuantas borro."""
    limite = timezone.now() - timedelta(days=DIAS_RETENCION_FOTOS)
    return FotoMarca.objects.filter(creada_en__lt=limite).delete()[0]


def guardar_foto(kiosco, empleado, tipo, data_url):
    """Guarda la foto del kiosco si es una imagen valida. Nunca lanza error: una foto mala o ausente no
    debe impedir la marca. Se reencoda a JPEG pequeno (quita metadatos y acota el tamano). Devuelve la
    FotoMarca o None."""
    if not kiosco.tomar_foto or tipo not in ('entrada', 'salida'):
        return None
    if not isinstance(data_url, str) or len(data_url) > MAX_FOTO_BASE64 or not data_url.startswith('data:image/jpeg;base64,'):
        return None
    try:
        from PIL import Image
        crudo = base64.b64decode(data_url.split(',', 1)[1], validate=True)
        imagen = Image.open(io.BytesIO(crudo))
        imagen.verify()
        imagen = Image.open(io.BytesIO(crudo)).convert('RGB')
        imagen.thumbnail((LADO_MAX_FOTO, LADO_MAX_FOTO))
        salida = io.BytesIO()
        imagen.save(salida, format='JPEG', quality=65, optimize=True)
        foto = FotoMarca.objects.create(
            empleado=empleado, kiosco=kiosco, tipo=tipo, fecha=timezone.localdate(), imagen=salida.getvalue())
        borrar_fotos_vencidas()
        return foto
    except Exception:  # noqa: BLE001 - una foto invalida nunca debe impedir la marca
        return None

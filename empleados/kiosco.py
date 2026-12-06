"""Logica del modo kiosco: PIN de los empleados y bloqueo por intentos fallidos.

El PIN nunca se guarda. Se guarda una huella HMAC-SHA256 con la SECRET_KEY y la empresa, para poder
buscar al empleado por su PIN (unico dentro de la empresa) sin poder recuperarlo. Si cambia la
SECRET_KEY hay que regenerar los PIN."""
import hashlib
import hmac
import secrets
from datetime import timedelta

from django.conf import settings
from django.db.models import F
from django.utils import timezone

from .models import Empleado, Kiosco

LONGITUD_PIN = 6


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

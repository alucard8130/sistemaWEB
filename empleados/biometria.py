"""Verificacion biometrica opcional (WebAuthn) para el checador personal.

El celular del empleado verifica su huella o rostro y entrega una firma; el servidor solo guarda la
llave publica. Al verificar, la sesion recuerda unos minutos que ese empleado paso la prueba, y las
vistas de marcar la exigen cuando la empresa lo activo y el empleado ya registro su biometria."""
import time

from django.http import JsonResponse

VIGENCIA_SEGUNDOS = 180
VIGENCIA_CHALLENGE = 600


def activa(empleado):
    empresa = empleado.empresa
    return bool(empresa and empresa.biometria_checador and empresa.tiene_nomina)


def requiere(empleado):
    """Exige verificar solo a quien ya registro su biometria (los demas siguen marcando normal)."""
    return activa(empleado) and empleado.credenciales_bio.exists()


def exigir(request, empleado):
    """None si puede marcar; si no, una respuesta 403 que el checador interpreta para pedir la biometria."""
    if not requiere(empleado):
        return None
    marca = (request.session.get('bio_ok') or {}).get(str(empleado.pk))
    if marca and 0 <= time.time() - marca <= VIGENCIA_SEGUNDOS:
        return None
    return JsonResponse({'error': 'Verifica tu huella o rostro para marcar.', 'requiere_biometria': True}, status=403)


def registrar_ok(request, empleado):
    ok = dict(request.session.get('bio_ok') or {})
    ok[str(empleado.pk)] = time.time()
    request.session['bio_ok'] = ok


def consumir(request, respuesta, empleado):
    """La verificacion sirve para una sola marca: se descarta cuando la marca se registro."""
    if respuesta.status_code == 200 and request.session.get('bio_ok'):
        ok = dict(request.session['bio_ok'])
        if ok.pop(str(empleado.pk), None) is not None:
            request.session['bio_ok'] = ok


def guardar_challenge(request, clave, token, challenge):
    request.session[clave] = {'ch': challenge.hex(), 'tk': str(token), 't': time.time()}


def sacar_challenge(request, clave, token):
    """Devuelve el challenge (bytes) una sola vez, o None si no existe, es de otro empleado o expiro."""
    dato = request.session.pop(clave, None)
    if not dato or dato.get('tk') != str(token) or time.time() - dato.get('t', 0) > VIGENCIA_CHALLENGE:
        return None
    return bytes.fromhex(dato['ch'])

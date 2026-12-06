"""Vistas del control de asistencia. Acceso público vía link único por
empleado (token UUID) -- no requieren login, el token ya identifica al
empleado. El link debe compartirse solo con el empleado correspondiente
(por WhatsApp, código QR impreso, etc.) ya que actúa como credencial."""

import json
from datetime import datetime, timedelta

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.templatetags import tz
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import biometria
from .horarios import fecha_de_jornada, horario_esperado, registro_abierto
from .models import Empleado, Incidencia, RegistroAsistencia, UbicacionEnVivo
from .utils import calcular_distancia_metros


def _json_dict(request):
    """Lee el cuerpo JSON de la petición; si no es un objeto JSON válido lanza ValueError
    (JSONDecodeError y UnicodeDecodeError son subclases) para responder 400 en vez de 500."""
    data = json.loads(request.body)
    if not isinstance(data, dict):
        raise json.JSONDecodeError('Se esperaba un objeto JSON', '', 0)
    return data


def _coordenada(valor, limite):
    """Convierte lat/lng a float. Si viene vacío, no es número o está fuera de rango regresa None
    (se registra la marca sin ubicación, igual que cuando el navegador no da coordenadas)."""
    try:
        numero = float(valor)
    except (TypeError, ValueError):
        return None
    if numero != numero or abs(numero) > limite:  # NaN o fuera de rango
        return None
    return numero


def marcar_asistencia(request, token):
    """Página que ve el empleado en su celular al abrir su link único."""
    empleado = get_object_or_404(Empleado, token_asistencia=token, activo=True)
    ahora = timezone.localtime()
    # Jornada en curso (puede ser de ayer si el turno cruza la medianoche) o, si no hay, la de hoy
    registro = registro_abierto(empleado, ahora) or RegistroAsistencia.objects.filter(
        empleado=empleado, fecha=fecha_de_jornada(empleado, ahora)).first()

    en_comida = bool(registro and registro.hora_inicio_comida and not registro.hora_fin_comida)

    contexto = {
        'empleado': empleado,
        'registro': registro,
        'puede_marcar_entrada': registro is None or registro.hora_entrada is None,
        'puede_marcar_inicio_comida': bool(
            registro and registro.hora_entrada and not registro.hora_salida
            and not registro.hora_inicio_comida
        ),
        'puede_marcar_fin_comida': en_comida,
        # Se puede marcar salida aunque se haya olvidado el regreso de comer (si no, el empleado
        # quedaría atrapado y la jornada se perdería); en ese caso la comida no se descuenta.
        'puede_marcar_salida': bool(registro and registro.hora_entrada and not registro.hora_salida),
        'ya_completo': bool(registro and registro.hora_entrada and registro.hora_salida),
        'token': token,
        'bio_activa': biometria.activa(empleado),
        'bio_inscrito': biometria.activa(empleado) and empleado.credenciales_bio.exists(),
    }
    return render(request, 'empleados/marcar_asistencia.html', contexto)


def _registrar_retardo_si_aplica(empleado, ahora, fecha):
    """Crea una Incidencia tipo 'retardo' automáticamente si la hora de
    entrada real pasa la hora esperada (del turno que le toca ese día) + tolerancia.
    No duplica si ya existe una incidencia de retardo para ese empleado ese día.
    Si ese día no le toca trabajar (descanso/festivo) no hay retardo."""
    horario = horario_esperado(empleado, fecha)
    if not horario or not horario['entrada']:
        return

    limite = horario['entrada'] + timedelta(minutes=horario['tolerancia'])

    if ahora > limite:
        Incidencia.objects.get_or_create(
            empleado=empleado,
            tipo='retardo',
            fecha=fecha,
            defaults={
                'descripcion': f"Retardo detectado automáticamente por el checador: entró a las {timezone.localtime(ahora).strftime('%H:%M')} "
                               f"(esperado: {timezone.localtime(horario['entrada']).strftime('%H:%M')})"
            }
        )


def _marcar_entrada(empleado, lat, lng, kiosco=None):
    """Registra la marca (la usan el link personal y el kiosco). Devuelve un JsonResponse."""
    ahora = timezone.localtime()
    fecha = fecha_de_jornada(empleado, ahora)

    abierto = registro_abierto(empleado, ahora)
    if abierto:
        if abierto.fecha == fecha:
            return JsonResponse({'error': 'Ya marcaste tu entrada hoy.'}, status=400)
        return JsonResponse({
            'error': f"Tienes una jornada abierta desde las {timezone.localtime(abierto.hora_entrada):%H:%M}. Marca tu salida primero."
        }, status=400)

    registro, _creado = RegistroAsistencia.objects.get_or_create(empleado=empleado, fecha=fecha)

    if registro.hora_entrada:
        return JsonResponse({'error': 'Ya marcaste tu entrada hoy.'}, status=400)

    registro.hora_entrada = ahora
    registro.lat_entrada = lat
    registro.lng_entrada = lng

    empresa = empleado.empresa
    if lat is not None and lng is not None and empresa and empresa.lat_oficina and empresa.lng_oficina:
        distancia = calcular_distancia_metros(lat, lng, empresa.lat_oficina, empresa.lng_oficina)
        registro.distancia_metros_entrada = distancia
        registro.dentro_de_rango_entrada = distancia <= empresa.radio_permitido_metros
    else:
        # Sin ubicación de oficina configurada, o el navegador no dio
        # coordenadas: se registra igual, sin poder validar el rango.
        registro.dentro_de_rango_entrada = None

    if kiosco is not None:
        registro.kiosco = kiosco
    registro.save()

    _registrar_retardo_si_aplica(empleado, ahora, fecha)

    mensaje = "✅ Entrada registrada correctamente."
    if registro.dentro_de_rango_entrada is False:
        mensaje += " ⚠️ Pareces estar fuera del rango permitido; quedó marcado para revisión."

    return JsonResponse({'ok': True, 'mensaje': mensaje, 'hora': ahora.strftime('%H:%M')})


@require_POST
def api_marcar_entrada(request, token):
    empleado = get_object_or_404(Empleado, token_asistencia=token, activo=True)

    try:
        data = _json_dict(request)
    except ValueError:
        return JsonResponse({'error': 'Solicitud inválida.'}, status=400)

    lat = _coordenada(data.get('lat'), 90)
    lng = _coordenada(data.get('lng'), 180)
    bloqueo = biometria.exigir(request, empleado)
    if bloqueo:
        return bloqueo
    respuesta = _marcar_entrada(empleado, lat, lng)
    biometria.consumir(request, respuesta, empleado)
    return respuesta


def _marcar_salida(empleado, lat, lng, kiosco=None):
    """Registra la marca (la usan el link personal y el kiosco). Devuelve un JsonResponse."""
    hoy = timezone.localdate()
    ahora = timezone.localtime()

    registro = registro_abierto(empleado, ahora)
    if not registro:
        if RegistroAsistencia.objects.filter(empleado=empleado, fecha=hoy, hora_salida__isnull=False).exists():
            return JsonResponse({'error': 'Ya marcaste tu salida hoy.'}, status=400)
        return JsonResponse({'error': 'Primero debes marcar tu entrada.'}, status=400)

    registro.hora_salida = ahora
    registro.lat_salida = lat
    registro.lng_salida = lng

    empresa = empleado.empresa
    if lat is not None and lng is not None and empresa and empresa.lat_oficina and empresa.lng_oficina:
        distancia = calcular_distancia_metros(lat, lng, empresa.lat_oficina, empresa.lng_oficina)
        registro.distancia_metros_salida = distancia
        registro.dentro_de_rango_salida = distancia <= empresa.radio_permitido_metros
    else:
        registro.dentro_de_rango_salida = None

    if kiosco is not None:
        registro.kiosco = kiosco
    registro.save()

    mensaje = "✅ Salida registrada correctamente."
    if registro.hora_inicio_comida and not registro.hora_fin_comida:
        mensaje += " ⚠️ No registraste tu regreso de comer; esa comida no se descuenta y quedó marcada para revisión."
    if registro.dentro_de_rango_salida is False:
        mensaje += " ⚠️ Pareces estar fuera del rango permitido; quedó marcado para revisión."

    return JsonResponse({'ok': True, 'mensaje': mensaje, 'hora': ahora.strftime('%H:%M')})


@require_POST
def api_marcar_salida(request, token):
    empleado = get_object_or_404(Empleado, token_asistencia=token, activo=True)

    try:
        data = _json_dict(request)
    except ValueError:
        return JsonResponse({'error': 'Solicitud inválida.'}, status=400)

    lat = _coordenada(data.get('lat'), 90)
    lng = _coordenada(data.get('lng'), 180)
    bloqueo = biometria.exigir(request, empleado)
    if bloqueo:
        return bloqueo
    respuesta = _marcar_salida(empleado, lat, lng)
    biometria.consumir(request, respuesta, empleado)
    return respuesta


def _marcar_inicio_comida(empleado, lat, lng, kiosco=None):
    """Registra la marca (la usan el link personal y el kiosco). Devuelve un JsonResponse."""
    hoy = timezone.localdate()
    ahora = timezone.localtime()

    registro = registro_abierto(empleado, ahora)
    if not registro:
        if RegistroAsistencia.objects.filter(empleado=empleado, fecha=hoy, hora_salida__isnull=False).exists():
            return JsonResponse({'error': 'Ya marcaste tu salida hoy, no puedes registrar comida.'}, status=400)
        return JsonResponse({'error': 'Primero debes marcar tu entrada.'}, status=400)
    if registro.hora_inicio_comida:
        return JsonResponse({'error': 'Ya marcaste tu salida a comer hoy.'}, status=400)

    registro.hora_inicio_comida = ahora
    registro.lat_inicio_comida = lat
    registro.lng_inicio_comida = lng

    empresa = empleado.empresa
    if lat is not None and lng is not None and empresa and empresa.lat_oficina and empresa.lng_oficina:
        distancia = calcular_distancia_metros(lat, lng, empresa.lat_oficina, empresa.lng_oficina)
        registro.distancia_metros_inicio_comida = distancia
        registro.dentro_de_rango_inicio_comida = distancia <= empresa.radio_permitido_metros
    else:
        registro.dentro_de_rango_inicio_comida = None

    if kiosco is not None:
        registro.kiosco = kiosco
    registro.save()
    return JsonResponse({'ok': True, 'mensaje': "🍽️ Salida a comer registrada.", 'hora': ahora.strftime('%H:%M')})


@require_POST
def api_marcar_inicio_comida(request, token):
    empleado = get_object_or_404(Empleado, token_asistencia=token, activo=True)

    try:
        data = _json_dict(request)
    except ValueError:
        return JsonResponse({'error': 'Solicitud inválida.'}, status=400)

    lat = _coordenada(data.get('lat'), 90)
    lng = _coordenada(data.get('lng'), 180)
    bloqueo = biometria.exigir(request, empleado)
    if bloqueo:
        return bloqueo
    respuesta = _marcar_inicio_comida(empleado, lat, lng)
    biometria.consumir(request, respuesta, empleado)
    return respuesta


def _marcar_fin_comida(empleado, lat, lng, kiosco=None):
    """Registra la marca (la usan el link personal y el kiosco). Devuelve un JsonResponse."""
    hoy = timezone.localdate()
    ahora = timezone.localtime()

    registro = registro_abierto(empleado, ahora)
    if not registro or not registro.hora_inicio_comida:
        return JsonResponse({'error': 'Primero debes marcar tu salida a comer.'}, status=400)
    if registro.hora_fin_comida:
        return JsonResponse({'error': 'Ya marcaste tu regreso de comer hoy.'}, status=400)

    registro.hora_fin_comida = ahora
    registro.lat_fin_comida = lat
    registro.lng_fin_comida = lng

    empresa = empleado.empresa
    if lat is not None and lng is not None and empresa and empresa.lat_oficina and empresa.lng_oficina:
        distancia = calcular_distancia_metros(lat, lng, empresa.lat_oficina, empresa.lng_oficina)
        registro.distancia_metros_fin_comida = distancia
        registro.dentro_de_rango_fin_comida = distancia <= empresa.radio_permitido_metros
    else:
        registro.dentro_de_rango_fin_comida = None

    if kiosco is not None:
        registro.kiosco = kiosco
    registro.save()
    return JsonResponse({'ok': True, 'mensaje': "✅ Regreso de comer registrado.", 'hora': ahora.strftime('%H:%M')})


@require_POST
def api_marcar_fin_comida(request, token):
    empleado = get_object_or_404(Empleado, token_asistencia=token, activo=True)

    try:
        data = _json_dict(request)
    except ValueError:
        return JsonResponse({'error': 'Solicitud inválida.'}, status=400)

    lat = _coordenada(data.get('lat'), 90)
    lng = _coordenada(data.get('lng'), 180)
    bloqueo = biometria.exigir(request, empleado)
    if bloqueo:
        return bloqueo
    respuesta = _marcar_fin_comida(empleado, lat, lng)
    biometria.consumir(request, respuesta, empleado)
    return respuesta


@require_POST
def api_actualizar_ubicacion(request, token):
    empleado = get_object_or_404(Empleado, token_asistencia=token, activo=True)

    try:
        data = _json_dict(request)
    except ValueError:
        return JsonResponse({'error': 'Solicitud inválida.'}, status=400)

    lat = _coordenada(data.get('lat'), 90)
    lng = _coordenada(data.get('lng'), 180)

    if lat is None or lng is None:
        return JsonResponse({'error': 'Sin coordenadas.'}, status=400)

    ubicacion, _creada = UbicacionEnVivo.objects.get_or_create(empleado=empleado)
    ubicacion.lat = lat
    ubicacion.lng = lng

    empresa = empleado.empresa
    if empresa and empresa.lat_oficina and empresa.lng_oficina:
        distancia = calcular_distancia_metros(lat, lng, empresa.lat_oficina, empresa.lng_oficina)
        ubicacion.distancia_metros = distancia
        ubicacion.dentro_de_zona = distancia <= empresa.radio_permitido_metros
    else:
        ubicacion.dentro_de_zona = None

    ubicacion.save()
    return JsonResponse({'ok': True})


MINUTOS_CONSIDERADO_VIGENTE = 2  # si no hay ping más reciente que esto, se considera "sin datos"


@login_required
def api_ubicaciones_en_vivo(request):
    """Devuelve el estatus de ubicación de los empleados activos de la
    empresa del usuario -- en vivo si el ping es reciente, o la última
    ubicación conocida si el checador está cerrado."""
    empresa = request.user.perfilusuario.empresa
    limite = tz.now() - timedelta(minutes=MINUTOS_CONSIDERADO_VIGENTE)

    ubicaciones = UbicacionEnVivo.objects.filter(
        empleado__empresa=empresa, empleado__activo=True,
    ).select_related('empleado')

    datos = {}
    for u in ubicaciones:
        vigente = u.actualizado_en >= limite
        datos[u.empleado_id] = {
            'dentro_de_zona': u.dentro_de_zona,   # siempre se manda, viva o no
            'vigente': vigente,
            'actualizado_en': tz.localtime(u.actualizado_en).strftime('%H:%M:%S'),
            'actualizado_fecha': tz.localtime(u.actualizado_en).strftime('%d/%m/%Y'),
        }

    return JsonResponse({'ubicaciones': datos})
"""Horario esperado de un empleado en una fecha: turnos, descansos, festivos y
jornadas que cruzan la medianoche. Es la única fuente de verdad para decidir
si hoy "le toca" trabajar (faltas) y a qué hora debía entrar (retardos)."""

import datetime as dt

from django.utils import timezone

from .models import AsignacionTurno, Empleado, RegistroAsistencia

# Una jornada abierta (con entrada y sin salida) se considera "en curso" hasta
# este número de horas. Pasado ese tiempo se asume salida olvidada. La LFT limita
# la jornada total (con extras) a 12 horas; el resto es margen.
MAX_HORAS_JORNADA_ABIERTA = 16


# ---------------------------------------------------------------- festivos
def _n_lunes(anio, mes, n):
    """n-ésimo lunes del mes."""
    d = dt.date(anio, mes, 1)
    d += dt.timedelta(days=(0 - d.weekday()) % 7)
    return d + dt.timedelta(weeks=n - 1)


def es_festivo_oficial(fecha):
    """Días de descanso obligatorio (art. 74 LFT): 1 ene, 1er lunes feb, 3er lunes mar,
    1 may, 16 sep, 3er lunes nov, 25 dic y, cada seis años desde 2024, 1 oct."""
    a = fecha.year
    fijos = {(1, 1), (5, 1), (9, 16), (12, 25)}
    if (fecha.month, fecha.day) in fijos:
        return True
    if a >= 2024 and (a - 2024) % 6 == 0 and (fecha.month, fecha.day) == (10, 1):
        return True
    return fecha in {_n_lunes(a, 2, 1), _n_lunes(a, 3, 3), _n_lunes(a, 11, 3)}


# ---------------------------------------------------------- horario esperado
def _aware(fecha, hora):
    naive = dt.datetime.combine(fecha, hora)
    return timezone.make_aware(naive) if timezone.is_naive(naive) else naive


def _desde_turno(turno, fecha):
    entrada = _aware(fecha, turno.hora_entrada)
    salida_fecha = fecha + dt.timedelta(days=1) if turno.cruza_medianoche else fecha
    return {
        'entrada': entrada,
        'salida': _aware(salida_fecha, turno.hora_salida),
        'tolerancia': turno.tolerancia_minutos,
        'turno': turno,
        'cruza_medianoche': turno.cruza_medianoche,
    }


def horario_esperado(empleado, fecha, asignaciones=None):
    """Devuelve None si NO se espera que trabaje ese día (descanso, o festivo sin
    asignación), o un diccionario con 'entrada' y 'salida' (datetimes con zona;
    pueden ser None si el empleado no tiene horas configuradas), 'tolerancia',
    'turno' y 'cruza_medianoche'.

    Prioridad: 1) calendario (AsignacionTurno), 2) modo semanal.
    `asignaciones` (opcional): dict {fecha: AsignacionTurno} ya cargado, para no consultar por cada día."""
    if asignaciones is None:
        asignacion = AsignacionTurno.objects.filter(empleado=empleado, fecha=fecha).select_related('turno').first()
    else:
        asignacion = asignaciones.get(fecha)
    if asignacion is not None:
        return _desde_turno(asignacion.turno, fecha) if asignacion.turno else None

    if empleado.modo_horario == Empleado.MODO_ROTATIVO:
        return None  # rotativo sin asignación ese día: no se le exige nada

    if fecha.weekday() not in empleado.dias_laborales_lista or es_festivo_oficial(fecha):
        return None

    if empleado.turno_id and empleado.turno.activo:
        return _desde_turno(empleado.turno, fecha)

    # Compatibilidad: horas esperadas sueltas del empleado (como antes de los turnos)
    entrada = salida = None
    cruza = False
    if empleado.hora_entrada_esperada:
        entrada = _aware(fecha, empleado.hora_entrada_esperada)
    if empleado.hora_salida_esperada and empleado.hora_entrada_esperada:
        cruza = empleado.hora_salida_esperada <= empleado.hora_entrada_esperada
        salida = _aware(fecha + dt.timedelta(days=1) if cruza else fecha, empleado.hora_salida_esperada)
    return {
        'entrada': entrada, 'salida': salida, 'tolerancia': empleado.tolerancia_minutos,
        'turno': None, 'cruza_medianoche': cruza,
    }


# --------------------------------------------------------- jornada abierta
def registro_abierto(empleado, ahora=None):
    """Jornada en curso: la última con entrada, sin salida y dentro del tiempo máximo."""
    ahora = ahora or timezone.localtime()
    limite = ahora - dt.timedelta(hours=MAX_HORAS_JORNADA_ABIERTA)
    return (
        RegistroAsistencia.objects.filter(
            empleado=empleado, hora_entrada__isnull=False, hora_salida__isnull=True,
            hora_entrada__gte=limite,
        ).order_by('-hora_entrada').first()
    )


def fecha_de_jornada(empleado, ahora=None):
    """Fecha a la que pertenece una entrada hecha ahora. Casi siempre es hoy; solo si
    llega tarde a un turno nocturno de AYER que aún no termina (ej. entra 00:30 a un
    turno 19:00-07:00) la entrada cuenta para ayer."""
    ahora = ahora or timezone.localtime()
    hoy = ahora.date()
    ayer = hoy - dt.timedelta(days=1)
    h_ayer = horario_esperado(empleado, ayer)
    if (
        h_ayer and h_ayer['cruza_medianoche'] and h_ayer['salida'] and ahora < h_ayer['salida']
        and not RegistroAsistencia.objects.filter(
            empleado=empleado, fecha=ayer, hora_entrada__isnull=False).exists()
    ):
        return ayer
    return hoy

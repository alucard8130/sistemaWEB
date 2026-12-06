"""Saldo de vacaciones por antigüedad (art. 76 LFT, reforma 'vacaciones dignas' 2023).

Días por años de servicio cumplidos: 1 año = 12, 2 = 14, 3 = 16, 4 = 18, 5 = 20;
de 6 a 10 = 22 y, de ahí, +2 días cada 5 años. La prima vacacional es de al menos 25%
del salario de esos días (se calcula en la nómina, no aquí). Las vacaciones deben
otorgarse dentro de los 6 meses siguientes al cumplir cada año de servicio (art. 81).

Se evalúa SOLO el periodo en curso (del último aniversario al siguiente): lo tomado en
años anteriores a la fecha en que se empezó a usar el sistema no se reconstruye.
"""
import calendar
import datetime as dt

from .models import AsignacionTurno, Incidencia

MESES_PARA_OTORGARLAS = 6


def dias_por_antiguedad(anios):
    if anios < 1:
        return 0
    if anios <= 5:
        return 10 + 2 * anios
    return 22 + 2 * ((anios - 6) // 5)


def _sumar_anios(fecha, anios):
    try:
        return fecha.replace(year=fecha.year + anios)
    except ValueError:  # 29 de febrero
        return fecha.replace(year=fecha.year + anios, day=28)


def _sumar_meses(fecha, meses):
    m = fecha.month - 1 + meses
    anio, mes = fecha.year + m // 12, m % 12 + 1
    return dt.date(anio, mes, min(fecha.day, calendar.monthrange(anio, mes)[1]))


def anios_cumplidos(ingreso, hoy):
    anios = hoy.year - ingreso.year
    if _sumar_anios(ingreso, anios) > hoy:
        anios -= 1
    return max(anios, 0)


def saldo_vacaciones(empleado, hoy=None):
    """Diccionario con el estado de vacaciones del periodo en curso."""
    hoy = hoy or dt.date.today()
    ingreso = empleado.fecha_ingreso
    base = {'empleado': empleado, 'ingreso': ingreso}
    if not ingreso:
        return {**base, 'estado': 'sin_fecha', 'anios': None}
    anios = anios_cumplidos(ingreso, hoy) if ingreso <= hoy else 0
    if anios < 1:
        return {**base, 'estado': 'sin_derecho', 'anios': 0, 'proximo': _sumar_anios(ingreso, 1)}

    inicio = _sumar_anios(ingreso, anios)
    fin = _sumar_anios(ingreso, anios + 1)
    derecho = dias_por_antiguedad(anios)
    tomados = sum(
        i.dias or 0 for i in Incidencia.objects.filter(
            empleado=empleado, tipo='vacaciones', fecha__gte=inicio, fecha__lt=fin)
    )
    saldo = derecho - tomados
    limite = _sumar_meses(inicio, MESES_PARA_OTORGARLAS)
    if saldo <= 0:
        estado = 'al_corriente'
    elif hoy > limite:
        estado = 'vencido'
    else:
        estado = 'pendiente'
    return {
        **base, 'estado': estado, 'anios': anios, 'derecho': derecho, 'tomados': tomados,
        'saldo': saldo, 'periodo_inicio': inicio, 'periodo_fin': fin, 'limite': limite,
        'proximo': fin, 'proximo_derecho': dias_por_antiguedad(anios + 1),
    }


def fecha_fin_vacaciones(empleado, inicio, dias):
    """Ultimo dia de vacaciones al contar `dias` DIAS DE TRABAJO a partir de `inicio`.

    No se cuentan los descansos del empleado (semanales o de su calendario) ni los festivos
    oficiales, porque no son dias de vacaciones. Devuelve un diccionario con:
      fin      -- fecha del ultimo dia de vacaciones
      regreso  -- primer dia que le toca volver a trabajar
      metodo   -- 'laborales', o 'naturales' si no se pudo leer su horario (rotativo sin calendario,
                  sin dias laborales marcados): entonces se cuentan dias corridos
    """
    from .horarios import horario_esperado

    dias = int(dias or 0)
    if dias < 1:
        return None
    limite = inicio + dt.timedelta(days=dias * 7 + 60)
    asignaciones = {
        a.fecha: a for a in AsignacionTurno.objects.filter(
            empleado=empleado, fecha__gte=inicio, fecha__lte=limite).select_related('turno')
    }
    contados = 0
    fin = None
    dia = inicio
    while dia <= limite:
        if horario_esperado(empleado, dia, asignaciones) is not None:
            contados += 1
            if contados == dias:
                fin = dia
                break
        dia += dt.timedelta(days=1)

    if fin is None:
        fin = inicio + dt.timedelta(days=dias - 1)
        return {'fin': fin, 'regreso': fin + dt.timedelta(days=1), 'metodo': 'naturales'}

    regreso = fin + dt.timedelta(days=1)
    for _ in range(60):
        if horario_esperado(empleado, regreso, asignaciones) is not None:
            break
        regreso += dt.timedelta(days=1)
    else:
        regreso = fin + dt.timedelta(days=1)
    return {'fin': fin, 'regreso': regreso, 'metodo': 'laborales'}

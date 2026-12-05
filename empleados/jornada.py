"""Horas trabajadas, jornada legal y horas extra por semana.

Todos los topes legales viven AQUI, en un solo lugar, para ajustarlos si la ley o
su interpretación cambia. Reforma laboral (DOF 1-may-2026): la jornada semanal baja
de 48 a 46 h en 2027, 44 en 2028, 42 en 2029 y 40 en 2030 (transitorio segundo). Horas
extra al doble (art. 66): tope semanal de 9 h en 2026 y 2027, 10 en 2028, 11 en 2029 y
12 en 2030 (transitorio cuarto), hasta 4 h al día y en máximo 4 días de la semana; las que
excedan el tope se pagan al triple (art. 68) y hasta 4 h por semana. Verifica siempre con
tu abogado o contador antes de pagar o descontar con base en estos números: el sistema
AVISA, no decide por ti.
"""
import datetime as dt
from decimal import Decimal

from .horarios import horario_esperado
from .models import AsignacionTurno, RegistroAsistencia

# Jornada semanal máxima legal por año (horas). Desde 2030, 40.
JORNADA_SEMANAL_LEGAL = {2026: 48, 2027: 46, 2028: 44, 2029: 42}
JORNADA_SEMANAL_FINAL = 40

TOPE_JORNADA_DIARIA_TOTAL = 12   # horas máximas en un día, contando extras
TOPE_EXTRAS_DIARIAS = 4          # horas extra máximas por día (art. 66 reformado; antes 3)
MAX_DIAS_CON_EXTRAS = 4          # días de la semana en que se pueden hacer horas extra (antes 3)
HORAS_TRIPLES_MAX_SEMANA = 4     # horas que pasan del tope semanal y se pagan al triple (art. 68)
MINIMO_EXTRA_MINUTOS = 15        # menos que esto no se cuenta como extra (ruido de marcado)
UMBRAL_AVISO = 0.8               # a partir del 80% de un tope se muestra aviso amarillo
DESCONTAR_COMIDA_DEL_TOTAL = True  # resta el tiempo de comida marcado de las horas trabajadas


def jornada_semanal_legal(anio):
    if anio >= 2030:
        return JORNADA_SEMANAL_FINAL
    return JORNADA_SEMANAL_LEGAL.get(anio, 48)


# Tope semanal de horas extra al doble por año (transitorio cuarto del decreto). Desde 2030, 12.
TOPE_EXTRAS_SEMANALES = {2026: 9, 2027: 9, 2028: 10, 2029: 11}
TOPE_EXTRAS_SEMANALES_FINAL = 12


def tope_extras_semanales(anio):
    if anio >= 2030:
        return TOPE_EXTRAS_SEMANALES_FINAL
    return TOPE_EXTRAS_SEMANALES.get(anio, 9)


def lunes_de(fecha):
    return fecha - dt.timedelta(days=fecha.weekday())


def _horas(delta):
    return round(delta.total_seconds() / 3600, 2)


def horas_del_registro(registro):
    """(presencia_horas, trabajadas_horas) o (None, None) si no hay entrada y salida válidas.
    presencia = entrada a salida. trabajadas = presencia menos la comida marcada."""
    if not registro or not registro.hora_entrada or not registro.hora_salida:
        return None, None
    if registro.hora_salida <= registro.hora_entrada:
        return None, None
    presencia = registro.hora_salida - registro.hora_entrada
    trabajadas = presencia
    if DESCONTAR_COMIDA_DEL_TOTAL and registro.hora_inicio_comida and registro.hora_fin_comida \
            and registro.hora_fin_comida > registro.hora_inicio_comida:
        trabajadas = presencia - (registro.hora_fin_comida - registro.hora_inicio_comida)
    return _horas(presencia), max(_horas(trabajadas), 0)


def resumen_semana(empleado, lunes, registros=None, asignaciones=None):
    """Resumen de la semana lunes-domingo de un empleado.

    registros: dict {fecha: RegistroAsistencia} ya cargado (opcional).
    asignaciones: dict {fecha: AsignacionTurno} ya cargado (opcional)."""
    domingo = lunes + dt.timedelta(days=6)
    if registros is None:
        registros = {r.fecha: r for r in RegistroAsistencia.objects.filter(
            empleado=empleado, fecha__gte=lunes, fecha__lte=domingo)}
    if asignaciones is None:
        asignaciones = {a.fecha: a for a in AsignacionTurno.objects.filter(
            empleado=empleado, fecha__gte=lunes, fecha__lte=domingo).select_related('turno')}

    anio = domingo.year  # la semana se evalúa con el año en que termina
    legal = jornada_semanal_legal(anio)
    tope_extras = tope_extras_semanales(anio)

    dias = []
    total_trabajadas = 0.0
    total_extras = 0.0
    alertas = []  # (nivel, texto)  nivel: 'alerta' | 'aviso' | 'info'

    for n in range(7):
        fecha = lunes + dt.timedelta(days=n)
        registro = registros.get(fecha)
        horario = horario_esperado(empleado, fecha, asignaciones)
        presencia, trabajadas = horas_del_registro(registro)

        programadas = None
        if horario and horario.get('entrada') and horario.get('salida'):
            programadas = _horas(horario['salida'] - horario['entrada'])

        extra = None
        descanso_trabajado = False
        if presencia is not None:
            if horario is None:
                descanso_trabajado = True
            elif programadas is not None:
                exceso = presencia - programadas
                extra = round(exceso, 2) if exceso * 60 >= MINIMO_EXTRA_MINUTOS else 0.0
        sin_salida = bool(registro and registro.hora_entrada and not registro.hora_salida)

        dia_alertas = []
        if presencia is not None and presencia > TOPE_JORNADA_DIARIA_TOTAL:
            dia_alertas.append(('alerta', f"Jornada de {presencia:g} h: rebasa el máximo de {TOPE_JORNADA_DIARIA_TOTAL} h."))
        if extra and extra > TOPE_EXTRAS_DIARIAS:
            dia_alertas.append(('alerta', f"{extra:g} h extra en el día: rebasa el máximo de {TOPE_EXTRAS_DIARIAS} h."))
        if sin_salida:
            motivo = "salida olvidada" if registro.salida_olvidada else "sin salida"
            dia_alertas.append(('aviso', f"Entrada sin salida ({motivo}); no suma horas hasta corregirla."))
        if registro and registro.hora_salida and registro.hora_inicio_comida and not registro.hora_fin_comida:
            dia_alertas.append(('aviso', "Salió sin registrar el regreso de comer; la comida no se descontó. Corrígela si procede."))
        if descanso_trabajado:
            dia_alertas.append(('info', "Trabajó en día de descanso o festivo: revisa si procede pago especial."))

        if trabajadas:
            total_trabajadas += trabajadas
        if extra:
            total_extras += extra
        alertas.extend((nivel, f"{fecha:%d/%m}: {texto}") for nivel, texto in dia_alertas)
        dias.append({
            'fecha': fecha, 'registro': registro, 'programadas': programadas,
            'presencia': presencia, 'trabajadas': trabajadas, 'extra': extra,
            'descanso_trabajado': descanso_trabajado, 'sin_salida': sin_salida,
            'descanso': horario is None and registro is None,
            'alertas': dia_alertas,
        })

    total_trabajadas = round(total_trabajadas, 2)
    total_extras = round(total_extras, 2)
    exceso_legal = round(max(total_trabajadas - legal, 0), 2)

    dias_con_extra = sum(1 for d in dias if d['extra'])
    if dias_con_extra > MAX_DIAS_CON_EXTRAS:
        alertas.append(('alerta', f"Horas extra en {dias_con_extra} días de la semana: el máximo es {MAX_DIAS_CON_EXTRAS} días."))
    if total_extras > tope_extras + HORAS_TRIPLES_MAX_SEMANA:
        alertas.append(('alerta', f"Semana con {total_extras:g} h extra: rebasa el máximo semanal de {tope_extras} h "
                                  f"y aun contando {HORAS_TRIPLES_MAX_SEMANA} h al triple."))
    elif total_extras > tope_extras:
        alertas.append(('alerta', f"Semana con {total_extras:g} h extra: rebasa el máximo semanal de {tope_extras} h; "
                                  f"las {total_extras - tope_extras:g} h que pasan se pagan al triple (art. 68, hasta {HORAS_TRIPLES_MAX_SEMANA} h)."))
    elif total_extras >= tope_extras * UMBRAL_AVISO:
        alertas.append(('aviso', f"Semana con {total_extras:g} h extra: cerca del máximo semanal de {tope_extras} h."))
    if exceso_legal > 0:
        alertas.append(('aviso', f"Trabajó {total_trabajadas:g} h; la jornada legal {anio} es de {legal} h "
                                 f"({exceso_legal:g} h por arriba)."))

    # Desglose de pago de las horas extra (art. 66 y 68): al doble hasta el tope, al triple lo que pasa
    # (hasta HORAS_TRIPLES_MAX_SEMANA); lo que pase de ahi no tiene cobertura legal y ya genera alerta.
    extras_dobles = round(min(total_extras, tope_extras), 2)
    extras_triples = round(min(max(total_extras - tope_extras, 0), HORAS_TRIPLES_MAX_SEMANA), 2)
    extras_sobrantes = round(max(total_extras - tope_extras - HORAS_TRIPLES_MAX_SEMANA, 0), 2)

    nivel = 'ok'
    if any(n == 'alerta' for n, _ in alertas):
        nivel = 'alerta'
    elif any(n == 'aviso' for n, _ in alertas):
        nivel = 'aviso'

    return {
        'empleado': empleado, 'lunes': lunes, 'domingo': domingo, 'dias': dias,
        'total_trabajadas': total_trabajadas, 'total_extras': total_extras,
        'jornada_legal': legal, 'tope_extras': tope_extras, 'exceso_legal': exceso_legal,
        'extras_dobles': extras_dobles, 'extras_triples': extras_triples, 'extras_sobrantes': extras_sobrantes,
        'alertas': alertas, 'nivel': nivel,
    }

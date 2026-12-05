"""Lógica de detección automática de faltas y salidas olvidadas."""
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from .horarios import MAX_HORAS_JORNADA_ABIERTA, horario_esperado
from .models import Empleado, Incidencia, RegistroAsistencia

# Tipos de incidencia que justifican no haber checado entrada ese día.
# OJO: 'dias festivos' y 'descanso' NO van aquí -- significan que el
# empleado SÍ trabajó ese día (festivo/descanso trabajado), no que estuvo
# ausente con permiso.
TIPOS_QUE_EXCUSAN_FALTA = ['permiso', 'vacaciones', 'incapacidad']

DESCRIPCION_SALIDA_OLVIDADA = (
    "Salida olvidada: la jornada quedó abierta (sin marcar salida) más de "
    f"{MAX_HORAS_JORNADA_ABIERTA} horas. Revisar y corregir con el empleado."
)


def detectar_y_registrar_faltas(fecha, empresa=None, ahora=None):
    """
    Para la fecha dada, revisa todos los empleados activos (de la empresa
    indicada, o todos si no se especifica) y crea una Incidencia tipo
    'falta' para quien debía trabajar ese día y no tenga una entrada
    registrada -- a menos que ya tenga una incidencia que lo justifique
    (permiso, vacaciones, incapacidad) cubriendo esa fecha.

    "Debía trabajar" se decide con su horario (turno, descansos semanales,
    calendario rotativo y festivos oficiales): un día de descanso nunca es falta.
    Solo se evalúa cuando su turno de ese día ya terminó; si el empleado no tiene
    horas configuradas, cuando el día ya pasó.

    Devuelve la lista de empleados a los que se les creó una falta nueva
    (no cuenta los que ya la tenían de antes, para evitar reportar
    duplicados en ejecuciones repetidas).
    """
    ahora = ahora or timezone.localtime()
    empleados = Empleado.objects.filter(activo=True).select_related('turno')
    if empresa:
        empleados = empleados.filter(empresa=empresa)

    faltas_creadas = []

    for empleado in empleados:
        horario = horario_esperado(empleado, fecha)
        if horario is None:
            continue  # descanso, festivo o rotativo sin turno ese día

        # ¿Ya terminó el turno de ese día?
        if horario['salida']:
            if ahora < horario['salida']:
                continue
        elif fecha >= ahora.date():
            continue

        tiene_entrada = RegistroAsistencia.objects.filter(
            empleado=empleado, fecha=fecha, hora_entrada__isnull=False,
        ).exists()
        if tiene_entrada:
            continue

        tiene_excusa = Incidencia.objects.filter(
            empleado=empleado, tipo__in=TIPOS_QUE_EXCUSAN_FALTA, fecha__lte=fecha,
        ).filter(
            Q(fecha_fin__gte=fecha) | Q(fecha_fin__isnull=True, fecha=fecha)
        ).exists()
        if tiene_excusa:
            continue

        incidencia, creada = Incidencia.objects.get_or_create(
            empleado=empleado,
            tipo='falta',
            fecha=fecha,
            defaults={'descripcion': 'Falta detectada automáticamente: no se registró entrada ese día.'}
        )
        if creada:
            faltas_creadas.append(empleado)

    return faltas_creadas


def marcar_salidas_olvidadas(empresa=None, ahora=None):
    """Marca como salida_olvidada las jornadas con entrada y sin salida que ya pasaron
    el tiempo máximo, y deja una Incidencia ('otro') para que alguien las revise.
    NO inventa una hora de salida: el registro queda tal cual lo marcó el empleado.
    Devuelve la lista de registros marcados."""
    ahora = ahora or timezone.localtime()
    limite = ahora - timedelta(hours=MAX_HORAS_JORNADA_ABIERTA)
    registros = RegistroAsistencia.objects.filter(
        hora_entrada__isnull=False, hora_salida__isnull=True,
        hora_entrada__lt=limite, salida_olvidada=False, empleado__activo=True,
    ).select_related('empleado')
    if empresa:
        registros = registros.filter(empleado__empresa=empresa)

    marcados = []
    for registro in registros:
        registro.salida_olvidada = True
        registro.save(update_fields=['salida_olvidada'])
        Incidencia.objects.get_or_create(
            empleado=registro.empleado, tipo='otro', fecha=registro.fecha,
            descripcion=DESCRIPCION_SALIDA_OLVIDADA,
        )
        marcados.append(registro)
    return marcados
"""Horas y jornada por semana, alertas de topes legales y bitácora de correcciones."""
import datetime as dt

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from empresas.decorators import premium_requerido
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

from conciliaciones.utils import validar_periodo_abierto

from .jornada import lunes_de, resumen_semana
from .models import AsignacionTurno, CorreccionAsistencia, Empleado, Incidencia, RegistroAsistencia
from .views_turnos import _empresa

PREFIJO_FALTA_AUTOMATICA = 'Falta detectada automáticamente'


def _fecha_iso(valor, defecto=None):
    try:
        return dt.date.fromisoformat((valor or '')[:10])
    except ValueError:
        return defecto


def _es_contador(request):
    perfil = getattr(request.user, 'perfilusuario', None)
    return bool(perfil and getattr(perfil, 'es_contador', False) and not request.user.is_superuser)


def _resumenes_semana(empresa, lunes, departamento=None):
    domingo = lunes + dt.timedelta(days=6)
    empleados = Empleado.objects.filter(empresa=empresa, activo=True).select_related('turno').order_by('nombre')
    if departamento:
        empleados = empleados.filter(departamento=departamento)
    empleados = list(empleados)
    ids = [e.id for e in empleados]
    registros, asignaciones = {}, {}
    for r in RegistroAsistencia.objects.filter(empleado_id__in=ids, fecha__gte=lunes, fecha__lte=domingo):
        registros.setdefault(r.empleado_id, {})[r.fecha] = r
    for a in AsignacionTurno.objects.filter(
            empleado_id__in=ids, fecha__gte=lunes, fecha__lte=domingo).select_related('turno'):
        asignaciones.setdefault(a.empleado_id, {})[a.fecha] = a
    return [
        resumen_semana(e, lunes, registros.get(e.id, {}), asignaciones.get(e.id, {}))
        for e in empleados
    ]


@login_required
@premium_requerido
def reporte_horas(request):
    empresa = _empresa(request)
    if not empresa:
        messages.error(request, "Selecciona una empresa.")
        return redirect('empleado_lista')

    hoy = timezone.localdate()
    lunes = lunes_de(_fecha_iso(request.GET.get('semana'), hoy))
    departamento = request.GET.get('departamento') or None
    resumenes = _resumenes_semana(empresa, lunes, departamento)

    detalle = None
    empleado_id = request.GET.get('empleado_id')
    if empleado_id and empleado_id.isdigit():
        detalle = next((r for r in resumenes if r['empleado'].id == int(empleado_id)), None)
        if detalle:
            marcados = set(CorreccionAsistencia.objects.filter(
                empleado=detalle['empleado'], fecha__gte=lunes, fecha__lte=lunes + dt.timedelta(days=6),
            ).values_list('fecha', flat=True))
            con_extra = set(Incidencia.objects.filter(
                empleado=detalle['empleado'], tipo='extra',
                fecha__gte=lunes, fecha__lte=lunes + dt.timedelta(days=6),
            ).values_list('fecha', flat=True))
            for d in detalle['dias']:
                d['corregido'] = d['fecha'] in marcados
                d['extra_registrada'] = d['fecha'] in con_extra

    return render(request, 'empleados/reporte_horas.html', {
        'resumenes': resumenes, 'detalle': detalle, 'lunes': lunes,
        'domingo': lunes + dt.timedelta(days=6),
        'semana_anterior': lunes - dt.timedelta(days=7),
        'semana_siguiente': lunes + dt.timedelta(days=7),
        'es_semana_actual': lunes == lunes_de(hoy),
        'departamento': departamento or '',
        'departamentos': Empleado.DEPARTAMENTO_CHOICES,
        'n_alertas': sum(1 for r in resumenes if r['nivel'] == 'alerta'),
        'n_avisos': sum(1 for r in resumenes if r['nivel'] == 'aviso'),
        'solo_lectura': _es_contador(request),
        'hoy_limite': hoy,
    })


@login_required
@premium_requerido
def exportar_reporte_horas(request):
    empresa = _empresa(request)
    if not empresa:
        return redirect('empleado_lista')
    lunes = lunes_de(_fecha_iso(request.GET.get('semana'), timezone.localdate()))
    resumenes = _resumenes_semana(empresa, lunes, request.GET.get('departamento') or None)

    wb = Workbook()
    ws = wb.active
    ws.title = 'Resumen semanal'
    encabezado = ['Empleado', 'Departamento', 'Semana del', 'Horas trabajadas', 'Jornada legal (h)',
                  'Horas sobre jornada legal', 'Horas extra detectadas', 'Máx. extras semana', 'Extras al doble', 'Extras al triple',
                  'Extras sin cobertura legal', 'Estado', 'Avisos']
    ws.append(encabezado)
    for r in resumenes:
        ws.append([
            r['empleado'].nombre, r['empleado'].get_departamento_display(), lunes.strftime('%d/%m/%Y'),
            r['total_trabajadas'], r['jornada_legal'], r['exceso_legal'], r['total_extras'], r['tope_extras'],
            r['extras_dobles'], r['extras_triples'], r['extras_sobrantes'],
            {'ok': 'Sin avisos', 'aviso': 'Aviso', 'alerta': 'Alerta'}[r['nivel']],
            ' | '.join(t for _, t in r['alertas']),
        ])
    det = wb.create_sheet('Detalle diario')
    det.append(['Empleado', 'Fecha', 'Entrada', 'Salida', 'Minutos comida', 'Horas programadas',
                'Horas en el centro', 'Horas trabajadas', 'Horas extra', 'Observaciones'])
    for r in resumenes:
        for d in r['dias']:
            reg = d['registro']
            if not reg and d['descanso']:
                continue
            loc = lambda v: timezone.localtime(v).strftime('%H:%M') if v else ''  # noqa: E731
            det.append([
                r['empleado'].nombre, d['fecha'].strftime('%d/%m/%Y'),
                loc(reg.hora_entrada) if reg else '', loc(reg.hora_salida) if reg else '',
                reg.minutos_comida if reg and reg.minutos_comida is not None else '',
                d['programadas'] if d['programadas'] is not None else '',
                d['presencia'] if d['presencia'] is not None else '',
                d['trabajadas'] if d['trabajadas'] is not None else '',
                d['extra'] if d['extra'] is not None else '',
                ' | '.join(t for _, t in d['alertas']),
            ])
    nota = wb.create_sheet('Notas')
    for linea in (
        'Horas calculadas con las marcas del reloj checador (entrada, comida y salida).',
        'Horas extra = horas en el centro por encima de las horas del turno de ese día.',
        'Las jornadas sin salida no suman horas hasta que se corrijan.',
        'Extras al doble = hasta el máximo semanal del año; al triple = las que pasan del máximo (hasta 4 h por semana, art. 68 LFT).',
        'Las columnas de doble y triple son una guía para tu nómina: el sistema no calcula importes.',
        'Los topes son los de la reforma laboral publicada en el DOF el 1-may-2026; confírmalos con tu contador o abogado.',
    ):
        nota.append([linea])
    for hoja in (ws, det):
        for c in hoja[1]:
            c.font = Font(bold=True, color='FFFFFF')
            c.fill = PatternFill('solid', fgColor='4B3F9E')
        hoja.freeze_panes = 'A2'
        for col in hoja.columns:
            hoja.column_dimensions[col[0].column_letter].width = 22
    resp = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    resp['Content-Disposition'] = f'attachment; filename="horas_semana_{lunes.isoformat()}.xlsx"'
    wb.save(resp)
    return resp


# ------------------------------------------------------------- correcciones
CAMPOS_HORA = [
    ('hora_entrada', 'Entrada'),
    ('hora_inicio_comida', 'Inicio de comida'),
    ('hora_fin_comida', 'Fin de comida'),
    ('hora_salida', 'Salida'),
]


class CorreccionForm(forms.Form):
    hora_entrada = forms.TimeField(required=False, label='Entrada', widget=forms.TimeInput(
        attrs={'type': 'time', 'class': 'form-control'}, format='%H:%M'))
    hora_inicio_comida = forms.TimeField(required=False, label='Inicio de comida', widget=forms.TimeInput(
        attrs={'type': 'time', 'class': 'form-control'}, format='%H:%M'))
    hora_fin_comida = forms.TimeField(required=False, label='Fin de comida', widget=forms.TimeInput(
        attrs={'type': 'time', 'class': 'form-control'}, format='%H:%M'))
    hora_salida = forms.TimeField(required=False, label='Salida', widget=forms.TimeInput(
        attrs={'type': 'time', 'class': 'form-control'}, format='%H:%M'))
    motivo = forms.CharField(
        min_length=10, label='Motivo de la corrección',
        widget=forms.Textarea(attrs={'rows': 3, 'class': 'form-control',
                                     'placeholder': 'Ej. Olvidó marcar salida; confirmado por su jefe directo.'}),
        error_messages={'min_length': 'Explica el motivo con al menos 10 caracteres.',
                        'required': 'El motivo es obligatorio.'},
    )


def _a_minuto(valor):
    return timezone.localtime(valor).replace(second=0, microsecond=0) if valor else None


def _texto(valor):
    return timezone.localtime(valor).strftime('%d/%m/%Y %H:%M') if valor else ''


def _armar_fechas(fecha, horas, existente):
    """Convierte las horas capturadas en datetimes. Las horas que 'regresan' respecto a la
    entrada (turno nocturno) se cuentan al día siguiente. Devuelve (dict, error)."""
    actual = {c: _a_minuto(getattr(existente, c, None)) if existente else None for c, _ in CAMPOS_HORA}
    nuevo = dict(actual)
    for campo, _ in CAMPOS_HORA:
        t = horas.get(campo)
        if t is not None:
            nuevo[campo] = timezone.make_aware(dt.datetime.combine(fecha, t))
    entrada = nuevo['hora_entrada']
    if entrada is None:
        if any(nuevo[c] for c, _ in CAMPOS_HORA[1:]):
            return None, "Captura primero la hora de entrada."
        return nuevo, None
    for campo, _ in CAMPOS_HORA[1:]:
        valor = nuevo[campo]
        if valor is None or (existente and horas.get(campo) is None):
            continue
        piso = entrada if campo != 'hora_salida' else entrada + dt.timedelta(minutes=1)
        while valor < piso:
            valor += dt.timedelta(days=1)
        nuevo[campo] = valor
    ini, fin, sal = nuevo['hora_inicio_comida'], nuevo['hora_fin_comida'], nuevo['hora_salida']
    if fin and not ini:
        return None, "Captura también el inicio de la comida."
    if ini and fin and fin < ini:
        return None, "El fin de la comida no puede ser antes de su inicio."
    if sal and ini and sal <= ini:
        return None, "La salida debe ser después del inicio de la comida."
    if sal and sal - entrada > dt.timedelta(hours=24):
        return None, "La jornada no puede durar más de 24 horas. Revisa las horas."
    return nuevo, None


@login_required
@premium_requerido
def registro_corregir(request, empleado_id, fecha):
    empresa = _empresa(request)
    empleado = get_object_or_404(Empleado, id=empleado_id)
    if not request.user.is_superuser and (not empresa or empleado.empresa_id != empresa.id):
        return redirect('reporte_horas')
    fecha_d = _fecha_iso(fecha)
    volver = f"{redirect('reporte_horas').url}?semana={fecha}&empleado_id={empleado.id}"
    if not fecha_d:
        messages.error(request, "Fecha no válida.")
        return redirect('reporte_horas')
    if _es_contador(request):
        messages.error(request, "Tu perfil es de solo lectura: no puedes corregir asistencia.")
        return redirect(volver)

    registro = RegistroAsistencia.objects.filter(empleado=empleado, fecha=fecha_d).first()
    inicial = {c: _a_minuto(getattr(registro, c)) for c, _ in CAMPOS_HORA} if registro else {}
    form = CorreccionForm(request.POST or None, initial={k: v.time() for k, v in inicial.items() if v})

    if request.method == 'POST' and form.is_valid():
        ok, error = validar_periodo_abierto(None, fecha_d, user=request.user)
        if not ok:
            form.add_error(None, error)
        else:
            horas = {c: form.cleaned_data.get(c) for c, _ in CAMPOS_HORA}
            nuevo, error = _armar_fechas(fecha_d, horas, registro)
            ahora = timezone.localtime()
            if error:
                form.add_error(None, error)
            elif any(v and v > ahora for v in nuevo.values()):
                form.add_error(None, "No puedes capturar horas en el futuro.")
            else:
                cambios = [
                    (c, getattr(registro, c, None) if registro else None, nuevo[c])
                    for c, _ in CAMPOS_HORA
                    if nuevo[c] and _a_minuto(getattr(registro, c, None) if registro else None) != nuevo[c]
                ]
                if not cambios:
                    form.add_error(None, "No cambiaste ninguna hora.")
                else:
                    with transaction.atomic():
                        creado = registro is None
                        if creado:
                            registro = RegistroAsistencia(empleado=empleado, fecha=fecha_d)
                        for campo, _, valor in cambios:
                            setattr(registro, campo, valor)
                        if nuevo['hora_salida']:
                            registro.salida_olvidada = False
                        registro.save()
                        motivo = form.cleaned_data['motivo'].strip()
                        if creado:
                            CorreccionAsistencia.objects.create(
                                empleado=empleado, fecha=fecha_d, campo='alta', motivo=motivo,
                                valor_nuevo='Registro creado', corregido_por=request.user)
                        for campo, anterior, valor in cambios:
                            CorreccionAsistencia.objects.create(
                                empleado=empleado, fecha=fecha_d, campo=campo, motivo=motivo,
                                valor_anterior=_texto(anterior), valor_nuevo=_texto(valor),
                                corregido_por=request.user)
                        quitadas = 0
                        if nuevo['hora_entrada']:
                            quitadas, _ = Incidencia.objects.filter(
                                empleado=empleado, tipo='falta', fecha=fecha_d,
                                descripcion__startswith=PREFIJO_FALTA_AUTOMATICA).delete()
                    extra = " Se quitó la falta automática de ese día." if quitadas else ""
                    messages.success(request, f"Corrección guardada y registrada en la bitácora.{extra}")
                    return redirect(volver)

    return render(request, 'empleados/registro_corregir.html', {
        'form': form, 'empleado': empleado, 'fecha': fecha_d, 'registro': registro, 'volver': volver,
    })


@login_required
@premium_requerido
def extra_registrar(request, empleado_id, fecha):
    """Convierte las horas extra detectadas de un día en una incidencia 'Hora Extra'.
    Quien pulsa el botón es quien las autoriza; las horas se recalculan aquí, no vienen del navegador."""
    empresa = _empresa(request)
    empleado = get_object_or_404(Empleado, id=empleado_id)
    if not request.user.is_superuser and (not empresa or empleado.empresa_id != empresa.id):
        return redirect('reporte_horas')
    fecha_d = _fecha_iso(fecha)
    if not fecha_d:
        messages.error(request, "Fecha no válida.")
        return redirect('reporte_horas')
    volver = f"{redirect('reporte_horas').url}?semana={fecha}&empleado_id={empleado.id}"
    if request.method != 'POST':
        return redirect(volver)
    if _es_contador(request):
        messages.error(request, "Tu perfil es de solo lectura: no puedes registrar horas extra.")
        return redirect(volver)
    ok, error = validar_periodo_abierto(None, fecha_d, user=request.user)
    if not ok:
        messages.error(request, error)
        return redirect(volver)

    resumen = resumen_semana(empleado, lunes_de(fecha_d))
    dia = next((d for d in resumen['dias'] if d['fecha'] == fecha_d), None)
    if not dia or not dia['extra']:
        messages.error(request, "Ese día no tiene horas extra detectadas.")
        return redirect(volver)
    if Incidencia.objects.filter(empleado=empleado, tipo='extra', fecha=fecha_d).exists():
        messages.info(request, "Ese día ya tiene una incidencia de hora extra registrada.")
        return redirect(volver)

    registro = dia['registro']
    local = lambda v: timezone.localtime(v).strftime('%H:%M')  # noqa: E731
    Incidencia.objects.create(
        empleado=empleado, tipo='extra', fecha=fecha_d, dias=1,
        descripcion=(
            f"Horas extra detectadas por el reloj checador: {dia['extra']:g} h "
            f"(entrada {local(registro.hora_entrada)}, salida {local(registro.hora_salida)}; "
            f"turno programado de {dia['programadas']:g} h). "
            f"Autorizadas por {request.user.get_username()} el {timezone.localdate():%d/%m/%Y}."
        ),
    )
    messages.success(request, f"Se registró la hora extra de {dia['extra']:g} h del {fecha_d:%d/%m/%Y}.")
    return redirect(volver)


@login_required
@premium_requerido
def bitacora_correcciones(request):
    empresa = _empresa(request)
    if not empresa:
        messages.error(request, "Selecciona una empresa.")
        return redirect('empleado_lista')
    hoy = timezone.localdate()
    fin = _fecha_iso(request.GET.get('fecha_fin'), hoy)
    inicio = _fecha_iso(request.GET.get('fecha_inicio'), hoy - dt.timedelta(days=30))
    correcciones = CorreccionAsistencia.objects.filter(
        empleado__empresa=empresa,
        fecha_correccion__date__gte=inicio, fecha_correccion__date__lte=fin,
    ).select_related('empleado', 'corregido_por')
    empleado_id = request.GET.get('empleado_id')
    if empleado_id and empleado_id.isdigit():
        correcciones = correcciones.filter(empleado_id=int(empleado_id))
    return render(request, 'empleados/bitacora_correcciones.html', {
        'correcciones': correcciones[:500], 'inicio': inicio, 'fin': fin,
        'empleados': Empleado.objects.filter(empresa=empresa).order_by('nombre'),
        'empleado_id': int(empleado_id) if empleado_id and empleado_id.isdigit() else '',
    })

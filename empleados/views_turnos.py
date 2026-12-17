"""Turnos y calendario de descansos: alta de turnos (matutino, nocturno, 12 h...) y
asignación por fecha para esquemas rotativos (ej. 12x12, 2 días de trabajo por 2 de descanso)."""

import calendar
import datetime as dt

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from empresas.decorators import premium_requerido
from django.db import transaction
from django.db.models import Count
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from empresas.models import Empresa

from .forms import TurnoForm
from .horarios import es_festivo_oficial, horario_esperado
from .models import AsignacionTurno, Empleado, Turno

MAX_DIAS_ASIGNACION = 92  # tres meses por generación


def _empresa(request):
    """Empresa con la que trabaja el usuario (en superusuario, la seleccionada)."""
    if request.user.is_superuser:
        empresa_id = request.session.get('empresa_id')
        if empresa_id:
            return Empresa.objects.filter(id=empresa_id).first()
    perfil = getattr(request.user, 'perfilusuario', None)
    return perfil.empresa if perfil and perfil.empresa_id else None


@login_required
@premium_requerido
def turno_lista(request):
    empresa = _empresa(request)
    if not empresa:
        messages.error(request, "Selecciona una empresa.")
        return redirect('empleado_lista')
    turnos = Turno.objects.filter(empresa=empresa).annotate(n_empleados=Count('empleados', distinct=True))
    return render(request, 'empleados/turnos_lista.html', {'turnos': turnos, 'empresa': empresa})


def _guardar_turno(request, empresa, turno=None):
    horas_originales = (turno.hora_entrada, turno.hora_salida, turno.tolerancia_minutos) if turno else None
    form = TurnoForm(request.POST or None, instance=turno, empresa=empresa)
    if request.method == 'POST' and form.is_valid():
        nuevo = form.save(commit=False)
        nuevo.empresa = empresa
        if turno and not request.user.is_superuser:
            en_uso = turno.empleados.exists() or turno.asignaciones.exists()
            horas_nuevas = (nuevo.hora_entrada, nuevo.hora_salida, nuevo.tolerancia_minutos)
            if en_uso and horas_nuevas != horas_originales:
                # Mismo criterio que el horario bloqueado de los empleados
                nuevo.hora_entrada, nuevo.hora_salida, nuevo.tolerancia_minutos = horas_originales
                messages.warning(
                    request,
                    "Este turno ya se usa en empleados o calendarios: las horas solo las puede cambiar un "
                    "superusuario. Se guardaron los demás cambios. Si necesitas otras horas, crea un turno nuevo."
                )
        nuevo.save()
        messages.success(request, "Turno guardado.")
        return None, redirect('turno_lista')
    return form, None


@login_required
@premium_requerido
def turno_crear(request):
    empresa = _empresa(request)
    if not empresa:
        messages.error(request, "Selecciona una empresa.")
        return redirect('empleado_lista')
    form, respuesta = _guardar_turno(request, empresa)
    if respuesta:
        return respuesta
    return render(request, 'empleados/turno_form.html', {'form': form, 'turno': None})


@login_required
@premium_requerido
def turno_editar(request, pk):
    empresa = _empresa(request)
    turno = get_object_or_404(Turno, pk=pk, empresa=empresa) if empresa else None
    if turno is None:
        return redirect('turno_lista')
    form, respuesta = _guardar_turno(request, empresa, turno)
    if respuesta:
        return respuesta
    return render(request, 'empleados/turno_form.html', {'form': form, 'turno': turno})


# ------------------------------------------------------------ calendario
class AsignarTurnosForm(forms.Form):
    empleados = forms.ModelMultipleChoiceField(queryset=Empleado.objects.none(), label="Empleados")
    turno = forms.ModelChoiceField(queryset=Turno.objects.none(), label="Turno que trabajan")
    fecha_inicio = forms.DateField(widget=forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'), label="Desde")
    fecha_fin = forms.DateField(widget=forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'), label="Hasta")
    dias_trabajo = forms.IntegerField(min_value=0, max_value=31, initial=2, label="Días de trabajo seguidos")
    dias_descanso = forms.IntegerField(min_value=0, max_value=31, initial=2, label="Días de descanso seguidos")
    arranca = forms.ChoiceField(
        choices=[('trabajo', 'Empieza trabajando'), ('descanso', 'Empieza descansando')],
        initial='trabajo', label="El primer día del rango",
    )
    pasar_a_rotativo = forms.BooleanField(
        required=False, initial=False,
        label="Poner a estos empleados en modo rotativo",
        help_text="Solo para personal de turnos rotativos: los días sin turno asignado cuentan como descanso y no generan falta. "
                  "Si es horario de oficina, déjalo sin marcar: se usa el horario y los días laborales de su ficha.",
    )

    def __init__(self, *args, empresa, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['empleados'].queryset = Empleado.objects.filter(empresa=empresa, activo=True).order_by('nombre')
        self.fields['turno'].queryset = Turno.objects.filter(empresa=empresa, activo=True)
        for campo in self.fields.values():
            if isinstance(campo.widget, forms.CheckboxInput):
                campo.widget.attrs['class'] = 'form-check-input'
            elif isinstance(campo.widget, forms.SelectMultiple):
                campo.widget.attrs.update({'class': 'form-select', 'size': 6})
            else:
                campo.widget.attrs['class'] = 'form-control'

    def clean(self):
        cleaned = super().clean()
        inicio, fin = cleaned.get('fecha_inicio'), cleaned.get('fecha_fin')
        if inicio and fin:
            if fin < inicio:
                self.add_error('fecha_fin', "La fecha final no puede ser anterior a la inicial.")
            elif (fin - inicio).days + 1 > MAX_DIAS_ASIGNACION:
                self.add_error('fecha_fin', f"Máximo {MAX_DIAS_ASIGNACION} días por vez.")
        if (cleaned.get('dias_trabajo') or 0) + (cleaned.get('dias_descanso') or 0) < 1:
            self.add_error('dias_descanso', "Indica al menos un día de trabajo o de descanso.")
        return cleaned


def _mes_desde_request(request):
    try:
        anio, mes = (int(x) for x in request.GET.get('mes', '').split('-'))
        return dt.date(anio, mes, 1)
    except (ValueError, TypeError):
        hoy = dt.date.today()  # noqa: DTZ011
        return dt.date(hoy.year, hoy.month, 1)


@login_required
@premium_requerido
def turnos_calendario(request):
    empresa = _empresa(request)
    if not empresa:
        messages.error(request, "Selecciona una empresa.")
        return redirect('empleado_lista')

    primer_dia = _mes_desde_request(request)
    n_dias = calendar.monthrange(primer_dia.year, primer_dia.month)[1]
    ultimo_dia = primer_dia.replace(day=n_dias)
    dias = [primer_dia + dt.timedelta(days=i) for i in range(n_dias)]

    empleados = list(Empleado.objects.filter(empresa=empresa, activo=True).select_related('turno').order_by('nombre'))
    asignaciones = {}
    for a in AsignacionTurno.objects.filter(
        empleado__in=empleados, fecha__gte=primer_dia, fecha__lte=ultimo_dia,
    ).select_related('turno'):
        asignaciones.setdefault(a.empleado_id, {})[a.fecha] = a

    filas = []
    for empleado in empleados:
        propias = asignaciones.get(empleado.id, {})
        celdas = []
        for dia in dias:
            h = horario_esperado(empleado, dia, asignaciones=propias)
            if h is None:
                celdas.append({'texto': 'D', 'clase': 'cal-descanso', 'asignado': dia in propias})
            else:
                nombre = h['turno'].nombre if h['turno'] else 'Horario'
                celdas.append({'texto': nombre[:3], 'clase': 'cal-trabajo', 'asignado': dia in propias, 'titulo': nombre})
        filas.append({'empleado': empleado, 'celdas': celdas})

    anterior = (primer_dia - dt.timedelta(days=1)).replace(day=1)
    siguiente = ultimo_dia + dt.timedelta(days=1)
    form = AsignarTurnosForm(empresa=empresa, initial={'fecha_inicio': primer_dia, 'fecha_fin': ultimo_dia})
    return render(request, 'empleados/turnos_calendario.html', {
        'empresa': empresa, 'filas': filas,
        'dias': [{'n': d.day, 'finde': d.weekday() >= 5, 'festivo': es_festivo_oficial(d), 'sem': 'LMXJVSD'[d.weekday()]} for d in dias],
        'mes': primer_dia, 'mes_anterior': anterior.strftime('%Y-%m'), 'mes_siguiente': siguiente.strftime('%Y-%m'),
        'form': form, 'hay_turnos': Turno.objects.filter(empresa=empresa, activo=True).exists(),
    })


@login_required
@require_POST
@premium_requerido
def turnos_asignar(request):
    empresa = _empresa(request)
    if not empresa:
        messages.error(request, "Selecciona una empresa.")
        return redirect('empleado_lista')
    form = AsignarTurnosForm(request.POST, empresa=empresa)
    if not form.is_valid():
        for campo, errores in form.errors.items():
            for e in errores:
                messages.error(request, f"{form.fields[campo].label if campo in form.fields else ''}: {e}")
        return redirect('turnos_calendario')

    d = form.cleaned_data
    turno = d['turno']
    ciclo = [turno] * d['dias_trabajo'] + [None] * d['dias_descanso']
    if d['arranca'] == 'descanso':
        ciclo = [None] * d['dias_descanso'] + [turno] * d['dias_trabajo']

    total_dias = (d['fecha_fin'] - d['fecha_inicio']).days + 1
    with transaction.atomic():
        for empleado in d['empleados']:
            for i in range(total_dias):
                AsignacionTurno.objects.update_or_create(
                    empleado=empleado, fecha=d['fecha_inicio'] + dt.timedelta(days=i),
                    defaults={'turno': ciclo[i % len(ciclo)]},
                )
            if d['pasar_a_rotativo'] and empleado.modo_horario != Empleado.MODO_ROTATIVO:
                empleado.modo_horario = Empleado.MODO_ROTATIVO
                empleado.save(update_fields=['modo_horario'])
    messages.success(request, f"Turnos asignados a {len(d['empleados'])} empleado(s) del {d['fecha_inicio']:%d/%m/%Y} al {d['fecha_fin']:%d/%m/%Y}.")
    return redirect(f"{reverse('turnos_calendario')}?mes={d['fecha_inicio']:%Y-%m}")

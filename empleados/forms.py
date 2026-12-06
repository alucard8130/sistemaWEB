from django import forms

from .models import Empleado, Incidencia, SolicitudPrestamo, Turno
from .vacaciones import fecha_fin_vacaciones, validar_vacaciones

DIAS_SEMANA = [('0', 'Lunes'), ('1', 'Martes'), ('2', 'Miércoles'), ('3', 'Jueves'), ('4', 'Viernes'), ('5', 'Sábado'), ('6', 'Domingo')]


class EmpleadoForm(forms.ModelForm):
    dias_laborales = forms.MultipleChoiceField(
        choices=DIAS_SEMANA, required=False, widget=forms.CheckboxSelectMultiple,
        label='Días que trabaja',
        help_text="Solo aplica en modo semanal. Los días que no marques son descanso (no generan falta).",
    )

    class Meta:
        model = Empleado
        fields = ['empresa', 'nombre','rfc', 'puesto', 'departamento','telefono', 'email', 'activo', 'fecha_ingreso', 'hora_entrada_esperada', 'hora_salida_esperada', 'tolerancia_minutos', 'turno', 'modo_horario', 'dias_laborales',]  # noqa: RUF012

        widgets = {  # noqa: RUF012
                'fecha_ingreso': forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}, format='%Y-%m-%d'),
                'hora_entrada_esperada': forms.TimeInput(attrs={'type': 'time'}),
                'hora_salida_esperada': forms.TimeInput(attrs={'type': 'time'}),
            }
        labels = {  # noqa: RUF012
                'fecha_ingreso': 'Fecha de ingreso',
                'hora_entrada_esperada': 'Hora de entrada esperada',
                'hora_salida_esperada': 'Hora de salida esperada',
                'tolerancia_minutos': 'Tolerancia de retardo (minutos)',
            }
        help_texts = {  # noqa: RUF012
                'hora_entrada_esperada': 'Se usa para el checador de asistencia: si el empleado marca su entrada después de esta hora + la tolerancia, se registra un retardo automáticamente.',
                'tolerancia_minutos': 'Minutos de gracia antes de contar retardo (ej. 10 = hasta 10 min tarde no cuenta).',
            }

    def __init__(self, *args, **kwargs):
        user = kwargs.pop('user', None)
        super().__init__(*args, **kwargs)
        self.fields['email'].required = True
        if user and not user.is_superuser:
            self.fields['empresa'].widget = forms.HiddenInput()

        self.fields['empresa'].required = False
        self.fields['fecha_ingreso'].required = False

        # Los campos de horario son opcionales -- un empleado puede no
        # tener horario fijo (ej. turnos variables) y el checador sigue
        # funcionando igual, solo sin detectar retardo automático.
        self.fields['hora_entrada_esperada'].required = False
        self.fields['hora_salida_esperada'].required = False

        # Turno: solo los turnos activos de la empresa del empleado (o del usuario)
        empresa = None
        if self.instance and self.instance.pk:
            empresa = self.instance.empresa
        elif user and not user.is_superuser:
            empresa = getattr(getattr(user, 'perfilusuario', None), 'empresa', None)
        turnos = Turno.objects.filter(activo=True)
        if empresa:
            turnos = turnos.filter(empresa=empresa)
        self.fields['turno'].queryset = turnos
        self.fields['turno'].required = False
        self.fields['turno'].empty_label = '— Sin turno (usar horas esperadas) —'
        self.initial['dias_laborales'] = [str(d) for d in self.instance.dias_laborales_lista]

        # Aplicar Bootstrap a cada campo
        for field_name, field in self.fields.items():
            widget = field.widget
            if isinstance(widget, forms.CheckboxSelectMultiple):
                continue
            if isinstance(widget, forms.CheckboxInput):
                widget.attrs['class'] = 'form-check-input'
            elif isinstance(widget, (forms.TextInput, forms.Select, forms.EmailInput, forms.Textarea,forms.NumberInput)):
                widget.attrs['class'] = 'form-control'

    def clean_dias_laborales(self):
        return ','.join(sorted(self.cleaned_data.get('dias_laborales') or []))

    def clean(self):
        cleaned = super().clean()
        if cleaned.get('modo_horario') == Empleado.MODO_SEMANAL and not cleaned.get('dias_laborales'):
            self.add_error('dias_laborales', 'Marca al menos un día de trabajo (o cambia a modo rotativo).')
        turno = cleaned.get('turno')
        empresa = cleaned.get('empresa') or (self.instance.empresa if self.instance.pk else None)
        if turno and empresa and turno.empresa_id != empresa.pk:
            self.add_error('turno', 'Ese turno pertenece a otra empresa.')
        return cleaned


class IncidenciaForm(forms.ModelForm):
    class Meta:
        model = Incidencia
        fields = ['empleado', 'tipo', 'fecha', 'fecha_fin', 'dias', 'descripcion', 'numero_incapacidad_imss', 'importe']  # noqa: RUF012
        widgets = {  # noqa: RUF012
            'fecha': forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}, format='%Y-%m-%d'),
            'fecha_fin': forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}, format='%Y-%m-%d'),
            'descripcion': forms.Textarea(attrs={'rows': 2, 'class': 'form-control'}),
            'importe': forms.NumberInput(attrs={'class': 'form-control'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if not isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs['class'] = 'form-control'
        self.fields['numero_incapacidad_imss'].required = False  # Por defecto no requerido
        self.fields['importe'].required = False  # Por defecto no requerido

    def clean(self):
        cleaned_data = super().clean()
        tipo = cleaned_data.get('tipo')
        numero_incapacidad = cleaned_data.get('numero_incapacidad_imss')
        if tipo == 'incapacidad' and not numero_incapacidad:
            self.add_error('numero_incapacidad_imss', 'Este campo es obligatorio para incidencias de incapacidad.')
        if tipo == 'vacaciones':
            # La fecha final no se captura: se calcula con la fecha inicial y los dias, sin contar
            # los descansos ni los festivos del empleado.
            empleado = cleaned_data.get('empleado')
            fecha = cleaned_data.get('fecha')
            dias = cleaned_data.get('dias')
            if dias is not None and dias < 1:
                self.add_error('dias', 'Captura al menos 1 día de vacaciones.')
            elif empleado and fecha and dias:
                cleaned_data['fecha_fin'] = fecha_fin_vacaciones(empleado, fecha, dias)['fin']
                # Con el modulo de nomina, los dias pedidos se validan contra los que realmente tiene.
                if empleado.empresa and empleado.empresa.tiene_nomina:
                    v = validar_vacaciones(empleado, fecha, dias, excluir_id=self.instance.pk)
                    if v['nivel'] == 'error':
                        self.add_error('dias', v['mensaje'])
        return cleaned_data


# ============================================================
# forms.py -- agregar junto a IncidenciaForm
# ============================================================
class SolicitudPrestamoForm(forms.ModelForm):
    class Meta:
        model = SolicitudPrestamo
        fields = ['empleado', 'monto', 'numero_parcialidades', 'motivo', 'fecha_primer_descuento']  # noqa: RUF012
        widgets = {  # noqa: RUF012
            'fecha_primer_descuento': forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}, format='%Y-%m-%d'),
        }


 




class TurnoForm(forms.ModelForm):
    class Meta:
        model = Turno
        fields = ['nombre', 'hora_entrada', 'hora_salida', 'tolerancia_minutos', 'activo']  # noqa: RUF012
        widgets = {  # noqa: RUF012
            'hora_entrada': forms.TimeInput(attrs={'type': 'time'}, format='%H:%M'),
            'hora_salida': forms.TimeInput(attrs={'type': 'time'}, format='%H:%M'),
        }
        help_texts = {  # noqa: RUF012
            'hora_salida': 'Si es menor o igual a la entrada (ej. 19:00 a 07:00), el turno cruza la medianoche.',
        }

    def __init__(self, *args, empresa=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.empresa = empresa
        for field in self.fields.values():
            if isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs['class'] = 'form-check-input'
            else:
                field.widget.attrs['class'] = 'form-control'

    def clean(self):
        cleaned = super().clean()
        nombre = (cleaned.get('nombre') or '').strip()
        entrada, salida = cleaned.get('hora_entrada'), cleaned.get('hora_salida')
        if entrada and salida and entrada == salida:
            self.add_error('hora_salida', 'La salida no puede ser igual a la entrada.')
        if nombre and self.empresa:
            repetido = Turno.objects.filter(empresa=self.empresa, nombre__iexact=nombre).exclude(pk=self.instance.pk)
            if repetido.exists():
                self.add_error('nombre', 'Ya existe un turno con ese nombre en la empresa.')
        return cleaned

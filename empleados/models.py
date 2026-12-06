
# Create your models here.
import uuid
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import models
from django.utils import timezone

from empresas.models import Empresa
from django.contrib.auth.models import User



class Turno(models.Model):
    """Turno de trabajo de una empresa (ej. Matutino 08:00-17:00, Nocturno 19:00-07:00).
    Si la hora de salida es igual o menor que la de entrada, el turno cruza la medianoche
    y la salida cae al día siguiente."""

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name='turnos')
    nombre = models.CharField(max_length=60)
    hora_entrada = models.TimeField()
    hora_salida = models.TimeField()
    tolerancia_minutos = models.PositiveIntegerField(
        default=10, help_text="Minutos de gracia antes de contar retardo"
    )
    activo = models.BooleanField(default=True)

    class Meta:
        unique_together = ('empresa', 'nombre')
        ordering = ['nombre']  # noqa: RUF012

    def __str__(self):
        return f"{self.nombre} ({self.hora_entrada:%H:%M}-{self.hora_salida:%H:%M})"

    @property
    def cruza_medianoche(self):
        return self.hora_salida <= self.hora_entrada

    @property
    def duracion_horas(self):
        entrada = datetime.combine(datetime(2000, 1, 1), self.hora_entrada)
        salida = datetime.combine(datetime(2000, 1, 1), self.hora_salida)
        if self.cruza_medianoche:
            salida += timedelta(days=1)
        return round((salida - entrada).total_seconds() / 3600, 2)


class Empleado(models.Model):
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE)
    nombre = models.CharField(max_length=100)
    rfc= models.CharField(max_length=13)
    PUESTOS_CHOICES = [  # noqa: RUF012
        ('GERENTE', 'Gerente'),
        ('SUPERVISOR', 'Supervisor'),
        ('JEFE', 'Jefe'),
        ('AUX', 'Auxiliar'),
        ('OPERATIVO', 'Operativo'),
        ('OTRO', 'Otro'),
    ]
    puesto = models.CharField(max_length=30, choices=PUESTOS_CHOICES)
    DEPARTAMENTO_CHOICES = [  # noqa: RUF012
        ('ADMIN', 'Administracion'),
        ('CONTA', 'Contabilidad'),
        ('MANTTO', 'Mantenimiento'),
        ('EST', 'Estacionamiento'),
        ('LIMP', 'Limpieza'),
        ('SEG', 'Seguridad'),
        ('OTRO', 'Otro'),
    ]
    departamento = models.CharField(max_length=30, choices=DEPARTAMENTO_CHOICES)
    telefono = models.CharField(max_length=20, blank=True, null=True)
    email = models.EmailField(blank=True, null=True)
    activo = models.BooleanField(default=True)
    fecha_ingreso = models.DateField(
        null=True, blank=True,
        help_text="Fecha en que ingresó a trabajar; se usa para calcular sus días de vacaciones por antigüedad."
    )
    token_asistencia = models.UUIDField(
        default=uuid.uuid4, editable=False, unique=True,
        help_text="Identifica al empleado en el link de marcar asistencia (sin necesidad de login)."
    )
    hora_entrada_esperada = models.TimeField(
        null=True, blank=True, help_text="Hora esperada de entrada, ej. 08:00"
    )
    hora_salida_esperada = models.TimeField(
        null=True, blank=True, help_text="Hora esperada de salida, ej. 17:00"
    )
    tolerancia_minutos = models.PositiveIntegerField(
        default=10, help_text="Minutos de gracia antes de contar retardo"
    )
    # --- Turnos y descansos -------------------------------------------------
    MODO_SEMANAL = 'semanal'
    MODO_ROTATIVO = 'rotativo'
    MODO_HORARIO_CHOICES = [  # noqa: RUF012
        (MODO_SEMANAL, 'Semanal fijo'),
        (MODO_ROTATIVO, 'Rotativo (según calendario)'),
    ]
    turno = models.ForeignKey(
        'Turno', on_delete=models.SET_NULL, null=True, blank=True, related_name='empleados',
        help_text="Turno base. Si se deja vacío se usan las horas de entrada/salida esperadas de arriba.",
    )
    modo_horario = models.CharField(max_length=10, choices=MODO_HORARIO_CHOICES, default=MODO_SEMANAL)
    dias_laborales = models.CharField(
        max_length=13, default='0,1,2,3,4,5',
        help_text="Días de la semana que trabaja (0=lunes ... 6=domingo). Solo aplica en modo semanal.",
    )
    # PIN para marcar en un kiosco compartido de la empresa. Nunca se guarda el PIN: solo su huella (HMAC).
    pin_kiosco_hash = models.CharField(max_length=64, blank=True, default='', editable=False)
    pin_kiosco_actualizado = models.DateTimeField(null=True, blank=True, editable=False)
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)
    # NUEVO: una vez que el horario se edita (después de la creación), se bloquea
    horario_bloqueado = models.BooleanField(
            default=False,
            help_text="Una vez editado el horario esperado, solo un superusuario puede volver a modificarlo."
        )
    
    def __str__(self):
        #return f"{self.nombre} ({self.empresa.nombre})"
        return f"{self.nombre}"
    
    @property
    def dias_laborales_lista(self):
        return [int(d) for d in (self.dias_laborales or '').split(',') if d.strip().isdigit()]

    @property
    def url_marcar_asistencia(self):
        """Ruta relativa del link único para marcar asistencia (sin dominio)."""
        from django.urls import reverse
        return reverse('marcar_asistencia', kwargs={'token': self.token_asistencia})

    @property
    def url_portal(self):
        """Ruta relativa del portal de autoservicio (mismo token que el checador)."""
        from django.urls import reverse
        return reverse('portal_empleado', kwargs={'token': self.token_asistencia})
    

#modulo inicidencias
class Incidencia(models.Model):
    TIPO_CHOICES = [  # noqa: RUF012
        ('falta', 'Falta'),
        ('retardo', 'Retardo'),
        ('extra', 'Hora Extra'),
        ('permiso', 'Permiso'),
        ('vacaciones', 'Vacaciones'),
        ('incapacidad', 'Incapacidad'),
        ('dias festivos', 'Festivos trabajados'),
        ('descanso', 'Descansos trabajados'),
        ('descuento', 'Descuento'),
        ('devolucion', 'Devolución'),
        ('otro', 'Otro'),
    ]
    empleado = models.ForeignKey(Empleado, on_delete=models.CASCADE)
    tipo = models.CharField(max_length=20, choices=TIPO_CHOICES)
    fecha = models.DateField(help_text="Fecha de la incidencia (o inicio del periodo)")
    fecha_fin = models.DateField(blank=True, null=True, help_text="Solo si aplica periodo (vacaciones, incapacidad, etc.)")
    dias = models.PositiveIntegerField(default=1, help_text="Cantidad de días de la incidencia")
    descripcion = models.TextField(blank=True)
    numero_incapacidad_imss = models.CharField(
        max_length=30, blank=True, null=True, verbose_name="Número de incapacidad IMSS",help_text="Capturar solo si el tipo de incidencia es 'Incapacidad'"
    )
    importe= models.DecimalField(
        max_digits=10,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="Solo si aplica descuento o devolución",
    )

    def __str__(self):
        if self.fecha_fin:
            return f"{self.empleado.nombre} - {self.get_tipo_display()} ({self.fecha} a {self.fecha_fin})"
        return f"{self.empleado.nombre} - {self.get_tipo_display()} ({self.fecha})"  

 
#regitsro de asistencia 
class RegistroAsistencia(models.Model):
    """Registro diario de entrada/salida de un empleado, con geolocalización."""

    empleado = models.ForeignKey(Empleado, on_delete=models.CASCADE, related_name='registros_asistencia')
    fecha = models.DateField()

    hora_entrada = models.DateTimeField(null=True, blank=True, help_text="Hora esperada de entrada, ej. 08:00")
    lat_entrada = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    lng_entrada = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    distancia_metros_entrada = models.FloatField(null=True, blank=True)
    dentro_de_rango_entrada = models.BooleanField(null=True, blank=True)

    hora_inicio_comida = models.DateTimeField(null=True, blank=True)
    lat_inicio_comida = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    lng_inicio_comida = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    distancia_metros_inicio_comida = models.FloatField(null=True, blank=True)
    dentro_de_rango_inicio_comida = models.BooleanField(null=True, blank=True)

    hora_fin_comida = models.DateTimeField(null=True, blank=True)
    lat_fin_comida = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    lng_fin_comida = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    distancia_metros_fin_comida = models.FloatField(null=True, blank=True)
    dentro_de_rango_fin_comida = models.BooleanField(null=True, blank=True)

    hora_salida = models.DateTimeField(null=True, blank=True, help_text="Hora esperada de salida, ej. 17:00")
    lat_salida = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    lng_salida = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    distancia_metros_salida = models.FloatField(null=True, blank=True)
    dentro_de_rango_salida = models.BooleanField(null=True, blank=True)
    # La jornada quedó abierta (sin salida) y ya pasó el tiempo máximo: lo marca revisar_asistencia.
    salida_olvidada = models.BooleanField(default=False)
    # Kiosco desde el que se hizo la ultima marca (vacio si fue desde el link personal del empleado)
    kiosco = models.ForeignKey('Kiosco', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')

    @property
    def en_comida(self):
        return bool(self.hora_inicio_comida and not self.hora_fin_comida)

    @property
    def minutos_comida(self):
        if self.hora_inicio_comida and self.hora_fin_comida:
            return round((self.hora_fin_comida - self.hora_inicio_comida).total_seconds() / 60)
        return None

    def __str__(self):
        return f"{self.empleado.nombre} - {self.fecha}"

    class Meta:
        verbose_name = 'Registro de Asistencia'
        verbose_name_plural = 'Registros de Asistencia'
        unique_together = ('empleado', 'fecha')  # un registro por empleado por día
        ordering = ['-fecha']  # noqa: RUF012


class AsignacionTurno(models.Model):
    """Calendario de turnos: qué turno trabaja un empleado en una fecha concreta.
    turno vacío = día de descanso. Sirve para esquemas rotativos (ej. 12x12, 2x2)."""

    empleado = models.ForeignKey(Empleado, on_delete=models.CASCADE, related_name='asignaciones_turno')
    fecha = models.DateField()
    turno = models.ForeignKey(Turno, on_delete=models.CASCADE, null=True, blank=True, related_name='asignaciones')

    class Meta:
        unique_together = ('empleado', 'fecha')
        ordering = ['fecha']  # noqa: RUF012

    def __str__(self):
        return f"{self.empleado.nombre} {self.fecha}: {self.turno.nombre if self.turno else 'Descanso'}"


class UbicacionEnVivo(models.Model):
    """Última ubicación reportada por el celular del empleado mientras
    tiene el checador (o la app) abierto. No es historial, es solo el
    estado más reciente -- se sobrescribe en cada ping."""
    empleado = models.OneToOneField(Empleado, on_delete=models.CASCADE, related_name='ubicacion_en_vivo_rel')
    lat = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    lng = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    distancia_metros = models.FloatField(null=True, blank=True)
    dentro_de_zona = models.BooleanField(null=True, blank=True)
    actualizado_en = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Ubicación de {self.empleado.nombre} — {self.actualizado_en}"


# ============================================================
# Agregar a empleados/models.py (o donde viva tu modelo
# Incidencia), como un modelo NUEVO e independiente.
# ============================================================



class SolicitudPrestamo(models.Model):
    ESTATUS_CHOICES = [  # noqa: RUF012
        ('pendiente', 'Pendiente de autorización'),
        ('aprobada', 'Aprobada'),
        ('rechazada', 'Rechazada'),
        ('liquidada', 'Liquidada'),
    ]

    empleado = models.ForeignKey(Empleado, on_delete=models.CASCADE, related_name='solicitudes_prestamo')
    fecha_solicitud = models.DateField(default=timezone.now)
    monto = models.DecimalField(max_digits=10, decimal_places=2, help_text="Monto total solicitado")
    motivo = models.TextField(blank=True)
    numero_parcialidades = models.PositiveIntegerField(default=1, help_text="Número de descuentos en los que se pagará")
    monto_parcialidad = models.DecimalField(
        max_digits=10, decimal_places=2, blank=True, null=True,
        help_text="Se calcula automático (monto / parcialidades) si se deja en blanco"
    )
    fecha_primer_descuento = models.DateField(blank=True, null=True)
    estatus = models.CharField(max_length=20, choices=ESTATUS_CHOICES, default='pendiente')
    registrado_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    fecha_registro = models.DateTimeField(auto_now_add=True)
    desde_portal = models.BooleanField(default=False, help_text="Solicitada por el empleado desde su portal")

    class Meta:
        ordering = ['-fecha_solicitud']  # noqa: RUF012

    def save(self, *args, **kwargs):
        if self.monto and self.numero_parcialidades and not self.monto_parcialidad:
            self.monto_parcialidad = (
                Decimal(str(self.monto)) / self.numero_parcialidades
            ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.empleado.nombre} — Préstamo ${self.monto} ({self.numero_parcialidades} parcialidad(es))"    

class CorreccionAsistencia(models.Model):
    """Bitácora de correcciones manuales a la asistencia. Nunca se edita ni se borra
    desde la pantalla: cada cambio a una hora queda con quién, cuándo y por qué."""

    CAMPO_CHOICES = [  # noqa: RUF012
        ('alta', 'Registro creado manualmente'),
        ('hora_entrada', 'Entrada'),
        ('hora_inicio_comida', 'Inicio de comida'),
        ('hora_fin_comida', 'Fin de comida'),
        ('hora_salida', 'Salida'),
    ]

    empleado = models.ForeignKey(Empleado, on_delete=models.CASCADE, related_name='correcciones_asistencia')
    fecha = models.DateField(help_text="Fecha del registro de asistencia corregido")
    campo = models.CharField(max_length=20, choices=CAMPO_CHOICES)
    valor_anterior = models.CharField(max_length=40, blank=True, default='')
    valor_nuevo = models.CharField(max_length=40, blank=True, default='')
    motivo = models.TextField()
    corregido_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    fecha_correccion = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha_correccion', '-id']  # noqa: RUF012
        verbose_name = 'Corrección de asistencia'
        verbose_name_plural = 'Correcciones de asistencia'

    def __str__(self):
        return f"{self.empleado.nombre} {self.fecha} — {self.get_campo_display()}"


class SolicitudEmpleado(models.Model):
    """Solicitud de vacaciones o permiso hecha por el empleado desde su portal.
    No cuenta como incidencia hasta que la empresa la aprueba: al aprobar se crea
    la Incidencia correspondiente y queda ligada aqui."""

    TIPO_CHOICES = [  # noqa: RUF012
        ('vacaciones', 'Vacaciones'),
        ('permiso', 'Permiso'),
    ]
    ESTATUS_CHOICES = [  # noqa: RUF012
        ('pendiente', 'Pendiente'),
        ('aprobada', 'Aprobada'),
        ('rechazada', 'Rechazada'),
    ]

    empleado = models.ForeignKey(Empleado, on_delete=models.CASCADE, related_name='solicitudes_portal')
    tipo = models.CharField(max_length=12, choices=TIPO_CHOICES)
    fecha = models.DateField(help_text="Primer dia solicitado")
    dias = models.PositiveIntegerField(default=1)
    fecha_fin = models.DateField(null=True, blank=True)
    motivo = models.TextField(blank=True)
    estatus = models.CharField(max_length=12, choices=ESTATUS_CHOICES, default='pendiente')
    comentario_respuesta = models.TextField(blank=True)
    resuelta_por = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    fecha_resolucion = models.DateTimeField(null=True, blank=True)
    incidencia = models.ForeignKey(Incidencia, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    creada_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-creada_en', '-id']  # noqa: RUF012

    def __str__(self):
        return f"{self.empleado.nombre} — {self.get_tipo_display()} {self.fecha} ({self.get_estatus_display()})"


class Kiosco(models.Model):
    """Equipo compartido de la empresa (tablet o celular en la entrada) donde los empleados marcan
    su asistencia con un PIN personal, sin usar su celular. El link del kiosco (token) lo abre la
    empresa en ese equipo; el PIN identifica al empleado. Tras varios PIN incorrectos el kiosco se bloquea."""

    MAX_INTENTOS = 5
    MINUTOS_BLOQUEO = 5

    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name='kioscos')
    nombre = models.CharField(max_length=60, help_text="Ej. Entrada principal")
    token = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    activo = models.BooleanField(default=True)
    tomar_foto = models.BooleanField(
        default=False,
        help_text="Toma una foto del empleado al marcar entrada y salida en este kiosco (se borra sola a los 30 dias).")
    intentos_fallidos = models.PositiveSmallIntegerField(default=0)
    bloqueado_hasta = models.DateTimeField(null=True, blank=True)
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['nombre']  # noqa: RUF012

    def __str__(self):
        return f"{self.nombre} ({self.empresa})"

    @property
    def bloqueado(self):
        return bool(self.bloqueado_hasta and self.bloqueado_hasta > timezone.now())

    @property
    def url(self):
        from django.urls import reverse
        return reverse('kiosco_pantalla', kwargs={'token': self.token})


class CredencialBiometrica(models.Model):
    """Llave WebAuthn (huella o Face ID del celular del empleado). Solo se guarda la llave publica: la
    huella o el rostro nunca salen del celular ni llegan al servidor."""

    empleado = models.ForeignKey(Empleado, on_delete=models.CASCADE, related_name='credenciales_bio')
    credential_id = models.CharField(max_length=512, unique=True)
    public_key = models.BinaryField()
    sign_count = models.BigIntegerField(default=0)
    dispositivo = models.CharField(max_length=120, blank=True, default='')
    creada_en = models.DateTimeField(auto_now_add=True)
    ultimo_uso = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"{self.empleado} - {self.dispositivo or 'dispositivo'}"


class FotoMarca(models.Model):
    """Foto tomada en el kiosco al marcar entrada o salida, como evidencia para el administrador.
    Es un dato personal: solo la ve el administrador de la empresa y se borra sola pasados DIAS_RETENCION."""

    TIPOS = [('entrada', 'Entrada'), ('salida', 'Salida')]  # noqa: RUF012

    empleado = models.ForeignKey(Empleado, on_delete=models.CASCADE, related_name='fotos_marca')
    kiosco = models.ForeignKey(Kiosco, on_delete=models.SET_NULL, null=True, blank=True, related_name='fotos')
    tipo = models.CharField(max_length=10, choices=TIPOS)
    fecha = models.DateField()
    imagen = models.BinaryField()
    creada_en = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-creada_en']  # noqa: RUF012

    def __str__(self):
        return f"{self.empleado} {self.tipo} {self.fecha}"

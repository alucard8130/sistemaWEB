"""Renta de espacios comerciales y promocionales dentro de las tiendas (sucursales).

Son contratos distintos a los de local: un cliente (marca, proveedor, telefonía…) renta exhibiciones en
varias sucursales por días o meses. Cada línea es sucursal + exhibición con precio y cantidad.
La facturación y la cobranza siguen en Oracle AR: aquí se captura, se autoriza y se entrega el archivo.
"""
from datetime import timedelta
from decimal import Decimal

from django.db import models

from .models import USER_MODEL, Contraparte, EmpresaScopedModel, Inmueble


class Exhibicion(EmpresaScopedModel):
    """Catálogo de exhibiciones rentables (góndola, cabecera, isla, módulo, estacionamiento…)."""

    class Linea(models.TextChoices):
        COMERCIAL = "COMERCIAL", "Espacios comerciales"
        PROMOCIONAL = "PROMOCIONAL", "Espacios promocionales"

    codigo = models.CharField(max_length=20)
    descripcion = models.CharField(max_length=150)
    linea_negocio = models.CharField(max_length=12, choices=Linea.choices, default=Linea.COMERCIAL)
    activo = models.BooleanField(default=True)

    class Meta:
        constraints = [  # noqa: RUF012
            models.UniqueConstraint(fields=["empresa", "codigo"], name="uq_exhibicion_empresa_codigo")
        ]
        ordering = ["linea_negocio", "codigo"]  # noqa: RUF012
        verbose_name = "exhibición"
        verbose_name_plural = "exhibiciones"

    def __str__(self):
        return f"{self.codigo} · {self.descripcion}"


class ContratoEspacio(EmpresaScopedModel):
    class Linea(models.TextChoices):
        COMERCIAL = "COMERCIAL", "Espacios comerciales"
        PROMOCIONAL = "PROMOCIONAL", "Espacios promocionales"

    class Tipo(models.TextChoices):
        ESPACIOS_COMERCIALES = "ESPACIOS_COMERCIALES", "Espacios comerciales"
        ESTACIONAMIENTOS = "ESTACIONAMIENTOS", "Estacionamientos"
        MODULO_PROPIEDAD_TCM = "MODULO_PROPIEDAD_TCM", "Módulo propiedad de la empresa"
        MODULO_PROPIEDAD_TERCEROS = "MODULO_PROPIEDAD_TERCEROS", "Módulo propiedad de terceros"
        PROMOCIONAL_1 = "PROMOCIONAL_1", "Espacios promocionales 1"
        PROMOCIONAL_2 = "PROMOCIONAL_2", "Espacios promocionales 2"
        PROMOCIONAL_3 = "PROMOCIONAL_3", "Espacios promocionales 3"

    TIPOS_POR_LINEA = {  # noqa: RUF012
        "COMERCIAL": ("ESPACIOS_COMERCIALES", "ESTACIONAMIENTOS", "MODULO_PROPIEDAD_TCM", "MODULO_PROPIEDAD_TERCEROS"),
        "PROMOCIONAL": ("PROMOCIONAL_1", "PROMOCIONAL_2", "PROMOCIONAL_3"),
    }

    class Estatus(models.TextChoices):
        INCOMPLETO = "INCOMPLETO", "Incompleto"
        AUTORIZADO = "AUTORIZADO", "Autorizado"
        CANCELADO = "CANCELADO", "Cancelado"
        VENCIDO = "VENCIDO", "Vencido"

    class Facturacion(models.TextChoices):
        MES = "MES", "Mensual"
        UNICA = "UNICA", "Una sola factura"

    class Periodo(models.TextChoices):
        MES = "MES", "Meses"
        DIAS = "DIAS", "Días"

    folio = models.CharField(max_length=20)
    linea_negocio = models.CharField(max_length=12, choices=Linea.choices, default=Linea.COMERCIAL)
    tipo = models.CharField(max_length=30, choices=Tipo.choices, default=Tipo.ESPACIOS_COMERCIALES)
    estatus = models.CharField(max_length=12, choices=Estatus.choices, default=Estatus.INCOMPLETO)
    cliente = models.ForeignKey(Contraparte, on_delete=models.PROTECT, related_name="contratos_espacio")
    telefono = models.CharField(max_length=30, blank=True)
    email = models.EmailField(blank=True)
    apoderado_legal = models.CharField(max_length=255, blank=True)
    seccion = models.CharField(max_length=60, default="100 GERENCIA", blank=True)
    categoria = models.CharField(max_length=80, blank=True)
    subcategoria = models.CharField(max_length=80, blank=True)
    marca_giro = models.CharField("Marca o giro", max_length=120, blank=True)
    caracteristicas = models.TextField(blank=True, help_text="Se imprimen en la descripción del contrato.")
    comentarios = models.TextField(blank=True)
    tipo_facturacion = models.CharField(max_length=6, choices=Facturacion.choices, default=Facturacion.MES)
    tipo_periodo = models.CharField(max_length=5, choices=Periodo.choices, default=Periodo.MES)
    periodos = models.PositiveSmallIntegerField(null=True, blank=True, help_text="Número de meses o días rentados.")
    fecha_captura = models.DateField(auto_now_add=True)
    fecha_firma = models.DateField(null=True, blank=True)
    fecha_inicio = models.DateField("Fecha de alta", null=True, blank=True)
    fecha_termino = models.DateField(null=True, blank=True, editable=False)
    fecha_cancelacion = models.DateField(null=True, blank=True)
    motivo_cancelacion = models.CharField(max_length=255, blank=True)
    tasa_iva = models.DecimalField(max_digits=5, decimal_places=4, default=Decimal("0.1600"))
    copiado_de = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="copias")
    creado_por = models.ForeignKey(USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        constraints = [  # noqa: RUF012
            models.UniqueConstraint(fields=["empresa", "folio"], name="uq_contrato_espacio_folio")
        ]
        indexes = [models.Index(fields=["empresa", "estatus", "fecha_termino"])]  # noqa: RUF012
        ordering = ["-id"]  # noqa: RUF012
        verbose_name = "contrato de espacios"
        verbose_name_plural = "contratos de espacios"
        permissions = [("autorizar_contratoespacio", "Puede autorizar y cancelar contratos de espacios")]  # noqa: RUF012

    def __str__(self):
        return f"Espacios {self.folio}"

    @property
    def subtotal(self):
        return sum((ln.importe for ln in self.lineas.all()), Decimal("0"))

    @property
    def iva(self):
        return (self.subtotal * self.tasa_iva).quantize(Decimal("0.01"))

    @property
    def total(self):
        return self.subtotal + self.iva

    @property
    def editable(self):
        return self.estatus != self.Estatus.CANCELADO


class LineaEspacio(EmpresaScopedModel):
    contrato = models.ForeignKey(ContratoEspacio, on_delete=models.CASCADE, related_name="lineas")
    sucursal = models.ForeignKey(Inmueble, on_delete=models.PROTECT, related_name="lineas_espacio")
    exhibicion = models.ForeignKey(Exhibicion, on_delete=models.PROTECT, related_name="lineas")
    precio = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    cantidad = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal("1"))

    class Meta:
        constraints = [  # noqa: RUF012
            models.UniqueConstraint(fields=["contrato", "sucursal", "exhibicion"], name="uq_linea_espacio")
        ]
        ordering = ["sucursal__clave", "exhibicion__codigo"]  # noqa: RUF012

    @property
    def importe(self):
        return (self.precio * self.cantidad).quantize(Decimal("0.01"))

    @property
    def importe_con_iva(self):
        return (self.importe * (1 + self.contrato.tasa_iva)).quantize(Decimal("0.01"))

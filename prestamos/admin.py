from django.contrib import admin

from .models import ParametrosPrestamo, SolicitudPrestamo

admin.site.register(ParametrosPrestamo)


@admin.register(SolicitudPrestamo)
class SolicitudPrestamoAdmin(admin.ModelAdmin):
    list_display = ("empresa", "proyecto", "monto_solicitado", "estatus", "recomendacion", "fecha_solicitud")
    list_filter = ("estatus", "recomendacion")

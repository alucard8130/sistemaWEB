from django.contrib import admin

from tutoria.models import MensajeTutoria, SesionTutoria, TemaTutoria


@admin.register(TemaTutoria)
class TemaTutoriaAdmin(admin.ModelAdmin):
    list_display = ("grado", "nombre", "orden", "activo")
    list_filter = ("grado", "activo")


@admin.register(SesionTutoria)
class SesionTutoriaAdmin(admin.ModelAdmin):
    list_display = ("alumno", "tema", "estado", "mensajes_alumno", "pistas_usadas", "inicio")
    list_filter = ("estado", "empresa")


admin.site.register(MensajeTutoria)

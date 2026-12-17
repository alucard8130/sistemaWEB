"""Admin mínimo del segmento Arrendamiento (pantallas definitivas: fase siguiente)."""
from django.contrib import admin

from . import models as m


class EmpresaScopedAdmin(admin.ModelAdmin):
    list_filter = ("empresa",)


for nombre in (
    "ConfiguracionArrendamiento", "SincronizacionExterna", "Contraparte", "Inmueble", "CuentaPredial",
    "Unidad", "Contrato", "ContratoParte", "ContratoVersion", "ContratoUnidad", "RelacionMaestroSub",
    "ConceptoCobro", "TerminoFinanciero", "Escalador", "PartidaCalendario", "Garantia", "Obligacion",
    "Opcion", "Documento", "PresupuestoMantenimiento",
):
    admin.site.register(getattr(m, nombre), EmpresaScopedAdmin)

admin.site.register(m.IndiceValor)


@admin.register(m.BitacoraAuditoria)
class BitacoraAdmin(admin.ModelAdmin):
    """Solo lectura: la bitácora es de solo anexar."""
    list_display = ("id", "empresa", "usuario", "accion", "entidad", "entidad_id", "creado_en")
    list_filter = ("empresa", "accion", "entidad")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(m.Incidencia)
class IncidenciaAdmin(EmpresaScopedAdmin):
    # Con muchos registros, las listas desplegables hacen lenta la pantalla:
    # estos campos se eligen por su número, con una lupa de búsqueda.
    raw_id_fields = ("inmueble", "unidad", "contrato", "proveedor", "gasto", "tipo_gasto")
    list_display = ("id", "empresa", "inmueble", "tipo", "prioridad", "estado", "fecha_reporte")
    list_filter = ("empresa", "estado", "prioridad", "tipo")
    list_select_related = ("empresa", "inmueble")


@admin.register(m.AccesoInmueble)
class AccesoInmuebleAdmin(EmpresaScopedAdmin):
    """Qué inmuebles ve cada reportante (gerente de tienda / administrador de plaza)."""

    raw_id_fields = ("usuario", "inmueble")
    list_display = ("usuario", "inmueble", "empresa")
    list_filter = ("empresa",)


@admin.register(m.EnlaceReporte)
class EnlaceReporteAdmin(EmpresaScopedAdmin):
    raw_id_fields = ("unidad",)
    list_display = ("unidad", "activo", "empresa", "creado_en")
    list_filter = ("empresa", "activo")
    readonly_fields = ("token",)

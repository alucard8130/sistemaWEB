from django.urls import path

from . import views

urlpatterns = [
    path("solicitar/", views.solicitar_prestamo, name="solicitar_prestamo"),
    path("mis-solicitudes/", views.mis_solicitudes_prestamo, name="mis_solicitudes_prestamo"),
    path("solicitud/<int:pk>/", views.detalle_solicitud_prestamo, name="detalle_solicitud_prestamo"),
    path("admin/solicitudes/", views.solicitudes_prestamo_admin, name="solicitudes_prestamo_admin"),
    path("admin/parametros/", views.parametros_prestamo, name="parametros_prestamo"),
]

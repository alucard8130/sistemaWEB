from django.urls import path

from tutoria import views

urlpatterns = [
    path("", views.tutoria_inicio, name="tutoria_inicio"),
    path("panel/", views.tutoria_panel, name="tutoria_panel"),
    path("sesion/<int:pk>/", views.tutoria_sesion, name="tutoria_sesion"),
    path("sesion/<int:pk>/mensaje/", views.tutoria_mensaje, name="tutoria_mensaje"),
    path("sesion/<int:pk>/cerrar/", views.tutoria_cerrar, name="tutoria_cerrar"),
]

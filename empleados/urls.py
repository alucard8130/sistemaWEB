from django.urls import path

from empleados import reportes, views_asistencia, views_biometria, views_horas, views_kiosco, views_portal, views_turnos, views_vacaciones

from . import views

urlpatterns = [
    path('', views.empleado_lista, name='empleado_lista'),
    path('nuevo/', views.empleado_crear, name='empleado_crear'),
    path('editar/<int:pk>/', views.empleado_editar, name='empleado_editar'),
    path('marcar/<uuid:token>/', views_asistencia.marcar_asistencia, name='marcar_asistencia'),
    path('marcar/<uuid:token>/entrada/', views_asistencia.api_marcar_entrada, name='api_marcar_entrada'),
    path('marcar/<uuid:token>/salida/', views_asistencia.api_marcar_salida, name='api_marcar_salida'),
    path('marcar/<uuid:token>/inicio_comida/', views_asistencia.api_marcar_inicio_comida, name='api_marcar_inicio_comida'),
    path('marcar/<uuid:token>/fin_comida/', views_asistencia.api_marcar_fin_comida, name='api_marcar_fin_comida'),
    path('marcar/<uuid:token>/ubicacion/', views_asistencia.api_actualizar_ubicacion, name='api_actualizar_ubicacion'),

     # Reporte (requiere login, cualquier usuario de la empresa)
    path('reporte/', reportes.reporte_asistencia, name='reporte_asistencia'),
    path('reporte/exportar/', reportes.exportar_reporte_asistencia, name='exportar_reporte_asistencia'),
    path('reporte/detectar-faltas/', reportes.detectar_faltas_manual, name='detectar_faltas_manual'),

    # Turnos y calendario de descansos
    path('turnos/', views_turnos.turno_lista, name='turno_lista'),
    path('turnos/nuevo/', views_turnos.turno_crear, name='turno_crear'),
    path('turnos/<int:pk>/editar/', views_turnos.turno_editar, name='turno_editar'),
    path('turnos/calendario/', views_turnos.turnos_calendario, name='turnos_calendario'),
    path('turnos/asignar/', views_turnos.turnos_asignar, name='turnos_asignar'),

    path('empleados/vacaciones/<int:incidencia_id>/pdf/', views.generar_solicitud_vacaciones_pdf, name='solicitud_vacaciones_pdf'),
    path('empleados/permiso/<int:incidencia_id>/pdf/', views.generar_solicitud_permiso_pdf, name='solicitud_permiso_pdf'),
    path('empleados/prestamo/<int:solicitud_id>/pdf/', views.generar_solicitud_prestamo_pdf, name='solicitud_prestamo_pdf'),
    path('empleados/prestamo/nuevo/', views.solicitud_prestamo_crear, name='solicitud_prestamo_crear'),
    path('empleados/prestamos/', views.solicitudes_prestamo_lista, name='solicitudes_prestamo_lista'),
    path('empleados/prestamos/<int:solicitud_id>/estatus/', views.solicitud_prestamo_cambiar_estatus, name='solicitud_prestamo_cambiar_estatus'), 

   
    # Horas y jornada semanal, correcciones y bitacora
    path('horas/', views_horas.reporte_horas, name='reporte_horas'),
    path('horas/exportar/', views_horas.exportar_reporte_horas, name='exportar_reporte_horas'),
    path('horas/bitacora/', views_horas.bitacora_correcciones, name='bitacora_correcciones'),
    path('horas/corregir/<int:empleado_id>/<str:fecha>/', views_horas.registro_corregir, name='registro_corregir'),
    path('horas/extra/<int:empleado_id>/<str:fecha>/', views_horas.extra_registrar, name='extra_registrar'),
    path('vacaciones/', views_vacaciones.vacaciones_saldos, name='vacaciones_saldos'),
    path('vacaciones/fecha-fin/', views.vacaciones_fecha_fin, name='vacaciones_fecha_fin'),

    # Portal de autoservicio del empleado (publico, con el token del checador)
    path('portal/<uuid:token>/', views_portal.portal, name='portal_empleado'),
    path('portal/<uuid:token>/solicitar/', views_portal.portal_solicitar, name='portal_solicitar'),
    path('portal/<uuid:token>/prestamo/', views_portal.portal_prestamo, name='portal_prestamo'),
    path('portal/<uuid:token>/fecha-fin/', views_portal.portal_fecha_fin, name='portal_fecha_fin'),
    path('portal/<uuid:token>/pdf/<str:tipo>/<int:pk>/', views_portal.portal_pdf, name='portal_pdf'),
    # Bandeja de solicitudes del portal (con login)
    path('solicitudes-portal/', views_portal.solicitudes_portal_lista, name='solicitudes_portal_lista'),
    path('solicitudes-portal/<int:pk>/resolver/', views_portal.solicitud_portal_resolver, name='solicitud_portal_resolver'),

    # Modo kiosco: tablet compartida donde se marca con PIN (publico, con el token del kiosco)
    path('kiosco/<uuid:token>/', views_kiosco.kiosco_pantalla, name='kiosco_pantalla'),
    path('kiosco/<uuid:token>/identificar/', views_kiosco.kiosco_identificar, name='kiosco_identificar'),
    path('kiosco/<uuid:token>/marcar/', views_kiosco.kiosco_marcar, name='kiosco_marcar'),
    # Administracion de kioscos y PIN (con login)
    path('kioscos/', views_kiosco.kioscos_lista, name='kioscos_lista'),
    path('kioscos/<int:pk>/activar/', views_kiosco.kiosco_toggle, name='kiosco_toggle'),
    path('kioscos/<int:pk>/nuevo-link/', views_kiosco.kiosco_regenerar, name='kiosco_regenerar'),
    path('kioscos/<int:pk>/foto/', views_kiosco.kiosco_toggle_foto, name='kiosco_toggle_foto'),
    path('kioscos/fotos/', views_kiosco.fotos_kiosco, name='fotos_kiosco'),
    path('kioscos/fotos/<int:pk>/imagen/', views_kiosco.foto_kiosco_imagen, name='foto_kiosco_imagen'),
    path('kioscos/fotos/<int:pk>/borrar/', views_kiosco.foto_kiosco_borrar, name='foto_kiosco_borrar'),
    path('empleados/<int:pk>/pin/', views_kiosco.empleado_pin_generar, name='empleado_pin_generar'),

    # Verificacion biometrica (huella / Face ID del celular) en el checador personal
    path('marcar/<uuid:token>/bio/registro/', views_biometria.bio_registro_opciones, name='bio_registro_opciones'),
    path('marcar/<uuid:token>/bio/registro/verificar/', views_biometria.bio_registro_verificar, name='bio_registro_verificar'),
    path('marcar/<uuid:token>/bio/auth/', views_biometria.bio_auth_opciones, name='bio_auth_opciones'),
    path('marcar/<uuid:token>/bio/auth/verificar/', views_biometria.bio_auth_verificar, name='bio_auth_verificar'),
    path('biometria/', views_biometria.biometria_config, name='biometria_config'),
    path('biometria/<int:pk>/reiniciar/', views_biometria.biometria_reiniciar, name='biometria_reiniciar'),

]

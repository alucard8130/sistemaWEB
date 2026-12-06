"""Modo kiosco: una tablet o celular de la empresa en la entrada donde los empleados marcan con su PIN.

Las pantallas publicas (kiosco_pantalla, kiosco_identificar, kiosco_marcar) se protegen con el token
del kiosco en el link y el PIN personal; tras varios PIN incorrectos el kiosco se bloquea unos minutos.
Las pantallas de administracion (kioscos_lista, ...) requieren login y el modulo de Nomina."""
import uuid

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from empleados import views_asistencia as va
from empresas.context_processors import empresa_actual
from empresas.decorators import premium_requerido

from .horarios import fecha_de_jornada, registro_abierto
from .kiosco import DIAS_RETENCION_FOTOS, empleado_por_pin, generar_pin, guardar_foto, registrar_acierto, registrar_fallo
from .models import Empleado, FotoMarca, Kiosco, RegistroAsistencia

ACCIONES = {
    'entrada': va._marcar_entrada,
    'salida': va._marcar_salida,
    'inicio_comida': va._marcar_inicio_comida,
    'fin_comida': va._marcar_fin_comida,
}


def _kiosco_publico(token):
    kiosco = get_object_or_404(Kiosco.objects.select_related('empresa'), token=token, activo=True)
    if not kiosco.empresa.tiene_nomina:
        raise Http404
    return kiosco


def _estado(empleado):
    """Que botones puede usar el empleado ahora (misma logica que el checador personal)."""
    ahora = timezone.localtime()
    registro = registro_abierto(empleado, ahora) or RegistroAsistencia.objects.filter(
        empleado=empleado, fecha=fecha_de_jornada(empleado, ahora)).first()
    return {
        'entrada': registro is None or registro.hora_entrada is None,
        'inicio_comida': bool(registro and registro.hora_entrada and not registro.hora_salida
                              and not registro.hora_inicio_comida),
        'fin_comida': bool(registro and registro.hora_inicio_comida and not registro.hora_fin_comida),
        'salida': bool(registro and registro.hora_entrada and not registro.hora_salida),
        'completo': bool(registro and registro.hora_entrada and registro.hora_salida),
    }


@never_cache
def kiosco_pantalla(request, token):
    kiosco = _kiosco_publico(token)
    return render(request, 'empleados/kiosco.html', {'kiosco': kiosco, 'dias_retencion': DIAS_RETENCION_FOTOS})


def _validar_pin(request, kiosco):
    """Devuelve (empleado, data, error_response)."""
    try:
        data = va._json_dict(request)
    except ValueError:
        return None, None, JsonResponse({'error': 'Solicitud inválida.'}, status=400)
    kiosco.refresh_from_db()
    if kiosco.bloqueado:
        minutos = max(1, int((kiosco.bloqueado_hasta - timezone.now()).total_seconds() // 60) + 1)
        return None, data, JsonResponse(
            {'error': f'Demasiados intentos. Espera {minutos} min e inténtalo de nuevo.', 'bloqueado': True}, status=429)
    empleado = empleado_por_pin(kiosco.empresa_id, str(data.get('pin', '')))
    if empleado is None:
        registrar_fallo(kiosco)
        if kiosco.bloqueado:
            return None, data, JsonResponse(
                {'error': 'Demasiados intentos. El kiosco se bloqueó unos minutos.', 'bloqueado': True}, status=429)
        return None, data, JsonResponse({'error': 'PIN incorrecto.'}, status=400)
    registrar_acierto(kiosco)
    return empleado, data, None


@require_POST
def kiosco_identificar(request, token):
    kiosco = _kiosco_publico(token)
    empleado, _data, error = _validar_pin(request, kiosco)
    if error:
        return error
    return JsonResponse({'ok': True, 'nombre': empleado.nombre, 'estado': _estado(empleado)})


@require_POST
def kiosco_marcar(request, token):
    kiosco = _kiosco_publico(token)
    empleado, data, error = _validar_pin(request, kiosco)
    if error:
        return error
    accion = ACCIONES.get(data.get('tipo'))
    if accion is None:
        return JsonResponse({'error': 'Acción inválida.'}, status=400)
    respuesta = accion(empleado, None, None, kiosco)
    if respuesta.status_code == 200:
        guardar_foto(kiosco, empleado, data.get('tipo'), data.get('foto'))
    return respuesta


# ---------------------------------------------------------------- administracion

def _empresa_admin(request):
    return empresa_actual(request).get('empresa_actual')


@login_required
@premium_requerido
def kioscos_lista(request):
    empresa = _empresa_admin(request)
    if empresa is None:
        messages.warning(request, "Selecciona una empresa para administrar sus kioscos.")
        return redirect('empleado_lista')
    if request.method == 'POST':
        nombre = (request.POST.get('nombre') or '').strip()[:60]
        if not nombre:
            messages.error(request, "Escribe un nombre para el kiosco (ej. Entrada principal).")
        else:
            Kiosco.objects.create(empresa=empresa, nombre=nombre)
            messages.success(request, f"Kiosco «{nombre}» creado. Abre su link en la tablet de la entrada.")
        return redirect('kioscos_lista')
    kioscos = Kiosco.objects.filter(empresa=empresa)
    con_pin = Empleado.objects.filter(empresa=empresa, activo=True).exclude(pin_kiosco_hash='').count()
    total = Empleado.objects.filter(empresa=empresa, activo=True).count()
    return render(request, 'empleados/kioscos_lista.html', {
        'empresa': empresa, 'kioscos': kioscos, 'con_pin': con_pin, 'total_empleados': total})


def _kiosco_admin(request, pk):
    empresa = _empresa_admin(request)
    if empresa is None:
        raise Http404
    return get_object_or_404(Kiosco, pk=pk, empresa=empresa)


@login_required
@premium_requerido
@require_POST
def kiosco_toggle(request, pk):
    kiosco = _kiosco_admin(request, pk)
    kiosco.activo = not kiosco.activo
    kiosco.save(update_fields=['activo'])
    messages.success(request, f"Kiosco «{kiosco.nombre}» {'activado' if kiosco.activo else 'desactivado'}.")
    return redirect('kioscos_lista')


@login_required
@premium_requerido
@require_POST
def kiosco_regenerar(request, pk):
    """Cambia el link del kiosco (por ejemplo si se perdio la tablet). El link anterior deja de servir."""
    kiosco = _kiosco_admin(request, pk)
    kiosco.token = uuid.uuid4()
    kiosco.intentos_fallidos = 0
    kiosco.bloqueado_hasta = None
    kiosco.save(update_fields=['token', 'intentos_fallidos', 'bloqueado_hasta'])
    messages.success(request, f"Nuevo link generado para «{kiosco.nombre}». El anterior ya no funciona.")
    return redirect('kioscos_lista')


@login_required
@premium_requerido
@require_POST
def empleado_pin_generar(request, pk):
    """Genera (o reinicia) el PIN de un empleado. Se muestra una sola vez, en el aviso."""
    empresa = _empresa_admin(request)
    if empresa is None:
        raise Http404
    empleado = get_object_or_404(Empleado, pk=pk, empresa=empresa, activo=True)
    pin = generar_pin(empleado)
    messages.success(
        request, f"PIN de {empleado.nombre}: {pin} — entrégaselo ahora; no se vuelve a mostrar. "
                 "Si lo olvida, genera uno nuevo.")
    return redirect('empleado_lista')


@login_required
@premium_requerido
@require_POST
def kiosco_toggle_foto(request, pk):
    kiosco = _kiosco_admin(request, pk)
    kiosco.tomar_foto = not kiosco.tomar_foto
    kiosco.save(update_fields=['tomar_foto'])
    if kiosco.tomar_foto:
        messages.success(request, f"El kiosco «{kiosco.nombre}» tomará una foto en cada entrada y salida. "
                                  "Avisa a tus empleados y mantén actualizado tu aviso de privacidad.")
    else:
        messages.success(request, f"El kiosco «{kiosco.nombre}» ya no toma fotos.")
    return redirect('kioscos_lista')


@login_required
@premium_requerido
def fotos_kiosco(request):
    """Fotos de las marcas hechas en el kiosco, para que el administrador las revise."""
    empresa = _empresa_admin(request)
    if empresa is None:
        messages.warning(request, "Selecciona una empresa para ver las fotos.")
        return redirect('empleado_lista')
    fotos = FotoMarca.objects.filter(empleado__empresa=empresa).select_related('empleado', 'kiosco').defer('imagen')
    empleado_id = (request.GET.get('empleado') or '').strip()
    fecha = (request.GET.get('fecha') or '').strip()
    if empleado_id.isdigit():
        fotos = fotos.filter(empleado_id=int(empleado_id))
    if fecha:
        try:
            fotos = fotos.filter(fecha=timezone.datetime.strptime(fecha, '%Y-%m-%d').date())
        except ValueError:
            fecha = ''
    pagina = Paginator(fotos, 24).get_page(request.GET.get('page'))
    empleados = Empleado.objects.filter(empresa=empresa).order_by('nombre')
    return render(request, 'empleados/fotos_kiosco.html', {
        'empresa': empresa, 'pagina': pagina, 'empleados': empleados,
        'empleado_id': empleado_id, 'fecha': fecha, 'dias_retencion': DIAS_RETENCION_FOTOS})


def _foto_admin(request, pk):
    empresa = _empresa_admin(request)
    if empresa is None:
        raise Http404
    return get_object_or_404(FotoMarca, pk=pk, empleado__empresa=empresa)


@login_required
@premium_requerido
def foto_kiosco_imagen(request, pk):
    foto = _foto_admin(request, pk)
    respuesta = HttpResponse(bytes(foto.imagen), content_type='image/jpeg')
    respuesta['Cache-Control'] = 'private, max-age=3600'
    return respuesta


@login_required
@premium_requerido
@require_POST
def foto_kiosco_borrar(request, pk):
    foto = _foto_admin(request, pk)
    foto.delete()
    messages.success(request, "Foto eliminada.")
    return redirect(request.META.get('HTTP_REFERER') or 'fotos_kiosco')

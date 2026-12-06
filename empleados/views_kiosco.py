"""Modo kiosco: una tablet o celular de la empresa en la entrada donde los empleados marcan con su PIN.

Las pantallas publicas (kiosco_pantalla, kiosco_identificar, kiosco_marcar) se protegen con el token
del kiosco en el link y el PIN personal; tras varios PIN incorrectos el kiosco se bloquea unos minutos.
Las pantallas de administracion (kioscos_lista, ...) requieren login y el modulo de Nomina."""
import uuid

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from empleados import views_asistencia as va
from empresas.context_processors import empresa_actual
from empresas.decorators import premium_requerido

from .horarios import fecha_de_jornada, registro_abierto
from .kiosco import empleado_por_pin, generar_pin, registrar_acierto, registrar_fallo
from .models import Empleado, Kiosco, RegistroAsistencia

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
    return render(request, 'empleados/kiosco.html', {'kiosco': kiosco})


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
    return accion(empleado, None, None, kiosco)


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

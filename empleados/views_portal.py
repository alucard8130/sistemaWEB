"""Portal de autoservicio del empleado.

Acceso publico con el MISMO link personal (token) del checador: no hay login ni PIN, asi
que el link funciona como credencial. Todas las vistas verifican token, empleado activo y
que la empresa tenga el modulo de nomina. El empleado solo puede ver y pedir lo suyo."""
import datetime as dt
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from .models import Empleado, Incidencia, SolicitudEmpleado, SolicitudPrestamo
from .vacaciones import fecha_fin_vacaciones, saldo_vacaciones, validar_vacaciones

MAX_PENDIENTES = 5      # tope de solicitudes pendientes por empleado (evita spam con el link)
MAX_DIAS = 90


def _empleado_portal(token):
    empleado = get_object_or_404(Empleado.objects.select_related('empresa'), token_asistencia=token, activo=True)
    if not empleado.empresa.tiene_nomina:
        raise Http404
    return empleado


def _fecha(valor):
    try:
        return dt.date.fromisoformat((valor or '').strip())
    except ValueError:
        return None


def _entero(valor, minimo=1, maximo=MAX_DIAS):
    try:
        n = int((valor or '').strip())
    except ValueError:
        return None
    return n if minimo <= n <= maximo else None


def _dias_pendientes(empleado, excluir_id=None):
    qs = empleado.solicitudes_portal.filter(tipo='vacaciones', estatus='pendiente')
    if excluir_id:
        qs = qs.exclude(pk=excluir_id)
    return sum(qs.values_list('dias', flat=True))


def _validar_vacaciones_portal(empleado, fecha, dias):
    """validar_vacaciones + los dias de otras solicitudes todavia pendientes."""
    pend = _dias_pendientes(empleado)
    v = validar_vacaciones(empleado, fecha, dias + pend)
    if v['nivel'] == 'error' and pend and 'aún no cumple' not in v['mensaje']:
        v = {'nivel': 'error', 'mensaje': (
            f"Ya tienes {pend} día(s) de vacaciones pendientes de autorización; "
            f"con {dias} más rebasarías los que te corresponden.")}
    return v


# ---------------------------------------------------------------- empleado (publico)
@require_GET
def portal(request, token):
    empleado = _empleado_portal(token)
    saldo = saldo_vacaciones(empleado)
    ctx = {
        'empleado': empleado,
        'empresa': empleado.empresa,
        'token': token,
        'saldo': saldo,
        'pendientes_dias': _dias_pendientes(empleado),
        'vacaciones_tomadas': empleado.incidencia_set.filter(tipo='vacaciones').order_by('-fecha')[:8],
        'solicitudes': empleado.solicitudes_portal.all()[:15],
        'prestamos': empleado.solicitudes_prestamo.all()[:8],
        'hoy': timezone.localdate(),
    }
    return render(request, 'empleados/portal.html', ctx)


@require_POST
def portal_solicitar(request, token):
    empleado = _empleado_portal(token)
    destino = redirect('portal_empleado', token=token)
    tipo = request.POST.get('tipo')
    fecha = _fecha(request.POST.get('fecha'))
    dias = _entero(request.POST.get('dias'))
    motivo = (request.POST.get('motivo') or '').strip()[:500]
    if tipo not in ('vacaciones', 'permiso'):
        messages.error(request, 'Tipo de solicitud no válido.')
        return destino
    if not fecha or dias is None:
        messages.error(request, f'Indica la fecha de inicio y los días (de 1 a {MAX_DIAS}).')
        return destino
    if fecha < timezone.localdate():
        messages.error(request, 'La fecha de inicio no puede ser anterior a hoy.')
        return destino
    if tipo == 'permiso' and not motivo:
        messages.error(request, 'Escribe el motivo del permiso.')
        return destino
    if empleado.solicitudes_portal.filter(estatus='pendiente').count() >= MAX_PENDIENTES:
        messages.error(request, 'Tienes demasiadas solicitudes pendientes. Espera a que se resuelvan.')
        return destino

    if tipo == 'vacaciones':
        v = _validar_vacaciones_portal(empleado, fecha, dias)
        if v['nivel'] == 'error':
            messages.error(request, v['mensaje'])
            return destino
        calculo = fecha_fin_vacaciones(empleado, fecha, dias)
        fin = calculo['fin'] if calculo else fecha + dt.timedelta(days=dias - 1)
    else:
        fin = fecha + dt.timedelta(days=dias - 1)

    SolicitudEmpleado.objects.create(
        empleado=empleado, tipo=tipo, fecha=fecha, dias=dias, fecha_fin=fin, motivo=motivo)
    messages.success(request, 'Tu solicitud se envió. Te avisaremos aquí cuando sea autorizada.')
    return destino


@require_POST
def portal_prestamo(request, token):
    empleado = _empleado_portal(token)
    destino = redirect('portal_empleado', token=token)
    try:
        monto = Decimal((request.POST.get('monto') or '').replace(',', '').strip())
    except InvalidOperation:
        monto = None
    partes = _entero(request.POST.get('parcialidades'), 1, 104)
    primer = _fecha(request.POST.get('primer_descuento')) if request.POST.get('primer_descuento') else None
    if monto is None or not monto.is_finite() or monto <= 0 or monto > Decimal('9999999') or partes is None:
        messages.error(request, 'Indica un monto válido y el número de descuentos.')
        return destino
    if empleado.solicitudes_prestamo.filter(estatus='pendiente').count() >= 2:
        messages.error(request, 'Ya tienes solicitudes de préstamo pendientes de autorización.')
        return destino
    SolicitudPrestamo.objects.create(
        empleado=empleado, fecha_solicitud=timezone.localdate(), monto=monto.quantize(Decimal('0.01')),
        numero_parcialidades=partes, motivo=(request.POST.get('motivo') or '').strip()[:500],
        fecha_primer_descuento=primer, desde_portal=True)
    messages.success(request, 'Tu solicitud de préstamo se envió para autorización.')
    return destino


@require_GET
def portal_fecha_fin(request, token):
    """Vista previa (fecha final y validacion) mientras el empleado llena el formulario."""
    empleado = _empleado_portal(token)
    fecha = _fecha(request.GET.get('fecha'))
    dias = _entero(request.GET.get('dias'))
    if not fecha or dias is None:
        return JsonResponse({'ok': False})
    calculo = fecha_fin_vacaciones(empleado, fecha, dias)
    if not calculo:
        return JsonResponse({'ok': False})
    v = _validar_vacaciones_portal(empleado, fecha, dias)
    return JsonResponse({
        'ok': True, 'fin': f"{calculo['fin']:%d/%m/%Y}", 'regreso': f"{calculo['regreso']:%d/%m/%Y}",
        'nivel': v['nivel'], 'mensaje': v['mensaje']})


@require_GET
def portal_pdf(request, token, tipo, pk):
    from . import views as v
    empleado = _empleado_portal(token)
    if tipo == 'prestamo':
        solicitud = get_object_or_404(SolicitudPrestamo, pk=pk, empleado=empleado)
        return v.pdf_prestamo(solicitud)
    sol = get_object_or_404(SolicitudEmpleado, pk=pk, empleado=empleado, tipo=tipo)
    if sol.estatus == 'rechazada':
        raise Http404
    aprobada = sol.estatus == 'aprobada' and sol.incidencia_id
    if tipo == 'vacaciones':
        folio = f"VAC-{sol.incidencia_id:05d}" if aprobada else f"SOL-{sol.pk:05d}"
        return v.pdf_vacaciones(empleado, sol.fecha, sol.fecha_fin, sol.dias, sol.motivo, folio,
                                contada=bool(aprobada), pendiente=not aprobada)
    folio = f"PER-{sol.incidencia_id:05d}" if aprobada else f"SOL-{sol.pk:05d}"
    return v.pdf_permiso(empleado, sol.fecha, sol.fecha_fin, sol.dias, sol.motivo, folio, pendiente=not aprobada)


# ---------------------------------------------------------------- empresa (con login)
def _empresa_usuario(request):
    if request.user.is_superuser:
        return None
    perfil = getattr(request.user, 'perfilusuario', None)
    if not perfil or not perfil.empresa_id:
        raise Http404
    return perfil.empresa


def _solicitudes_visibles(request):
    qs = SolicitudEmpleado.objects.select_related('empleado', 'empleado__empresa')
    empresa = _empresa_usuario(request)
    return qs if empresa is None else qs.filter(empleado__empresa=empresa)


@login_required
def solicitudes_portal_lista(request):
    estatus = request.GET.get('estatus', 'pendiente')
    qs = _solicitudes_visibles(request)
    if estatus in dict(SolicitudEmpleado.ESTATUS_CHOICES):
        qs = qs.filter(estatus=estatus)
    else:
        estatus = ''
    prestamos = SolicitudPrestamo.objects.filter(estatus='pendiente', desde_portal=True)
    empresa = _empresa_usuario(request)
    if empresa is not None:
        prestamos = prestamos.filter(empleado__empresa=empresa)
    return render(request, 'empleados/solicitudes_portal.html', {
        'solicitudes': qs[:200], 'estatus': estatus, 'prestamos_pendientes': prestamos.count(),
        'estatus_choices': SolicitudEmpleado.ESTATUS_CHOICES})


@login_required
@require_POST
def solicitud_portal_resolver(request, pk):
    sol = get_object_or_404(_solicitudes_visibles(request), pk=pk)
    accion = request.POST.get('accion')
    comentario = (request.POST.get('comentario') or '').strip()[:300]
    destino = redirect('solicitudes_portal_lista')
    if sol.estatus != 'pendiente':
        messages.warning(request, 'Esa solicitud ya había sido resuelta.')
        return destino
    if accion == 'aprobar':
        if sol.tipo == 'vacaciones':
            v = validar_vacaciones(sol.empleado, sol.fecha, sol.dias)
            if v['nivel'] == 'error':
                messages.error(request, f"No se puede aprobar: {v['mensaje']}")
                return destino
        sol.incidencia = Incidencia.objects.create(
            empleado=sol.empleado, tipo=sol.tipo, fecha=sol.fecha, fecha_fin=sol.fecha_fin,
            dias=sol.dias, descripcion=sol.motivo)
        sol.estatus = 'aprobada'
        messages.success(request, f"Solicitud de {sol.empleado.nombre} aprobada y registrada como incidencia.")
    elif accion == 'rechazar':
        sol.estatus = 'rechazada'
        messages.success(request, f"Solicitud de {sol.empleado.nombre} rechazada.")
    else:
        messages.error(request, 'Acción no válida.')
        return destino
    sol.comentario_respuesta = comentario
    sol.resuelta_por = request.user
    sol.fecha_resolucion = timezone.now()
    sol.save()
    return destino

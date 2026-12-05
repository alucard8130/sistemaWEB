"""Pantalla de saldos de vacaciones por empleado."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from empresas.decorators import premium_requerido
from django.shortcuts import redirect, render
from django.utils import timezone

from .models import Empleado
from .vacaciones import saldo_vacaciones
from .views_turnos import _empresa


@login_required
@premium_requerido
def vacaciones_saldos(request):
    empresa = _empresa(request)
    if not empresa:
        messages.error(request, "Selecciona una empresa.")
        return redirect('empleado_lista')
    hoy = timezone.localdate()
    filas = [saldo_vacaciones(e, hoy) for e in Empleado.objects.filter(empresa=empresa, activo=True).order_by('nombre')]
    return render(request, 'empleados/vacaciones_saldos.html', {
        'filas': filas, 'hoy': hoy,
        'n_vencidas': sum(1 for f in filas if f['estado'] == 'vencido'),
        'n_pendientes': sum(1 for f in filas if f['estado'] == 'pendiente'),
        'n_sin_fecha': sum(1 for f in filas if f['estado'] == 'sin_fecha'),
    })

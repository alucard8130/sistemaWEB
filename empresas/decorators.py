"""Decoradores de acceso por plan de la empresa."""
from functools import wraps

from django.contrib import messages
from django.shortcuts import redirect

from empresas.context_processors import empresa_actual


def premium_requerido(vista):
    """Solo deja pasar si la empresa activa del usuario es PREMIUM (la misma empresa que
    ve el menú: el superusuario con la que tiene seleccionada, y el contador con la que
    está atendiendo). El superusuario siempre pasa. Sin premium, la empresa solo tiene
    Incidencias en el módulo de nómina y se regresa a esa pantalla con un aviso."""

    @wraps(vista)
    def envoltura(request, *args, **kwargs):
        if request.user.is_authenticated and not request.user.is_superuser:
            empresa = empresa_actual(request).get('empresa_actual')
            if not (empresa and empresa.es_premium):
                messages.warning(
                    request,
                    "Esta función es parte de la versión PREMIUM. Con tu plan actual tienes acceso a Incidencias.",
                )
                return redirect('incidencias_lista')
        return vista(request, *args, **kwargs)

    return envoltura

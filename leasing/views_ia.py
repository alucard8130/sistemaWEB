"""Pantallas de IA: asistente de consulta."""
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from .access import leasing_view
from .services import ia_asistente as asis

HISTORIAL_MAX = 6


@leasing_view("leasing.usar_asistente")
def asistente(request):
    e = request.empresa_leasing
    historial = request.session.get("ia_historial", [])
    if request.method == "POST":
        try:
            c = asis.preguntar(e, request.user, request.POST.get("pregunta", ""), historial=historial)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            if c.error:
                messages.error(request, c.error)
            else:
                historial = (historial + [[c.pregunta, c.respuesta]])[-HISTORIAL_MAX:]
                request.session["ia_historial"] = historial
        return redirect("leasing:ia_asistente")
    return render(request, "leasing/ia/asistente.html", {
        "empresa": e, "seccion": "ia", "subseccion": "asistente", "historial": historial,
        "herramientas": [h["name"] for h in asis.herramientas_para(request.user)],
    })


@require_POST
@leasing_view("leasing.usar_asistente")
def asistente_limpiar(request):
    request.session.pop("ia_historial", None)
    return redirect("leasing:ia_asistente")

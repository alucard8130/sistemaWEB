import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Max, Q, Sum
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from escuelas.decoradores import empresa_activa, requiere_membresia_activa_escuela
from escuelas.models import Alumno
from tutoria import services
from tutoria.models import SesionTutoria, TemaTutoria


def _empresa_con_tutoria(request):
    """Empresa activa si es escuela y tiene el modulo de tutoria; si no, 404."""
    empresa = empresa_activa(request)
    if not empresa or not empresa.tiene_tutoria:
        raise Http404("El módulo de tutoría no está activo para esta empresa.")
    return empresa


def _grado_numero(alumno):
    """Convierte el grado del roster ('3', '3°', '3ro') al numero 1-6; None si no se puede."""
    digitos = "".join(c for c in (alumno.grado or "") if c.isdigit())
    return int(digitos) if digitos and 1 <= int(digitos) <= 6 else None


@login_required
@requiere_membresia_activa_escuela
def tutoria_inicio(request):
    empresa = _empresa_con_tutoria(request)

    if request.method == "POST":
        alumno = get_object_or_404(Alumno, pk=request.POST.get("alumno"), empresa=empresa, activo=True)
        tema = get_object_or_404(TemaTutoria, pk=request.POST.get("tema"), activo=True)
        sesion = SesionTutoria.objects.filter(
            empresa=empresa, alumno=alumno, tema=tema, estado="en_proceso"
        ).first()
        if not sesion:
            sesion = SesionTutoria.objects.create(
                empresa=empresa, alumno=alumno, tema=tema, iniciada_por=request.user
            )
        return redirect("tutoria_sesion", pk=sesion.pk)

    alumnos = Alumno.objects.filter(empresa=empresa, activo=True, nivel="primaria")
    temas = TemaTutoria.objects.filter(activo=True)
    return render(request, "tutoria/inicio.html", {
        "empresa": empresa,
        "alumnos": [(a, _grado_numero(a)) for a in alumnos],
        "temas": temas,
    })


@login_required
@requiere_membresia_activa_escuela
def tutoria_sesion(request, pk):
    empresa = _empresa_con_tutoria(request)
    sesion = get_object_or_404(SesionTutoria.objects.select_related("tema", "alumno"), pk=pk, empresa=empresa)
    services.iniciar_conversacion(sesion)
    return render(request, "tutoria/sesion.html", {
        "empresa": empresa,
        "sesion": sesion,
        "mensajes": sesion.mensajes.all(),
        "limite": services.MAX_MENSAJES_ALUMNO_POR_SESION,
        "max_largo": services.MAX_LARGO_MENSAJE,
    })


@login_required
@requiere_membresia_activa_escuela
@require_POST
def tutoria_mensaje(request, pk):
    empresa = _empresa_con_tutoria(request)
    sesion = get_object_or_404(SesionTutoria.objects.select_related("tema"), pk=pk, empresa=empresa)
    try:
        texto = json.loads(request.body or "{}").get("mensaje", "")
    except (ValueError, AttributeError):
        return JsonResponse({"error": "Solicitud inválida."}, status=400)
    respuesta, dominado = services.responder(sesion, texto)
    return JsonResponse({"respuesta": respuesta, "dominado": dominado})


@login_required
@requiere_membresia_activa_escuela
def tutoria_cerrar(request, pk):
    empresa = _empresa_con_tutoria(request)
    sesion = get_object_or_404(SesionTutoria, pk=pk, empresa=empresa)
    if request.method == "POST":
        if sesion.estado == "en_proceso":
            sesion.estado = "cerrada"
            sesion.save(update_fields=["estado", "ultima_actividad"])
        messages.success(request, "Sesión cerrada.")
    return redirect("tutoria_inicio")


@login_required
@requiere_membresia_activa_escuela
def tutoria_panel(request):
    """Panel del maestro: avance por alumno y tema."""
    empresa = _empresa_con_tutoria(request)
    resumen = (
        SesionTutoria.objects.filter(empresa=empresa)
        .values("alumno__id", "alumno__nombre", "alumno__grado", "alumno__grupo")
        .annotate(
            sesiones=Count("id"),
            dominados=Count("id", filter=Q(estado="dominado")),
            mensajes=Sum("mensajes_alumno"),
            pistas=Sum("pistas_usadas"),
            ultima=Max("ultima_actividad"),
        )
        .order_by("alumno__grado", "alumno__grupo", "alumno__nombre")
    )
    detalle = SesionTutoria.objects.filter(empresa=empresa).select_related("alumno", "tema").order_by("-inicio")[:100]
    return render(request, "tutoria/panel.html", {"empresa": empresa, "resumen": resumen, "detalle": detalle})

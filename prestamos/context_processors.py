from .models import ParametrosPrestamo


def prestamos_context(request):
    """Expone si el programa de préstamos está activo, para mostrar u ocultar el menú."""
    if not request.user.is_authenticated:
        return {}
    try:
        activo = ParametrosPrestamo.objects.filter(activo=True).exists()
    except Exception:  # noqa: BLE001  (tabla aún sin migrar)
        activo = False
    return {"prestamos_activo": activo}

from django import template

register = template.Library()

_ETAPA = {
    "PROSPECTO": "lc-b-gris", "VISITA": "lc-b-info", "PROPUESTA": "lc-b-info", "NEGOCIACION": "lc-b-aviso",
    "FIRMA": "lc-b-marca", "GANADA": "lc-b-ok", "PERDIDA": "lc-b-alerta",
    "NUEVA": "lc-b-acento", "RENOVACION": "lc-b-info",
}


@register.filter
def badge_etapa(valor):
    return _ETAPA.get(valor, "lc-b-gris")


@register.filter
def diferencia_clase(valor):
    try:
        return "" if float(valor) == 0 else ("lc-ok-txt" if float(valor) > 0 else "lc-mal-txt")
    except (TypeError, ValueError):
        return ""

"""Recordatorios automáticos de cuotas por correo.

Pensado para correr una vez al día (Cron Job de Render), igual que facturar_automatico.
No requiere migraciones: decide qué enviar solo por la fecha de vencimiento.

Calendario de envíos (días respecto al vencimiento):
  -3  -> aviso preventivo
   0  -> vence hoy
  +3, +7 -> adeudo vencido
  +22, +37, +52... (cada 15 días después del día 7, hasta --max-dias) -> adeudo vencido

Cuando una cuota del cliente cae en uno de esos días, el correo lista TODAS sus cuotas
pendientes, con su referencia de pago y las cuentas donde depositar.

Uso:
  python manage.py recordatorios_cuotas --dry-run            # solo muestra qué enviaría
  python manage.py recordatorios_cuotas                      # envía (segmento habitacional)
  python manage.py recordatorios_cuotas --segmento todos     # todos los segmentos
  python manage.py recordatorios_cuotas --empresa 12         # una sola empresa
  python manage.py recordatorios_cuotas --enviar-a yo@correo.com --hoy 2026-12-20   # prueba
"""
import datetime as dt
from collections import OrderedDict, defaultdict

from django.conf import settings
from django.core.mail import EmailMessage, EmailMultiAlternatives
from django.core.management.base import BaseCommand
from django.utils.html import escape

from empresas.models import CuentaBancaria, Empresa
from facturacion.models import Factura

DIAS_PREVENTIVO = -3
DIAS_VENCE_HOY = 0
DIAS_VENCIDO_FIJOS = (3, 7)
CADA_N_DIAS = 15


def etapa_del_dia(dias, max_dias=90):
    """dias = hoy - fecha_vencimiento. Devuelve 'preventivo' | 'hoy' | 'vencido' | None."""
    if dias == DIAS_PREVENTIVO:
        return "preventivo"
    if dias == DIAS_VENCE_HOY:
        return "hoy"
    if dias in DIAS_VENCIDO_FIJOS:
        return "vencido"
    if 7 < dias <= max_dias and (dias - 7) % CADA_N_DIAS == 0:
        return "vencido"
    return None


def _dinero(x):
    return "${:,.2f}".format(round(float(x), 2))  # noqa: UP032


def _ubicacion(f):
    if f.local_id:
        return f"Unidad {f.local.numero}"
    if f.area_comun_id:
        return f"Área común {f.area_comun.numero}"
    locs = list(f.locales_incluidos.all())
    return "Unidades " + ", ".join(l.numero for l in locs) if locs else "—"


def _referencias(facturas):
    refs = OrderedDict()
    for f in facturas:
        if f.local_id:
            r = f.local.referencia_mostrar
            if r:
                refs[r] = f"Unidad {f.local.numero}"
        elif f.area_comun_id:
            r = f.area_comun.referencia_mostrar
            if r:
                refs[r] = f"Área común {f.area_comun.numero}"
        else:
            locs = list(f.locales_incluidos.select_related("grupo_facturacion"))
            grupo = next((l.grupo_facturacion for l in locs if l.grupo_facturacion_id), None)
            if grupo and grupo.referencia_mostrar:
                refs[grupo.referencia_mostrar] = f"Grupo {grupo.nombre}"
            else:
                for l in locs:
                    if l.referencia_mostrar:
                        refs[l.referencia_mostrar] = f"Unidad {l.numero}"
    return refs


def _cuentas(empresa):
    return list(
        CuentaBancaria.objects.filter(
            empresa=empresa, activa=True, mostrar_en_referencia_pago=True
        ).exclude(tipo_cuenta="INVERSION")
    )


def construir_correo(cliente, facturas, empresa, etapa, hoy):
    total = sum(f.saldo_pendiente for f in facturas)
    refs = _referencias(facturas)
    cuentas = _cuentas(empresa)

    if etapa == "preventivo":
        asunto = f"Recordatorio: su cuota vence pronto — {empresa.nombre}"
        titulo = "Recordatorio de pago"
        intro = "Le recordamos que tiene una cuota próxima a vencer. Pagar a tiempo ayuda a mantener al día los servicios y gastos comunes."
        color = "#152A52"
    elif etapa == "hoy":
        asunto = f"Su cuota vence hoy — {empresa.nombre}"
        titulo = "Su cuota vence hoy"
        intro = "Le recordamos que hoy vence su cuota. Si ya realizó su pago, por favor ignore este mensaje."
        color = "#152A52"
    else:
        asunto = f"Adeudo pendiente — {empresa.nombre}"
        titulo = "Adeudo pendiente"
        intro = "Le informamos que tiene cuotas vencidas. Le pedimos regularizar su pago a la brevedad. Si ya pagó, envíe su comprobante para aplicarlo."
        color = "#c0392b"

    filas = ""
    for f in facturas:
        dias = (hoy - f.fecha_vencimiento).days
        est = "Vence hoy" if dias == 0 else (f"Vence en {-dias} día(s)" if dias < 0 else f"Vencida hace {dias} día(s)")
        filas += (
            f'<tr><td style="padding:8px 10px;border-bottom:1px solid #eee">{escape(f.folio)}</td>'
            f'<td style="padding:8px 10px;border-bottom:1px solid #eee">{escape(_ubicacion(f))}</td>'
            f'<td style="padding:8px 10px;border-bottom:1px solid #eee">{f.fecha_vencimiento:%d/%m/%Y}<br><small style="color:#888">{est}</small></td>'
            f'<td style="padding:8px 10px;border-bottom:1px solid #eee;text-align:right;font-weight:bold">{_dinero(f.saldo_pendiente)}</td></tr>'
        )

    bloque_ref = ""
    if refs:
        filas_ref = "".join(
            f'<tr><td style="padding:6px 10px;color:#444">{escape(e)}</td>'
            f'<td style="padding:6px 10px;font-family:monospace;font-weight:bold;color:#152A52">{escape(r)}</td></tr>'
            for r, e in refs.items()
        )
        lis = "".join(
            f"<li>{escape(c.get_banco_display())}"
            + (f" — CLABE: <strong>{escape(c.clabe)}</strong>" if c.clabe else "")
            + (f" — Cuenta: {escape(c.numero_cuenta)}" if c.numero_cuenta else "")
            + "</li>"
            for c in cuentas
        )
        bloque_ref = (
            '<p style="margin:18px 0 6px;font-weight:bold;color:#152A52">Referencia de pago</p>'
            '<p style="margin:0 0 6px;font-size:13px;color:#555">Escríbala en el concepto de su transferencia para que su pago se identifique solo.</p>'
            f'<table width="100%" cellpadding="0" cellspacing="0" style="border:1px solid #e0e0e0">{filas_ref}</table>'
            + (f'<p style="margin:10px 0 4px;font-size:13px;color:#555">Cuentas para depósito o transferencia:</p><ul style="margin:0;padding-left:18px;font-size:13px;color:#444">{lis}</ul>' if lis else "")
        )

    email_empresa = empresa.email or ""
    contacto = (
        f'¿Ya pagó? Envíe su comprobante a <a href="mailto:{escape(email_empresa)}">{escape(email_empresa)}</a> o súbalo desde la app.'
        if email_empresa else "¿Ya pagó? Envíe su comprobante por la app."
    )
    html = f"""<!DOCTYPE html><html><head><meta charset="utf-8"></head>
<body style="margin:0;padding:24px 0;background:#f4f6f8;font-family:Arial,sans-serif">
<table width="100%" cellpadding="0" cellspacing="0"><tr><td align="center">
<table width="600" cellpadding="0" cellspacing="0" style="background:#fff;border-radius:10px;overflow:hidden">
<tr><td style="background:{color};padding:22px 28px;text-align:center"><h1 style="margin:0;color:#fff;font-size:20px">{escape(empresa.nombre)}</h1>
<p style="margin:6px 0 0;color:#dfe7f5;font-size:13px">{titulo}</p></td></tr>
<tr><td style="padding:24px 28px;color:#333;font-size:14px;line-height:1.6">
<p style="margin:0 0 10px">Estimado(a) <strong>{escape(cliente.nombre)}</strong>,</p>
<p style="margin:0 0 16px;color:#555">{intro}</p>
<table width="100%" cellpadding="0" cellspacing="0" style="border:1px solid #e0e0e0;font-size:13px">
<tr style="background:#f0f4f8"><th align="left" style="padding:8px 10px">Folio</th><th align="left" style="padding:8px 10px">Unidad</th><th align="left" style="padding:8px 10px">Vencimiento</th><th align="right" style="padding:8px 10px">Saldo</th></tr>
{filas}
<tr style="background:#f8f9fb"><td colspan="3" align="right" style="padding:10px;font-weight:bold">Total pendiente:</td><td align="right" style="padding:10px;font-weight:bold;color:{color}">{_dinero(total)}</td></tr>
</table>
{bloque_ref}
<p style="margin:18px 0 0;text-align:center"><a href="{settings.PORTAL_PAGOS_URL}" style="display:inline-block;background:#152A52;color:#fff;text-decoration:none;padding:12px 26px;border-radius:6px;font-weight:bold">Consultar mi saldo y pagar</a></p>
<p style="margin:16px 0 0;font-size:13px;color:#555;background:#fff8e1;border-left:4px solid #f9a825;padding:10px 14px">{contacto}</p>
</td></tr>
<tr><td style="background:#f0f4f8;padding:14px 28px;text-align:center;color:#888;font-size:12px">Mensaje automático de <strong>{escape(empresa.nombre)}</strong>. Por favor no responda a este correo.</td></tr>
</table></td></tr></table></body></html>"""

    texto = (
        f"{empresa.nombre}\n{titulo}\n\nEstimado(a) {cliente.nombre}: {intro}\n\n"
        + "\n".join(f"- {f.folio} ({_ubicacion(f)}) vence {f.fecha_vencimiento:%d/%m/%Y}: {_dinero(f.saldo_pendiente)}" for f in facturas)
        + f"\n\nTotal pendiente: {_dinero(total)}"
        + ("\n\nReferencia de pago:\n" + "\n".join(f"- {e}: {r}" for r, e in refs.items()) if refs else "")
        + f"\n\nConsulte su saldo y pague en: {settings.PORTAL_PAGOS_URL}"
    )
    return asunto, texto, html


class Command(BaseCommand):
    help = "Envía recordatorios automáticos de cuotas (preventivo, vence hoy y vencidas) por correo."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="No envía nada; solo muestra qué se enviaría.")
        parser.add_argument("--segmento", default="habitacional", help="habitacional (default), comercial, escuela, arrendamiento o todos.")
        parser.add_argument("--empresa", type=int, help="ID de una sola empresa.")
        parser.add_argument("--hoy", help="Fecha de prueba AAAA-MM-DD (por defecto, hoy).")
        parser.add_argument("--enviar-a", dest="enviar_a", help="Envía todo a este correo en lugar del cliente (pruebas).")
        parser.add_argument("--max-dias", type=int, default=90, help="Deja de recordar pasados estos días de vencida (default 90).")

    def handle(self, *args, **o):
        hoy = dt.date.fromisoformat(o["hoy"]) if o.get("hoy") else dt.date.today()  # noqa: DTZ011
        dry = o["dry_run"]
        empresas = Empresa.objects.filter(estado="activa", es_premium=True)
        if o["segmento"] != "todos":
            empresas = empresas.filter(segmento=o["segmento"])
        if o.get("empresa"):
            empresas = empresas.filter(pk=o["empresa"])

        self.stdout.write(f"{'[SIMULACIÓN] ' if dry else ''}Recordatorios {hoy:%d/%m/%Y} — {empresas.count()} empresa(s).")
        resumen, total_env = [], 0

        for empresa in empresas:
            try:
                pend = (
                    Factura.objects.filter(empresa=empresa, estatus="pendiente", activo=True)
                    .select_related("cliente", "local", "area_comun")
                    .prefetch_related("locales_incluidos")
                    .order_by("fecha_vencimiento")
                )
                por_cliente = defaultdict(list)
                for f in pend:
                    if f.saldo_pendiente > 0.005:
                        por_cliente[f.cliente_id].append(f)

                enviados, sin_correo = 0, []
                for facturas in por_cliente.values():
                    cliente = facturas[0].cliente
                    if cliente.nombre.strip().lower() == "venta al publico en general":
                        continue
                    etapas = [etapa_del_dia((hoy - f.fecha_vencimiento).days, o["max_dias"]) for f in facturas]
                    etapas = [e for e in etapas if e]
                    if not etapas:
                        continue
                    etapa = "vencido" if "vencido" in etapas else ("hoy" if "hoy" in etapas else "preventivo")
                    destino = o.get("enviar_a") or cliente.email
                    if not destino:
                        sin_correo.append(cliente.nombre)
                        continue
                    asunto, texto, html = construir_correo(cliente, facturas, empresa, etapa, hoy)
                    self.stdout.write(f"  {empresa.nombre}: {cliente.nombre} -> {destino} [{etapa}] {len(facturas)} cuota(s)")
                    if not dry:
                        msg = EmailMultiAlternatives(asunto, texto, settings.DEFAULT_FROM_EMAIL, [destino],
                                                     reply_to=[empresa.email] if empresa.email else None)
                        msg.attach_alternative(html, "text/html")
                        msg.send(fail_silently=True)
                    enviados += 1

                total_env += enviados
                linea = f"{empresa.nombre}: {enviados} recordatorio(s)"
                if sin_correo:
                    linea += f"; sin correo registrado: {', '.join(sin_correo[:15])}{'…' if len(sin_correo) > 15 else ''}"
                resumen.append(linea)
            except Exception as e:  # noqa: BLE001
                resumen.append(f"⚠️ {empresa.nombre}: ERROR -- {e}")
                self.stdout.write(self.style.ERROR(f"{empresa.nombre}: {e}"))

        if resumen and not dry and (total_env or any("ERROR" in r or "sin correo" in r for r in resumen)):
            admin_email = getattr(settings, "EMAIL_HOST_USER", None)
            if admin_email:
                EmailMessage(
                    subject=f"Recordatorios automáticos — {hoy:%d/%m/%Y}",
                    body="Resumen:\n\n" + "\n".join(resumen),
                    from_email=settings.DEFAULT_FROM_EMAIL, to=[admin_email],
                ).send(fail_silently=True)
        self.stdout.write(self.style.SUCCESS(f"Listo: {total_env} recordatorio(s){' (simulados)' if dry else ''}."))

"""Registro y verificacion de huella/rostro (WebAuthn) del checador personal y su administracion."""
import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST
from webauthn import (
    base64url_to_bytes,
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import bytes_to_base64url
from webauthn.helpers.structs import (
    AuthenticatorAttachment,
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from empleados import biometria
from empleados.views_asistencia import _json_dict
from empresas.context_processors import empresa_actual
from empresas.decorators import premium_requerido

from .models import CredencialBiometrica, Empleado

RP_NAME = 'GESAC'


def _empleado(token):
    return get_object_or_404(Empleado.objects.select_related('empresa'), token_asistencia=token, activo=True)


def _contexto_rp(request):
    host = request.get_host()
    return host.split(':')[0], f"{request.scheme}://{host}"


def _requiere_activa(empleado):
    if not biometria.activa(empleado):
        raise Http404


def _error(texto, status=400):
    return JsonResponse({'error': texto}, status=status)


@require_POST
def bio_registro_opciones(request, token):
    empleado = _empleado(token)
    _requiere_activa(empleado)
    if empleado.credenciales_bio.exists():
        return _error('Ya registraste tu huella o rostro. Si cambiaste de celular, pide a tu administrador que la reinicie.', 409)
    rp_id, _origen = _contexto_rp(request)
    opciones = generate_registration_options(
        rp_id=rp_id, rp_name=RP_NAME,
        user_id=empleado.token_asistencia.bytes, user_name=empleado.nombre, user_display_name=empleado.nombre,
        authenticator_selection=AuthenticatorSelectionCriteria(
            authenticator_attachment=AuthenticatorAttachment.PLATFORM,
            resident_key=ResidentKeyRequirement.DISCOURAGED,
            user_verification=UserVerificationRequirement.REQUIRED),
    )
    biometria.guardar_challenge(request, 'bio_reg', token, opciones.challenge)
    return JsonResponse(json.loads(options_to_json(opciones)))


@require_POST
def bio_registro_verificar(request, token):
    empleado = _empleado(token)
    _requiere_activa(empleado)
    if empleado.credenciales_bio.exists():
        return _error('Ya registraste tu huella o rostro.', 409)
    try:
        data = _json_dict(request)
    except ValueError:
        return _error('Solicitud inválida.')
    challenge = biometria.sacar_challenge(request, 'bio_reg', token)
    if challenge is None:
        return _error('La solicitud expiró. Vuelve a intentarlo.')
    rp_id, origen = _contexto_rp(request)
    try:
        verificado = verify_registration_response(
            credential=data, expected_challenge=challenge, expected_rp_id=rp_id,
            expected_origin=origen, require_user_verification=True)
    except Exception:  # noqa: BLE001 - cualquier fallo de verificacion es "no valido"
        return _error('No se pudo verificar tu huella o rostro. Inténtalo de nuevo.')
    cred_id = bytes_to_base64url(verificado.credential_id)
    if CredencialBiometrica.objects.filter(credential_id=cred_id).exists():
        return _error('Esa llave ya está registrada.', 409)
    agente = (request.META.get('HTTP_USER_AGENT') or '')[:120]
    CredencialBiometrica.objects.create(
        empleado=empleado, credential_id=cred_id, public_key=verificado.credential_public_key,
        sign_count=verificado.sign_count, dispositivo=agente)
    return JsonResponse({'ok': True, 'mensaje': '✅ Listo: tu huella o rostro quedó activado para marcar.'})


@require_POST
def bio_auth_opciones(request, token):
    empleado = _empleado(token)
    _requiere_activa(empleado)
    credenciales = list(empleado.credenciales_bio.all())
    if not credenciales:
        return _error('Aún no registras tu huella o rostro.', 409)
    rp_id, _origen = _contexto_rp(request)
    opciones = generate_authentication_options(
        rp_id=rp_id, user_verification=UserVerificationRequirement.REQUIRED,
        allow_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(c.credential_id)) for c in credenciales])
    biometria.guardar_challenge(request, 'bio_auth', token, opciones.challenge)
    return JsonResponse(json.loads(options_to_json(opciones)))


@require_POST
def bio_auth_verificar(request, token):
    empleado = _empleado(token)
    _requiere_activa(empleado)
    try:
        data = _json_dict(request)
    except ValueError:
        return _error('Solicitud inválida.')
    challenge = biometria.sacar_challenge(request, 'bio_auth', token)
    if challenge is None:
        return _error('La solicitud expiró. Vuelve a intentarlo.')
    credencial = empleado.credenciales_bio.filter(credential_id=str(data.get('id', ''))).first()
    if credencial is None:
        return _error('Esta huella o rostro no está registrada para ti.', 403)
    rp_id, origen = _contexto_rp(request)
    try:
        resultado = verify_authentication_response(
            credential=data, expected_challenge=challenge, expected_rp_id=rp_id, expected_origin=origen,
            credential_public_key=bytes(credencial.public_key), credential_current_sign_count=credencial.sign_count,
            require_user_verification=True)
    except Exception:  # noqa: BLE001
        return _error('No se pudo verificar tu huella o rostro. Inténtalo de nuevo.', 403)
    credencial.sign_count = resultado.new_sign_count
    credencial.ultimo_uso = timezone.now()
    credencial.save(update_fields=['sign_count', 'ultimo_uso'])
    biometria.registrar_ok(request, empleado)
    return JsonResponse({'ok': True})


# ---------------------------------------------------------------- administracion

@login_required
@premium_requerido
def biometria_config(request):
    empresa = empresa_actual(request).get('empresa_actual')
    if empresa is None:
        messages.warning(request, "Selecciona una empresa para administrar la verificación biométrica.")
        return redirect('empleado_lista')
    if request.method == 'POST':
        empresa.biometria_checador = request.POST.get('activar') == '1'
        empresa.save(update_fields=['biometria_checador'])
        messages.success(request, "Verificación biométrica " + ("activada." if empresa.biometria_checador else "desactivada."))
        return redirect('biometria_config')
    empleados = (Empleado.objects.filter(empresa=empresa, activo=True).order_by('nombre')
                 .prefetch_related('credenciales_bio'))
    filas = [{'empleado': e, 'registrada': bool(e.credenciales_bio.all())} for e in empleados]
    return render(request, 'empleados/biometria.html', {
        'empresa': empresa, 'filas': filas,
        'registrados': sum(1 for f in filas if f['registrada']), 'total': len(filas)})


@login_required
@premium_requerido
@require_POST
def biometria_reiniciar(request, pk):
    empresa = empresa_actual(request).get('empresa_actual')
    if empresa is None:
        raise Http404
    empleado = get_object_or_404(Empleado, pk=pk, empresa=empresa)
    borradas, _ = empleado.credenciales_bio.all().delete()
    messages.success(request, f"Se reinició la huella/rostro de {empleado.nombre} ({borradas} registro{'s' if borradas != 1 else ''}). "
                              "Podrá registrarla de nuevo desde su link.")
    return redirect('biometria_config')

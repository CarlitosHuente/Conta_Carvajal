"""Correos del portal. Nunca llevan montos ni nombres de trabajadores: el detalle se ve dentro de la app."""

from django.conf import settings
from django.contrib.auth.models import User
from django.core.mail import send_mail

SITIO = 'https://contacarvajal.cl'


def _enviar(asunto, texto, destinatarios):
    """Devuelve True si se envió. Un problema de correo nunca interrumpe al usuario."""
    destinatarios = [d for d in destinatarios if d]
    if not settings.CORREO_ACTIVO or not destinatarios:
        return False
    return bool(sum(
        send_mail(asunto, texto, settings.DEFAULT_FROM_EMAIL, [d], fail_silently=True) or 0
        for d in destinatarios
    ))


def avisar_contador(solicitud):
    return _enviar(
        f'Solicitud de liquidación: {solicitud.empresa.razon_social} {solicitud.mes:02d}/{solicitud.ano}',
        f'Un cliente necesita ayuda con sus liquidaciones.\n\nRevísala en {SITIO}/rrhh/solicitudes/',
        [settings.AVISOS_EMAIL],
    )


def avisar_liquidaciones_listas(empresa, mes, ano):
    destinatarios = User.objects.filter(
        is_active=True, perfil__empresa=empresa, perfil__rol='cliente',
        permisos_acceso__empresa=empresa, permisos_acceso__modulo='rrhh',
        permisos_acceso__submodulo='portal', permisos_acceso__accion='ver', permisos_acceso__permitido=True,
    ).values_list('email', flat=True).distinct()
    return _enviar(
        f'Liquidaciones de {mes:02d}/{ano} listas',
        f'Las liquidaciones de {empresa.razon_social} de {mes:02d}/{ano} ya están listas.\n\n'
        f'Descárgalas en {SITIO}/rrhh/portal/?mes={mes}&ano={ano}',
        destinatarios,
    )


def enviar_acceso(user, empresa, enlace):
    return _enviar(
        'Tu acceso a ContaCarvajal',
        f'Ya puedes ver las liquidaciones de {empresa.razon_social}.\n\n'
        f'1. Crea tu clave aquí: {enlace}\n'
        f'2. Entra en {SITIO} con tu usuario: {user.username}\n\n'
        'El enlace sirve una vez y vence en 3 días.',
        [user.email],
    )

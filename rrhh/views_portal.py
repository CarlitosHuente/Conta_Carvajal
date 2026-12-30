"""Portal de clientes y bandeja de solicitudes del contador."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlencode, urlsafe_base64_encode
from django.views.decorators.http import require_POST

from core.models import Empresa, PerfilUsuario, PermisoAccesoUsuario
from core.permissions import ensure_empresa_operativa, require_access
from core.vista import limpiar_vista_cliente, vista_cliente_activa

from .correos import avisar_liquidaciones_listas, enviar_acceso
from .libro_remuneraciones import MESES
from .models import Liquidacion, SolicitudLiquidacion
from .portal import (
    DERIVADA, GENERADA, RUT_EMPRESA_PRUEBA, liquidaciones_del_mes, periodos_disponibles, resolver_mes, simular_mes,
    solicitud_pendiente, trabajadores_del_mes,
)
from .views import _respuesta_si_no_admin, render_liquidacion_pdf


def _periodo_elegido(datos):
    disponibles = periodos_disponibles()
    try:
        if datos.get('periodo'):
            ano, mes = datos['periodo'].split('-')
        else:
            mes, ano = datos.get('mes'), datos.get('ano')
        periodo = (int(mes), int(ano))
    except (TypeError, ValueError):
        return disponibles[0]
    return periodo if periodo in disponibles else disponibles[0]


def _leer_respuestas(datos, trabajadores):
    """Devuelve (respuestas para volver a mostrar, días por trabajador, error)."""
    respuestas = {k: v.strip()[:2000] for k, v in datos.items()}
    respuestas.setdefault('comentario', '')
    dias = {}
    if respuestas.get('mes_completo') not in ('si', 'no') or respuestas.get('cambios') not in ('si', 'no'):
        return respuestas, dias, 'Responde las dos preguntas para continuar.'
    if respuestas['mes_completo'] == 'no':
        for trabajador in trabajadores:
            texto = respuestas.get(f'dias_{trabajador.pk}', '')
            if not (texto.isascii() and texto.isdigit() and int(texto) <= 30):
                return respuestas, {}, f'Indica los días trabajados de {trabajador.nombre_completo}, de 0 a 30.'
            if int(texto) < 30:
                motivo = respuestas.get(f'motivo_{trabajador.pk}')
                if motivo not in ('ausencia', 'licencia'):
                    return respuestas, {}, f'Indica por qué {trabajador.nombre_completo} no completó el mes.'
                dias[trabajador.pk] = (int(texto), motivo == 'licencia')
        if trabajadores and not dias:
            return respuestas, {}, 'Indica los días de quien no trabajó el mes completo.'
    if respuestas['cambios'] == 'si' and not respuestas['comentario']:
        return respuestas, dias, 'Cuéntanos qué cambió para que tu contador pueda ayudarte.'
    if respuestas['cambios'] == 'no':
        respuestas['comentario'] = ''
    return respuestas, dias, ''


@login_required
@require_access('rrhh', 'portal', 'ver')
def portal_view(request):
    empresa_id, redirect_response = ensure_empresa_operativa(request)
    if redirect_response:
        return redirect_response
    empresa = get_object_or_404(Empresa, pk=empresa_id)

    respuestas = {}
    error = ''
    if request.method == 'POST':
        mes, ano = _periodo_elegido(request.POST)
        destino = f"{reverse('rrhh:portal')}?{urlencode({'mes': mes, 'ano': ano})}"
        trabajadores = trabajadores_del_mes(empresa, mes, ano)
        respuestas, dias, error = _leer_respuestas(request.POST, trabajadores)
        if not error:
            args = (empresa, request.user, mes, ano, respuestas['cambios'] == 'si', respuestas['comentario'], dias)
            if vista_cliente_activa(request) and empresa.rut != RUT_EMPRESA_PRUEBA:
                messages.info(request, simular_mes(*args))
                return redirect(destino)
            resultado = resolver_mes(*args)
            if resultado == GENERADA:
                messages.success(request, 'Liquidación generada. Ya puedes descargarla.')
            elif resultado == DERIVADA:
                messages.info(request, 'Se envió a tu contador para que genere la liquidación.')
            else:
                messages.info(request, 'Este mes ya está emitido o en revisión.')
            return redirect(destino)
    else:
        mes, ano = _periodo_elegido(request.GET)

    pendiente = solicitud_pendiente(empresa, mes, ano)
    anteriores = Liquidacion.objects.filter(contrato__trabajador__empresa=empresa).exclude(
        mes=mes, ano=ano,
    ).select_related('contrato__trabajador').order_by('-ano', '-mes', 'contrato__trabajador__apellido_paterno')
    en_revision = SolicitudLiquidacion.objects.filter(
        empresa=empresa, estado=SolicitudLiquidacion.PENDIENTE,
    ).values_list('mes', 'ano')
    for mes_r, ano_r in en_revision:
        anteriores = anteriores.exclude(mes=mes_r, ano=ano_r)
    return render(request, 'rrhh/portal/inicio.html', {
        'empresa': empresa, 'mes': mes, 'ano': ano, 'mes_nombre': MESES[mes],
        'periodos': [{'mes': m, 'ano': a, 'nombre': MESES[m]} for m, a in periodos_disponibles()],
        'pendiente': pendiente, 'respuestas': respuestas, 'error': error,
        'filas': [{
            'trabajador': t,
            'dias': respuestas.get(f'dias_{t.pk}', '30'),
            'licencia': respuestas.get(f'motivo_{t.pk}') == 'licencia',
        } for t in trabajadores_del_mes(empresa, mes, ano)],
        'liquidaciones': [] if pendiente else liquidaciones_del_mes(empresa, mes, ano),
        'anteriores': anteriores[:500],
    })


@login_required
@require_access('rrhh', 'portal', 'ver')
def portal_pdf_view(request, pk):
    empresa_id, redirect_response = ensure_empresa_operativa(request)
    if redirect_response:
        return redirect_response
    liquidacion = get_object_or_404(Liquidacion, pk=pk, contrato__trabajador__empresa_id=empresa_id)
    if solicitud_pendiente(empresa_id, liquidacion.mes, liquidacion.ano):
        raise Http404('La liquidación está en revisión.')
    return render_liquidacion_pdf(request, liquidacion)


# --- Contador ---

@login_required
def solicitudes_view(request):
    denegado = _respuesta_si_no_admin(request)
    if denegado:
        return denegado
    solicitudes = SolicitudLiquidacion.objects.select_related('empresa', 'creada_por')
    return render(request, 'rrhh/portal/solicitudes.html', {
        'pendientes': solicitudes.filter(estado=SolicitudLiquidacion.PENDIENTE),
        'resueltas': solicitudes.filter(estado=SolicitudLiquidacion.RESUELTA)[:20],
    })


@login_required
@require_POST
def solicitud_abrir_view(request, pk):
    """Entra a la empresa de la solicitud, directo a las novedades del mes."""
    denegado = _respuesta_si_no_admin(request)
    if denegado:
        return denegado
    solicitud = get_object_or_404(SolicitudLiquidacion, pk=pk)
    request.session['empresa_activa_id'] = solicitud.empresa_id
    limpiar_vista_cliente(request.session)
    return redirect(f"{reverse('rrhh:ingresar_novedades')}?mes={solicitud.mes}&ano={solicitud.ano}")


@login_required
@require_POST
def solicitud_resolver_view(request, pk):
    denegado = _respuesta_si_no_admin(request)
    if denegado:
        return denegado
    solicitud = get_object_or_404(SolicitudLiquidacion, pk=pk, estado=SolicitudLiquidacion.PENDIENTE)
    if not liquidaciones_del_mes(solicitud.empresa, solicitud.mes, solicitud.ano).exists():
        messages.error(request, 'Primero emite las liquidaciones de ese mes.')
        return redirect('rrhh:solicitudes')
    solicitud.estado = SolicitudLiquidacion.RESUELTA
    solicitud.resuelta_en = timezone.now()
    solicitud.save(update_fields=['estado', 'resuelta_en'])
    avisar_liquidaciones_listas(solicitud.empresa, solicitud.mes, solicitud.ano)
    messages.success(request, 'Solicitud resuelta. El cliente ya puede descargar las liquidaciones.')
    return redirect('rrhh:solicitudes')


@login_required
def accesos_portal_view(request):
    """Da o quita el acceso al portal y crea el enlace para que el cliente defina su clave."""
    denegado = _respuesta_si_no_admin(request)
    if denegado:
        return denegado
    empresa_id, redirect_response = ensure_empresa_operativa(request)
    if redirect_response:
        return redirect_response
    empresa = get_object_or_404(Empresa, pk=empresa_id)
    perfiles = PerfilUsuario.objects.filter(
        empresa=empresa, rol='cliente', user__is_superuser=False, user__is_staff=False,
    ).select_related('user')

    enlace = usuario_enlace = ''
    correo_enviado = False
    if request.method == 'POST':
        user = get_object_or_404(perfiles, user_id=request.POST.get('user_id')).user
        permiso = {'user': user, 'empresa': empresa, 'modulo': 'rrhh', 'submodulo': 'portal', 'accion': 'ver'}
        if request.POST.get('accion') == 'quitar':
            PermisoAccesoUsuario.objects.filter(**permiso).delete()
            messages.success(request, f'{user.username} ya no tiene acceso al portal.')
            return redirect('rrhh:accesos_portal')
        email = request.POST.get('email', '').strip()
        try:
            if email:
                validate_email(email)
        except ValidationError:
            messages.error(request, 'Revisa el correo del cliente: no es válido.')
            return redirect('rrhh:accesos_portal')
        with transaction.atomic():
            PermisoAccesoUsuario.objects.update_or_create(**permiso, defaults={'permitido': True})
            user.email = email
            user.save(update_fields=['email'])
        enlace = request.build_absolute_uri(reverse('crear_clave', kwargs={
            'uidb64': urlsafe_base64_encode(force_bytes(user.pk)),
            'token': default_token_generator.make_token(user),
        }))
        usuario_enlace = user.username
        correo_enviado = enviar_acceso(user, empresa, enlace)

    con_permiso = set(PermisoAccesoUsuario.objects.filter(
        empresa=empresa, modulo='rrhh', submodulo='portal', accion='ver', permitido=True,
    ).values_list('user_id', flat=True))
    return render(request, 'rrhh/portal/accesos.html', {
        'empresa': empresa, 'enlace': enlace, 'usuario_enlace': usuario_enlace,
        'correo_enviado': correo_enviado,
        'usuarios': [{
            'user': p.user, 'activo': p.user_id in con_permiso, 'tiene_clave': p.user.has_usable_password(),
        } for p in perfiles],
    })

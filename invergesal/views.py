import base64
import io
import json
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

import pytz
from django.contrib import messages
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.template.loader import render_to_string
from django.views.decorators.http import require_http_methods, require_POST

from invergesal.permissions import invergesal_required
from invergesal.services import drive
from invergesal.services.data_processor import CONSOLIDATED_FILENAME, generar_reporte_consolidado
from invergesal.services.reports import (
    aplicar_filtros,
    cargar_datos_en_cache,
    clear_cache,
    construir_tabla,
    filtros_desde_request,
    get_calidad,
    get_cache_info,
    get_cached_df,
    get_folder_id,
    merge_calidad,
    obtener_detalle_cajas_por_puerto,
)
from invergesal.services.parametros_viaje import guardar_parametros_viaje
from invergesal.services.simulacion_escalas import construir_simulacion
from invergesal.services.conexiones_saldos import (
    guardar_urls,
    serializar_conexiones,
)
from invergesal.services.ajustes_ventas import asignar_limbo, guardar_ajuste, quitar_ajuste
from invergesal.services.ventas_banano import (
    cargar_ventas_banano,
    clear_ventas_cache,
    listar_semanas_vendedores,
    resumir_semana_vendedores,
    resumir_ventas,
)
from invergesal.services.parametros_gastos import (
    crear_parametro,
    eliminar_parametro,
    parse_anio,
    parse_semana,
    parse_valor,
    serializar_parametros,
    tarifas_para_semana,
)
from invergesal.services.despachos_pina import (
    cargar_despachos,
    get_despachos_cache_info,
    resumir_despachos,
)
from invergesal.services.saldos_ecuador import (
    agrupar_por_di,
    anios_disponibles,
    cargar_marcas,
    cargar_saldos_ecuador,
    cargar_todas_las_marcas,
    construir_liquidacion,
    construir_liquidacion_pina,
    codigo_liquidacion,
    clear_saldos_cache,
    es_despachos,
    es_liquidacion,
    fruta_de_pestana,
    FUENTES,
    get_saldos_cache_info,
    grupos_frutas,
    MARCAS_BANANO,
    MARCAS_PINA,
    normalizar_pestana,
    semanas_disponibles,
    _tramos_extra_limpios,
)


def _logo_data_uri():
    logo_path = Path(__file__).resolve().parent / 'static' / 'invergesal' / 'img' / 'logo.png'
    if not logo_path.exists():
        return ''
    b64 = base64.b64encode(logo_path.read_bytes()).decode('ascii')
    return f'data:image/png;base64,{b64}'


def _excel_response(buffer, filename):
    """HttpResponse en memoria: FileResponse+BytesIO revienta Passenger (Internal Error)."""
    if hasattr(buffer, 'seek'):
        buffer.seek(0)
    payload = buffer.getvalue() if hasattr(buffer, 'getvalue') else buffer
    response = HttpResponse(
        payload,
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


def _render_pdf(html, base_url=None):
    try:
        from weasyprint import HTML
        return HTML(string=html, base_url=base_url).write_pdf(), 'application/pdf', 'attachment; filename=reporte_carga.pdf'
    except Exception:
        try:
            from xhtml2pdf import pisa
            output = io.BytesIO()
            pisa.CreatePDF(src=html, dest=output, encoding='utf-8')
            output.seek(0)
            return output.read(), 'application/pdf', 'attachment; filename=reporte_carga.pdf'
        except Exception:
            return html.encode('utf-8'), 'text/html; charset=utf-8', 'inline; filename=reporte_carga.html'


def _opciones_filtros(df):
    return {
        'all_semanas': sorted(df['SEMANA'].unique()),
        'all_puertos': sorted(df['PUERTO_DESCARGA'].dropna().unique()),
        'all_navieras': sorted(df['NAVIERA'].dropna().unique()),
        'all_consignatarios': sorted(df['CONSIGNATARIO'].dropna().unique()),
    }


@invergesal_required
@require_http_methods(['GET', 'POST'])
def estadisticas(request):
    success, message = cargar_datos_en_cache()
    if not success:
        messages.error(request, message)
        return render(request, 'invergesal/estadisticas_error.html', {
            'message': message,
            'calidad': get_calidad(),
        })

    df = get_cached_df()
    opciones = _opciones_filtros(df)
    defaults = {
        'semanas': opciones['all_semanas'][-10:],
        'puertos': ['SAN ANTONIO', 'VALPARAISO'],
        'naviera': 'TODAS',
        'consignatario': '',
    }
    filtros = filtros_desde_request(request, defaults)
    df_filtrado = aplicar_filtros(
        df, filtros['semanas'], filtros['puertos'], filtros['naviera'], filtros['consignatario']
    )
    tabla_final = construir_tabla(df_filtrado, filtros['semanas'])

    return render(request, 'invergesal/estadisticas.html', {
        'tabla_final': tabla_final,
        'semanas_columnas': filtros['semanas'],
        'all_semanas': opciones['all_semanas'],
        'all_puertos': opciones['all_puertos'],
        'all_navieras': opciones['all_navieras'],
        'all_consignatarios': opciones['all_consignatarios'],
        'semanas_seleccionadas': filtros['semanas'],
        'puertos_seleccionados': filtros['puertos'],
        'naviera_seleccionada': filtros['naviera'],
        'consignatario_busqueda': filtros['consignatario'],
        'cache_info': get_cache_info(),
        'calidad': get_calidad(),
    })


@invergesal_required
def generar_reporte(request):
    folder_id = get_folder_id()
    if not folder_id:
        messages.error(request, 'Error: El ID de la carpeta de Google Drive no está configurado.')
        return redirect('invergesal:estadisticas')

    messages.info(request, 'Iniciando el procesamiento. Esto puede tardar y refrescará el caché.')
    success, message, calidad = generar_reporte_consolidado(folder_id)
    if success:
        clear_cache()
        messages.success(request, message)
        cargar_datos_en_cache(force_refresh=True)
        merge_calidad(get_calidad(), calidad)
    else:
        messages.error(request, message)
        merge_calidad(get_calidad(), calidad)
    return redirect('invergesal:estadisticas')


@invergesal_required
@require_POST
def detalle_puerto(request):
    try:
        body = json.loads(request.body.decode() or '{}')
        puerto = (body.get('puerto') or '').strip()
    except Exception:
        return JsonResponse({'error': 'Solicitud inválida', 'filas': []}, status=400)
    if not puerto:
        return JsonResponse({'error': 'Indica un puerto', 'filas': []}, status=400)
    try:
        filas = obtener_detalle_cajas_por_puerto(puerto)
    except Exception as exc:
        return JsonResponse({'error': str(exc), 'filas': []}, status=500)
    return JsonResponse({'puerto': puerto, 'filas': filas})


@invergesal_required
def descargar_reporte(request):
    folder_id = get_folder_id()
    file_info = drive.find_file_by_name(CONSOLIDATED_FILENAME, folder_id)
    if not file_info:
        messages.warning(request, 'El reporte consolidado no existe. Por favor, genérelo primero.')
        return redirect('invergesal:estadisticas')

    file_bytes = drive.download_file(file_info['id'])
    if not file_bytes:
        messages.error(request, 'No se pudo descargar el archivo desde Google Drive.')
        return redirect('invergesal:estadisticas')

    return _excel_response(file_bytes, CONSOLIDATED_FILENAME)


@invergesal_required
@require_POST
def descargar_reporte_pdf(request):
    success, message = cargar_datos_en_cache()
    if not success:
        messages.error(request, message)
        return redirect('invergesal:estadisticas')

    df = get_cached_df()
    filtros = filtros_desde_request(request)
    df_filtrado = aplicar_filtros(
        df, filtros['semanas'], filtros['puertos'], filtros['naviera'], filtros['consignatario']
    )
    tabla_final = construir_tabla(df_filtrado, filtros['semanas'])
    html = render_to_string('invergesal/reporte_pdf.html', {
        'tabla_final': tabla_final,
        'semanas_columnas': filtros['semanas'],
        'cache_info': get_cache_info(),
        'logo_data_uri': _logo_data_uri(),
        'fecha_generacion': datetime.now(pytz.timezone('America/Santiago')).strftime('%d/%m/%Y %H:%M:%S'),
    })
    payload, content_type, disposition = _render_pdf(html)
    response = HttpResponse(payload, content_type=content_type)
    response['Content-Disposition'] = disposition
    return response


@invergesal_required
@require_POST
def descargar_filtrado(request):
    success, message = cargar_datos_en_cache()
    if not success:
        messages.error(request, message)
        return redirect('invergesal:estadisticas')

    df = get_cached_df()
    filtros = filtros_desde_request(request)
    df_filtrado = aplicar_filtros(
        df, filtros['semanas'], filtros['puertos'], filtros['naviera'], filtros['consignatario']
    )
    output_buffer = io.BytesIO()
    df_filtrado.to_excel(output_buffer, index=False, sheet_name='Datos Filtrados')
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    return _excel_response(output_buffer, f'Reporte_Filtrado_{timestamp}.xlsx')


def _anio_saldos(request, anios, anio_default):
    raw = (request.GET.get('anio') or '').strip()
    if not raw:
        return anio_default
    try:
        anio = int(raw)
    except (TypeError, ValueError):
        return anio_default
    if anios and anio not in anios:
        return anio_default
    return anio


def _fuente_saldos(request):
    return normalizar_pestana(request.GET.get('fuente'))


def _contexto_saldos_vacio(fuente, message, extra=None):
    ctx = {
        'grupos': [],
        'anios': [],
        'anio_seleccionado': None,
        'semana_seleccionada': None,
        'semanas': [],
        'fuente': fuente,
        'es_liquidacion': es_liquidacion(fuente),
        'es_despachos': es_despachos(fuente),
        'grupos_frutas': grupos_frutas(),
        'cache_info': {},
        'totales': {'dis': 0, 'contenedores': 0, 'cajas': 0, 'total': 0},
        'liquidacion': None,
        'parametros_gastos': None,
        'conexiones_saldos': serializar_conexiones(),
        'error_carga': message,
    }
    if extra:
        ctx.update(extra)
    return ctx


@invergesal_required
@require_http_methods(['GET'])
def saldos_ecuador(request):
    fuente = _fuente_saldos(request)
    if es_despachos(fuente):
        return _saldos_despachos(request)
    if es_liquidacion(fuente):
        return _saldos_liquidacion(request, fruta_de_pestana(fuente))

    success, message, filas = cargar_saldos_ecuador(fuente)
    if not success:
        return render(
            request,
            'invergesal/saldos_ecuador.html',
            _contexto_saldos_vacio(fuente, message, {'cache_info': get_saldos_cache_info(fuente)}),
        )
    if message:
        messages.warning(request, message)

    anios = anios_disponibles(filas)
    anio_default = anios[0] if anios else datetime.now().year
    anio = _anio_saldos(request, anios, anio_default)
    grupos = agrupar_por_di(filas, anio)
    totales = {
        'dis': len(grupos),
        'contenedores': sum(g['num_contenedores'] for g in grupos),
        'cajas': sum(g['cajas'] for g in grupos),
        'total': round(sum(g['total'] for g in grupos), 2),
    }
    return render(request, 'invergesal/saldos_ecuador.html', {
        'grupos': grupos,
        'anios': anios,
        'anio_seleccionado': anio,
        'semana_seleccionada': None,
        'semanas': [],
        'fuente': fuente,
        'es_liquidacion': es_liquidacion(fuente),
        'es_despachos': es_despachos(fuente),
        'grupos_frutas': grupos_frutas(),
        'cache_info': get_saldos_cache_info(fuente),
        'totales': totales,
        'liquidacion': None,
        'parametros_gastos': None,
        'conexiones_saldos': serializar_conexiones(),
        'error_carga': '',
    })


def _saldos_despachos(request):
    fuente = 'despachos'
    success, message, bloques = cargar_despachos()
    anios = sorted({b['anio'] for b in bloques if b.get('anio')}, reverse=True)
    anio_default = anios[0] if anios else datetime.now().year
    anio = _anio_saldos(request, anios, anio_default)
    resumen = resumir_despachos(bloques, anio)
    if not success and not bloques:
        return render(
            request,
            'invergesal/saldos_ecuador.html',
            _contexto_saldos_vacio(fuente, message, {
                'cache_info': get_despachos_cache_info(),
                'anios': anios,
                'anio_seleccionado': anio,
            }),
        )
    if message:
        messages.warning(request, message)
    return render(request, 'invergesal/saldos_ecuador.html', {
        'grupos': [],
        'anios': anios,
        'anio_seleccionado': anio,
        'semana_seleccionada': None,
        'semanas': [],
        'fuente': fuente,
        'es_liquidacion': False,
        'es_despachos': True,
        'grupos_frutas': grupos_frutas(),
        'cache_info': get_despachos_cache_info(),
        'totales': {'dis': 0, 'contenedores': 0, 'cajas': 0, 'total': 0},
        'liquidacion': None,
        'parametros_gastos': None,
        'conexiones_saldos': serializar_conexiones(),
        'error_carga': '',
        'despacho_bloques': resumen['bloques'],
        'despacho_alertas': resumen['alertas'],
        'despacho_totales': resumen['totales'],
    })


def _dis_de_semana(datos, anio, semana):
    grupos = {}
    for clave, filas in datos.items():
        marca = FUENTES.get(clave, {}).get('nombre', clave)
        for fila in filas:
            if fila.get('ano') != anio or fila.get('sem') != semana or not fila.get('di'):
                continue
            grupo = grupos.setdefault(str(fila['di']), {
                'di': str(fila['di']),
                'naves': [],
                'marcas': [],
                'contenedores': 0,
                'cajas': 0,
            })
            nave = (fila.get('nave') or '').strip()
            if nave and nave not in grupo['naves']:
                grupo['naves'].append(nave)
            if marca and marca not in grupo['marcas']:
                grupo['marcas'].append(marca)
            if (fila.get('contenedor') or '').strip():
                grupo['contenedores'] += 1
            grupo['cajas'] += fila.get('cajas') or 0
    dis = list(grupos.values())
    dis.sort(key=lambda item: int(item['di']) if str(item['di']).isdigit() else 0)
    for item in dis:
        item['naves_txt'] = ' · '.join(item['naves'])
        item['marcas_txt'] = ' · '.join(item['marcas'])
    return dis


def _semana_vendedores(request):
    codigo = (request.GET.get('semana_venta') or '').strip()
    ok, _mensaje, crudo = cargar_ventas_banano()
    if not ok or crudo is None:
        return [], '', None
    semanas = listar_semanas_vendedores(crudo)
    if codigo not in {item['codigo'] for item in semanas}:
        codigo = ''
    resumen = resumir_semana_vendedores(crudo, codigo) if codigo else None
    return semanas, codigo, resumen


def _ventas_liquidacion(datos, anio, semana):
    dis = {
        str(fila['di'])
        for filas in datos.values()
        for fila in filas
        if fila.get('ano') == anio and fila.get('sem') == semana and fila.get('di')
    }
    ok, mensaje, crudo = cargar_ventas_banano()
    if not ok or crudo is None:
        vacio = resumir_ventas(None, dis)
        vacio['error'] = mensaje
        return vacio
    resumen = resumir_ventas(crudo, dis)
    if mensaje and 'caché' in mensaje:
        resumen['aviso'] = mensaje
    return resumen


def _clave_tc(anio, semana, fruta):
    return f'{fruta}:{codigo_liquidacion(anio, semana)}'


def _saldos_liquidacion(request, fruta='banano'):
    fruta = 'pina' if fruta == 'pina' else 'banano'
    claves = MARCAS_PINA if fruta == 'pina' else MARCAS_BANANO
    fuente = 'liquidacion_pina' if fruta == 'pina' else 'liquidacion'
    success, message, datos = cargar_marcas(claves)
    anios = sorted({
        anio
        for filas in datos.values()
        for anio in anios_disponibles(filas)
    }, reverse=True)
    anio_default = anios[0] if anios else datetime.now().year
    anio = _anio_saldos(request, anios, anio_default)
    semanas_nros = sorted({
        sem
        for filas in datos.values()
        for sem in semanas_disponibles(filas, anio)
    }, reverse=True)
    semana_default = semanas_nros[0] if semanas_nros else 1
    raw_sem = (request.GET.get('semana') or '').strip()
    try:
        semana = int(raw_sem) if raw_sem else semana_default
    except (TypeError, ValueError):
        semana = semana_default
    if semanas_nros and semana not in semanas_nros:
        semana = semana_default
    semanas = [{'numero': s, 'codigo': codigo_liquidacion(anio, s)} for s in semanas_nros]
    params = serializar_parametros(anio, semana, fruta=fruta)
    if fruta == 'pina':
        semanas_vendedores, semana_venta, venta_semana = [], '', None
    else:
        semanas_vendedores, semana_venta, venta_semana = _semana_vendedores(request)

    if not success and not any(datos.values()):
        return render(
            request,
            'invergesal/saldos_ecuador.html',
            _contexto_saldos_vacio(fuente, message, {
                'anios': anios,
                'anio_seleccionado': anio,
                'semanas': semanas,
                'semana_seleccionada': semana,
                'parametros_gastos': params,
                'conexiones_saldos': serializar_conexiones(),
                'semanas_vendedores': semanas_vendedores,
                'semana_venta': semana_venta,
                'venta_semana': venta_semana,
            }),
        )
    if message:
        messages.warning(request, message)

    extras = _extras_tc_sesion(request, _clave_tc(anio, semana, fruta))
    tarifas = tarifas_para_semana(anio, semana, fruta=fruta)
    ventas = None
    if fruta == 'pina':
        liquidacion = construir_liquidacion_pina(datos.get('frugalp') or [], anio, semana, extras, tarifas)
    else:
        liquidacion = construir_liquidacion(datos, anio, semana, extras, tarifas)
        ventas = _ventas_liquidacion(datos, anio, semana)
    infos = [get_saldos_cache_info(clave) for clave in claves]
    cache_info = next((info for info in infos if info.get('modifiedTimeLocal')), {})
    return render(request, 'invergesal/saldos_ecuador.html', {
        'grupos': [],
        'anios': anios,
        'anio_seleccionado': anio,
        'semana_seleccionada': semana,
        'semanas': semanas,
        'fuente': fuente,
        'es_liquidacion': True,
        'es_despachos': False,
        'grupos_frutas': grupos_frutas(),
        'cache_info': cache_info,
        'totales': {'dis': 0, 'contenedores': 0, 'cajas': 0, 'total': 0},
        'liquidacion': liquidacion,
        'parametros_gastos': params,
        'conexiones_saldos': serializar_conexiones(),
        'error_carga': '',
        'ventas': ventas,
        'dis_semana': _dis_de_semana(datos, anio, semana),
        'semanas_vendedores': semanas_vendedores,
        'semana_venta': semana_venta,
        'venta_semana': venta_semana,
    })


SESSION_TC_EXTRA = 'saldos_ecuador_tc_extra'


def _extras_tc_sesion(request, codigo):
    return list((request.session.get(SESSION_TC_EXTRA) or {}).get(str(codigo), []))


def _set_extras_tc_sesion(request, codigo, extras):
    data = dict(request.session.get(SESSION_TC_EXTRA) or {})
    codigo = str(codigo)
    if extras:
        data[codigo] = extras
    else:
        data.pop(codigo, None)
    request.session[SESSION_TC_EXTRA] = data
    request.session.modified = True


def _limpiar_extras_tc_sesion(request):
    request.session.pop(SESSION_TC_EXTRA, None)


@invergesal_required
@require_POST
def guardar_tc_extra_liquidacion(request):
    try:
        payload = json.loads(request.body.decode('utf-8') or '{}')
    except json.JSONDecodeError:
        return JsonResponse({'ok': False, 'error': 'Datos inválidos'}, status=400)
    try:
        anio = int(payload.get('anio'))
        semana = int(payload.get('semana'))
    except (TypeError, ValueError):
        return JsonResponse({'ok': False, 'error': 'Semana inválida'}, status=400)
    extras = payload.get('extras') or []
    if not isinstance(extras, list):
        return JsonResponse({'ok': False, 'error': 'Ajustes inválidos'}, status=400)
    limpios = _tramos_extra_limpios(extras[:40])
    fruta = 'pina' if str(payload.get('fruta') or '').strip().lower() == 'pina' else 'banano'
    _set_extras_tc_sesion(request, _clave_tc(anio, semana, fruta), limpios)
    return JsonResponse({'ok': True, 'extras': limpios})


@invergesal_required
@require_POST
def guardar_parametro_gasto(request):
    try:
        payload = json.loads(request.body.decode('utf-8') or '{}')
    except json.JSONDecodeError:
        return JsonResponse({'ok': False, 'error': 'Datos inválidos'}, status=400)
    accion = (payload.get('accion') or 'crear').strip().lower()
    if accion == 'eliminar':
        ok, mensaje = eliminar_parametro(payload.get('id'))
        return JsonResponse({'ok': ok, 'error': None if ok else mensaje, 'mensaje': mensaje})
    ok, mensaje, _obj = crear_parametro(
        (payload.get('concepto') or '').strip(),
        parse_anio(payload.get('anio_desde')),
        parse_semana(payload.get('semana_desde')),
        parse_anio(payload.get('anio_hasta')),
        parse_semana(payload.get('semana_hasta')),
        parse_valor(payload.get('valor')),
        fruta=payload.get('fruta'),
    )
    status = 200 if ok else 400
    return JsonResponse({'ok': ok, 'error': None if ok else mensaje, 'mensaje': mensaje}, status=status)


def _redirect_liquidacion(request):
    params = {
        'fuente': (request.POST.get('fuente') or 'liquidacion').strip() or 'liquidacion',
    }
    for clave in ('anio', 'semana', 'semana_venta'):
        valor = (request.POST.get(clave) or '').strip()
        if valor:
            params[clave] = valor
    return redirect(f'{reverse("invergesal:saldos_ecuador")}?{urlencode(params)}')


@invergesal_required
@require_POST
def guardar_ajuste_venta(request):
    accion = request.POST.get('accion')
    if accion == 'quitar':
        ok, mensaje = quitar_ajuste(request.POST.get('ajuste_id'))
    elif accion == 'asignar':
        ok, mensaje = asignar_limbo(request.POST.get('ajuste_id'), request.POST.get('di_destino'))
    else:
        ok, mensaje = guardar_ajuste(request.POST)
    if ok:
        messages.success(request, mensaje)
    else:
        messages.error(request, mensaje)
    return _redirect_liquidacion(request)


@invergesal_required
@require_POST
def guardar_conexiones_saldos(request):
    try:
        payload = json.loads(request.body.decode('utf-8') or '{}')
    except json.JSONDecodeError:
        return JsonResponse({'ok': False, 'error': 'Datos inválidos'}, status=400)
    ok, mensaje = guardar_urls(
        payload.get('banagreen'),
        payload.get('corproban'),
        payload.get('frugalp'),
        payload.get('despachos_app'),
        payload.get('det_despachos_app'),
        payload.get('desglose_ventas'),
    )
    if not ok:
        return JsonResponse({'ok': False, 'error': mensaje}, status=400)
    clear_saldos_cache()
    clear_ventas_cache()
    success, carga_msg, _datos = cargar_todas_las_marcas(force_refresh=True)
    ok_ventas, msg_ventas, _ventas = cargar_ventas_banano(force_refresh=True)
    if success and ok_ventas:
        carga_msg = f'{carga_msg} {msg_ventas}'.strip()
    elif not ok_ventas:
        messages.warning(request, msg_ventas)
    if success:
        messages.success(request, mensaje + ' ' + (carga_msg or 'Se actualizaron BANAGREEN, CORPROBAN y FRUGALP.'))
    else:
        messages.warning(request, f'{mensaje} No se pudo leer el CSV nuevo: {carga_msg}')
    return JsonResponse({'ok': True, 'mensaje': mensaje, 'carga_ok': success})


@invergesal_required
def actualizar_saldos_ecuador(request):
    _limpiar_extras_tc_sesion(request)
    fuente = _fuente_saldos(request)
    anio = (request.GET.get('anio') or '').strip()
    semana = (request.GET.get('semana') or '').strip()
    if fuente == 'despachos':
        success, message, _bloques = cargar_despachos(force_refresh=True)
    elif fuente == 'liquidacion':
        success, message, _datos = cargar_marcas(MARCAS_BANANO, force_refresh=True)
        ok_ventas, msg_ventas, _ventas = cargar_ventas_banano(force_refresh=True)
        if success and ok_ventas:
            message = f'{message} {msg_ventas}'.strip()
        elif success and not ok_ventas:
            messages.warning(request, msg_ventas)
        elif not ok_ventas:
            messages.warning(request, msg_ventas)
    elif fuente == 'liquidacion_pina':
        success, message, _datos = cargar_marcas(MARCAS_PINA, force_refresh=True)
    else:
        success, message, _filas = cargar_saldos_ecuador(fuente, force_refresh=True)
    if success:
        messages.success(request, message or 'Saldos Ecuador actualizado.')
    else:
        messages.error(request, message)
    redirect_url = reverse('invergesal:saldos_ecuador')
    params = [f'fuente={fuente}']
    if anio.isdigit():
        params.append(f'anio={anio}')
    if es_liquidacion(fuente) and semana.isdigit():
        params.append(f'semana={semana}')
    return redirect(f'{redirect_url}?{"&".join(params)}')


@invergesal_required
def calendario_escalas(request):
    success, message = cargar_datos_en_cache()
    if not success:
        messages.error(request, message)
    df = get_cached_df() if success else None
    mes_txt = (request.GET.get('mes') or '').strip()
    return render(request, 'invergesal/calendario_escalas.html', {
        'simulacion': construir_simulacion(df, mes_txt=mes_txt),
        'cache_info': get_cache_info() if success else {},
    })


def _url_escalas(**extra):
    params = {k: v for k, v in extra.items() if v}
    query = '&'.join(f'{k}={v}' for k, v in params.items())
    url = reverse('invergesal:calendario_escalas')
    return f'{url}?{query}' if query else url


@invergesal_required
@require_POST
def guardar_dias_viaje_view(request):
    ok, mensaje = guardar_parametros_viaje(
        request.POST.get('dias_san_antonio'),
        request.POST.get('dias_valparaiso'),
        request.POST.getlist('buque_nombre'),
        request.POST.getlist('buque_dias'),
        request.POST.getlist('color_hasta'),
        request.POST.getlist('color_hex'),
    )
    if ok:
        messages.success(request, mensaje)
    else:
        messages.error(request, mensaje)
    return redirect(_url_escalas(mes=(request.POST.get('mes') or '').strip()))

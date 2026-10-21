"""Ajustes manuales de ventas: mover cajas a otra DI o soltarlas de una nave."""
import json
from datetime import datetime
from pathlib import Path
from threading import Lock

import pytz
from django.conf import settings

from invergesal.services.saldos_ecuador import _parse_di
from invergesal.services.ventas_banano import _norm

_LOCK = Lock()


def ruta_json():
    configurada = getattr(settings, 'INVERGESAL_AJUSTES_VENTAS_JSON', None)
    if configurada:
        return Path(configurada)
    return Path(settings.BASE_DIR) / 'invergesal_data' / 'ajustes_ventas.json'


def _archivo_vacio():
    return {'siguiente_id': 1, 'ajustes': []}


def _leer_crudo():
    ruta = ruta_json()
    if not ruta.exists():
        return _archivo_vacio()
    try:
        data = json.loads(ruta.read_text(encoding='utf-8') or '{}')
    except (OSError, json.JSONDecodeError):
        return _archivo_vacio()
    if not isinstance(data, dict):
        return _archivo_vacio()
    ajustes = data.get('ajustes')
    if not isinstance(ajustes, list):
        ajustes = []
    try:
        siguiente = int(data.get('siguiente_id') or 1)
    except (TypeError, ValueError):
        siguiente = 1
    return {'siguiente_id': max(siguiente, 1), 'ajustes': ajustes}


def _guardar_crudo(data):
    ruta = ruta_json()
    ruta.parent.mkdir(parents=True, exist_ok=True)
    temporal = ruta.with_suffix('.json.tmp')
    temporal.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    temporal.replace(ruta)


def _entero(valor):
    try:
        return int(str(valor).strip())
    except (TypeError, ValueError):
        return None


def _miles(numero):
    return f'{int(numero):,}'.replace(',', '.')


def texto_ajuste(ajuste):
    cajas = _miles(ajuste.get('cajas') or 0)
    origen = ajuste.get('di_origen') or ''
    if ajuste.get('accion') == 'mover':
        frase = (
            f'{ajuste.get("vendedor")}: {cajas} cajas salen de la DI {origen} '
            f'y quedan en la DI {ajuste.get("di_destino") or ""}'
        )
    elif ajuste.get('accion') == 'limbo':
        frase = (
            f'{ajuste.get("vendedor")}: {cajas} cajas quedan en limbo, '
            'sin DI, hasta que se asignen'
        )
    elif ajuste.get('accion') == 'asignar':
        frase = (
            f'{ajuste.get("vendedor")}: {cajas} cajas salen del limbo '
            f'y quedan en la DI {ajuste.get("di_destino") or ""}'
        )
    elif ajuste.get('accion') == 'omitir':
        semana = ajuste.get('semana') or ''
        frase = (
            f'{ajuste.get("vendedor")}: se omiten {cajas} cajas despachadas '
            f'de la DI {origen}'
        )
        if semana:
            frase += f' (semana {semana})'
    else:
        frase = (
            f'{ajuste.get("vendedor")}: {cajas} cajas de la DI {origen} '
            'no se usan para saldar esa nave'
        )
    nota = str(ajuste.get('nota') or '').strip()
    if nota:
        frase += f'. {nota}'
    return frase


def listar_ajustes():
    crudo = _leer_crudo()
    salida = []
    for ajuste in crudo['ajustes']:
        if not isinstance(ajuste, dict):
            continue
        orden = _entero(ajuste.get('orden'))
        cajas = _entero(ajuste.get('cajas'))
        accion = ajuste.get('accion')
        if not cajas or cajas <= 0 or accion not in ('mover', 'soltar', 'omitir', 'limbo', 'asignar'):
            continue
        if accion == 'omitir':
            detalle_orden = _entero(ajuste.get('detalle_orden'))
            despacho_id = str(ajuste.get('despacho_id') or '').strip().lower()
            if not despacho_id or detalle_orden is None:
                continue
        elif orden is None:
            continue
        else:
            detalle_orden = None
            despacho_id = ''
        limpio = {
            'id': ajuste.get('id'),
            'vendedor': str(ajuste.get('vendedor') or '').strip(),
            'clave': _norm(ajuste.get('clave') or ajuste.get('vendedor')),
            'orden': orden,
            'despacho_id': despacho_id,
            'detalle_orden': detalle_orden,
            'semana': str(ajuste.get('semana') or '').strip(),
            'semana_despacho': str(ajuste.get('semana_despacho') or '').strip(),
            'guia': str(ajuste.get('guia') or '').strip(),
            'camara': str(ajuste.get('camara') or '').strip(),
            'nave': str(ajuste.get('nave') or '').strip(),
            'producto': str(ajuste.get('producto') or '').strip(),
            'di_origen': _parse_di(ajuste.get('di_origen')) or str(ajuste.get('di_origen') or '').strip(),
            'di_destino': _parse_di(ajuste.get('di_destino')) or '',
            'cajas': cajas,
            'accion': accion,
            'nota': str(ajuste.get('nota') or '').strip(),
        }
        limpio['texto'] = texto_ajuste(limpio)
        salida.append(limpio)
    return salida


def _cajas_venta(clave, orden):
    from invergesal.services.ventas_banano import cargar_ventas_banano

    ok, mensaje, datos = cargar_ventas_banano()
    if not ok or not datos:
        return None, mensaje or 'No se pudo leer la liquidación.'
    for venta in datos.get('ventas') or []:
        if venta.get('clave') == clave and venta.get('orden') == orden and venta.get('cajas', 0) > 0:
            return int(venta['cajas']), ''
    return None, 'No se encontró esa liquidación.'


def _guardar_omision(datos, vendedor, clave, cajas, nota):
    despacho_id = str(datos.get('despacho_id') or '').strip().lower()
    detalle_orden = _entero(datos.get('detalle_orden'))
    di_origen = _parse_di(datos.get('di_origen'))
    if not despacho_id or detalle_orden is None or not di_origen:
        return False, 'Falta el despacho que quieres omitir.'
    if not nota:
        return False, 'Escribe una observación para saber por qué se omite.'
    with _LOCK:
        crudo = _leer_crudo()
        for ajuste in crudo['ajustes']:
            if not isinstance(ajuste, dict) or ajuste.get('accion') != 'omitir':
                continue
            if str(ajuste.get('despacho_id') or '').lower() == despacho_id and _entero(ajuste.get('detalle_orden')) == detalle_orden:
                return False, 'Ese despacho ya está omitido.'
        crudo['ajustes'].append({
            'id': crudo['siguiente_id'],
            'vendedor': vendedor,
            'clave': clave,
            'orden': None,
            'despacho_id': despacho_id,
            'detalle_orden': detalle_orden,
            'semana': str(datos.get('semana_despacho') or '').strip(),
            'semana_despacho': '',
            'guia': str(datos.get('guia') or '').strip(),
            'camara': str(datos.get('camara') or '').strip(),
            'nave': str(datos.get('nave') or '').strip(),
            'producto': str(datos.get('producto') or '').strip(),
            'di_origen': di_origen,
            'di_destino': '',
            'cajas': cajas,
            'accion': 'omitir',
            'nota': nota,
            'creado': datetime.now(pytz.timezone('America/Santiago')).strftime('%d/%m/%Y %H:%M:%S'),
        })
        crudo['siguiente_id'] += 1
        _guardar_crudo(crudo)
    return True, (
        f'Se omitieron {_miles(cajas)} cajas de {vendedor}. '
        'No entran en el despacho ni en la liquidación.'
    )


def asignar_limbo(ajuste_id, di_destino):
    """Saca un movimiento del limbo y lo deja fijo en la DI indicada."""
    identificador = _entero(ajuste_id)
    di = _parse_di(di_destino)
    if identificador is None:
        return False, 'No se indicó qué movimiento asignar.'
    if not di:
        return False, 'Escribe la DI donde quieres asignar esas cajas.'
    with _LOCK:
        crudo = _leer_crudo()
        ajuste = next((
            item for item in crudo['ajustes']
            if isinstance(item, dict) and _entero(item.get('id')) == identificador
        ), None)
        if ajuste is None or ajuste.get('accion') != 'limbo':
            return False, 'Ese movimiento ya no está en limbo.'
        ajuste['accion'] = 'asignar'
        ajuste['di_destino'] = di
        _guardar_crudo(crudo)
        cajas = _entero(ajuste.get('cajas')) or 0
        vendedor = ajuste.get('vendedor') or ''
    return True, f'Se asignaron {_miles(cajas)} cajas de {vendedor} a la DI {di}.'


def guardar_ajuste(datos):
    accion = str(datos.get('accion') or '').strip()
    completa = accion in ('mover_todo', 'limbo_todo')
    if accion == 'mover_todo':
        accion = 'mover'
    elif accion == 'limbo_todo':
        accion = 'limbo'
    if accion not in ('mover', 'soltar', 'omitir', 'limbo'):
        return False, 'El ajuste tiene que ser mover, soltar, omitir o limbo.'
    vendedor = str(datos.get('vendedor') or '').strip()
    clave = _norm(datos.get('clave') or vendedor)
    cajas = _entero(datos.get('cajas'))
    nota = ' '.join(str(datos.get('nota') or '').split())[:200]
    if not vendedor or not clave:
        return False, 'Falta el movimiento que quieres ajustar.'
    if not cajas or cajas <= 0:
        return False, 'Indica cuántas cajas quieres ajustar.'
    if accion == 'omitir':
        return _guardar_omision(datos, vendedor, clave, cajas, nota)
    vendedor = str(datos.get('vendedor') or '').strip()
    clave = _norm(datos.get('clave') or vendedor)
    orden = _entero(datos.get('orden'))
    cajas = _entero(datos.get('cajas'))
    di_origen = _parse_di(datos.get('di_origen'))
    di_destino = _parse_di(datos.get('di_destino'))
    if not vendedor or not clave or orden is None:
        return False, 'Falta el movimiento que quieres ajustar.'
    if not cajas or cajas <= 0:
        return False, 'Indica cuántas cajas quieres ajustar.'
    if not di_origen:
        return False, 'Falta la DI de origen.'
    if accion == 'mover':
        if not di_destino:
            return False, 'Elige la DI de destino.'
        if di_destino == di_origen:
            return False, 'La DI de destino tiene que ser otra.'
    else:
        di_destino = ''
    disponibles, error = _cajas_venta(clave, orden)
    if disponibles is None:
        return False, error
    with _LOCK:
        crudo = _leer_crudo()
        usado = 0
        for ajuste in crudo['ajustes']:
            if not isinstance(ajuste, dict):
                continue
            if _norm(ajuste.get('clave')) == clave and _entero(ajuste.get('orden')) == orden:
                usado += _entero(ajuste.get('cajas')) or 0
        if completa:
            cajas = disponibles - usado
            if cajas <= 0:
                return False, 'Esa liquidación ya está ajustada por completo.'
        elif usado + cajas > disponibles:
            return False, (
                f'{vendedor} tiene {disponibles} cajas en esa liquidación '
                f'y ya hay {usado} ajustadas.'
            )
        ajuste = {
            'id': crudo['siguiente_id'],
            'vendedor': vendedor,
            'clave': clave,
            'orden': orden,
            'semana': str(datos.get('semana_liq') or '').strip(),
            'semana_despacho': str(datos.get('semana_despacho') or '').strip(),
            'di_origen': di_origen,
            'di_destino': di_destino,
            'cajas': cajas,
            'accion': accion,
            'nota': nota,
            'creado': datetime.now(pytz.timezone('America/Santiago')).strftime('%d/%m/%Y %H:%M:%S'),
        }
        crudo['ajustes'].append(ajuste)
        crudo['siguiente_id'] += 1
        _guardar_crudo(crudo)
    if accion == 'mover':
        return True, (
            f'Se movieron {_miles(cajas)} cajas de {vendedor} '
            f'de la DI {di_origen} a la DI {di_destino}.'
        )
    if accion == 'limbo':
        return True, (
            f'Se dejaron {_miles(cajas)} cajas de {vendedor} en limbo. '
            'No se asignan a ninguna DI hasta que las tomes.'
        )
    return True, (
        f'Se soltaron {_miles(cajas)} cajas de {vendedor} de la DI {di_origen}. '
        'Esas cajas no saldan esa nave.'
    )


def quitar_ajuste(ajuste_id):
    identificador = _entero(ajuste_id)
    if identificador is None:
        return False, 'No se indicó qué ajuste quitar.'
    with _LOCK:
        crudo = _leer_crudo()
        queda = [
            ajuste for ajuste in crudo['ajustes']
            if not isinstance(ajuste, dict) or _entero(ajuste.get('id')) != identificador
        ]
        if len(queda) == len(crudo['ajustes']):
            return False, 'Ese ajuste ya no está.'
        crudo['ajustes'] = queda
        _guardar_crudo(crudo)
    return True, 'Se quitó el ajuste. Las cajas vuelven a repartirse con la regla.'

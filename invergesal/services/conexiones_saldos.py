from pathlib import Path
from threading import Lock
from urllib.parse import urlparse
import json

from django.conf import settings

_LOCK = Lock()

URL_BANAGREEN_DEFAULT = (
    'https://docs.google.com/spreadsheets/d/e/'
    '2PACX-1vTebUVntcwTrub69mvm-Kvstg2tH0A8hQN1tRcXUaonP8Bh3xt7DjQyTxOGDI_Z7Q/'
    'pub?gid=780129547&single=true&output=csv'
)
URL_CORPROBAN_DEFAULT = (
    'https://docs.google.com/spreadsheets/d/e/'
    '2PACX-1vQxsc3moRN_zu-NmIp236fgyFWv3lSijASotWh1OAtkNkh0y-gzZt8q05_6bdH_Dg/'
    'pub?gid=598736898&single=true&output=csv'
)
URL_FRUGALP_DEFAULT = (
    'https://docs.google.com/spreadsheets/d/e/'
    '2PACX-1vQxsc3moRN_zu-NmIp236fgyFWv3lSijASotWh1OAtkNkh0y-gzZt8q05_6bdH_Dg/'
    'pub?gid=700350807&single=true&output=csv'
)
_LIBRO_VENTAS = (
    'https://docs.google.com/spreadsheets/d/e/'
    '2PACX-1vR57ZS9-kyjHL3EsjtWe6IYDfd-5g-4WicpBExX0hEqQl_NGKHFuDkurSspLVRSz6WrJudULEaaL5Ce/'
)
URL_DESPACHOS_APP_DEFAULT = _LIBRO_VENTAS + 'pub?gid=0&single=true&output=csv'
URL_DET_DESPACHOS_APP_DEFAULT = _LIBRO_VENTAS + 'pub?gid=212282079&single=true&output=csv'
URL_DESGLOSE_VENTAS_DEFAULT = _LIBRO_VENTAS + 'pub?gid=975714461&single=true&output=csv'
DEFAULTS = {
    'banagreen': URL_BANAGREEN_DEFAULT,
    'corproban': URL_CORPROBAN_DEFAULT,
    'frugalp': URL_FRUGALP_DEFAULT,
    'despachos_app': URL_DESPACHOS_APP_DEFAULT,
    'det_despachos_app': URL_DET_DESPACHOS_APP_DEFAULT,
    'desglose_ventas': URL_DESGLOSE_VENTAS_DEFAULT,
}
_SETTINGS = {
    'banagreen': 'INVERGESAL_SALDOS_ECUADOR_CSV_URL',
    'corproban': 'INVERGESAL_SALDOS_ECUADOR_CORPROBAN_CSV_URL',
    'frugalp': 'INVERGESAL_SALDOS_ECUADOR_FRUGALP_CSV_URL',
    'despachos_app': 'INVERGESAL_VENTAS_DESPACHOS_CSV_URL',
    'det_despachos_app': 'INVERGESAL_VENTAS_DETALLE_CSV_URL',
    'desglose_ventas': 'INVERGESAL_VENTAS_DESGLOSE_CSV_URL',
}
_NOMBRES = {
    'banagreen': 'BANAGREEN',
    'corproban': 'CORPROBAN',
    'frugalp': 'FRUGALP',
    'despachos_app': 'Despachos',
    'det_despachos_app': 'Detalle de despachos',
    'desglose_ventas': 'Desglose de ventas',
}


def ruta_json():
    configurada = getattr(settings, 'INVERGESAL_CONEXIONES_SALDOS_JSON', None)
    if configurada:
        return Path(configurada)
    return Path(settings.BASE_DIR) / 'invergesal_data' / 'conexiones_saldos.json'


def _archivo_vacio():
    return dict(DEFAULTS)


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
    return data


def _escribir_crudo(data):
    ruta = ruta_json()
    ruta.parent.mkdir(parents=True, exist_ok=True)
    tmp = ruta.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    tmp.replace(ruta)


def normalizar_url(valor):
    return str(valor or '').strip()


def url_valida(valor):
    texto = normalizar_url(valor)
    parsed = urlparse(texto)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        return False
    return True


def url_csv(fuente):
    clave = str(fuente or '').strip().lower()
    data = _leer_crudo()
    guardada = normalizar_url(data.get(clave))
    if url_valida(guardada):
        return guardada
    setting = _SETTINGS.get(clave)
    if setting:
        desde_settings = normalizar_url(getattr(settings, setting, '') or '')
        if url_valida(desde_settings):
            return desde_settings
    return DEFAULTS.get(clave) or ''


def urls_actuales():
    return {clave: url_csv(clave) for clave in DEFAULTS}


def serializar_conexiones():
    return urls_actuales()


def guardar_urls(
    banagreen,
    corproban,
    frugalp,
    despachos_app=None,
    det_despachos_app=None,
    desglose_ventas=None,
):
    entrantes = {
        'banagreen': banagreen,
        'corproban': corproban,
        'frugalp': frugalp,
        'despachos_app': despachos_app,
        'det_despachos_app': det_despachos_app,
        'desglose_ventas': desglose_ventas,
    }
    with _LOCK:
        actual = _leer_crudo()
        for clave, valor in entrantes.items():
            if valor is None:
                if not url_valida(actual.get(clave)):
                    actual[clave] = DEFAULTS[clave]
                continue
            texto = normalizar_url(valor)
            if not url_valida(texto):
                return False, (
                    f'La URL de {_NOMBRES[clave]} no es válida. '
                    'Debe empezar con http:// o https://.'
                )
            actual[clave] = texto
        for clave, url in DEFAULTS.items():
            if not url_valida(actual.get(clave)):
                actual[clave] = url
        _escribir_crudo(actual)
    return True, 'Conexiones guardadas.'

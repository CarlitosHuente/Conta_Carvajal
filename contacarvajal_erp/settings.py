"""
Django settings for contacarvajal_erp project.
"""

from pathlib import Path
import os
import sys

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv



# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent

# --- SECTOR SEGURIDAD (LOCAL vs PRODUCCIÓN) ---
IN_PRODUCTION = '/home/contaca3' in str(BASE_DIR)

# Las claves viven en secretos.env, que está en el servidor y nunca se sube a git.
# Ver secretos.env.ejemplo.
load_dotenv(BASE_DIR / 'secretos.env')


def _secreto(nombre, valor_local=''):
    """Lee una clave del entorno. En producción es obligatoria; en local usa un valor de prueba."""
    valor = os.environ.get(nombre, '')
    if valor:
        return valor
    if IN_PRODUCTION:
        raise ImproperlyConfigured(f'Falta {nombre} en secretos.env.')
    return valor_local


SECRET_KEY = _secreto('DJANGO_SECRET_KEY', 'clave-solo-para-desarrollo-local')

DEBUG = not IN_PRODUCTION

# IMPORTANTE: En producción, Django es muy estricto con los nombres de dominio.
if IN_PRODUCTION:
    ALLOWED_HOSTS = ['contacarvajal.cl', 'www.contacarvajal.cl']
    # Django 4+: obligatorio para POST/HTTPS detrás del dominio público (evita 403 CSRF).
    CSRF_TRUSTED_ORIGINS = [
        'https://contacarvajal.cl',
        'https://www.contacarvajal.cl',
    ]
else:
    ALLOWED_HOSTS = ['localhost', '127.0.0.1']

# --- SECTOR ESTÁTICOS (PARA WHITENOISE) ---
STATIC_URL = '/static/'
STATIC_ROOT = os.path.join(BASE_DIR, 'static')

if IN_PRODUCTION:
    # Cambiamos a CompressedStaticFilesStorage para evitar el error de manifiesto faltante
    STATICFILES_STORAGE = 'whitenoise.storage.CompressedStaticFilesStorage'
# --- FIN SECTOR SEGURIDAD ---

# Application definition

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'django.contrib.humanize', # Para formatos de números
    'core.apps.CoreConfig', # Apuntamos a la configuración para que cargue las señales
    'rrhh',
    'contabilidad.apps.ContabilidadConfig',
    'invergesal.apps.InvergesalConfig',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware', # Recomendado para estáticos en cPanel
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'core.middleware.PermisosContabilidadMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'contacarvajal_erp.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [os.path.join(BASE_DIR, 'templates')],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'rrhh.context_processors.indicadores_globales',
                'core.context_processors.empresa_context', # <-- AÑADIDO
                'core.context_processors.ui_theme',
            ],
        },
    },
]

WSGI_APPLICATION = 'contacarvajal_erp.wsgi.application'


# --- BASE DE DATOS INTELIGENTE ---
if IN_PRODUCTION:
    # Configuración para HostingChile (cPanel)
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.mysql',
            'NAME': os.environ.get('DB_NAME', 'contaca3_erp'),
            'USER': os.environ.get('DB_USER', 'contaca3_carvajal'),
            'PASSWORD': _secreto('DB_PASSWORD'),
            'HOST': 'localhost',
            'PORT': '3306',
        }
    }
else:
    # Configuración Local (VS Code)
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': BASE_DIR / 'db.sqlite3',
        }
    }


# Password validation
AUTH_PASSWORD_VALIDATORS = [
    { 'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator', },
    { 'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator', },
    { 'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator', },
    { 'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator', },
]


# Internationalization
LANGUAGE_CODE = 'es-cl'
TIME_ZONE = 'America/Santiago'
USE_I18N = True
USE_TZ = True
USE_L10N = True


# --- CONCEPTOS VARIABLES (solo cálculo tipo TRAMOS) ---
# En novedades el monto capturado es BRUTO (neto + IVA). La clasificación en tramos usa ese bruto.
# El % del tramo elegido se aplica sobre el NETO entero: round(bruto / (1 + IVA/100)).
# Para cambiar el alícuota sin tocar código: variable de entorno CONCEPTO_VARIABLE_TRAMOS_IVA_PORCIENTO (entero, ej. 19).
CONCEPTO_VARIABLE_TRAMOS_IVA_PORCIENTO = int(
    os.environ.get('CONCEPTO_VARIABLE_TRAMOS_IVA_PORCIENTO', '19')
)


# --- ARCHIVOS ESTÁTICOS (CSS, JS, IMAGES) ---
# --- INICIO SECTOR ESTÁTICOS ---
STATIC_URL = '/static/'

# Carpeta FINAL donde cPanel recolectará todo (Prohibido editar archivos aquí manualmente)
STATIC_ROOT = os.path.join(BASE_DIR, 'static')

# Carpeta donde TÚ trabajas tus CSS/JS (Aquí sí editas)
STATICFILES_DIRS = [
    os.path.join(BASE_DIR, 'static_local'),
]

# MOTOR DE WHITENOISE (Vital para Producción)
# Esto permite que Django sirva los archivos comprimidos y cacheados eficientemente.
if not DEBUG:
    STATICFILES_STORAGE = 'whitenoise.storage.CompressedManifestStaticFilesStorage'
    
# --- ARCHIVOS MEDIA (LOGOS Y DOCUMENTOS SUBIDOS) ---
MEDIA_URL = '/media/'
MEDIA_ROOT = os.path.join(BASE_DIR, 'media')

# --- FIN SECTOR ESTÁTICOS ---

# --- CACHÉ (UF/UTM y datos poco cambiantes) ---
CACHES = {
    'default': {
        'BACKEND': (
            'django.core.cache.backends.filebased.FileBasedCache'
            if IN_PRODUCTION
            else 'django.core.cache.backends.locmem.LocMemCache'
        ),
        'LOCATION': os.path.join(BASE_DIR, '.django_cache'),
        'OPTIONS': {'MAX_ENTRIES': 300},
    }
}

# En producción: priorizar BD local; API solo si INDICADORES_USAR_API=true
INDICADORES_USAR_API = os.environ.get('INDICADORES_USAR_API', 'false').lower() in ('1', 'true', 'yes')
INDICADORES_API_TIMEOUT = float(os.environ.get('INDICADORES_API_TIMEOUT', '1.5'))

# --- UI: tema glass (reversible sin tocar templates) ---
# Desactivar: UI_GLASS_ENABLED=false en entorno, o cambiar a False aquí.
# Sin blur (más rápido): UI_GLASS_BLUR=0 — mantiene transparencias, sin backdrop-filter.
_ui_glass_default = 'false' if IN_PRODUCTION else 'true'
UI_GLASS_ENABLED = os.environ.get('UI_GLASS_ENABLED', _ui_glass_default).lower() in ('1', 'true', 'yes')
UI_GLASS_BLUR = max(0, min(24, int(os.environ.get('UI_GLASS_BLUR', '10'))))

# --- CORREOS (opcional: solo se envían si EMAIL_PASSWORD está en secretos.env) ---
EMAIL_HOST = os.environ.get('EMAIL_HOST', 'certiweb.hostchile.cl')
EMAIL_PORT = int(os.environ.get('EMAIL_PORT', '465'))
EMAIL_USE_SSL = EMAIL_PORT == 465
EMAIL_USE_TLS = EMAIL_PORT == 587
EMAIL_HOST_USER = os.environ.get('EMAIL_USER', 'avisos@contacarvajal.cl')
EMAIL_HOST_PASSWORD = os.environ.get('EMAIL_PASSWORD', '')
EMAIL_TIMEOUT = 5
DEFAULT_FROM_EMAIL = f'ContaCarvajal <{EMAIL_HOST_USER}>'
CORREO_ACTIVO = bool(EMAIL_HOST_PASSWORD)
AVISOS_EMAIL = os.environ.get('AVISOS_EMAIL', '')  # recibe las solicitudes de los clientes

LOGIN_URL = 'login'
LOGIN_REDIRECT_URL = 'core:home'
LOGOUT_REDIRECT_URL = 'login'

# --- INVERGESAL (Google Drive, independiente de empresa activa) ---
INVERGESAL_GDRIVE_FOLDER_ID = os.environ.get(
    'GDRIVE_FOLDER_ID',
    '1ETgMvLZMJPAXB0_izkHjPtZha8HwoiPx',
)
INVERGESAL_GOOGLE_CREDENTIALS_FILE = os.environ.get(
    'GOOGLE_APPLICATION_CREDENTIALS_FILE',
    str(BASE_DIR / 'credenciales_google.json'),
)
INVERGESAL_GOOGLE_CREDENTIALS_JSON = os.environ.get(
    'GOOGLE_APPLICATION_CREDENTIALS_JSON',
    '',
)
INVERGESAL_SALDOS_ECUADOR_CSV_URL = os.environ.get(
    'INVERGESAL_SALDOS_ECUADOR_CSV_URL',
    'https://docs.google.com/spreadsheets/d/e/'
    '2PACX-1vTebUVntcwTrub69mvm-Kvstg2tH0A8hQN1tRcXUaonP8Bh3xt7DjQyTxOGDI_Z7Q/'
    'pub?gid=780129547&single=true&output=csv',
)
INVERGESAL_SALDOS_ECUADOR_CORPROBAN_CSV_URL = os.environ.get(
    'INVERGESAL_SALDOS_ECUADOR_CORPROBAN_CSV_URL',
    'https://docs.google.com/spreadsheets/d/e/'
    '2PACX-1vQxsc3moRN_zu-NmIp236fgyFWv3lSijASotWh1OAtkNkh0y-gzZt8q05_6bdH_Dg/'
    'pub?gid=598736898&single=true&output=csv',
)
INVERGESAL_SALDOS_ECUADOR_FRUGALP_CSV_URL = os.environ.get(
    'INVERGESAL_SALDOS_ECUADOR_FRUGALP_CSV_URL',
    'https://docs.google.com/spreadsheets/d/e/'
    '2PACX-1vQxsc3moRN_zu-NmIp236fgyFWv3lSijASotWh1OAtkNkh0y-gzZt8q05_6bdH_Dg/'
    'pub?gid=700350807&single=true&output=csv',
)
INVERGESAL_VENTAS_DESPACHOS_CSV_URL = os.environ.get(
    'INVERGESAL_VENTAS_DESPACHOS_CSV_URL',
    'https://docs.google.com/spreadsheets/d/e/'
    '2PACX-1vR57ZS9-kyjHL3EsjtWe6IYDfd-5g-4WicpBExX0hEqQl_NGKHFuDkurSspLVRSz6WrJudULEaaL5Ce/'
    'pub?gid=0&single=true&output=csv',
)
INVERGESAL_VENTAS_DETALLE_CSV_URL = os.environ.get(
    'INVERGESAL_VENTAS_DETALLE_CSV_URL',
    'https://docs.google.com/spreadsheets/d/e/'
    '2PACX-1vR57ZS9-kyjHL3EsjtWe6IYDfd-5g-4WicpBExX0hEqQl_NGKHFuDkurSspLVRSz6WrJudULEaaL5Ce/'
    'pub?gid=212282079&single=true&output=csv',
)
INVERGESAL_VENTAS_DESGLOSE_CSV_URL = os.environ.get(
    'INVERGESAL_VENTAS_DESGLOSE_CSV_URL',
    'https://docs.google.com/spreadsheets/d/e/'
    '2PACX-1vR57ZS9-kyjHL3EsjtWe6IYDfd-5g-4WicpBExX0hEqQl_NGKHFuDkurSspLVRSz6WrJudULEaaL5Ce/'
    'pub?gid=975714461&single=true&output=csv',
)
INVERGESAL_DESPACHOS_PINA_CSV_URL = os.environ.get(
    'INVERGESAL_DESPACHOS_PINA_CSV_URL',
    'https://docs.google.com/spreadsheets/d/e/'
    '2PACX-1vTwE4fSqakYZeQIj42lo0jFcRnpn-pbFcXPdj5_9QwthIH0C9nj_nd-8SOOzsYFEA/'
    'pub?gid=1107584981&single=true&output=csv',
)
INVERGESAL_SALDOS_ECUADOR_CSV_TIMEOUT = int(os.environ.get('INVERGESAL_SALDOS_ECUADOR_CSV_TIMEOUT', '45'))
INVERGESAL_AISSTREAM_API_KEY = os.environ.get('INVERGESAL_AISSTREAM_API_KEY', '')
INVERGESAL_AISSTREAM_API_KEY_FILE = os.environ.get(
    'INVERGESAL_AISSTREAM_API_KEY_FILE',
    str(BASE_DIR / 'aisstream_api_key.txt'),
)
INVERGESAL_AIS_LISTEN_SECONDS = int(os.environ.get('INVERGESAL_AIS_LISTEN_SECONDS', '90'))
INVERGESAL_PARAMETROS_VIAJE_JSON = os.environ.get(
    'INVERGESAL_PARAMETROS_VIAJE_JSON',
    str(BASE_DIR / 'invergesal_data' / 'parametros_viaje.json'),
)

# --- SEGURIDAD ---
# Permite que los PDFs se previsualicen en la pantalla dividida (iframes/embeds)
X_FRAME_OPTIONS = 'SAMEORIGIN'
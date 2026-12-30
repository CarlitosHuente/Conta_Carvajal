"""Permisos de Contabilidad para clientes, aplicados a todo el módulo y no pantalla por pantalla."""

from django.http import HttpResponseForbidden

from .models import PermisoAccesoUsuario
from .vista import es_admin_real

LECTURA = ('GET', 'HEAD', 'OPTIONS')
ESCRITURA = ('crear', 'editar', 'eliminar', 'administrar')

# Prefijo del nombre de la ruta -> submódulo. Una ruta que no calza exige permiso a todo el módulo.
SUBMODULOS = (
    ('f29', 'f29'), ('rcv', 'f29'), ('proveedor', 'f29'),
    ('plan_cuentas', 'plan_cuentas'),
    ('plantilla', 'plantillas'), ('acciones_rapidas', 'plantillas'),
    ('libro', 'libro_diario'), ('asiento', 'libro_diario'),
    ('analisis', 'libro_diario'), ('balance', 'libro_diario'),
)


class PermisosContabilidadMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        ruta = request.resolver_match
        user = request.user
        if ruta.app_name != 'contabilidad' or not user.is_authenticated or es_admin_real(user):
            return None
        perfil = getattr(user, 'perfil', None)
        permisos = PermisoAccesoUsuario.objects.filter(
            user=user, empresa_id=getattr(perfil, 'empresa_id', None), modulo='contabilidad', permitido=True,
        )
        if request.method in LECTURA:
            permisos = permisos.filter(accion='ver')
        else:
            permisos = permisos.filter(accion__in=ESCRITURA)
        if ruta.url_name != 'hub':
            submodulo = next((s for prefijo, s in SUBMODULOS if ruta.url_name.startswith(prefijo)), '')
            permisos = permisos.filter(submodulo__in={submodulo, ''})
        if permisos.exists():
            return None
        return HttpResponseForbidden('No tienes permiso para esta sección.')

import os
import re
import tempfile

from django.contrib.auth.models import User
from django.core import signing
from django.test import TestCase, override_settings
from django.urls import get_resolver

from core.models import Empresa, PerfilUsuario, PermisoAccesoUsuario

from .models import CuentaContable, DeclaracionF29


def rutas_contabilidad():
    modulo = next(r for r in get_resolver().url_patterns if getattr(r, 'app_name', '') == 'contabilidad')
    return ['/contabilidad/' + re.sub(r'<[^>]*>', '1', str(p.pattern)) for p in modulo.url_patterns]


class AccesosContabilidadTests(TestCase):
    def setUp(self):
        self.empresa = Empresa.objects.create(rut='11111111-1', razon_social='Uno', tiene_contabilidad=True)
        self.otra = Empresa.objects.create(rut='22222222-2', razon_social='Dos', tiene_contabilidad=True)
        self.cliente = PerfilUsuario.objects.get(empresa=self.empresa).user
        self.permitir('rrhh', 'portal', 'ver')
        self.client.force_login(self.cliente)
        self.client.get('/')

    def permitir(self, modulo, submodulo, accion):
        PermisoAccesoUsuario.objects.create(
            user=self.cliente, empresa=self.empresa, modulo=modulo, submodulo=submodulo, accion=accion)

    def f29(self, empresa, **extra):
        return {'empresa_id': empresa.pk, 'mes': 1, 'ano': 2026, 'folio': '1', **extra}

    def test_cliente_del_portal_no_entra_a_ninguna_pantalla(self):
        for ruta in rutas_contabilidad():
            with self.subTest(ruta):
                self.assertEqual(self.client.get(ruta).status_code, 403)
                self.assertEqual(self.client.post(ruta).status_code, 403)

    def test_permiso_de_lectura_no_permite_escribir_ni_ver_otro_submodulo(self):
        self.permitir('contabilidad', 'plan_cuentas', 'ver')
        self.assertEqual(self.client.get('/contabilidad/plan-cuentas/').status_code, 200)
        self.assertEqual(self.client.post('/contabilidad/plan-cuentas/cargar-base/').status_code, 403)
        self.assertEqual(self.client.get('/contabilidad/balance-tributario/').status_code, 403)
        self.assertFalse(CuentaContable.objects.exists())

    def test_cliente_con_permiso_solo_guarda_f29_de_su_empresa(self):
        self.permitir('contabilidad', 'f29', 'crear')
        self.assertEqual(self.client.post('/contabilidad/f29/guardar/', self.f29(self.otra)).status_code, 404)
        self.client.post('/contabilidad/f29/guardar/', self.f29(self.empresa))
        self.assertEqual(DeclaracionF29.objects.get().empresa, self.empresa)

    def test_guardar_solo_borra_el_pdf_temporal_firmado(self):
        admin = User.objects.create_user('admin')
        PerfilUsuario.objects.create(user=admin, rol='admin')
        self.client.force_login(admin)
        with tempfile.TemporaryDirectory() as media, override_settings(MEDIA_ROOT=media):
            os.makedirs(os.path.join(media, 'tmp'))
            ajeno, temporal = os.path.join(media, 'ajeno.txt'), os.path.join(media, 'tmp', 'a.pdf')
            for ruta in (ajeno, temporal):
                open(ruta, 'w').close()
            self.client.post('/contabilidad/f29/guardar/', self.f29(
                self.empresa, ruta_absoluta=ajeno, token_pdf='falso'))
            self.assertTrue(os.path.exists(ajeno) and os.path.exists(temporal))
            self.client.post('/contabilidad/f29/guardar/', self.f29(
                self.empresa, token_pdf=signing.dumps({'f': 'a.pdf'})))
            self.assertFalse(os.path.exists(temporal))
        self.assertEqual(self.client.get('/contabilidad/').status_code in (200, 302), True)

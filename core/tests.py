from importlib import import_module

from django.apps import apps
from django.contrib.auth.models import User
from django.test import TestCase

from .models import PerfilUsuario


class BloquearClavesTests(TestCase):
    def test_solo_bloquea_clientes_con_clave_igual_al_usuario(self):
        def crear(nombre, clave, rol):
            user = User.objects.create_user(nombre, password=clave)
            PerfilUsuario.objects.create(user=user, rol=rol)

        crear('111111111', '111111111', 'cliente')
        crear('222222222', 'otra-clave', 'cliente')
        import_module('core.migrations.0005_bloquear_claves_iguales_al_usuario').bloquear_claves(apps, None)
        self.assertFalse(User.objects.get(username='111111111').has_usable_password())
        self.assertTrue(User.objects.get(username='222222222').check_password('otra-clave'))

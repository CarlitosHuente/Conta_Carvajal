"""Bloquea a los usuarios de cliente cuya clave es su propio nombre de usuario (el RUT)."""

from django.contrib.auth.hashers import check_password, make_password
from django.db import migrations


def bloquear_claves(apps, schema_editor):
    PerfilUsuario = apps.get_model('core', 'PerfilUsuario')
    for perfil in PerfilUsuario.objects.filter(rol='cliente').select_related('user'):
        user = perfil.user
        if check_password(user.username, user.password):
            user.password = make_password(None)
            user.save(update_fields=['password'])
            print(f'\n  Clave bloqueada: {user.username}', end='')


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0004_perfilusuario_puede_invergesal'),
        ('auth', '0012_alter_user_first_name_max_length'),
    ]

    operations = [migrations.RunPython(bloquear_claves, migrations.RunPython.noop)]

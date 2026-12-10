# Creates the "Map makers" role: a group whose members may add historical maps
# through the public /maps/new/ form without being admins (staff).
# Admins give someone the role by adding them to the group on their user page.

from django.contrib.auth.management import create_permissions
from django.db import migrations

GROUP_NAME = "Map makers"
PERMISSIONS = ["add_historicalmap"]


def create_role(apps, schema_editor):
    # Django normally creates model permissions after all migrations finish;
    # make sure they already exist on a brand-new database
    app_config = apps.get_app_config("catalog")
    app_config.models_module = True
    create_permissions(app_config, apps=apps, verbosity=0)
    app_config.models_module = None

    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")
    group, _ = Group.objects.get_or_create(name=GROUP_NAME)
    group.permissions.add(
        *Permission.objects.filter(
            content_type__app_label="catalog", codename__in=PERMISSIONS
        )
    )


def remove_role(apps, schema_editor):
    apps.get_model("auth", "Group").objects.filter(name=GROUP_NAME).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0012_user_favorite_volumes"),
        ("auth", "0012_alter_user_first_name_max_length"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [migrations.RunPython(create_role, remove_role)]

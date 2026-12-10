# Lets map makers also edit and delete maps through the public pages
# (/maps/<id>/edit/ and /maps/<id>/delete/), not just add them.

from django.contrib.auth.management import create_permissions
from django.db import migrations

GROUP_NAME = "Map makers"
PERMISSIONS = ["change_historicalmap", "delete_historicalmap"]


def grant(apps, schema_editor):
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


def revoke(apps, schema_editor):
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")
    for group in Group.objects.filter(name=GROUP_NAME):
        group.permissions.remove(
            *Permission.objects.filter(
                content_type__app_label="catalog", codename__in=PERMISSIONS
            )
        )


class Migration(migrations.Migration):
    dependencies = [("catalog", "0013_map_maker_role")]

    operations = [migrations.RunPython(grant, revoke)]

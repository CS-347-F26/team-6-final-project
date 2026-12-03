# Removes profile pictures from media/avatars/ once nothing points at them.
# Hooked up in CatalogConfig.ready() (catalog/apps.py).
from django.db import transaction
from django.db.models.signals import post_delete, pre_save
from django.dispatch import receiver

from .models import User


# Delete the file only after the database change commits, so a failed or
# rolled-back save never leaves a user pointing at a missing picture
def _delete_file_later(storage, name):
    if name:
        transaction.on_commit(lambda: storage.delete(name))


# Account deleted: its picture goes too
@receiver(post_delete, sender=User)
def delete_avatar_with_user(sender, instance, **kwargs):
    _delete_file_later(instance.avatar.storage, instance.avatar.name)


# Picture replaced or cleared: delete the old file
@receiver(pre_save, sender=User)
def delete_replaced_avatar(sender, instance, **kwargs):
    if not instance.pk:
        return  # brand-new user, nothing to replace
    old = sender.objects.filter(pk=instance.pk).values_list("avatar", flat=True).first()
    if old and old != instance.avatar.name:
        _delete_file_later(instance.avatar.storage, old)

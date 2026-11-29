"""All'approvazione (o se cambia la foto di un articolo approvato) l'articolo va nella coda dei video.

Solo l'id finisce in Redis, dopo il commit; il render lo fa il worker. Lo stato precedente si legge
qui con una query per chiave primaria e solo per gli articoli che vengono salvati come approvati:
la cache 'article_approval_state_*' di home la cancella handle_article_approval prima di noi.
"""
import logging

from django.conf import settings
from django.db import transaction
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from home.models import Articolo

logger = logging.getLogger(__name__)


@receiver(pre_save, sender=Articolo)
def video_stato_precedente(sender, instance, **kwargs):
    instance._video_da_accodare = False
    if not settings.VIDEO.get('ATTIVO', True) or not instance.approvato:
        return
    if not instance.pk:
        instance._video_da_accodare = True
        return
    vecchio = (Articolo.objects.filter(pk=instance.pk)
               .values('approvato', 'foto', 'foto_upload').first())
    if vecchio is None or not vecchio['approvato']:
        instance._video_da_accodare = True
        return
    foto_upload = instance.foto_upload.name if instance.foto_upload else ''
    if (vecchio['foto'] or '') != (instance.foto or '') or (vecchio['foto_upload'] or '') != foto_upload:
        instance._video_da_accodare = True


@receiver(post_save, sender=Articolo)
def video_accoda_approvato(sender, instance, created, **kwargs):
    if not getattr(instance, '_video_da_accodare', False):
        return
    instance._video_da_accodare = False
    if not instance.has_shareable_image:
        return
    from .archivio import accoda
    articolo_id = instance.pk
    transaction.on_commit(lambda: accoda(articolo_id))
    logger.info("Video: articolo %s in coda", articolo_id)

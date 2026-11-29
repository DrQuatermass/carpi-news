import logging
import threading
from django.db.models.signals import post_delete, post_save, pre_delete, pre_save
from django.dispatch import receiver
from django.core.cache import cache
from django.core.cache.utils import make_template_fragment_key
from django.core.files.base import ContentFile
from django.utils import timezone
from django.db import close_old_connections
from .models import Articolo
from .image_variants import (
    ArticleImageVariantError,
    ensure_article_image_variants,
    has_all_article_image_variants,
)
from .image_validation import validate_articolo_images
from .email_notifications import send_article_approval_notification
from .social_sharing import social_manager
from .indexing_notifier import notifier
from PIL import Image
import io
from pathlib import Path

logger = logging.getLogger(__name__)


def invalidate_categorie_menu_cache():
    cache.delete('categorie_menu')
    cache.delete('categorie_menu_rubriche_end')


@receiver(post_save, sender=Articolo)
@receiver(post_delete, sender=Articolo)
def invalidate_categorie_menu_on_article_change(sender, instance, **kwargs):
    invalidate_categorie_menu_cache()


@receiver(pre_delete, sender=Articolo)
def registra_articolo_eliminato(sender, instance, **kwargs):
    # Registro delle cancellazioni: i monitor non reimportano la fonte (home/eliminazione.py)
    from home.eliminazione import registra_da_segnale
    registra_da_segnale(sender, instance, **kwargs)


def generate_responsive_versions(image_path, widths=[400, 600, 800], quality=65):
    """
    Genera versioni responsive di un'immagine

    Args:
        image_path: Path assoluto dell'immagine
        widths: Lista di larghezze per le versioni responsive
        quality: Qualità WebP (0-100)

    Returns:
        List di path creati
    """
    from django.conf import settings

    created_files = []

    try:
        source_path = Path(image_path)

        # Apri immagine originale
        with Image.open(source_path) as img:
            original_width, original_height = img.size

            for width in widths:
                # Salta se l'immagine è già più piccola
                if original_width <= width:
                    continue

                # Nome file output
                output_stem = f"{source_path.stem}-{width}w"
                output_path = source_path.parent / f"{output_stem}.webp"

                # Salta se esiste già
                if output_path.exists():
                    logger.info(f"Versione {width}w già esistente: {output_path.name}")
                    continue

                # Ridimensiona
                ratio = width / original_width
                new_height = int(original_height * ratio)
                img_resized = img.resize((width, new_height), Image.Resampling.LANCZOS)

                # Converti in RGB se necessario
                if img_resized.mode in ('RGBA', 'LA', 'P'):
                    background = Image.new('RGB', img_resized.size, (255, 255, 255))
                    if img_resized.mode == 'P':
                        img_resized = img_resized.convert('RGBA')
                    if img_resized.mode in ('RGBA', 'LA'):
                        background.paste(img_resized, mask=img_resized.split()[-1])
                    else:
                        background.paste(img_resized)
                    img_resized = background

                # Salva come WebP
                img_resized.save(output_path, 'WebP', quality=quality, method=6)

                created_files.append(str(output_path))
                logger.info(f"Versione responsive creata: {output_path.name} ({width}x{new_height})")

        return created_files

    except Exception as e:
        logger.error(f"Errore generazione versioni responsive: {e}")
        return []


def convert_uploaded_image_to_webp(image_field, quality=65, max_width=1200):
    """
    Converte un'immagine caricata in WebP ottimizzato

    Args:
        image_field: Campo ImageField di Django
        quality: Qualità WebP (0-100, default 75 per bilanciare qualità/dimensione)
        max_width: Larghezza massima per ridimensionamento (default 1200px)

    Returns:
        ContentFile con l'immagine WebP convertita, o None se errore
    """
    try:
        # Apri l'immagine dal campo
        image_field.seek(0)
        img = Image.open(image_field)

        # Log dimensioni originali
        original_format = img.format
        width, height = img.size
        logger.info(f"Conversione immagine: {width}x{height} {original_format} -> WebP")

        # Ridimensiona se troppo grande (ottimizzazione performance web)
        if width > max_width:
            ratio = max_width / width
            new_height = int(height * ratio)
            img = img.resize((max_width, new_height), Image.Resampling.LANCZOS)
            logger.info(f"Immagine ridimensionata: {width}x{height} -> {max_width}x{new_height}")

        # Converti in RGB se necessario (per PNG con trasparenza)
        if img.mode in ('RGBA', 'LA', 'P'):
            background = Image.new('RGB', img.size, (255, 255, 255))
            if img.mode == 'P':
                img = img.convert('RGBA')
            background.paste(img, mask=img.split()[-1] if img.mode == 'RGBA' else None)
            img = background
            logger.debug("Immagine convertita in RGB (rimozione trasparenza)")

        # Salva come WebP in memoria
        webp_io = io.BytesIO()
        img.save(webp_io, 'WebP', quality=quality, method=6)
        webp_io.seek(0)

        # Calcola risparmio
        image_field.seek(0)
        original_size = len(image_field.read())
        webp_size = len(webp_io.getvalue())
        savings = original_size - webp_size
        savings_percent = (savings / original_size) * 100 if original_size > 0 else 0

        logger.info(f"Conversione WebP completata: {original_size/1024:.1f}KB -> {webp_size/1024:.1f}KB (risparmio: {savings_percent:.1f}%)")

        # Ritorna il ContentFile con i dati WebP
        return ContentFile(webp_io.getvalue())

    except Exception as e:
        logger.error(f"Errore durante conversione WebP: {e}")
        return None


@receiver(pre_save, sender=Articolo)
def convert_foto_upload_to_webp(sender, instance, **kwargs):
    """
    Converte automaticamente le immagini caricate in WebP prima del salvataggio
    """
    # Verifica se c'è un'immagine caricata
    if not instance.foto_upload:
        return

    # Controlla se è un nuovo upload o se l'immagine è cambiata
    if instance.pk:
        try:
            old_instance = Articolo.objects.get(pk=instance.pk)
            # Se l'immagine non è cambiata, salta la conversione
            if old_instance.foto_upload == instance.foto_upload:
                return
        except Articolo.DoesNotExist:
            pass

    # Converti/normalizza PNG, JPG, JPEG e WebP.
    file_ext = Path(instance.foto_upload.name).suffix.lower()
    if file_ext not in ['.png', '.jpg', '.jpeg', '.webp']:
        logger.debug(f"Formato non supportato per conversione WebP: {file_ext}")
        return

    target_name = f"{instance.slug or Path(instance.foto_upload.name).stem}-original.webp"
    if file_ext == ".webp" and Path(instance.foto_upload.name).name == target_name:
        logger.debug(f"Immagine WebP gia' normalizzata: {instance.foto_upload.name}")
        return

    logger.info(f"Conversione/normalizzazione immagine caricata in WebP: {instance.foto_upload.name}")

    # Byte dell'originale, per conservarne la copia ad alta risoluzione (app video)
    try:
        instance.foto_upload.seek(0)
        original_bytes = instance.foto_upload.read()
    except Exception:
        original_bytes = None

    # Converti l'immagine
    webp_content = convert_uploaded_image_to_webp(instance.foto_upload)

    if webp_content:
        webp_name = target_name

        # Sostituisci il file con la versione WebP
        instance.foto_upload.save(webp_name, webp_content, save=False)
        logger.info(f"Immagine convertita e salvata come: {webp_name}")

        if original_bytes:
            try:
                from PIL import ImageOps
                from .image_variants import save_original_hd
                with Image.open(io.BytesIO(original_bytes)) as original:
                    save_original_hd(ImageOps.exif_transpose(original), instance.foto_upload.name)
            except Exception as e:
                logger.warning(f"Originale HD non conservato per {instance.foto_upload.name}: {e}")
    else:
        logger.warning(f"Impossibile convertire {instance.foto_upload.name} in WebP, mantengo originale")


@receiver(post_save, sender=Articolo)
def generate_responsive_images_on_save(sender, instance, created, update_fields=None, **kwargs):
    """
    Genera versioni responsive quando viene salvato un articolo approvato.
    Le bozze non devono materializzare immagini derivate: la foto principale puo'
    ancora cambiare prima dell'approvazione.
    """
    approval_state = None
    if created:
        approval_state = cache.get(f'article_approval_state_new_{id(instance)}')
    elif instance.pk:
        approval_state = cache.get(f'article_approval_state_{instance.pk}')

    if approval_state:
        was_approved = approval_state['was_approved']
        is_approved = approval_state['is_approved']
        image_changed = approval_state.get('image_changed', False)
    else:
        was_approved = False
        is_approved = instance.approvato
        image_changed = created or update_fields is None or bool({"foto", "foto_upload"} & set(update_fields or []))

    if update_fields and set(update_fields).issubset({"foto_valida", "image_16x9", "image_4x3", "image_1x1"}):
        return

    if not is_approved:
        populated_variant_fields = [
            field_name
            for field_name in ("image_16x9", "image_4x3", "image_1x1")
            if getattr(instance, field_name)
        ]
        if populated_variant_fields and instance.pk:
            type(instance).objects.filter(pk=instance.pk).update(
                image_16x9="",
                image_4x3="",
                image_1x1="",
            )
            instance.image_16x9 = ""
            instance.image_4x3 = ""
            instance.image_1x1 = ""
            logger.info("Varianti immagine rimosse da articolo non approvato %s", instance.pk)
        if image_changed:
            def validate_in_background():
                fresh_instance = Articolo.objects.get(pk=instance.pk)
                validate_articolo_images(fresh_instance)

            thread = threading.Thread(target=validate_in_background, name=f"ValidateArticleImages-{instance.pk}")
            thread.daemon = True
            thread.start()
        return

    approval_started = (not was_approved and is_approved) or (created and is_approved)
    if approval_started:
        return
    should_prepare_images = image_changed or not has_all_article_image_variants(instance)
    if not should_prepare_images:
        return

    def prepare_in_background():
        fresh_instance = Articolo.objects.get(pk=instance.pk)
        validate_articolo_images(fresh_instance)
        image_changed_in_thread = image_changed
        try:
            if fresh_instance.approvato:
                variant_fields = ensure_article_image_variants(fresh_instance, force=image_changed_in_thread)
                if variant_fields:
                    logger.info(f"Generate {len(variant_fields)} varianti NewsArticle per {fresh_instance.titolo}")
        except ArticleImageVariantError as e:
            logger.warning(f"Immagine articolo non processabile per varianti NewsArticle ({fresh_instance.titolo}): {e}")
        except Exception as e:
            logger.error(f"Errore generazione varianti NewsArticle per {fresh_instance.titolo}: {e}", exc_info=True)

        generate_responsive_images_for_article(fresh_instance)

    thread = threading.Thread(target=prepare_in_background, name=f"PrepareArticleImages-{instance.pk}")
    thread.daemon = True
    thread.start()


def generate_responsive_images_for_article(instance):
    from django.conf import settings

    image_path = None

    # PrioritÃ  1: foto_upload (upload manuale)
    if instance.foto_upload:
        image_path = instance.foto_upload.path
    # PrioritÃ  2: foto che punta a /media/images/ (scaricata dai monitor)
    elif instance.foto and instance.foto.startswith('/media/images/'):
        # Converti URL relativo in path assoluto
        relative_path = instance.foto.replace('/media/', '')
        image_path = str(Path(settings.MEDIA_ROOT) / relative_path)

    # Se non c'Ã¨ immagine locale, esci
    if not image_path:
        return

    # Verifica che il file esista
    if not Path(image_path).exists():
        logger.warning(f"Immagine non trovata per generazione responsive: {image_path}")
        return

    try:
        logger.info(f"Generazione versioni responsive per: {image_path}")
        created_files = generate_responsive_versions(image_path, widths=[400, 600, 800], quality=65)
        if created_files:
            logger.info(f"Generate {len(created_files)} versioni responsive per {instance.titolo}")
        else:
            logger.warning(f"Nessuna versione responsive creata per: {instance.titolo} (possibile immagine troppo piccola o versioni giÃ  esistenti)")
    except Exception as e:
        logger.error(f"Errore generazione responsive in background per {instance.titolo}: {e}", exc_info=True)


def ensure_publication_images_ready(instance):
    """Genera immagine locale e varianti articolo prima di social e indicizzazione."""
    try:
        validate_articolo_images(instance)
        created = ensure_article_image_variants(instance)
        if created:
            logger.info(
                "Varianti NewsArticle pronte prima della pubblicazione per %s: %s",
                instance.titolo,
                ", ".join(created),
            )

        # Versioni 400/600/800w per lo srcset di homepage e articolo: senza, ai telefoni
        # arriva l'originale (LCP lento). Prima si generavano solo a un salvataggio successivo.
        def responsive_in_background(pk=instance.pk):
            try:
                generate_responsive_images_for_article(Articolo.objects.get(pk=pk))
            finally:
                close_old_connections()

        threading.Thread(target=responsive_in_background, name=f"ResponsiveImages-{instance.pk}", daemon=True).start()
        return created
    except ArticleImageVariantError as e:
        logger.warning(
            "Immagine articolo non processabile prima della pubblicazione (%s): %s",
            instance.titolo,
            e,
        )
    except Exception as e:
        logger.error(
            "Errore generazione varianti prima della pubblicazione per %s: %s",
            instance.titolo,
            e,
            exc_info=True,
        )
    return {}


def invalidate_rss_feeds():
    """
    Invalida la cache dei feed RSS per forzare l'aggiornamento immediato
    """
    try:
        # Django syndication framework usa cache interno per i feed
        # Invalidiamo le chiavi di cache comuni per i feed RSS
        cache_keys_to_invalidate = [
            'syndication:rss-feed',
            'syndication:atom-feed', 
            'syndication:recenti-feed',
            'feeds:ArticoliFeedRSS',
            'feeds:ArticoliFeedAtom',
            'feeds:ArticoliRecentiFeed',
        ]
        
        for key in cache_keys_to_invalidate:
            cache.delete(key)
        
        # Invalida anche eventuali cache con timestamp
        from datetime import datetime
        today = datetime.now().strftime('%Y%m%d')
        cache.delete(f'rss_feed_{today}')
        cache.delete(f'rss_recenti_{today}')
        
        logger.info("Cache dei feed RSS invalidata per aggiornamento immediato")
        
    except Exception as e:
        logger.error(f"Errore nell'invalidazione cache RSS: {e}")


@receiver(pre_save, sender=Articolo)
def track_approval_change(sender, instance, **kwargs):
    """Traccia i cambiamenti dello stato di approvazione prima del salvataggio"""
    if instance.pk:
        try:
            # Ottieni lo stato precedente dall'oggetto esistente
            old_instance = Articolo.objects.get(pk=instance.pk)
            # Salva lo stato precedente in cache per il post_save
            old_upload = getattr(old_instance.foto_upload, 'name', '') or ''
            new_upload = getattr(instance.foto_upload, 'name', '') or ''
            cache.set(f'article_approval_state_{instance.pk}', {
                'was_approved': old_instance.approvato,
                'is_approved': instance.approvato,
                'image_changed': (old_instance.foto or '') != (instance.foto or '') or old_upload != new_upload,
            }, 60)  # Cache per 1 minuto

            # Per pubbliredazionali, traccia anche il payment_status
            if instance.is_pubbliredazionale:
                cache.set(f'pubbliredazionale_payment_state_{instance.pk}', {
                    'was_paid': old_instance.payment_status == 'completed',
                    'is_paid': instance.payment_status == 'completed',
                }, 60)
        except Articolo.DoesNotExist:
            # Caso edge: pk esiste ma oggetto non trovato
            cache.set(f'article_approval_state_{instance.pk}', {
                'was_approved': False,
                'is_approved': instance.approvato,
                'image_changed': False,
            }, 60)
    else:
        # Nuovo articolo (pk è None) - usa l'id dell'oggetto Python temporaneamente
        cache.set(f'article_approval_state_new_{id(instance)}', {
            'was_approved': False,
            'is_approved': instance.approvato,
            'image_changed': False,
        }, 60)


@receiver(post_save, sender=Articolo)
def article_created_notification(sender, instance, created, **kwargs):
    """
    Invia notifica email quando viene creato un nuovo articolo non approvato
    ESCLUSI i pubbliredazionali (che hanno il proprio flusso di notifica al pagamento)
    """
    # Skip pubbliredazionali - hanno il loro flusso di notifica
    if instance.is_pubbliredazionale:
        return

    if created and not instance.approvato:
        logger.info(f"Nuovo articolo creato (ID: {instance.id}) - Invio notifica email")

        # Invia email di notifica in modo asincrono per non bloccare il salvataggio
        try:
            success = send_article_approval_notification(instance)
            if success:
                logger.info(f"Notifica email inviata per articolo ID {instance.id}")
            else:
                logger.warning(f"Impossibile inviare notifica email per articolo ID {instance.id}")
        except Exception as e:
            logger.error(f"Errore nell'invio notifica per articolo ID {instance.id}: {e}")


def _localizza_background(instance):
    """Localizza l'articolo in un thread: AI e Nominatim chiedono qualche secondo e
    l'approvazione dall'admin non deve aspettarli. Un luogo inserito a mano non si tocca."""
    if instance.luogo_origine == 'manuale':
        return
    import threading

    def esegui(pk=instance.pk):
        from django.db import connection
        try:
            from .localizzazione import localizza
            articolo = Articolo.objects.filter(pk=pk).first()
            if articolo:
                origine = localizza(articolo)
                logger.info("Articolo %s localizzato (%s): %s %s", pk, origine, articolo.comune, articolo.luogo_nome)
        except Exception as e:
            logger.error("Localizzazione articolo %s fallita: %s", pk, e)
        finally:
            connection.close()

    threading.Thread(target=esegui, name=f"Localizza-{instance.pk}", daemon=True).start()


@receiver(post_save, sender=Articolo)
def handle_article_approval(sender, instance, created, **kwargs):
    """
    Gestisce la condivisione automatica quando un articolo viene approvato
    E invia email al cliente se è un pubbliredazionale
    """
    # Recupera lo stato di approvazione dalla cache
    approval_state = cache.get(f'article_approval_state_{instance.pk}')

    # Per articoli nuovi, controlla anche la cache temporanea
    if not approval_state and created:
        approval_state = cache.get(f'article_approval_state_new_{id(instance)}')
        if approval_state:
            cache.delete(f'article_approval_state_new_{id(instance)}')

    if not approval_state:
        # Se non c'è cache, assumiamo sia un nuovo articolo
        was_approved = False
        is_approved = instance.approvato
    else:
        was_approved = approval_state['was_approved']
        is_approved = approval_state['is_approved']
        # Pulizia cache
        if instance.pk:
            cache.delete(f'article_approval_state_{instance.pk}')

    # Condividi se:
    # 1. L'articolo è passato da non approvato ad approvato (approvazione manuale)
    # 2. L'articolo è nuovo e già approvato (auto-approvazione)
    # 3. Per pubbliredazionali: condividi SOLO se anche pagato (payment_status='completed')
    if (not was_approved and is_approved) or (created and is_approved):
        # Luogo (comune, posto, coordinate) appena approvato, anche se programmato per il futuro
        _localizza_background(instance)

        if instance.data_pubblicazione and instance.data_pubblicazione > timezone.now():
            logger.info(
                "Articolo '%s' approvato ma programmato per il futuro. Pubblicazione rimandata.",
                instance.titolo,
            )
            return

        # Per pubbliredazionali, verifica anche che siano pagati
        if instance.is_pubbliredazionale:
            if instance.payment_status != 'completed':
                logger.info(f"Pubbliredazionale '{instance.titolo}' approvato ma non ancora pagato. Condivisione rimandata al pagamento.")
                # Invia email al cliente per approvazione (ma non condivide)
                from .email_notifications import send_pubbliredazionale_approved_notification
                try:
                    send_pubbliredazionale_approved_notification(instance)
                except Exception as e:
                    logger.error(f"Errore invio email approvazione pubbliredazionale ID {instance.id}: {e}")
                return  # NON condividere ancora
            else:
                logger.info(f"Pubbliredazionale '{instance.titolo}' approvato E pagato. Procedo con condivisione.")

        logger.info(f"Articolo '{instance.titolo}' appena approvato, aggiorno feed RSS e avvio condivisione automatica")

        # I link interni sono già stati aggiunti durante la generazione (polish_article)
        # Non è necessario riaggiungerli qui

        ensure_publication_images_ready(instance)

        # Invalida immediatamente la cache RSS per IFTTT (veloce, sincrono)
        invalidate_rss_feeds()
        # Invalida cache homepage (tutte le varianti categoria)
        cache.clear()

        # Condivisione automatica in background thread per evitare timeout
        # Instagram con retry può impiegare fino a 90 secondi
        import threading
        thread = threading.Thread(
            target=_share_article_background,
            args=(instance.id, instance.titolo),
            name=f"ShareArticle-{instance.id}"
        )
        thread.daemon = True  # Thread termina quando il main process termina
        thread.start()

        logger.info(f"Condivisione social avviata in background per: {instance.titolo}")

        # Notifica motori di ricerca dell'articolo pubblicato (già in background)
        _notify_search_engines_background(instance)

        logger.info(f"Feed RSS aggiornato per articolo: {instance.titolo}")


@receiver(post_save, sender=Articolo)
def handle_pubbliredazionale_payment(sender, instance, created, **kwargs):
    """
    Gestisce la condivisione automatica quando un pubbliredazionale viene pagato.
    Se il pubbliredazionale è già approvato E il pagamento è appena stato completato,
    triggera la condivisione social.
    """
    if not instance.is_pubbliredazionale:
        return

    # Recupera lo stato del pagamento dalla cache
    payment_state = cache.get(f'pubbliredazionale_payment_state_{instance.pk}')

    if not payment_state:
        return  # Nessun cambiamento di payment_status

    was_paid = payment_state['was_paid']
    is_paid = payment_state['is_paid']

    # Pulizia cache
    cache.delete(f'pubbliredazionale_payment_state_{instance.pk}')

    # Condividi se:
    # 1. Il pagamento è passato da non completato a completato
    # 2. L'articolo è già approvato (approvato=True)
    if not was_paid and is_paid:
        if instance.approvato:
            logger.info(f"Pubbliredazionale '{instance.titolo}' pagato e già approvato. Avvio condivisione automatica.")

            # I link interni sono già stati aggiunti durante la generazione
            ensure_publication_images_ready(instance)

            # Invalida cache RSS
            invalidate_rss_feeds()

            # Condivisione automatica in background
            import threading
            thread = threading.Thread(
                target=_share_article_background,
                args=(instance.id, instance.titolo),
                name=f"SharePubbliredazionale-{instance.id}"
            )
            thread.daemon = True
            thread.start()

            logger.info(f"Condivisione social avviata per pubbliredazionale pagato: {instance.titolo}")

            # Notifica motori di ricerca
            _notify_search_engines_background(instance)

            logger.info(f"Feed RSS aggiornato per pubbliredazionale: {instance.titolo}")
        else:
            logger.info(f"Pubbliredazionale '{instance.titolo}' pagato ma non ancora approvato. Condivisione rimandata all'approvazione.")


def _notify_search_engines_background(instance):
    """
    Notifica i motori di ricerca (Google, Bing, Yandex) della pubblicazione dell'articolo.
    Eseguito in background per non bloccare il salvataggio.
    """
    if instance.escluso_da_google:
        logger.info(f"[SIGNAL] Nessuna notifica indicizzazione (noindex): {instance.titolo}")
        return
    logger.warning(f"[SIGNAL] Avvio notifica indicizzazione per: {instance.titolo}")

    def _notify():
        try:
            from django.conf import settings
            import sys
            article_url = f"{settings.SITE_URL}/articolo/{instance.slug}/"

            logger.warning(f"[SIGNAL] Chiamata API per: {article_url}")
            sys.stdout.flush()

            results = notifier.notify_article_published(article_url)

            # Log risultati con WARNING per visibilità
            if results['indexnow']['success']:
                logger.warning(f"[SIGNAL INDEXING] IndexNow OK: {instance.titolo}")
            else:
                logger.warning(f"[SIGNAL INDEXING] IndexNow FAIL: {instance.titolo} - {results['indexnow']['message'][:100]}")

            if results['google']['success']:
                logger.warning(f"[SIGNAL INDEXING] Google OK: {instance.titolo}")
            else:
                logger.warning(f"[SIGNAL INDEXING] Google FAIL: {instance.titolo} - {results['google']['message'][:100]}")

            sys.stdout.flush()

        except Exception as e:
            logger.error(f"[SIGNAL] Errore notifica motori ricerca: {instance.titolo} - {e}")
            import traceback
            logger.error(traceback.format_exc())
            sys.stdout.flush()

    # Avvia thread
    thread = threading.Thread(target=_notify)
    thread.daemon = True
    thread.start()


def _share_article_background(article_id, article_title):
    """
    Esegue la condivisione sui social in background thread.
    Utilizzato per evitare timeout HTTP quando Instagram impiega molto tempo (retry con delay fino a 90s).

    Args:
        article_id: ID dell'articolo da condividere
        article_title: Titolo dell'articolo (per logging)
    """
    try:
        # Piccolo ritardo per evitare race conditions con la transazione di approvazione
        import time
        time.sleep(1)

        # Lock distribuito per evitare che più worker Gunicorn eseguano la condivisione contemporaneamente
        from django.core.cache import cache
        from .models import SocialPublicationLog
        lock_key = f'share_article_lock_{article_id}'
        # 15 minuti: con il video (2-3 minuti di lavorazione) la condivisione completa supera i 3
        # minuti di prima. Il lucchetto si toglie comunque a fine condivisione.
        lock_timeout = 900

        # Tenta di acquisire il lock (atomic operation)
        if not cache.add(lock_key, 'locked', lock_timeout):
            logger.info(f"[Background Thread] Condivisione già in corso per articolo {article_id} (altro worker), skip")
            return

        try:
            logger.info(f"[Background Thread] Lock acquisito, inizio condivisione social per: {article_title}")

            # Ricarica l'articolo dal database per sicurezza
            from .models import Articolo
            from .social_sharing import social_manager

            articolo = Articolo.objects.get(pk=article_id)

            # La localizzazione parte insieme a questa condivisione e impiega qualche secondo
            # (AI + coordinate): senza attenderla il primo post usciva con il comune vecchio o
            # vuoto. Al massimo 20 secondi, poi si pubblica con quello che c'e'.
            if articolo.luogo_origine != 'manuale':
                from datetime import timedelta
                partenza = timezone.now() - timedelta(seconds=30)
                for _ in range(20):
                    aggiornato = Articolo.objects.filter(pk=article_id).values_list('luogo_aggiornato', flat=True).first()
                    if aggiornato and aggiornato >= partenza:
                        break
                    time.sleep(1)
                articolo = Articolo.objects.get(pk=article_id)

            # Verifica che sia ancora approvato (doppio controllo)
            if not articolo.approvato:
                logger.warning(f"[Background Thread] Articolo '{article_title}' non più approvato, annullo condivisione")
                return

            # Per pubbliredazionali, verifica anche che siano pagati
            if articolo.is_pubbliredazionale and articolo.payment_status != 'completed':
                logger.warning(f"[Background Thread] Pubbliredazionale '{article_title}' non ancora pagato, annullo condivisione")
                return

            # Doppio controllo: verifica se è già stato condiviso su TUTTE le piattaforme
            # Questo previene duplicati anche se il lock scade prematuramente.
            # facebook_story e instagram richiedono foto: ignorati se manca.
            platforms = ['telegram', 'facebook', 'facebook_story', 'instagram',
                         'instagram_story', 'instagram_reel']
            requires_photo = {'facebook_story', 'instagram', 'instagram_story', 'instagram_reel'}
            # il Reel Facebook conta solo se e' acceso (FACEBOOK_REEL_ENABLED)
            if social_manager.platforms.get('facebook_reel', {}).get('enabled'):
                platforms.append('facebook_reel')
                requires_photo.add('facebook_reel')
            already_shared_all = all(
                SocialPublicationLog.objects.filter(
                    articolo=articolo,
                    platform=platform,
                    success=True
                ).exists()
                for platform in platforms if articolo.has_shareable_image or platform not in requires_photo
            )

            if already_shared_all:
                logger.info(f"[Background Thread] Articolo '{article_title}' già condiviso su tutte le piattaforme, skip completo")
                return

            # Esegui la condivisione (con retry automatico Instagram e protezione duplicati interna)
            results = social_manager.share_article_on_approval(articolo)
        finally:
            # Rilascia il lock
            cache.delete(lock_key)
            logger.info(f"[Background Thread] Lock rilasciato per articolo {article_id}")

        # Log dei risultati
        successful_platforms = [platform for platform, success in results.items() if success]
        failed_platforms = [platform for platform, success in results.items() if not success]

        success_count = len(successful_platforms)
        total_count = len(results)

        if success_count == total_count:
            logger.info(f"[Background Thread] ✓ Condivisione completata: {success_count}/{total_count} piattaforme per '{article_title}'")
            logger.info(f"[Background Thread] Piattaforme: {', '.join(successful_platforms)}")
        elif success_count > 0:
            logger.warning(f"[Background Thread] ⚠ Condivisione parziale: {success_count}/{total_count} piattaforme per '{article_title}'")
            logger.info(f"[Background Thread] Successo: {', '.join(successful_platforms)}")
            logger.warning(f"[Background Thread] Fallito: {', '.join(failed_platforms)}")
        else:
            logger.error(f"[Background Thread] ✗ Condivisione fallita su tutte le piattaforme per '{article_title}'")
            logger.error(f"[Background Thread] Piattaforme fallite: {', '.join(failed_platforms)}")

    except Articolo.DoesNotExist:
        logger.error(f"[Background Thread] Articolo ID {article_id} non trovato durante condivisione")
    except Exception as e:
        logger.error(f"[Background Thread] Errore durante condivisione per '{article_title}': {str(e)}")
        import traceback
        logger.error(f"[Background Thread] Traceback: {traceback.format_exc()}")

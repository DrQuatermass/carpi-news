import logging
import re
import requests
import time
import unicodedata
from typing import Dict, Optional
from django.conf import settings
from django.core.cache import cache
from PIL import Image
from io import BytesIO


logger = logging.getLogger(__name__)

MAX_HASHTAG_INSTAGRAM = 5


# Stato di attesa (inizio di SocialPublicationLog.error_message) di Storia e Reel Facebook
# rimandati rispetto al post con il link
REEL_RIMANDATO = "Rimandato"
REEL_RIMANDATI_ULTIMA_USCITA = "reel_rimandati_ultima_uscita"  # cache: quando e' uscito l'ultimo


class SocialMediaManager:
    """Gestisce la condivisione automatica sui social media - Telegram, Facebook e Instagram

    Twitter è ora gestito automaticamente via RSS + IFTTT
    """

    def __init__(self):
        # Telegram, Facebook e Instagram - Twitter gestito via RSS + IFTTT
        self.platforms = {
            'telegram': {
                'name': 'Telegram',
                'enabled': getattr(settings, 'TELEGRAM_AUTO_SHARE', False),
                'bot_token': getattr(settings, 'TELEGRAM_BOT_TOKEN', None),
                'chat_id': getattr(settings, 'TELEGRAM_CHAT_ID', None),
            },
            'facebook': {
                'name': 'Facebook',
                'enabled': getattr(settings, 'FACEBOOK_AUTO_SHARE', False),
                'page_id': getattr(settings, 'FACEBOOK_PAGE_ID', None),
                'access_token': getattr(settings, 'FACEBOOK_ACCESS_TOKEN', None),
            },
            'facebook_story': {
                'name': 'Facebook Story',
                # Riusa il video verticale, ma pubblica una Storia.
                'enabled': (
                    getattr(settings, 'FACEBOOK_AUTO_SHARE', False)
                    and getattr(settings, 'FACEBOOK_STORY_ENABLED', False)
                ),
                'page_id': getattr(settings, 'FACEBOOK_PAGE_ID', None),
                'access_token': getattr(settings, 'FACEBOOK_ACCESS_TOKEN', None),
            },
            'facebook_reel': {
                'name': 'Facebook Reel',
                'enabled': (
                    getattr(settings, 'FACEBOOK_AUTO_SHARE', False)
                    and getattr(settings, 'FACEBOOK_REEL_ENABLED', False)
                ),
                'page_id': getattr(settings, 'FACEBOOK_PAGE_ID', None),
                'access_token': getattr(settings, 'FACEBOOK_ACCESS_TOKEN', None),
            },
            'instagram': {
                'name': 'Instagram',
                'enabled': getattr(settings, 'INSTAGRAM_AUTO_SHARE', False),
                'account_id': getattr(settings, 'INSTAGRAM_ACCOUNT_ID', None),
                'access_token': getattr(settings, 'FACEBOOK_ACCESS_TOKEN', None),  # Usa stesso token di Facebook
            },
            'instagram_story': {
                'name': 'Instagram Story',
                # Storia richiede sia INSTAGRAM_AUTO_SHARE che INSTAGRAM_STORY_ENABLED
                'enabled': (
                    getattr(settings, 'INSTAGRAM_AUTO_SHARE', False)
                    and getattr(settings, 'INSTAGRAM_STORY_ENABLED', False)
                ),
                'account_id': getattr(settings, 'INSTAGRAM_ACCOUNT_ID', None),
                'access_token': getattr(settings, 'FACEBOOK_ACCESS_TOKEN', None),
            },
            'instagram_reel': {
                'name': 'Instagram Reel',
                'enabled': (
                    getattr(settings, 'INSTAGRAM_AUTO_SHARE', False)
                    and getattr(settings, 'INSTAGRAM_REEL_ENABLED', False)
                ),
                'account_id': getattr(settings, 'INSTAGRAM_ACCOUNT_ID', None),
                'access_token': getattr(settings, 'FACEBOOK_ACCESS_TOKEN', None),
            },
            'threads': {
                'name': 'Threads',
                'enabled': getattr(settings, 'THREADS_AUTO_SHARE', False),
                'access_token': getattr(settings, 'THREADS_ACCESS_TOKEN', None),
            },
        }

    def _normalize_url(self, url: str) -> str:
        """
        Normalizza URL rimuovendo doppi slash e altri problemi comuni

        Args:
            url: URL da normalizzare

        Returns:
            URL normalizzato
        """
        if not url:
            return url

        # Separa protocollo dal resto
        if '://' in url:
            protocol, rest = url.split('://', 1)
            # Rimuovi doppi slash dal path (ma non dal protocollo)
            while '//' in rest:
                rest = rest.replace('//', '/')
            url = f"{protocol}://{rest}"

        return url

    def _get_article_url(self, articolo) -> str:
        """URL canonico dell'articolo."""
        return f"https://ombradelportico.it/articolo/{articolo.slug}/"

    def _get_social_article_url(self, articolo) -> str:
        """URL usato dai social per forzare metadata da articolo, non da evento."""
        return f"{self._get_article_url(articolo)}?social_share=1"

    def _get_absolute_image_url(self, foto_field: str) -> Optional[str]:
        """
        Converte il campo foto in URL assoluto utilizzabile dalle API social

        Args:
            foto_field: Il contenuto del campo foto dell'articolo

        Returns:
            URL assoluto dell'immagine normalizzato o None se non valido
        """
        if not foto_field:
            return None

        # Se è già un URL assoluto, normalizzalo e ritornalo
        if foto_field.startswith('http://') or foto_field.startswith('https://'):
            return self._normalize_url(foto_field)

        # Se è un percorso relativo (es. /media/images/downloaded/...)
        if foto_field.startswith('/media/'):
            url = f"https://ombradelportico.it{foto_field}"
            return self._normalize_url(url)

        # Se non inizia con /, aggiungi il prefisso completo
        if not foto_field.startswith('/'):
            url = f"https://ombradelportico.it/media/{foto_field}"
            return self._normalize_url(url)

        # Path statico locale servito dal sito
        if foto_field.startswith('/static/'):
            return self._normalize_url(f"https://ombradelportico.it{foto_field}")

        # Fallback: aggiungi il dominio
        url = f"https://ombradelportico.it{foto_field}"
        return self._normalize_url(url)

    def _get_article_image_url(self, articolo) -> Optional[str]:
        """URL assoluto immagine articolo (priorità: foto_upload, poi campo foto)."""
        try:
            social_url = articolo.get_social_image_url()
            if social_url:
                return self._normalize_url(social_url)
        except Exception as exc:
            logger.warning("Impossibile ottenere immagine social ottimizzata per %s: %s", articolo.pk, exc)

        site_url = getattr(settings, 'SITE_URL', 'https://ombradelportico.it')
        if getattr(articolo, 'foto_upload', None):
            try:
                if articolo.foto_upload.name:
                    return self._normalize_url(f"{site_url}{articolo.foto_upload.url}")
            except (ValueError, AttributeError):
                pass
        if articolo.foto:
            return self._get_absolute_image_url(str(articolo.foto).strip())
        return None

    def _get_article_original_image_url(self, articolo) -> Optional[str]:
        """URL assoluto della foto originale dell'articolo (caricata o scaricata), non ritagliata."""
        site_url = getattr(settings, 'SITE_URL', 'https://ombradelportico.it')
        if getattr(articolo, 'foto_upload', None):
            try:
                if articolo.foto_upload.name:
                    return self._normalize_url(f"{site_url}{articolo.foto_upload.url}")
            except (ValueError, AttributeError):
                pass
        if articolo.foto and str(articolo.foto).strip():
            return self._get_absolute_image_url(str(articolo.foto).strip())
        return None

    def _log_enabled_platforms(self) -> None:
        enabled = [name for name, cfg in self.platforms.items() if cfg.get('enabled')]
        logger.info(
            "Piattaforme social abilitate: %s",
            ', '.join(enabled) if enabled else 'nessuna',
        )

    def _log_skipped_publication(self, articolo, platform: str, reason: str) -> None:
        """Registra in admin un tentativo saltato (piattaforma disabilitata o senza foto)."""
        from .models import SocialPublicationLog

        SocialPublicationLog.objects.update_or_create(
            articolo=articolo,
            platform=platform,
            defaults={
                'success': False,
                'error_message': reason[:1000],
            },
        )

    def _tracking_link(self, articolo, platform: str, medium: str):
        """Restituisce (short_url, ShortLink) per salvare il tracking nel log."""
        try:
            from .share_links import build_short_share_url, get_or_create_short_link

            short_link = get_or_create_short_link(articolo, platform, medium)
            return build_short_share_url(articolo, platform, medium), short_link
        except Exception as e:
            logger.warning(f"Tracking link non generato per {platform}/{medium}: {e}")
            return "", None

    def _prepare_publication_slot(self, articolo, platform: str) -> tuple[bool, bool]:
        """
        Gestisce lock/duplicati per una piattaforma.

        Returns:
            (should_share, already_published_successfully)
        """
        from .models import SocialPublicationLog
        from django.db import transaction
        from django.utils import timezone
        from datetime import timedelta

        with transaction.atomic():
            if SocialPublicationLog.objects.select_for_update().filter(
                articolo=articolo,
                platform=platform,
                success=True,
            ).exists():
                return False, True

            log_entry = (
                SocialPublicationLog.objects.select_for_update()
                .filter(articolo=articolo, platform=platform)
                .first()
            )

            if log_entry and (log_entry.error_message or '').startswith(REEL_RIMANDATO):
                # Reel o Storia Facebook in attesa della loro ora: li fa uscire pubblica_reel_rimandati
                return False, False

            if log_entry and log_entry.error_message == 'In progress...':
                stale_after = timezone.now() - timedelta(minutes=15)
                last_touch = log_entry.updated_at or log_entry.published_at
                if last_touch and last_touch > stale_after:
                    logger.info(f"{platform}: pubblicazione in corso da altro worker, skip")
                    return False, False
                logger.warning(
                    f"{platform}: slot 'In progress...' obsoleto per articolo {articolo.id}, ritento"
                )

            if log_entry:
                log_entry.success = False
                log_entry.error_message = 'In progress...'
                log_entry.save(update_fields=['success', 'error_message', 'updated_at'])
            else:
                SocialPublicationLog.objects.create(
                    articolo=articolo,
                    platform=platform,
                    success=False,
                    error_message='In progress...',
                )

        return True, False

    @staticmethod
    def uscita_reel_rimandato(creato, ore: float):
        """Quando escono Storia e Reel Facebook di un articolo approvato a `creato`: `ore` dopo,
        ma mai tra le 22 e le 7 (si va alle 7 del mattino)."""
        from django.utils import timezone
        from datetime import timedelta

        uscita = timezone.localtime(creato + timedelta(hours=ore))
        if uscita.hour >= 22:
            uscita = (uscita + timedelta(days=1)).replace(hour=7, minute=0, second=0, microsecond=0)
        elif uscita.hour < 7:
            uscita = uscita.replace(hour=7, minute=0, second=0, microsecond=0)
        return uscita

    def _rimanda_reel_facebook(self, articolo, platform: str) -> bool:
        """Dal 26/11/2026 Storia e Reel Facebook non escono piu' insieme al post con il link
        ma FACEBOOK_REEL_RITARDO_ORE dopo (default 3; 0 = insieme, come prima): tre contenuti
        in tre minuti si dividevano lo stesso pubblico. Qui si segna solo l'attesa; li pubblica
        `pubblica_reel_rimandati` dal cron. True se la pubblicazione e' rimandata."""
        from .models import SocialPublicationLog
        from django.db import transaction
        from django.utils import timezone

        ore = float(getattr(settings, 'FACEBOOK_REEL_RITARDO_ORE', 3) or 0)
        if ore <= 0:
            return False
        with transaction.atomic():
            log = (SocialPublicationLog.objects.select_for_update()
                   .filter(articolo=articolo, platform=platform).first())
            if log:
                # gia' in attesa: resta in attesa; gia' tentato o riuscito: flusso normale
                return (log.error_message or '').startswith(REEL_RIMANDATO)
            uscita = self.uscita_reel_rimandato(timezone.now(), ore)
            SocialPublicationLog.objects.create(
                articolo=articolo, platform=platform, success=False,
                error_message=f"{REEL_RIMANDATO}: esce il {uscita:%d/%m} alle {uscita:%H:%M}")
        logger.info(f"{platform}: rimandato alle {uscita:%H:%M} del {uscita:%d/%m} per '{articolo.titolo}'")
        return True

    def pubblica_reel_rimandati(self, adesso=None) -> int:
        """Fa uscire Storie e Reel Facebook rimandati la cui ora e' arrivata. Restituisce quanti
        ne ha pubblicati. Chiamato da `pubblica_programmati` (cron ogni 5 minuti)."""
        from .models import SocialPublicationLog
        from django.utils import timezone

        adesso = adesso or timezone.now()
        ore = float(getattr(settings, 'FACEBOOK_REEL_RITARDO_ORE', 3) or 0)
        in_attesa = (SocialPublicationLog.objects
                     .filter(platform__in=('facebook_story', 'facebook_reel'), success=False,
                             error_message__startswith=REEL_RIMANDATO, articolo__approvato=True)
                     .select_related('articolo').order_by('published_at', 'id'))
        # Dal 27/11/2026 un articolo alla volta, a FACEBOOK_REEL_DISTANZA_MINUTI dal precedente:
        # dieci articoli approvati insieme davano dieci reel in venti minuti, fermi a 6-17
        # visualizzazioni l'uno (quelli usciti da soli la stessa mattina: 76-177).
        distanza = float(getattr(settings, 'FACEBOOK_REEL_DISTANZA_MINUTI', 30) or 0)
        if distanza > 0:
            ultima = cache.get(REEL_RIMANDATI_ULTIMA_USCITA)
            if ultima and (adesso - ultima).total_seconds() < distanza * 60:
                return 0
            if not 7 <= timezone.localtime(adesso).hour < 22:
                return 0  # la coda puo' arrivare a sera: il resto esce dalle 7
        pubblicati = 0
        articolo_del_giro = None
        for log in in_attesa:
            if self.uscita_reel_rimandato(log.published_at, ore) > adesso:
                continue
            if distanza > 0:
                if articolo_del_giro is None:
                    articolo_del_giro = log.articolo_id
                    cache.set(REEL_RIMANDATI_ULTIMA_USCITA, adesso, 24 * 3600)
                elif log.articolo_id != articolo_del_giro:
                    continue
            # La riga si prende cambiandone lo stato: un secondo cron partito nel frattempo la salta
            presa = SocialPublicationLog.objects.filter(
                pk=log.pk, error_message__startswith=REEL_RIMANDATO,
            ).update(error_message='In progress...', updated_at=timezone.now(),
                     # da qui parte la finestra dei tentativi di recupero, se la pubblicazione fallisce
                     published_at=timezone.now())
            if not presa:
                continue
            articolo, platform = log.articolo, log.platform
            if not self.platforms[platform]['enabled'] or not articolo.has_shareable_image:
                self._finalize_publication(articolo, platform, False, "Disabilitato o senza immagine")
                continue
            if platform == 'facebook_story':
                success, error_msg = self._share_to_facebook_story(articolo)
                medium = 'story'
            else:
                success, error_msg = self._share_to_facebook_reel(articolo)
                medium = 'reel'
            shared_url, short_link = self._tracking_link(articolo, 'facebook', medium)
            self._finalize_publication(articolo, platform, success, None if success else error_msg,
                                       shared_url=shared_url, short_link=short_link)
            pubblicati += 1 if success else 0
        return pubblicati

    def _finalize_publication(
        self,
        articolo,
        platform: str,
        success: bool,
        error_message: Optional[str] = None,
        shared_url: str = "",
        short_link=None,
        instagram_media_id: str = "",
    ) -> None:
        from .models import SocialPublicationLog

        defaults = {
            'success': success,
            'error_message': None if success else (error_message or '')[:1000],
        }
        if shared_url:
            defaults['shared_url'] = shared_url
        if short_link is not None:
            defaults['short_link'] = short_link
        if instagram_media_id:
            defaults['instagram_media_id'] = instagram_media_id

        log, _created = SocialPublicationLog.objects.update_or_create(
            articolo=articolo,
            platform=platform,
            defaults=defaults,
        )
        if instagram_media_id:
            media_ids = list(log.instagram_media_ids or [])
            if instagram_media_id not in media_ids:
                media_ids.append(instagram_media_id)
                log.instagram_media_ids = media_ids[-50:]
                log.save(update_fields=['instagram_media_ids', 'updated_at'])
        if success and instagram_media_id and platform in ('instagram', 'instagram_reel'):
            # Collaboratori invitati su questo post: se ne leggera' l'esito (home/collaboratori_ig.py)
            from home.collaboratori_ig import registra_inviti
            registra_inviti(articolo, instagram_media_id)

    def _refresh_facebook_link_preview(self, article_url: str, access_token: str) -> None:
        """
        Chiede a Facebook di aggiornare la cache Open Graph prima del post.
        Non blocca la condivisione se fallisce: /feed userà comunque il link.
        """
        try:
            response = requests.post(
                "https://graph.facebook.com/v24.0/",
                data={
                    'id': article_url,
                    'scrape': 'true',
                    'access_token': access_token,
                },
                timeout=15,
            )
            if response.status_code == 200:
                logger.info(f"Facebook: cache Open Graph aggiornata per {article_url}")
            else:
                logger.warning(
                    f"Facebook: refresh Open Graph fallito {response.status_code} - {response.text[:500]}"
                )
        except Exception as e:
            logger.warning(f"Facebook: errore refresh Open Graph per {article_url}: {str(e)[:200]}")

    def _prepara_anteprima_gruppi(self, articolo, access_token: str) -> None:
        """Fa leggere a Facebook il link breve usato nei gruppi (crea il link se manca)."""
        try:
            from .gruppi_facebook import link_gruppi
            self._refresh_facebook_link_preview(link_gruppi(articolo), access_token)
        except Exception as e:
            logger.warning(f"Facebook: anteprima del link dei gruppi non preparata: {str(e)[:200]}")

    def _validate_image_url(self, image_url: str, timeout: int = 10) -> bool:
        """
        Valida che un URL immagine sia accessibile e contenga un'immagine valida

        Args:
            image_url: URL dell'immagine da validare
            timeout: Timeout in secondi per la richiesta HEAD

        Returns:
            True se l'immagine è accessibile e valida, False altrimenti
        """
        try:
            logger.info(f"Validazione immagine: {image_url}")

            headers = {
                'User-Agent': 'Mozilla/5.0 (compatible; OmbraDelPortico/1.0; +https://ombradelportico.it)',
                'Accept': 'image/*',
            }

            response = requests.head(image_url, timeout=timeout, headers=headers, allow_redirects=True)

            if response.status_code == 200:
                content_type = response.headers.get('Content-Type', '').lower()
                if 'image' in content_type:
                    logger.info(f"Immagine valida: {content_type}")
                    return True
                else:
                    logger.warning(f"URL non è un'immagine: Content-Type={content_type}")
                    return False
            else:
                logger.warning(f"Immagine non accessibile: HTTP {response.status_code}")
                return False

        except requests.exceptions.Timeout:
            logger.error(f"Timeout validazione immagine ({timeout}s): {image_url}")
            return False
        except requests.exceptions.RequestException as e:
            logger.error(f"Errore validazione immagine: {str(e)[:200]}")
            return False
        except Exception as e:
            logger.error(f"Errore imprevisto validazione: {str(e)[:200]}")
            return False

    def _cleanup_instagram_local_file(self, articolo_slug: str) -> None:
        """
        Rimuove il template Instagram locale dopo pubblicazione riuscita.
        Una volta che Meta ha scaricato l'immagine dall'URL e l'ha pubblicata,
        il file in MEDIA_ROOT/images/instagram_temp/<slug>_ig.jpg non e' piu'
        necessario (Instagram serve il post dalla propria CDN). Non blocca
        nulla se il file e' gia' assente o non eliminabile.
        """
        import os
        from pathlib import Path
        try:
            cartella = Path(settings.MEDIA_ROOT) / "images" / "instagram_temp"
            # la foto singola e le schede del carosello (<slug>_ig_c1.jpg, ...)
            for local_path in [cartella / f"{articolo_slug}_ig.jpg", *cartella.glob(f"{articolo_slug}_ig_c[0-9].jpg")]:
                if local_path.exists():
                    size_kb = local_path.stat().st_size // 1024
                    local_path.unlink()
                    logger.info(f"Instagram: file locale rimosso {local_path.name} ({size_kb} KB liberati)")
        except OSError as e:
            logger.warning(f"Instagram: cleanup file locale fallito per {articolo_slug}: {e}")

    def _scarica_foto_instagram(self, image_url: str) -> Optional[bytes]:
        """Scarica la foto dell'articolo (tre tentativi). None se non si riesce."""
        # 1) Scarica l'immagine sorgente con retry esponenziale
        max_retries = 3
        response = None
        for attempt in range(max_retries):
            try:
                headers = {
                    'User-Agent': 'Mozilla/5.0 (compatible; OmbraDelPortico/1.0; +https://ombradelportico.it)',
                    'Accept': 'image/webp,image/jpeg,image/png,image/*,*/*',
                    'Accept-Encoding': 'gzip, deflate',
                }
                logger.info(f"Instagram: download immagine (tentativo {attempt + 1}/{max_retries}): {image_url}")
                resp = requests.get(image_url, timeout=30, headers=headers)
                if resp.status_code == 200:
                    response = resp
                    break
                logger.warning(f"Instagram: HTTP {resp.status_code} (tentativo {attempt + 1}/{max_retries})")
            except requests.exceptions.RequestException as e:
                logger.warning(f"Instagram: errore download tentativo {attempt + 1}/{max_retries}: {str(e)[:100]}")
            if attempt < max_retries - 1:
                time.sleep(2 ** attempt)

        if response is None:
            logger.error(f"Instagram: download immagine fallito dopo {max_retries} tentativi")
            return None
        return response.content

    def _prepare_instagram_carousel(self, image_url: str, articolo_slug: str, title: str,
                                    category: str, punti: list) -> list:
        """Schede del carosello (copertina, punti chiave, invito) come URL pubblici.
        Lista vuota se non si riesce: chi chiama ripiega sulla foto singola."""
        from .instagram_templates import render_instagram_carousel
        import tempfile, os

        contenuto = self._scarica_foto_instagram(image_url)
        if contenuto is None:
            return []
        tmp_fd, tmp_path = tempfile.mkstemp(prefix=f"ig_src_{articolo_slug}_", suffix=".img")
        try:
            with os.fdopen(tmp_fd, "wb") as tmp:
                tmp.write(contenuto)
            percorsi = render_instagram_carousel(tmp_path, articolo_slug, title, category or "Notizie", punti)
            # ?v=: stesso nome a ogni generazione, e Meta riusava l'immagine gia' scaricata
            # (copertina col titolo vecchio dopo una correzione, 5/12/2026)
            versione = int(time.time())
            return [f"https://ombradelportico.it/media/images/instagram_temp/{p.name}?v={versione}"
                    for p in percorsi]
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    def _prepare_instagram_image(self, image_url: str, articolo_slug: str,
                                  title: str = "", category: str = "Notizie") -> Optional[str]:
        """
        Scarica l'immagine articolo, applica il template Instagram 1080x1080
        coerente con il Reel (logo + card + badge categoria + titolo Playfair +
        CTA "Scrivi LINK" con la spiegazione del DM automatico) e ritorna l'URL pubblico dell'immagine
        salvata in MEDIA_ROOT/images/instagram_temp/<slug>_ig.jpg.

        Args:
            image_url: URL assoluto dell'immagine originale dell'articolo
            articolo_slug: slug per il nome file output
            title: titolo dell'articolo (overlay)
            category: categoria (badge sopra il titolo)

        Returns:
            URL pubblico dell'immagine template, oppure None se errore.
        """
        from .instagram_templates import render_instagram_post

        contenuto = self._scarica_foto_instagram(image_url)
        if contenuto is None:
            return None

        # 2) Salva la sorgente in un file temp
        import tempfile, os
        tmp_fd, tmp_path = tempfile.mkstemp(prefix=f"ig_src_{articolo_slug}_", suffix=".img")
        try:
            with os.fdopen(tmp_fd, "wb") as tmp:
                tmp.write(contenuto)

            # 3) Genera il template via il modulo dedicato
            out_path = render_instagram_post(
                image_path=tmp_path,
                slug=articolo_slug,
                title=title,
                category=category or "Notizie",
            )
            if out_path is None:
                logger.error(f"Instagram: render template fallito per slug={articolo_slug}")
                return None

            final_url = (f"https://ombradelportico.it/media/images/instagram_temp/{out_path.name}"
                         f"?v={int(time.time())}")
            logger.info(f"Instagram: template salvato -> {final_url}")
            return final_url
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    def share_article_on_approval(self, articolo) -> Dict[str, bool]:
        """
        Condivide automaticamente un articolo su Telegram, Facebook e Instagram quando viene approvato
        Con tracking per evitare duplicati - controlla se già pubblicato prima di condividere
        Twitter è ora gestito automaticamente via RSS + IFTTT

        Args:
            articolo: Istanza del modello Articolo

        Returns:
            Dict con il risultato della condivisione (Telegram, Facebook, Instagram)
        """
        from .models import SocialPublicationLog
        from django.db import transaction

        results = {}
        article_url = self._get_social_article_url(articolo)

        logger.info(f"Avvio condivisione social per articolo: {articolo.titolo} (Twitter via RSS+IFTTT)")
        self._log_enabled_platforms()

        # Telegram
        if self.platforms['telegram']['enabled']:
            should_share = False
            with transaction.atomic():
                # Controlla se già pubblicato con successo (lock a livello DB per prevenire race conditions)
                already_published = SocialPublicationLog.objects.select_for_update().filter(
                    articolo=articolo,
                    platform='telegram',
                    success=True
                ).exists()

                if already_published:
                    logger.info(f"Telegram: Articolo '{articolo.titolo}' già pubblicato, skip")
                    results['telegram'] = True
                else:
                    # Crea un record "in progress" per prevenire condivisioni parallele
                    log_entry, created = SocialPublicationLog.objects.get_or_create(
                        articolo=articolo,
                        platform='telegram',
                        defaults={'success': False, 'error_message': 'In progress...'}
                    )

                    # Se il record esisteva già, un altro worker sta gestendo questa condivisione
                    if not created:
                        logger.info(f"Telegram: Condivisione in corso da altro worker, skip")
                        results['telegram'] = log_entry.success
                    else:
                        should_share = True

            # Esegui condivisione fuori dalla transazione per evitare lock lunghi
            if should_share:
                success = self._share_to_telegram(articolo, article_url)
                results['telegram'] = success
                # Aggiorna il record
                SocialPublicationLog.objects.filter(
                    articolo=articolo,
                    platform='telegram'
                ).update(
                    success=success,
                    error_message=None if success else "Errore condivisione Telegram"
                )
        else:
            logger.info("Condivisione Telegram disabilitata")

        # Facebook
        if self.platforms['facebook']['enabled']:
            should_share = False
            with transaction.atomic():
                # Controlla se già pubblicato con successo (lock a livello DB per prevenire race conditions)
                already_published = SocialPublicationLog.objects.select_for_update().filter(
                    articolo=articolo,
                    platform='facebook',
                    success=True
                ).exists()

                if already_published:
                    logger.info(f"Facebook: Articolo '{articolo.titolo}' già pubblicato, skip")
                    results['facebook'] = True
                else:
                    # Crea un record "in progress" per prevenire condivisioni parallele
                    log_entry, created = SocialPublicationLog.objects.get_or_create(
                        articolo=articolo,
                        platform='facebook',
                        defaults={'success': False, 'error_message': 'In progress...'}
                    )

                    # Se il record esisteva già, un altro worker sta gestendo questa condivisione
                    if not created:
                        logger.info(f"Facebook: Condivisione in corso da altro worker, skip")
                        results['facebook'] = log_entry.success
                    else:
                        should_share = True

            # Esegui condivisione fuori dalla transazione per evitare lock lunghi
            if should_share:
                success = self._share_to_facebook(articolo, article_url)
                results['facebook'] = success
                # Aggiorna il record
                SocialPublicationLog.objects.filter(
                    articolo=articolo,
                    platform='facebook'
                ).update(
                    success=success,
                    error_message=None if success else "Errore condivisione Facebook"
                )
        else:
            logger.info("Condivisione Facebook disabilitata")

        # Facebook Story (indipendente dal post Pagina: richiede immagine)
        if self.platforms['facebook_story']['enabled']:
            if articolo.has_shareable_image:
                if self._rimanda_reel_facebook(articolo, 'facebook_story'):
                    should_share, already_done = False, False
                else:
                    should_share, already_done = self._prepare_publication_slot(
                        articolo, 'facebook_story'
                    )
                if already_done:
                    logger.info(f"Facebook Story: Articolo '{articolo.titolo}' già pubblicato, skip")
                    results['facebook_story'] = True
                elif should_share:
                    success, error_msg = self._share_to_facebook_story(articolo)
                    results['facebook_story'] = success
                    shared_url, short_link = self._tracking_link(articolo, 'facebook', 'story')
                    self._finalize_publication(
                        articolo, 'facebook_story', success,
                        None if success else error_msg,
                        shared_url=shared_url,
                        short_link=short_link,
                    )
                else:
                    results['facebook_story'] = False
            else:
                reason = "Facebook Story richiede un'immagine - post saltato"
                logger.warning(f"Facebook Story saltata per '{articolo.titolo}': immagine obbligatoria")
                self._log_skipped_publication(articolo, 'facebook_story', reason)
                results['facebook_story'] = False
        else:
            reason = (
                "Disabilitato in .env: imposta FACEBOOK_STORY_ENABLED=True "
                "(richiede anche FACEBOOK_AUTO_SHARE=True)"
            )
            if getattr(settings, 'FACEBOOK_AUTO_SHARE', False):
                self._log_skipped_publication(articolo, 'facebook_story', reason)
            logger.info("Pubblicazione Facebook Story disabilitata")
            results['facebook_story'] = False

        # Facebook Reel: dal 19/11/2026 esce all'approvazione di ogni articolo con foto, eventi
        # compresi (prima solo dal promemoria degli eventi del giorno dopo). Sta dopo la Storia
        # perche' riusa lo stesso video. Si spegne con FACEBOOK_REEL_ENABLED=False.
        if self.platforms['facebook_reel']['enabled']:
            if articolo.has_shareable_image:
                if self._rimanda_reel_facebook(articolo, 'facebook_reel'):
                    should_share, already_done = False, False
                else:
                    should_share, already_done = self._prepare_publication_slot(articolo, 'facebook_reel')
                if already_done:
                    logger.info(f"Facebook Reel: Articolo '{articolo.titolo}' già pubblicato, skip")
                    results['facebook_reel'] = True
                elif should_share:
                    success, error_msg = self._share_to_facebook_reel(articolo)
                    results['facebook_reel'] = success
                    shared_url, short_link = self._tracking_link(articolo, 'facebook', 'reel')
                    self._finalize_publication(
                        articolo, 'facebook_reel', success,
                        None if success else error_msg,
                        shared_url=shared_url,
                        short_link=short_link,
                    )
                else:
                    results['facebook_reel'] = False
            else:
                logger.warning(f"Facebook Reel saltato per '{articolo.titolo}': immagine obbligatoria")
                results['facebook_reel'] = False
        else:
            logger.info("Pubblicazione Facebook Reel disabilitata")

        # Instagram (solo se c'è un'immagine)
        if self.platforms['instagram']['enabled']:
            if articolo.has_shareable_image:
                should_share = False
                with transaction.atomic():
                    # Controlla se già pubblicato con successo (lock a livello DB per prevenire race conditions)
                    already_published = SocialPublicationLog.objects.select_for_update().filter(
                        articolo=articolo,
                        platform='instagram',
                        success=True
                    ).exists()

                    if already_published:
                        logger.info(f"Instagram: Articolo '{articolo.titolo}' già pubblicato, skip")
                        results['instagram'] = True
                    else:
                        # Crea un record "in progress" per prevenire condivisioni parallele
                        log_entry, created = SocialPublicationLog.objects.get_or_create(
                            articolo=articolo,
                            platform='instagram',
                            defaults={'success': False, 'error_message': 'In progress...'}
                        )

                        # Se il record esisteva già, un altro worker sta gestendo questa condivisione
                        if not created:
                            logger.info(f"Instagram: Condivisione in corso da altro worker, skip")
                            results['instagram'] = log_entry.success
                        else:
                            should_share = True

                # Esegui condivisione fuori dalla transazione per evitare lock lunghi
                if should_share:
                    # Usa retry automatico con delay crescente
                    success, error_msg = self._share_to_instagram_with_retry(articolo, article_url)
                    results['instagram'] = success
                    # In caso di successo error_msg e' l'id del post: il webhook dei DM lo usa
                    # per riconoscere l'articolo dei commenti
                    self._finalize_publication(
                        articolo, 'instagram', success,
                        None if success else error_msg,
                        instagram_media_id=error_msg if success else "",
                    )
            else:
                logger.warning(f"Condivisione Instagram saltata per '{articolo.titolo}': immagine obbligatoria")
                results['instagram'] = False
        else:
            logger.info("Condivisione Instagram disabilitata")

        # Instagram Story (richiede immagine)
        if self.platforms['instagram_story']['enabled']:
            if articolo.has_shareable_image:
                should_share, already_done = self._prepare_publication_slot(
                    articolo, 'instagram_story'
                )
                if already_done:
                    logger.info(f"IG Story: '{articolo.titolo}' gia' pubblicata, skip")
                    results['instagram_story'] = True
                elif should_share:
                    success, error_msg = self._share_to_instagram_story(articolo)
                    results['instagram_story'] = success
                    shared_url, short_link = self._tracking_link(articolo, 'instagram', 'story')
                    self._finalize_publication(
                        articolo, 'instagram_story', success,
                        None if success else error_msg,
                        shared_url=shared_url,
                        short_link=short_link,
                        instagram_media_id=error_msg if success else "",
                    )
                else:
                    results['instagram_story'] = False
            else:
                reason = "Instagram Story richiede un'immagine - post saltato"
                logger.warning(f"IG Story saltata per '{articolo.titolo}': immagine obbligatoria")
                self._log_skipped_publication(articolo, 'instagram_story', reason)
                results['instagram_story'] = False
        else:
            reason = (
                "Disabilitato in .env: imposta INSTAGRAM_STORY_ENABLED=True "
                "(richiede anche INSTAGRAM_AUTO_SHARE=True)"
            )
            if getattr(settings, 'INSTAGRAM_AUTO_SHARE', False):
                self._log_skipped_publication(articolo, 'instagram_story', reason)
            logger.info("Pubblicazione IG Story disabilitata")
            results['instagram_story'] = False

        # Instagram Reel (richiede immagine)
        if self.platforms['instagram_reel']['enabled']:
            if articolo.has_shareable_image:
                should_share, already_done = self._prepare_publication_slot(
                    articolo, 'instagram_reel'
                )
                if already_done:
                    logger.info(f"IG Reel: '{articolo.titolo}' gia' pubblicato, skip")
                    results['instagram_reel'] = True
                elif should_share:
                    success, error_msg = self._share_to_instagram_reel(articolo)
                    results['instagram_reel'] = success
                    shared_url, short_link = self._tracking_link(articolo, 'instagram', 'reel')
                    self._finalize_publication(
                        articolo, 'instagram_reel', success,
                        None if success else error_msg,
                        shared_url=shared_url,
                        short_link=short_link,
                        instagram_media_id=error_msg if success else "",
                    )
                else:
                    results['instagram_reel'] = False
            else:
                reason = "Instagram Reel richiede un'immagine - post saltato"
                logger.warning(f"IG Reel saltato per '{articolo.titolo}': immagine obbligatoria")
                self._log_skipped_publication(articolo, 'instagram_reel', reason)
                results['instagram_reel'] = False
        else:
            reason = (
                "Disabilitato in .env: imposta INSTAGRAM_REEL_ENABLED=True "
                "(richiede anche INSTAGRAM_AUTO_SHARE=True)"
            )
            if getattr(settings, 'INSTAGRAM_AUTO_SHARE', False):
                self._log_skipped_publication(articolo, 'instagram_reel', reason)
            logger.info("Pubblicazione IG Reel disabilitata")
            results['instagram_reel'] = False

        # Threads: post di testo con la scheda del link (home/threads.py), foto non necessaria
        if self.platforms['threads']['enabled']:
            results['threads'] = self._share_to_threads(articolo)
        else:
            logger.info("Pubblicazione Threads disabilitata")

        # Log risultati finali
        success_count = sum(1 for success in results.values() if success)
        total_count = len(results)
        logger.info(f"Condivisione completata: {success_count}/{total_count} piattaforme per '{articolo.titolo}'")

        return results

    def retry_failed_platforms_only(self, articolo, only_platforms=None) -> Dict[str, bool]:
        """
        Riprova la condivisione SOLO sulle piattaforme che non hanno avuto successo.
        Utile quando Instagram fallisce temporaneamente e serve un retry manuale.

        Args:
            articolo: Istanza del modello Articolo

        Returns:
            Dict con il risultato del retry per le piattaforme fallite
        """
        from .models import SocialPublicationLog

        results = {}
        article_url = self._get_social_article_url(articolo)
        only_platforms = set(only_platforms) if only_platforms else None

        def should_retry_platform(platform: str) -> bool:
            return only_platforms is None or platform in only_platforms

        logger.info(f"Retry condivisione solo piattaforme fallite per: {articolo.titolo}")

        # Telegram - retry solo se non pubblicato con successo
        if self.platforms['telegram']['enabled'] and should_retry_platform('telegram'):
            already_published = SocialPublicationLog.objects.filter(
                articolo=articolo,
                platform='telegram',
                success=True
            ).exists()

            if already_published:
                logger.info(f"Telegram: già pubblicato con successo, skip retry")
                results['telegram'] = True
            else:
                logger.info(f"Telegram: tentativo retry...")
                success = self._share_to_telegram(articolo, article_url)
                results['telegram'] = success
                SocialPublicationLog.objects.create(
                    articolo=articolo,
                    platform='telegram',
                    success=success,
                    error_message=None if success else "Retry fallito"
                )

        # Facebook - retry solo se non pubblicato con successo
        if self.platforms['facebook']['enabled'] and should_retry_platform('facebook'):
            already_published = SocialPublicationLog.objects.filter(
                articolo=articolo,
                platform='facebook',
                success=True
            ).exists()

            if already_published:
                logger.info(f"Facebook: già pubblicato con successo, skip retry")
                results['facebook'] = True
            else:
                logger.info(f"Facebook: tentativo retry...")
                success = self._share_to_facebook(articolo, article_url)
                results['facebook'] = success
                SocialPublicationLog.objects.create(
                    articolo=articolo,
                    platform='facebook',
                    success=success,
                    error_message=None if success else "Retry fallito"
                )

        # Facebook Story - retry solo se non pubblicato con successo
        if self.platforms['facebook_story']['enabled'] and should_retry_platform('facebook_story'):
            if articolo.has_shareable_image:
                already_published = SocialPublicationLog.objects.filter(
                    articolo=articolo,
                    platform='facebook_story',
                    success=True
                ).exists()

                if already_published:
                    logger.info(f"Facebook Story: già pubblicata, skip retry")
                    results['facebook_story'] = True
                else:
                    logger.info(f"Facebook Story: tentativo retry...")
                    should_share, _ = self._prepare_publication_slot(articolo, 'facebook_story')
                    if should_share:
                        success, error_msg = self._share_to_facebook_story(articolo)
                        results['facebook_story'] = success
                        self._finalize_publication(
                            articolo, 'facebook_story', success,
                            None if success else error_msg,
                        )
                    else:
                        results['facebook_story'] = False
            else:
                logger.warning(f"Facebook Story: immagine obbligatoria, skip retry")
                results['facebook_story'] = False

        # Facebook Reel - retry solo se non pubblicato con successo
        if self.platforms['facebook_reel']['enabled'] and should_retry_platform('facebook_reel'):
            if articolo.has_shareable_image:
                already_published = SocialPublicationLog.objects.filter(
                    articolo=articolo,
                    platform='facebook_reel',
                    success=True
                ).exists()

                if already_published:
                    logger.info("Facebook Reel: gia' pubblicato con successo, skip retry")
                    results['facebook_reel'] = True
                else:
                    logger.info("Facebook Reel: tentativo retry...")
                    should_share, _ = self._prepare_publication_slot(articolo, 'facebook_reel')
                    if should_share:
                        success, error_msg = self._share_to_facebook_reel(articolo)
                        results['facebook_reel'] = success
                        shared_url, short_link = self._tracking_link(articolo, 'facebook', 'reel')
                        self._finalize_publication(
                            articolo, 'facebook_reel', success,
                            None if success else error_msg,
                            shared_url=shared_url,
                            short_link=short_link,
                        )
                    else:
                        results['facebook_reel'] = False
            else:
                logger.warning("Facebook Reel: immagine obbligatoria, skip retry")
                results['facebook_reel'] = False

        # Instagram - retry solo se non pubblicato con successo
        if self.platforms['instagram']['enabled'] and should_retry_platform('instagram'):
            if articolo.has_shareable_image:
                already_published = SocialPublicationLog.objects.filter(
                    articolo=articolo,
                    platform='instagram',
                    success=True
                ).exists()

                if already_published:
                    logger.info(f"Instagram: già pubblicato con successo, skip retry")
                    results['instagram'] = True
                else:
                    logger.info(f"Instagram: tentativo retry con delay...")
                    # Usa retry automatico anche per retry manuali
                    success, error_msg = self._share_to_instagram_with_retry(articolo, article_url)
                    results['instagram'] = success
                    self._finalize_publication(
                        articolo, 'instagram', success,
                        None if success else error_msg,
                        instagram_media_id=error_msg if success else "",
                    )
            else:
                logger.warning(f"Instagram: immagine obbligatoria, skip retry")
                results['instagram'] = False

        # Instagram Story
        if (
            self.platforms['instagram_story']['enabled']
            and should_retry_platform('instagram_story')
            and articolo.has_shareable_image
        ):
            if SocialPublicationLog.objects.filter(
                articolo=articolo, platform='instagram_story', success=True
            ).exists():
                results['instagram_story'] = True
            else:
                should_share, _ = self._prepare_publication_slot(articolo, 'instagram_story')
                if should_share:
                    success, error_msg = self._share_to_instagram_story(articolo)
                    results['instagram_story'] = success
                    shared_url, short_link = self._tracking_link(articolo, 'instagram', 'story')
                    self._finalize_publication(
                        articolo, 'instagram_story', success,
                        None if success else error_msg,
                        shared_url=shared_url,
                        short_link=short_link,
                        instagram_media_id=error_msg if success else "",
                    )
                else:
                    results['instagram_story'] = False

        # Instagram Reel
        if (
            self.platforms['instagram_reel']['enabled']
            and should_retry_platform('instagram_reel')
            and articolo.has_shareable_image
        ):
            if SocialPublicationLog.objects.filter(
                articolo=articolo, platform='instagram_reel', success=True
            ).exists():
                results['instagram_reel'] = True
            else:
                should_share, _ = self._prepare_publication_slot(articolo, 'instagram_reel')
                if should_share:
                    success, error_msg = self._share_to_instagram_reel(articolo)
                    results['instagram_reel'] = success
                    shared_url, short_link = self._tracking_link(articolo, 'instagram', 'reel')
                    self._finalize_publication(
                        articolo, 'instagram_reel', success,
                        None if success else error_msg,
                        shared_url=shared_url,
                        short_link=short_link,
                        instagram_media_id=error_msg if success else "",
                    )
                else:
                    results['instagram_reel'] = False

        # Threads
        if self.platforms['threads']['enabled'] and should_retry_platform('threads'):
            results['threads'] = self._share_to_threads(articolo)

        success_count = sum(1 for success in results.values() if success)
        total_count = len(results)
        logger.info(f"Retry completato: {success_count}/{total_count} piattaforme")

        return results

    def _share_to_threads(self, articolo) -> bool:
        """Pubblica su Threads con lock e log come le altre piattaforme."""
        from .threads import pubblica_articolo

        should_share, already_done = self._prepare_publication_slot(articolo, 'threads')
        if already_done:
            logger.info(f"Threads: '{articolo.titolo}' gia' pubblicato, skip")
            return True
        if not should_share:
            return False
        success, id_o_errore, link = pubblica_articolo(articolo)
        self._finalize_publication(
            articolo, 'threads', success,
            None if success else id_o_errore,
            shared_url=link,
        )
        return success

    def _share_to_telegram(self, articolo, article_url: str) -> bool:
        """Condivide su Telegram tramite Bot API con foto se disponibile"""
        try:
            config = self.platforms['telegram']
            if not config['bot_token'] or not config['chat_id']:
                logger.warning("Configurazione Telegram incompleta")
                return False
            
            # Prepara il messaggio
            message = f"📰 *{articolo.titolo}*\n\n{articolo.sommario[:300]}...\n\n[Leggi tutto]({article_url})\n\n#CarpiNews #OmbraDelPortico"
            
            # Se l'articolo ha una foto, usa sendPhoto, altrimenti sendMessage
            if articolo.has_shareable_image:
                absolute_image_url = self._get_article_image_url(articolo)
                if absolute_image_url:
                    # URL dell'API Telegram per inviare foto
                    url = f"https://api.telegram.org/bot{config['bot_token']}/sendPhoto"
                    
                    data = {
                        'chat_id': config['chat_id'],
                        'photo': absolute_image_url,
                        'caption': message,
                        'parse_mode': 'Markdown'
                    }
                else:
                    # Se non riusciamo a ottenere un URL valido, invia solo il testo
                    url = f"https://api.telegram.org/bot{config['bot_token']}/sendMessage"
                    
                    data = {
                        'chat_id': config['chat_id'],
                        'text': message,
                        'parse_mode': 'Markdown',
                        'disable_web_page_preview': False
                    }
            else:
                # URL dell'API Telegram per messaggio di testo
                url = f"https://api.telegram.org/bot{config['bot_token']}/sendMessage"
                
                data = {
                    'chat_id': config['chat_id'],
                    'text': message,
                    'parse_mode': 'Markdown',
                    'disable_web_page_preview': False
                }
            
            response = requests.post(url, data=data, timeout=10)
            
            # Debug logging per analizzare la risposta dell'API
            logger.info(f"Telegram API response status: {response.status_code}")
            logger.info(f"Telegram API response body: {response.text}")
            absolute_url = self._get_article_image_url(articolo)
            logger.info(
                f"Telegram foto URL: {absolute_url or 'Nessuna foto'} "
                f"(foto_upload={bool(getattr(articolo, 'foto_upload', None))}, foto={bool(articolo.foto)})"
            )
            logger.info(f"Telegram foto URL assoluto: {absolute_url if absolute_url else 'Nessuna foto valida'}")
            
            if response.status_code == 200:
                photo_info = " con foto" if articolo.has_shareable_image else ""
                logger.info(f"Articolo condiviso su Telegram{photo_info}: {articolo.titolo}")
                return True
            else:
                logger.error(f"Errore condivisione Telegram: {response.status_code} - {response.text}")
                return False
                
        except Exception as e:
            logger.error(f"Errore condivisione Telegram per articolo '{articolo.titolo}': {str(e)}")
            return False

    def _get_page_access_token(self, user_token: str, page_id: str) -> Optional[str]:
        """
        Ottiene il Page Access Token.

        Accetta sia:
        - User token con permesso pages_show_list/pages_manage_posts, da cui ricava
          il Page token della pagina.
        - Page token gia' pronto, che viene restituito direttamente se appartiene
          alla pagina configurata.

        Args:
            user_token: User Access Token oppure Page Access Token
            page_id: ID della pagina Facebook

        Returns:
            Page Access Token o None se non disponibile
        """
        if not user_token or not page_id:
            return None
        try:
            # Se nel .env e' gia' stato configurato un Page Access Token,
            # /me restituisce direttamente la pagina.
            me_resp = requests.get(
                "https://graph.facebook.com/v24.0/me",
                params={"fields": "id,name", "access_token": user_token},
                timeout=10,
            )
            if me_resp.status_code == 200:
                me_data = me_resp.json()
                if str(me_data.get("id")) == str(page_id):
                    logger.info(f"FACEBOOK_ACCESS_TOKEN e' gia' Page Access Token per page {page_id}")
                    return user_token

            url = f"https://graph.facebook.com/v24.0/{page_id}"
            params = {
                'fields': 'access_token',
                'access_token': user_token
            }
            response = requests.get(url, params=params, timeout=10)

            if response.status_code == 200:
                data = response.json()
                page_token = data.get('access_token')
                if page_token:
                    logger.info(f"Page Access Token ottenuto con successo per page {page_id}")
                    return page_token
                else:
                    logger.warning(f"Nessun Page Access Token trovato nella risposta")
                    return None
            else:
                logger.error(f"Errore nel recupero Page Access Token: {response.status_code} - {response.text}")
                return None

        except Exception as e:
            logger.error(f"Errore nel recupero Page Access Token: {str(e)}")
            return None

    def _share_to_facebook(self, articolo, article_url: str) -> bool:
        """Condivide su Facebook Page tramite Graph API"""
        try:
            config = self.platforms['facebook']
            if not config['access_token'] or not config['page_id']:
                logger.warning("Configurazione Facebook incompleta")
                return False

            # Ottieni il Page Access Token (necessario per pubblicare)
            page_token = self._get_page_access_token(config['access_token'], config['page_id'])
            if not page_token:
                logger.error("Impossibile ottenere Page Access Token")
                return False

            # Etichetta le visite che arrivano dal post: prima il link era l'indirizzo semplice
            # e nei log il post della Pagina non si distingueva dal resto di Facebook
            separatore = '&' if '?' in article_url else '?'
            article_url = f"{article_url}{separatore}utm_source=facebook&utm_medium=post&utm_campaign=share"

            # Prepara il contenuto del post
            # Facebook supporta fino a 63206 caratteri, ma è meglio limitare
            # Dal 26/11/2026 il post apre con il sommario e non piu' con il titolo: il titolo lo
            # mostra gia' la scheda del link, e ripeterlo sopra occupava le uniche righe che
            # Facebook lascia visibili prima di "Altro" (la Voce apre con una frase diversa).
            sommario = (articolo.sommario or "").strip()
            if sommario:
                message = sommario[:500] + ("..." if len(sommario) > 500 else "")
            else:
                message = articolo.titolo

            # Domanda "acchiappa-commenti" generata dall'AI (solo Facebook, per ora).
            # Se vuota, il post resta identico a prima (nessuna regressione).
            spunto = (getattr(articolo, 'spunto_social', '') or '').strip()
            if spunto:
                message += f"\n\n{spunto}"

            # Aggiorna la cache Open Graph prima di pubblicare.
            # Evita il parametro picture su /feed: non è affidabile per link post moderni.
            self._refresh_facebook_link_preview(article_url, page_token)

            # Anche il link breve dei gruppi: chi lo incolla in un gruppo subito dopo
            # l'approvazione deve trovare l'anteprima gia' pronta (26/11/2026: post senza
            # foto e titolo perche' Facebook non aveva ancora letto il link).
            self._prepara_anteprima_gruppi(articolo, page_token)

            # Usa sempre l'endpoint /feed con il link
            # Facebook genererà automaticamente l'anteprima con immagine dal sito
            # Cliccando sull'immagine, l'utente va direttamente all'articolo
            url = f"https://graph.facebook.com/v24.0/{config['page_id']}/feed"
            data = {
                'access_token': page_token,
                'message': message,
                'link': article_url,
            }
            # Luogo: il comune dell'articolo (home/luoghi_meta.py), come su Instagram
            from home.luoghi_meta import place_id_per
            place_id = place_id_per(articolo)
            if place_id:
                data['place'] = place_id
            response = requests.post(url, data=data, timeout=30)
            if response.status_code != 200 and place_id:
                # Un luogo che Meta non accetta non deve far saltare il post: si riprova senza
                logger.warning(
                    f"Facebook: post con luogo {place_id} rifiutato, riprovo senza: {response.text[:300]}"
                )
                data.pop('place')
                response = requests.post(url, data=data, timeout=30)

            # Debug logging
            logger.info(f"Facebook API response status: {response.status_code}")
            logger.info(f"Facebook API response body: {response.text}")

            if response.status_code == 200:
                response_data = response.json()
                post_id = response_data.get('id') or response_data.get('post_id')
                logger.info(f"Articolo condiviso su Facebook (Post ID: {post_id}): {articolo.titolo}")
                return True
            else:
                logger.error(f"Errore condivisione Facebook: {response.status_code} - {response.text}")
                return False

        except Exception as e:
            logger.error(f"Errore condivisione Facebook per articolo '{articolo.titolo}': {str(e)}")
            return False

    def _share_to_facebook_story(self, articolo) -> tuple[bool, str]:
        """
        Genera un video verticale 1080x1920 e lo pubblica come Storia Facebook.

        Indipendente dal post Pagina standard: ognuno ha il proprio SocialPublicationLog.
        Restituisce (success, error_message_or_post_id).
        """
        try:
            from .facebook_reels import reel_manager  # import locale per evitare costo a startup

            config = self.platforms['facebook_story']
            if not config['access_token'] or not config['page_id']:
                error = "Configurazione Facebook Story incompleta"
                logger.warning(error)
                return False, error

            # Le Stories video richiedono SEMPRE un'immagine sorgente per generare il video.
            if not articolo.has_shareable_image:
                error = "Facebook Story richiede un'immagine - post saltato"
                logger.warning(error)
                return False, error

            page_token = self._get_page_access_token(config['access_token'], config['page_id'])
            if not page_token:
                error = "Impossibile ottenere Page Access Token per Story"
                logger.error(error)
                return False, error

            logger.info(f"Facebook Story: avvio generazione + upload per '{articolo.titolo}'")
            success, info = reel_manager.publish(articolo, page_token)
            if success:
                logger.info(f"Facebook Story pubblicata (post_id={info}): {articolo.titolo}")
                return True, info
            else:
                logger.error(f"Facebook Story fallita per '{articolo.titolo}': {info}")
                return False, info

        except Exception as e:
            error = f"Eccezione Facebook Story '{articolo.titolo}': {e}"
            logger.error(error, exc_info=True)
            return False, error

    def _share_to_facebook_reel(self, articolo) -> tuple[bool, str]:
        """Genera un video verticale e lo pubblica come vero Reel Facebook."""
        try:
            from .facebook_reels import facebook_reel_manager

            config = self.platforms['facebook_reel']
            if not config['access_token'] or not config['page_id']:
                error = "Configurazione Facebook Reel incompleta"
                logger.warning(error)
                return False, error

            if not articolo.has_shareable_image:
                error = "Facebook Reel richiede un'immagine - post saltato"
                logger.warning(error)
                return False, error

            page_token = self._get_page_access_token(config['access_token'], config['page_id'])
            if not page_token:
                error = "Impossibile ottenere Page Access Token per Facebook Reel"
                logger.error(error)
                return False, error

            logger.info(f"Facebook Reel: avvio generazione + upload per '{articolo.titolo}'")
            success, info = facebook_reel_manager.publish(articolo, page_token)
            if success:
                logger.info(f"Facebook Reel pubblicato (id={info}): {articolo.titolo}")
                return True, info

            logger.error(f"Facebook Reel fallito per '{articolo.titolo}': {info}")
            return False, info

        except Exception as e:
            error = f"Eccezione Facebook Reel '{articolo.titolo}': {e}"
            logger.error(error, exc_info=True)
            return False, error

    def _share_to_instagram_with_retry(self, articolo, article_url: str, max_retries: int = 3) -> tuple[bool, str]:
        """
        Wrapper per _share_to_instagram con retry automatico e delay crescente

        Args:
            articolo: Istanza del modello Articolo
            article_url: URL completo dell'articolo
            max_retries: Numero massimo di tentativi (default 3)

        Returns:
            Tuple (success: bool, error_message: str). Se riesce, il secondo valore e' l'id
            del post su Instagram (serve al webhook dei DM per collegare i commenti).
        """
        delays = [0, 30, 60]  # Delay in secondi: immediato, +30s, +60s

        for attempt in range(max_retries):
            # Delay prima del tentativo (eccetto il primo)
            if attempt > 0:
                delay = delays[min(attempt, len(delays) - 1)]
                logger.info(f"Instagram: Tentativo {attempt + 1}/{max_retries} in {delay}s...")
                time.sleep(delay)
            else:
                logger.info(f"Instagram: Tentativo {attempt + 1}/{max_retries}...")

            success, error_msg = self._share_to_instagram(articolo, article_url)

            if success:
                if attempt > 0:
                    logger.info(f"Instagram: Successo al tentativo {attempt + 1}/{max_retries}")
                return True, error_msg
            else:
                logger.warning(f"Instagram: Tentativo {attempt + 1}/{max_retries} fallito: {error_msg[:200]}")

                # Se è l'ultimo tentativo, ritorna l'errore
                if attempt == max_retries - 1:
                    final_error = f"Fallito dopo {max_retries} tentativi. Ultimo errore: {error_msg}"
                    logger.error(f"Instagram: {final_error}")
                    return False, final_error

        return False, f"Fallito dopo {max_retries} tentativi"

    def _share_to_instagram(self, articolo, article_url: str) -> tuple[bool, str]:
        """
        Condivide su Instagram tramite Instagram Graph API (processo in 2 fasi)

        Fase 1: Crea un container media (carica immagine + caption)
        Fase 2: Pubblica il container

        IMPORTANTE: Instagram richiede SEMPRE un'immagine. Post solo testo non supportati.

        Returns:
            Tuple (success: bool, error_message: str)
        """
        try:
            config = self.platforms['instagram']
            if not config['access_token'] or not config['account_id']:
                error = "Configurazione Instagram incompleta"
                logger.warning(error)
                return False, error

            # Verifica che ci sia un'immagine
            if not articolo.has_shareable_image:
                error = "Instagram richiede un'immagine - post saltato"
                logger.error(error)
                return False, error

            # Ottieni Page Access Token (necessario per Instagram)
            page_token = self._get_page_access_token(
                config['access_token'],
                getattr(settings, 'FACEBOOK_PAGE_ID', '')
            )
            if not page_token:
                error = "Impossibile ottenere Page Access Token per Instagram"
                logger.error(error)
                return False, error

            # Prepara caption (max 2200 caratteri)
            caption = f"{articolo.titolo}\n\n{articolo.sommario[:450]}"
            if len(articolo.sommario) > 450:
                caption += "..."

            # Invito al DM automatico (home/views_webhooks.py): i link nelle didascalie
            # non sono cliccabili
            from .instagram_templates import IG_CTA_DIDASCALIA
            caption += f"\n\n{IG_CTA_DIDASCALIA}"

            # Aggiungi hashtags basati sulla categoria
            hashtags = self._get_instagram_hashtags(articolo)
            caption += f"\n\n{hashtags}"

            # Limita a 2200 caratteri
            if len(caption) > 2200:
                caption = caption[:2197] + "..."

            # URL immagine assoluto
            # La foto originale, come il Reel, e non la variante 16:9 delle anteprime: da quella il
            # riquadro quadrato del modello ritagliava una seconda volta e teneva solo il centro
            original_image_url = (self._get_article_original_image_url(articolo)
                                  or self._get_article_image_url(articolo))
            if not original_image_url:
                error = "URL immagine non valido (né foto né foto_upload utilizzabili)"
                logger.error(error)
                return False, error

            # Carosello al posto della foto singola quando l'articolo ha i punti chiave del video
            # (dal 26/11/2026). Se non si riesce a prepararlo o Meta lo rifiuta, esce la foto.
            post_id = self._pubblica_carosello_instagram(
                articolo, config['account_id'], page_token, caption, original_image_url)
            if post_id:
                self._cleanup_instagram_local_file(articolo.slug)
                return True, post_id

            # Prepara immagine per Instagram (template 1080x1080 con logo, card, badge e CTA)
            image_url = self._prepare_instagram_image(
                original_image_url,
                articolo.slug,
                articolo.titolo,
                articolo.categoria or "Notizie",
            )
            if not image_url:
                error = f"Impossibile preparare immagine per Instagram"
                logger.error(error)
                return False, error

            # FASE 1: Crea container media
            logger.info(f"Instagram: Creazione container media per '{articolo.titolo}'...")
            create_url = f"https://graph.facebook.com/v24.0/{config['account_id']}/media"
            create_data = {
                'access_token': page_token,
                'image_url': image_url,
                'caption': caption,
            }

            # Luogo: il comune dell'articolo (home/luoghi_meta.py), come per i Reel
            from home.luoghi_meta import place_id_per
            location_id = place_id_per(articolo)
            if location_id:
                create_data['location_id'] = location_id

            # Testo alternativo (lettori di schermo): l'API lo accetta solo per i post con foto
            alt_text = self._testo_alternativo(articolo)
            if alt_text:
                create_data['alt_text'] = alt_text

            # Account invitati a firmare il post (home/collaboratori_ig.py)
            from home.collaboratori_ig import parametro_collaboratori
            collaboratori = parametro_collaboratori(articolo)
            if collaboratori:
                create_data['collaborators'] = collaboratori

            create_response = requests.post(create_url, data=create_data, timeout=30)
            logger.info(f"Instagram container response: {create_response.status_code} - {create_response.text}")

            # Collaboratori, testo alternativo e luogo sono in piu': se Meta li rifiuta non devono
            # far saltare il post. Si tolgono uno alla volta, in quest'ordine, e si riprova.
            for extra in ('collaborators', 'alt_text', 'location_id'):
                if create_response.status_code == 200 or extra not in create_data:
                    continue
                logger.warning(
                    f"Instagram: container con {extra} rifiutato, riprovo senza: "
                    f"{create_response.text[:300]}"
                )
                create_data.pop(extra)
                create_response = requests.post(create_url, data=create_data, timeout=30)
                logger.info(
                    f"Instagram container response (senza {extra}): {create_response.status_code} - "
                    f"{create_response.text}"
                )

            if create_response.status_code != 200:
                error = f"Errore creazione container Instagram: {create_response.text}"
                logger.error(error)
                return False, error

            container_id = create_response.json().get('id')
            if not container_id:
                error = "Container ID non ricevuto da Instagram"
                logger.error(error)
                return False, error

            logger.info(f"Instagram: Container creato con ID {container_id}")

            # Attendi che Instagram processi l'immagine (necessario per evitare errore "Media not ready")
            logger.info("Instagram: Attesa 5 secondi per il processamento dell'immagine...")
            time.sleep(5)

            # FASE 2: Pubblica il container
            logger.info(f"Instagram: Pubblicazione container {container_id}...")
            publish_url = f"https://graph.facebook.com/v24.0/{config['account_id']}/media_publish"
            publish_data = {
                'access_token': page_token,
                'creation_id': container_id,
            }

            publish_response = requests.post(publish_url, data=publish_data, timeout=30)
            logger.info(f"Instagram publish response: {publish_response.status_code} - {publish_response.text}")

            if publish_response.status_code == 200:
                post_id = publish_response.json().get('id')
                logger.info(f"Articolo condiviso su Instagram (Post ID: {post_id}): {articolo.titolo}")
                logger.info("Instagram: Ricordati di mantenere il link del sito nella bio per gli utenti")
                # Cleanup: Instagram ha gia' scaricato e processato l'immagine,
                # il file locale non serve piu'. Su failure NON eliminiamo per debug.
                self._cleanup_instagram_local_file(articolo.slug)
                return True, str(post_id or "")
            else:
                error = f"Errore pubblicazione Instagram: {publish_response.text}"
                logger.error(error)
                return False, error

        except Exception as e:
            error = f"Errore condivisione Instagram per articolo '{articolo.titolo}': {str(e)}"
            logger.error(error)
            import traceback
            logger.error(traceback.format_exc())
            return False, error

    def _pubblica_carosello_instagram(self, articolo, account_id: str, page_token: str,
                                      caption: str, image_url: str) -> str:
        """Pubblica il carosello (copertina con la foto, una scheda per punto chiave, invito
        a scrivere LINK) e restituisce l'id del post. Stringa vuota se il carosello non si puo'
        fare (spento con INSTAGRAM_CAROSELLO=False, meno di due punti chiave, schede non
        generate, rifiuto di Meta): chi chiama pubblica allora la foto singola. Un errore di
        rete durante la pubblicazione finale invece si propaga, per non rischiare due post."""
        if not getattr(settings, 'INSTAGRAM_CAROSELLO', True):
            return ""
        try:
            from .instagram_templates import punti_carosello, IG_CTA_INVITO
            from home.luoghi_meta import place_id_per

            # Con Storia e Reel Facebook rimandati, il video non ha ancora scritto i punti:
            # punti_per li rilegge o li fa scrivere ora all'AI e li salva per i video
            from .reel_animato import punti_per
            punti = punti_carosello("\n".join(punti_per(articolo)))
            if len(punti) < 2:
                logger.info("Instagram: articolo senza punti chiave, esce la foto singola")
                return ""
            schede = self._prepare_instagram_carousel(
                image_url, articolo.slug, articolo.titolo, articolo.categoria or "Notizie", punti)
            if not schede:
                return ""

            media_url = f"https://graph.facebook.com/v24.0/{account_id}/media"
            # Testo alternativo di ogni scheda: quello che c'e' scritto sopra
            testi = [self._testo_alternativo(articolo)] + punti + [IG_CTA_INVITO]
            figli = []
            for scheda, testo in zip(schede, testi):
                dati = {'access_token': page_token, 'image_url': scheda,
                        'is_carousel_item': 'true', 'alt_text': testo[:1000]}
                risposta = requests.post(media_url, data=dati, timeout=30)
                if risposta.status_code != 200:
                    dati.pop('alt_text')
                    risposta = requests.post(media_url, data=dati, timeout=30)
                figlio = risposta.json().get('id') if risposta.status_code == 200 else None
                if not figlio:
                    logger.warning(f"Instagram: scheda del carosello rifiutata, esce la foto singola: "
                                   f"{risposta.text[:300]}")
                    return ""
                figli.append(figlio)

            dati = {'access_token': page_token, 'media_type': 'CAROUSEL',
                    'children': ','.join(figli), 'caption': caption}
            location_id = place_id_per(articolo)
            if location_id:
                dati['location_id'] = location_id
            # Collaboratori: solo sul contenitore del carosello, non sulle schede
            from home.collaboratori_ig import parametro_collaboratori
            collaboratori = parametro_collaboratori(articolo)
            if collaboratori:
                dati['collaborators'] = collaboratori
            risposta = requests.post(media_url, data=dati, timeout=30)
            if risposta.status_code != 200 and 'collaborators' in dati:
                logger.warning(f"Instagram: carosello con collaboratori rifiutato, riprovo senza: "
                               f"{risposta.text[:300]}")
                dati.pop('collaborators')
                risposta = requests.post(media_url, data=dati, timeout=30)
            if risposta.status_code != 200 and 'location_id' in dati:
                logger.warning(f"Instagram: carosello con luogo rifiutato, riprovo senza: {risposta.text[:300]}")
                dati.pop('location_id')
                risposta = requests.post(media_url, data=dati, timeout=30)
            contenitore = risposta.json().get('id') if risposta.status_code == 200 else None
            if not contenitore:
                logger.warning(f"Instagram: carosello rifiutato, esce la foto singola: {risposta.text[:300]}")
                return ""
        except Exception as e:
            logger.warning(f"Instagram: carosello non preparato, esce la foto singola: {str(e)[:200]}")
            return ""

        publish_url = f"https://graph.facebook.com/v24.0/{account_id}/media_publish"
        publish_data = {'access_token': page_token, 'creation_id': contenitore}
        risposta = None
        for attesa in (5, 10):      # Instagram deve prima elaborare le immagini
            time.sleep(attesa)
            risposta = requests.post(publish_url, data=publish_data, timeout=30)
            logger.info(f"Instagram carosello publish response: {risposta.status_code} - {risposta.text}")
            if risposta.status_code == 200:
                post_id = str(risposta.json().get('id') or "")
                logger.info(f"Carosello pubblicato su Instagram (Post ID: {post_id}, "
                            f"{len(figli)} schede): {articolo.titolo}")
                return post_id
        logger.warning(f"Instagram: pubblicazione del carosello fallita, esce la foto singola: "
                       f"{risposta.text[:300]}")
        return ""

    def _share_to_instagram_story(self, articolo) -> tuple[bool, str]:
        """Genera e pubblica una Storia Instagram (video 1080x1920, 15s, con musica)."""
        try:
            from .instagram_story import ig_story_manager
            config = self.platforms['instagram_story']
            if not config['access_token'] or not config['account_id']:
                return False, "Configurazione Instagram Story incompleta"
            if not articolo.has_shareable_image:
                return False, "Instagram Story richiede un'immagine - skip"
            page_token = self._get_page_access_token(config['access_token'],
                                                     getattr(settings, 'FACEBOOK_PAGE_ID', ''))
            if not page_token:
                return False, "Impossibile ottenere Page Access Token per IG Story"
            logger.info(f"IG Story: avvio generazione + upload per '{articolo.titolo}'")
            success, info = ig_story_manager.publish(articolo, page_token)
            if success:
                logger.info(f"IG Story pubblicata (media_id={info}): {articolo.titolo}")
            else:
                logger.error(f"IG Story fallita per '{articolo.titolo}': {info}")
            return success, info
        except Exception as e:
            error = f"Eccezione IG Story '{articolo.titolo}': {e}"
            logger.error(error, exc_info=True)
            return False, error

    def _share_to_instagram_reel(self, articolo) -> tuple[bool, str]:
        """Genera e pubblica un Reel Instagram (video 1080x1920, 15s, con musica)."""
        try:
            from .instagram_story import ig_reel_manager
            config = self.platforms['instagram_reel']
            if not config['access_token'] or not config['account_id']:
                return False, "Configurazione Instagram Reel incompleta"
            if not articolo.has_shareable_image:
                return False, "Instagram Reel richiede un'immagine - skip"
            page_token = self._get_page_access_token(config['access_token'],
                                                     getattr(settings, 'FACEBOOK_PAGE_ID', ''))
            if not page_token:
                return False, "Impossibile ottenere Page Access Token per IG Reel"
            logger.info(f"IG Reel: avvio generazione + upload per '{articolo.titolo}'")
            success, info = ig_reel_manager.publish(articolo, page_token)
            if success:
                logger.info(f"IG Reel pubblicato (media_id={info}): {articolo.titolo}")
            else:
                logger.error(f"IG Reel fallito per '{articolo.titolo}': {info}")
            return success, info
        except Exception as e:
            error = f"Eccezione IG Reel '{articolo.titolo}': {e}"
            logger.error(error, exc_info=True)
            return False, error

    @staticmethod
    def _hashtagify(value: str) -> str:
        """Converte un tag editoriale/SEO in hashtag Instagram pulito."""
        if not value:
            return ""

        normalized = unicodedata.normalize("NFKD", str(value))
        ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
        compact = re.sub(r"[^A-Za-z0-9]+", "", ascii_text)
        if not compact or compact.isdigit():
            return ""
        return f"#{compact[:40]}"

    @staticmethod
    def _punti_chiave(articolo) -> str:
        """I punti chiave del video (uno per riga), riletti dal database: li salva il primo
        video, che esce prima del post di Instagram."""
        punti = ""
        if getattr(articolo, "pk", None):
            punti = type(articolo).objects.filter(pk=articolo.pk).values_list("reel_punti", flat=True).first() or ""
        return punti or getattr(articolo, "reel_punti", "") or ""

    @staticmethod
    def _testo_alternativo(articolo) -> str:
        """Testo alternativo del post con foto di Instagram: il titolo, che e' scritto
        nell'immagine, e i punti chiave del video dello stesso articolo (idea di Sven,
        24/11/2026). I punti si rileggono dal database: li salva il primo video, che esce
        prima del post con foto. Senza punti, l'inizio del sommario. Massimo 1000 caratteri."""
        punti = SocialMediaManager._punti_chiave(articolo)
        frasi = [p.strip().rstrip(".") + "." for p in punti.splitlines() if p.strip()]
        if not frasi:
            sommario = re.sub(r"\s+", " ", getattr(articolo, "sommario", "") or "").strip()
            if sommario:
                frasi = [sommario[:300].rsplit(" ", 1)[0] + "..." if len(sommario) > 300 else sommario]
        titolo = (articolo.titolo or "").strip().rstrip(".")
        testo = " ".join([f"Foto dell'articolo con il titolo: {titolo}."] + frasi)
        return testo[:1000]

    def _get_instagram_hashtags(self, articolo_or_categoria=None, categoria: str = "") -> str:
        """
        Genera hashtag da tag SEO dell'articolo + pochi tag locali/brand.

        I tag AI/editoriali sono piu' specifici della sola categoria; teniamo
        comunque una base territoriale per discovery locale e deduplichiamo.
        """
        articolo = None
        if hasattr(articolo_or_categoria, "tag_list"):
            articolo = articolo_or_categoria
            categoria = getattr(articolo, "categoria", "") or categoria
        elif articolo_or_categoria:
            categoria = str(articolo_or_categoria)

        # Al massimo 5 (dal 24/11/2026): da dicembre 2025 Instagram ne ammette cinque per contenuto.
        # Prima ne partivano fino a 12 con in testa cinque fissi (#OmbraDelPortico, #Carpi,
        # #CarpiNews, #Modena, #EmiliaRomagna), quindi quelli dell'articolo restavano fuori.
        # Ora: il comune dell'articolo, fino a tre sue parole chiave, la categoria.
        comune = (getattr(articolo, "comune", "") if articolo is not None else "") or "Carpi"
        tags = [self._hashtagify(comune.title()) or "#Carpi"]

        # Tag SEO specifici dell'articolo, generati dall'AI o inseriti in admin.
        if articolo is not None:
            for tag in getattr(articolo, "tag_list", [])[:3]:
                hashtag = self._hashtagify(tag)
                if hashtag:
                    tags.append(hashtag)

        category_tag = self._hashtagify(categoria)
        if category_tag:
            tags.append(category_tag)

        # Fallback categoria: usato solo quando mancano tag SEO sufficienti.
        category_hashtags = {
            'Sport': '#SportCarpi #CarpiFC #CalcioCarpi #SerieB #SportLocale',
            'Politica': '#PoliticaCarpi #ComuneCarpi #AmministrazioneCarpi #PoliticaLocale #Cittadinanza',
            'Cultura & Eventi': '#CulturaCarpi #EventiCarpi #CosaFareACarpi #WeekendCarpi #VisitCarpi',
            'Cronaca': '#CronacaCarpi #CronacaModena #NotizieLocali #CarpiNews',
            'Economia': '#EconomiaCarpi #ImpreseCarpi #BusinessModena #LavoroCarpi',
            'Attualita': '#AttualitaCarpi #NotizieOggi #CarpiNews',
            "L'Eco del Consiglio": '#ConsiglioComunale #PoliticaCarpi #ComuneCarpi',
            'Editoriale': '#Editoriale #OpinioniCarpi #CarpiNews',
        }
        if len(tags) < MAX_HASHTAG_INSTAGRAM:
            fallback = category_hashtags.get(categoria, '#NotizieLocali')
            tags.extend(fallback.split())

        deduped = []
        seen = set()
        for tag in tags:
            key = tag.lower()
            if key not in seen:
                seen.add(key)
                deduped.append(tag)

        return " ".join(deduped[:MAX_HASHTAG_INSTAGRAM]).strip()

    def get_platform_status(self) -> Dict[str, Dict]:
        """Stato configurazione di tutte le piattaforme."""
        status = {}

        # Telegram
        tg = self.platforms['telegram']
        tg_ok = bool(tg['bot_token'] and tg['chat_id'])
        status['telegram'] = {'name': tg['name'], 'enabled': tg['enabled'],
                               'configured': tg_ok, 'ready': tg['enabled'] and tg_ok}

        # Facebook
        fb = self.platforms['facebook']
        fb_ok = bool(fb['access_token'] and fb['page_id'])
        status['facebook'] = {'name': fb['name'], 'enabled': fb['enabled'],
                               'configured': fb_ok, 'ready': fb['enabled'] and fb_ok}

        # Facebook Story (video 1080x1920 con musica)
        fbr = self.platforms['facebook_story']
        fbr_ok = bool(fbr['access_token'] and fbr['page_id'])
        status['facebook_story'] = {'name': fbr['name'], 'enabled': fbr['enabled'],
                                    'configured': fbr_ok, 'ready': fbr['enabled'] and fbr_ok,
                                    'note': 'Video 1080x1920 con musica royalty-free'}

        # Facebook Reel (vero Reel via /video_reels)
        fbrl = self.platforms['facebook_reel']
        fbrl_ok = bool(fbrl['access_token'] and fbrl['page_id'])
        status['facebook_reel'] = {'name': fbrl['name'], 'enabled': fbrl['enabled'],
                                   'configured': fbrl_ok, 'ready': fbrl['enabled'] and fbrl_ok,
                                   'note': 'Video 1080x1920 pubblicato via /video_reels'}

        # Instagram
        ig = self.platforms['instagram']
        ig_ok = bool(ig['access_token'] and ig['account_id'])
        status['instagram'] = {'name': ig['name'], 'enabled': ig['enabled'],
                                'configured': ig_ok, 'ready': ig['enabled'] and ig_ok,
                                'note': 'Richiede immagine - post solo testo non supportati'}

        # IG Story
        igs = self.platforms['instagram_story']
        igs_ok = bool(igs['access_token'] and igs['account_id'])
        status['instagram_story'] = {'name': igs['name'], 'enabled': igs['enabled'],
                                      'configured': igs_ok, 'ready': igs['enabled'] and igs_ok,
                                      'note': 'Video 1080x1920 - link sticker non supportato via API'}

        # IG Reel
        igr = self.platforms['instagram_reel']
        igr_ok = bool(igr['access_token'] and igr['account_id'])
        status['instagram_reel'] = {'name': igr['name'], 'enabled': igr['enabled'],
                                     'configured': igr_ok, 'ready': igr['enabled'] and igr_ok,
                                     'note': 'Video 1080x1920 con musica royalty-free'}

        # Threads
        th = self.platforms['threads']
        th_ok = bool(th['access_token'])
        status['threads'] = {'name': th['name'], 'enabled': th['enabled'],
                             'configured': th_ok, 'ready': th['enabled'] and th_ok,
                             'note': 'Post di testo con scheda del link, token rinnovato da solo'}

        # RSS Twitter
        status['rss_managed'] = {
            'name': 'Twitter via RSS+IFTTT',
            'enabled': True, 'configured': True, 'ready': True,
            'feeds': [
                'https://ombradelportico.it/feed/rss/',
                'https://ombradelportico.it/feed/recenti/',
                'https://ombradelportico.it/feed/atom/'
            ]
        }
        return status


# Istanza globale del manager
social_manager = SocialMediaManager()

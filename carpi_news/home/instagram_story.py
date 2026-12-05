"""
Storia e Reel automatici Instagram per Ombra del Portico.

Riusa la pipeline di generazione video di home.facebook_reels (stesso template
grafico 1080x1920 con logo, card, badge, titolo, musica royalty-free) ma:
- Salva in media/stories/ o media/ig_reels/ a seconda del target
- CTA "Scrivi LINK" con la spiegazione del DM automatico (home/views_webhooks.py): dal
  23/11/2026 il video Instagram e' diverso da quello Facebook. La didascalia del Reel invita a
  commentare LINK (i link nelle didascalie non sono cliccabili).
- Pubblica via Instagram Graph API con media_type=STORIES o REELS

Limitazioni Meta (importanti da sapere):
- Link Sticker (lo "swipe-up") nelle Storie NON e' esposto via Graph API.
  Si puo' aggiungere solo dall'app nativa.
- La musica via Music Sticker (catalogo Meta) NON e' esposta via API.
  Quella che usiamo e' musica royalty-free embedded direttamente nel video.

Punti d'ingresso pubblici:
    from home.instagram_story import ig_story_manager, ig_reel_manager
    story_manager.publish(articolo, page_token) -> (ok, info)
    reel_manager.publish(articolo, page_token)  -> (ok, info)
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Optional, Tuple

import requests
from django.conf import settings

from home.facebook_reels import FacebookReelGenerator, ReelConfig
from home.instagram_templates import IG_CTA_DIDASCALIA, IG_CTA_INVITO, IG_CTA_PULSANTE, IG_CTA_SPIEGAZIONE
from home.reel_animato import ReelAnimatoGenerator

logger = logging.getLogger(__name__)


def _config_instagram(config: Optional[ReelConfig]) -> ReelConfig:
    """Cartella del video Instagram, uno per Storia e Reel. La schermata finale e' quella di
    Facebook ("Leggi su ombradelportico.it"); l'invito a scrivere LINK e' la riga fissa sotto
    titolo e punti (invito_testi)."""
    if config is None:
        config = ReelConfig.from_settings()
    config.output_dir_name = "ig_video"
    return config


# -----------------------------------------------------------------------------
# GENERATORS (sottoclassi che cambiano solo cta + output dir)
# -----------------------------------------------------------------------------
class InstagramStoryGenerator(ReelAnimatoGenerator):
    """Genera il video 1080x1920 destinato a Storia Instagram (15s)."""

    invito_testi = IG_CTA_INVITO

    def __init__(self, config: Optional[ReelConfig] = None):
        # Cartella condivisa con InstagramReelGenerator (stesso CTA, stesso video):
        # cosi' Story e Reel IG riusano lo stesso MP4 invece di rigenerarlo.
        super().__init__(_config_instagram(config))


class InstagramReelGenerator(ReelAnimatoGenerator):
    """Genera il video 1080x1920 destinato a Reel Instagram (15s).
    Condivide la cartella e il file di output con InstagramStoryGenerator
    perche' i due video sono identici (stesso CTA, stesso template)."""

    invito_testi = IG_CTA_INVITO

    def __init__(self, config: Optional[ReelConfig] = None):
        config = _config_instagram(config)
        config.video_fade_in_seconds = 0
        super().__init__(config)


# -----------------------------------------------------------------------------
# PUBLISHER (endpoint Instagram /media + /media_publish con media_type)
# -----------------------------------------------------------------------------
class InstagramVideoPublisher:
    """
    Pubblica un video MP4 su Instagram come Storia o Reel.

    Differenza Story vs Reel:
    - media_type=STORIES -> sparisce dopo 24h, va nelle Storie
    - media_type=REELS   -> rimane permanente, va in Feed/Reels (con caption)
    """

    GRAPH_VERSION = "v24.0"

    def __init__(self, ig_user_id: str, page_access_token: str, media_type: str = "STORIES"):
        if media_type not in ("STORIES", "REELS"):
            raise ValueError(f"media_type non valido: {media_type}")
        self.ig_user_id = ig_user_id
        self.page_token = page_access_token
        self.media_type = media_type

    def publish(self, video_url: str, caption: str = "",
                location_id: str = "",
                cover_url: str = "",
                audio_name: str = "",
                thumb_offset_ms: int = 1000,
                collaborators: str = "") -> Tuple[bool, str]:
        """
        Esegue create_container -> wait -> media_publish.

        Args:
            video_url: URL pubblico del video MP4 (Meta deve poterlo scaricare)
            caption: testo della caption (usata solo per REELS, ignorata per STORIES)

        Returns:
            (success, error_or_media_id)
        """
        try:
            # FASE 1: crea container
            create_url = f"https://graph.facebook.com/{self.GRAPH_VERSION}/{self.ig_user_id}/media"
            data = {
                "access_token": self.page_token,
                "media_type": self.media_type,
                "video_url": video_url,
            }
            if self.media_type == "REELS" and caption:
                # Caption supportata solo per Reels (max 2200 char)
                data["caption"] = caption[:2200]
            if self.media_type == "REELS":
                # Nel feed e nella griglia del profilo, non solo nella sezione Reel
                # (fino al 19/11/2026 era "false"). INSTAGRAM_REEL_SHARE_TO_FEED=False per tornare indietro.
                nel_feed = getattr(settings, "INSTAGRAM_REEL_SHARE_TO_FEED", True)
                data["share_to_feed"] = "true" if nel_feed else "false"

            # Metadati avanzati per discovery (entrambi i media_type)
            if location_id:
                data["location_id"] = location_id
            # Cover e audio_name supportati solo per REELS
            if self.media_type == "REELS":
                if cover_url:
                    data["cover_url"] = cover_url
                elif thumb_offset_ms is not None:
                    # Evita thumbnail nere quando Meta usa il frame 0 del video.
                    data["thumb_offset"] = str(max(0, int(thumb_offset_ms)))
                if audio_name:
                    data["audio_name"] = audio_name[:50]  # limite IG ~50 char
                # Account invitati a firmare il Reel (home/collaboratori_ig.py); non per le Storie
                if collaborators:
                    data["collaborators"] = collaborators

            logger.info(f"IG {self.media_type}: creazione container per {video_url}")
            create_resp = requests.post(create_url, data=data, timeout=30)
            logger.info(f"IG {self.media_type} container: {create_resp.status_code} - {create_resp.text[:500]}")

            if create_resp.status_code != 200 and self.media_type == "REELS":
                optional_keys = {"cover_url", "location_id", "audio_name", "collaborators"}
                if optional_keys.intersection(data):
                    fallback_data = {
                        key: value
                        for key, value in data.items()
                        if key not in optional_keys
                    }
                    if thumb_offset_ms is not None:
                        # Mantiene una thumbnail non nera senza dipendere da cover_url.
                        fallback_data["thumb_offset"] = str(max(0, int(thumb_offset_ms)))
                    logger.warning(
                        "IG Reel: container con metadata extra fallito, retry minimale: %s",
                        create_resp.text[:500],
                    )
                    create_resp = requests.post(create_url, data=fallback_data, timeout=30)
                    logger.info(
                        f"IG REELS fallback container: {create_resp.status_code} - "
                        f"{create_resp.text[:500]}"
                    )

            if create_resp.status_code != 200:
                return False, f"Container fallito: {create_resp.text[:500]}"

            container_id = create_resp.json().get("id")
            if not container_id:
                return False, "Container ID non ricevuto"

            # FASE 2: attendi processing (Instagram impiega tempo per i video)
            # Per i video serve un po' di tempo: 5-15s di solito basta
            ok, wait_error = self._wait_container_ready(container_id, max_wait_s=60)
            if not ok:
                if wait_error:
                    return False, wait_error
                return False, f"Container {container_id} non e' diventato READY in tempo"

            # FASE 3: pubblica. Alcuni container video IG non sono piu' leggibili
            # via GET /{container_id} anche se sono stati creati dal token corrente:
            # in quel caso il polling viene bypassato e il publish fa retry finche'
            # Meta completa la lavorazione.
            return self._publish_container(container_id)

        except requests.RequestException as e:
            return False, f"Errore HTTP: {e}"
        except Exception as e:
            logger.error(f"IG {self.media_type}: eccezione publish", exc_info=True)
            return False, str(e)

    def _wait_container_ready(self, container_id: str, max_wait_s: int = 60,
                               poll_interval_s: int = 5) -> tuple[bool, str]:
        """
        Polla lo status del container fino a 'FINISHED' o errore.
        I video Instagram passano da IN_PROGRESS -> FINISHED in ~5-15s.
        """
        url = f"https://graph.facebook.com/{self.GRAPH_VERSION}/{container_id}"
        params = {"access_token": self.page_token, "fields": "status_code,status"}
        elapsed = 0
        while elapsed < max_wait_s:
            time.sleep(poll_interval_s)
            elapsed += poll_interval_s
            try:
                resp = requests.get(url, params=params, timeout=15)
                if resp.status_code != 200:
                    error_msg = self._format_graph_error(resp)
                    logger.warning(
                        f"IG container {container_id}: poll status fallito "
                        f"{resp.status_code}: {error_msg}"
                    )
                    if self._is_rate_limited_response(resp):
                        return False, f"Meta rate limit durante poll container {container_id}: {error_msg}"
                    if self._is_container_poll_permission_error(resp):
                        logger.warning(
                            f"IG container {container_id}: status non leggibile dal token, "
                            "procedo con media_publish con retry"
                        )
                        time.sleep(10)
                        return True, ""
                    continue
                payload = resp.json()
                status_code = payload.get("status_code", "")
                logger.info(f"IG container {container_id}: status_code={status_code} (elapsed={elapsed}s)")
                if status_code == "FINISHED":
                    return True, ""
                if status_code in ("ERROR", "EXPIRED"):
                    logger.error(f"IG container in stato terminale {status_code}: {payload}")
                    return False, f"Container {container_id} in stato terminale {status_code}: {payload}"
            except requests.RequestException as e:
                logger.warning(f"IG: errore poll status {e}")
        logger.error(f"IG container {container_id}: timeout dopo {max_wait_s}s")
        return False, ""

    def _publish_container(self, container_id: str, max_wait_s: int = 90,
                           retry_interval_s: int = 10) -> Tuple[bool, str]:
        publish_url = f"https://graph.facebook.com/{self.GRAPH_VERSION}/{self.ig_user_id}/media_publish"
        publish_data = {
            "access_token": self.page_token,
            "creation_id": container_id,
        }
        elapsed = 0
        last_error = ""

        while elapsed <= max_wait_s:
            logger.warning(
                f"IG {self.media_type}: media_publish container {container_id} "
                f"(elapsed={elapsed}s)"
            )
            pub_resp = requests.post(publish_url, data=publish_data, timeout=30)
            logger.warning(
                f"IG {self.media_type} publish container {container_id}: "
                f"{pub_resp.status_code} - {pub_resp.text[:500]}"
            )

            if pub_resp.status_code == 200:
                media_id = pub_resp.json().get("id", "")
                return True, media_id

            last_error = self._format_graph_error(pub_resp)
            if not self._is_publish_retryable_response(pub_resp):
                return False, f"Publish fallito container {container_id}: {pub_resp.text[:500]}"

            time.sleep(retry_interval_s)
            elapsed += retry_interval_s

        return False, f"Publish timeout container {container_id}: {last_error}"

    @staticmethod
    def _format_graph_error(resp: requests.Response) -> str:
        try:
            payload = resp.json()
        except ValueError:
            return resp.text[:500]

        error = payload.get("error") if isinstance(payload, dict) else None
        if not isinstance(error, dict):
            return str(payload)[:500]

        message = error.get("message", "")
        code = error.get("code", "")
        subcode = error.get("error_subcode", "")
        transient = error.get("is_transient", "")
        parts = [str(message)[:300]]
        if code != "":
            parts.append(f"code={code}")
        if subcode != "":
            parts.append(f"subcode={subcode}")
        if transient != "":
            parts.append(f"is_transient={transient}")
        for header_name in ("x-app-usage", "x-page-usage", "x-business-use-case-usage"):
            header_value = resp.headers.get(header_name)
            if header_value:
                parts.append(f"{header_name}={header_value[:200]}")
        return " | ".join(part for part in parts if part)

    @staticmethod
    def _is_rate_limited_response(resp: requests.Response) -> bool:
        try:
            payload = resp.json()
        except ValueError:
            return resp.status_code == 429

        error = payload.get("error") if isinstance(payload, dict) else None
        if not isinstance(error, dict):
            return resp.status_code == 429
        return resp.status_code == 429 or error.get("code") in (4, 17, 32, 613)

    @staticmethod
    def _graph_error(resp: requests.Response) -> dict:
        try:
            payload = resp.json()
        except ValueError:
            return {}
        error = payload.get("error") if isinstance(payload, dict) else None
        return error if isinstance(error, dict) else {}

    @classmethod
    def _is_container_poll_permission_error(cls, resp: requests.Response) -> bool:
        error = cls._graph_error(resp)
        return (
            resp.status_code == 400
            and error.get("code") == 100
            and error.get("error_subcode") == 33
        )

    @classmethod
    def _is_publish_retryable_response(cls, resp: requests.Response) -> bool:
        if cls._is_rate_limited_response(resp):
            return True

        error = cls._graph_error(resp)
        message = str(error.get("message", "")).lower()
        code = error.get("code")
        subcode = error.get("error_subcode")

        retryable_fragments = (
            "not ready",
            "not finished",
            "in progress",
            "processing",
            "try again",
            "temporarily",
        )
        if any(fragment in message for fragment in retryable_fragments):
            return True

        return code in (1, 2, 4, 17, 32, 613) or subcode in (2207008, 2207027)


# -----------------------------------------------------------------------------
# FACADES: orchestrazione generazione + pubblicazione + cleanup
# -----------------------------------------------------------------------------
class _BaseIgVideoManager:
    """Base condivisa tra Story e Reel Instagram."""

    GENERATOR_CLASS = None       # da settare in subclass
    MEDIA_TYPE = None            # 'STORIES' o 'REELS'
    OUTPUT_SUBDIR = None         # 'stories' o 'ig_reels'

    def __init__(self):
        self.generator = self.GENERATOR_CLASS()

    def generate(self, articolo) -> Optional[str]:
        return self.generator.generate(articolo)

    def publish(self, articolo, page_token: str) -> Tuple[bool, str]:
        """Genera video, lo pubblica su Instagram, fa cleanup su successo."""
        ig_user_id = getattr(settings, "INSTAGRAM_ACCOUNT_ID", "")
        if not ig_user_id:
            return False, "INSTAGRAM_ACCOUNT_ID non configurato"
        if not page_token:
            return False, "Page access token mancante"

        video_path = self.generate(articolo)
        if not video_path:
            return False, "Generazione video fallita"

        # URL pubblico per Meta (deve essere accessibile da internet)
        video_filename = Path(video_path).name
        # ?v= dalla data del file: stesso nome per articolo, e Meta riusava il video gia' scaricato
        video_url = (f"https://ombradelportico.it/media/{self.OUTPUT_SUBDIR}/{video_filename}"
                     f"?v={int(Path(video_path).stat().st_mtime)}")

        caption = self._build_caption(articolo)

        # Metadati avanzati per discovery.
        # Le Stories IG accettano un set di parametri piu' stretto dei Reel:
        # il location tag viene inviato solo ai Reel per evitare reject del container.
        # Il luogo e' quello del comune dell'articolo (home/luoghi_meta.py), non sempre Carpi.
        location_id = ""
        if self.MEDIA_TYPE == "REELS":
            from home.luoghi_meta import place_id_per
            location_id = place_id_per(articolo)
        audio_name = getattr(settings, "INSTAGRAM_REEL_AUDIO_NAME", "") if self.MEDIA_TYPE == "REELS" else ""
        cover_url = self._build_cover_url(articolo) if self.MEDIA_TYPE == "REELS" else ""
        collaborators = ""
        if self.MEDIA_TYPE == "REELS":
            from home.collaboratori_ig import parametro_collaboratori
            collaborators = parametro_collaboratori(articolo)

        publisher = InstagramVideoPublisher(ig_user_id, page_token, media_type=self.MEDIA_TYPE)
        success, info = publisher.publish(
            video_url,
            caption=caption,
            location_id=location_id,
            cover_url=cover_url,
            audio_name=audio_name,
            thumb_offset_ms=1000,
            collaborators=collaborators,
        )

        if success:
            # Non eliminiamo subito: l'altra piattaforma IG (Story/Reel) potrebbe
            # ancora dover usare lo stesso file (output_dir_name='ig_video' condiviso).
            # Il cleanup periodico (management command 'cleanup_social_media') rimuove
            # i file piu' vecchi del TTL.
            logger.info(f"IG {self.MEDIA_TYPE}: file locale mantenuto per reuse cross-platform: {video_path}")
        else:
            logger.info(
                f"IG {self.MEDIA_TYPE}: mantengo file locale per debug -> {video_path} "
                f"(motivo: {info[:200]})"
            )
        return success, info

    @staticmethod
    def _cleanup_local_file(video_path: str) -> None:
        try:
            p = Path(video_path)
            if p.exists():
                size_kb = p.stat().st_size // 1024
                p.unlink()
                logger.info(f"IG: file locale rimosso {p.name} ({size_kb} KB liberati)")
        except OSError as e:
            logger.warning(f"IG: cleanup fallito per {video_path}: {e}")

    @staticmethod
    def _build_cover_url(articolo) -> str:
        """
        Genera cover thumbnail 1080x1920 per il Reel IG riusando il template
        verticale del video. Meta raccomanda 9:16 per evitare crop/spazi vuoti;
        se il Reel viene condiviso nel feed, Instagram ne ritaglia il centro 1:1.
        """
        try:
            from home.facebook_reels import FacebookReelGenerator
            import tempfile

            # La copertina e' un'immagine ferma: porta l'invito come il post con foto
            config = _config_instagram(None)
            config.cta_text = IG_CTA_PULSANTE
            config.cta_hint = IG_CTA_SPIEGAZIONE
            tmp_gen = FacebookReelGenerator(config)
            image_path = tmp_gen._resolve_image_path(articolo)
            if not image_path:
                logger.warning(f"IG Reel cover: nessuna immagine valida per {articolo.slug}")
                return ""

            covers_dir = Path(settings.BASE_DIR) / "media" / "ig_reel_covers"
            covers_dir.mkdir(parents=True, exist_ok=True)

            with tempfile.TemporaryDirectory(prefix="ig_reel_cover_") as tmpdir:
                frame_path = tmp_gen._compose_frame(
                    image_path=image_path,
                    title=articolo.titolo,
                    category=articolo.categoria or "Notizie",
                    out_dir=Path(tmpdir),
                )
                final = covers_dir / f"{articolo.slug}_cover.jpg"
                Path(frame_path).replace(final)

            url = f"https://ombradelportico.it/media/ig_reel_covers/{final.name}"
            logger.info(f"IG Reel cover: generata {url}")
            return url
        except Exception as e:
            logger.warning(f"IG Reel cover: generazione fallita ({e})")
            return ""

    @staticmethod
    def _build_reel_description_link(articolo) -> str:
        """Link tracciato da inserire nella descrizione del Reel IG."""
        try:
            from home.share_links import build_short_share_url

            url = build_short_share_url(articolo, "instagram", "reel")
        except Exception:
            url = (f"https://ombradelportico.it/articolo/{articolo.slug}/"
                   f"?utm_source=instagram&utm_medium=reel&utm_campaign=share")
        return url

    def _build_caption(self, articolo) -> str:
        """Caption del Reel IG (ignorata per Storia). Hashtag iperlocali da social_sharing."""
        sommario = (articolo.sommario or "")[:500]
        if articolo.sommario and len(articolo.sommario) > 500:
            sommario += "..."
        try:
            from home.social_sharing import social_manager
            hashtags = social_manager._get_instagram_hashtags(articolo)
        except Exception:
            hashtags = "#Carpi"
        parts = [
            articolo.titolo,
            "",
            sommario,
            "",
            IG_CTA_DIDASCALIA,
            "",
            hashtags,
        ]
        return "\n".join(p for p in parts if p is not None)[:2200]


class InstagramStoryManager(_BaseIgVideoManager):
    GENERATOR_CLASS = InstagramStoryGenerator
    MEDIA_TYPE = "STORIES"
    OUTPUT_SUBDIR = "ig_video"


class InstagramReelManager(_BaseIgVideoManager):
    GENERATOR_CLASS = InstagramReelGenerator
    MEDIA_TYPE = "REELS"
    OUTPUT_SUBDIR = "ig_video"


# Istanze condivise pronte all\'uso
ig_story_manager = InstagramStoryManager()
ig_reel_manager = InstagramReelManager()

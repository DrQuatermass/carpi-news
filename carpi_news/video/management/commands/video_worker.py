"""Worker dei video: un articolo alla volta, modelli caricati una volta sola.

    python manage.py video_worker

In produzione gira come servizio (deploy/carpi-video.service): nice 19, OMP_NUM_THREADS=1.
Prende gli id dalla coda Redis; ogni RECUPERO_MINUTI rifa' gli articoli approvati nelle ultime
RECUPERO_ORE ore senza info.json (Redis riavviato, worker fermo, approvazioni perse).
"""
import logging
import signal
import time
from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import close_old_connections
from django.utils import timezone

from home.models import Articolo
from video import archivio
from video.modelli import modelli
from video.pipeline import genera

logger = logging.getLogger('video')


class Command(BaseCommand):
    help = "Worker dei video dalle foto degli articoli (coda Redis + recupero dal database)"

    def handle(self, *args, **opts):
        cfg = settings.VIDEO
        self._fermati = False
        signal.signal(signal.SIGTERM, self._ferma)
        signal.signal(signal.SIGINT, self._ferma)

        m = modelli(cfg)
        self.stdout.write("Video worker avviato, modelli caricati")
        prossimo_recupero = 0.0
        while not self._fermati:
            if time.monotonic() >= prossimo_recupero:
                self._recupero(m, cfg)
                prossimo_recupero = time.monotonic() + 60 * cfg['RECUPERO_MINUTI']
            try:
                articolo_id = archivio.preleva(timeout=20)
            except Exception as exc:
                logger.warning("Video worker: Redis non risponde (%s), riprovo tra 30 s", exc)
                self._attendi(30)
                continue
            if articolo_id is not None:
                self._lavora(articolo_id, m)
        self.stdout.write("Video worker fermato")

    def _ferma(self, *_):
        self._fermati = True

    def _attendi(self, secondi):
        fine = time.monotonic() + secondi
        while not self._fermati and time.monotonic() < fine:
            time.sleep(1)

    def _lavora(self, articolo_id, m, forzato=None):
        close_old_connections()
        articolo = Articolo.objects.filter(pk=articolo_id).first()
        if articolo is None or not articolo.approvato:
            return
        info = genera(articolo, m, forzato)
        logger.info("Video articolo %s: %s %s %s in %ss (%s)", articolo_id, info.get('stato'),
                    info.get('effetto', ''), ','.join(info.get('formati', {}) or []),
                    info.get('tempi', {}).get('totale_s'), info.get('motivo_fallback') or info.get('errore') or '')

    def _recupero(self, m, cfg):
        close_old_connections()
        da = timezone.now() - timedelta(hours=cfg['RECUPERO_ORE'])
        ids = list(Articolo.objects.filter(approvato=True, data_pubblicazione__gte=da)
                   .order_by('-data_pubblicazione').values_list('pk', flat=True))
        mancanti = []
        for pk in ids:
            info = archivio.leggi_info(pk)
            if info is None:
                mancanti.append(pk)
            elif info.get('stato') == 'in_lavorazione':
                # c'e' un worker solo e ora non sta lavorando: quel render si e' interrotto
                # (memoria esaurita o riavvio). Non si riprova da soli, per non ricadere nel loop.
                info.update(stato='errore', errore="render interrotto (memoria esaurita o riavvio del "
                                                   "worker): rifallo con render_video")
                archivio.scrivi_info(pk, info)
                logger.warning("Video articolo %s: render interrotto, segnato come errore", pk)
        if mancanti:
            logger.info("Video worker: recupero %s articoli senza video", len(mancanti))
        for pk in mancanti:
            if self._fermati:
                return
            articolo = Articolo.objects.filter(pk=pk).first()
            if articolo is not None and articolo.has_shareable_image:
                self._lavora(pk, m)

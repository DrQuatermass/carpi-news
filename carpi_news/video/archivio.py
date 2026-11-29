"""Dove stanno i video e il loro info.json, e la coda Redis.

media/video/<id>/
    1x1.mp4 (riquadro 750x750 della foto nel template dei reel) e gli altri formati di
    settings.VIDEO['FORMATI'], ciascuno solo se la foto basta
    info.json  -> stato ('pronto' | 'errore' | 'saltato'), effetto, motivi, metriche, tempi
"""
from __future__ import annotations

import json
import re
import logging
import os
import tempfile
from pathlib import Path
from typing import Optional

from django.conf import settings

logger = logging.getLogger(__name__)

_FORMATO = re.compile(r'^\d+x\d+$')


def cartella(articolo_id: int) -> Path:
    return Path(settings.MEDIA_ROOT) / 'video' / str(int(articolo_id))


def percorso_formato(articolo_id: int, formato: str) -> Path:
    if not _FORMATO.match(str(formato)):
        raise ValueError(f"Formato non valido: {formato}")
    return cartella(articolo_id) / f'{formato}.mp4'


def url_formato(articolo_id: int, formato: str) -> str:
    return f"{settings.MEDIA_URL.rstrip('/')}/video/{int(articolo_id)}/{formato}.mp4"


def leggi_info(articolo_id: int) -> Optional[dict]:
    path = cartella(articolo_id) / 'info.json'
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        logger.warning("info.json illeggibile per articolo %s: %s", articolo_id, exc)
        return None


def scrivi_info(articolo_id: int, info: dict) -> None:
    """Scrittura atomica: chi legge vede il file vecchio o quello nuovo, mai a meta'."""
    dest = cartella(articolo_id)
    dest.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dest, prefix='.info-', suffix='.json')
    with os.fdopen(fd, 'w', encoding='utf-8') as fh:
        json.dump(info, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, dest / 'info.json')


def rimuovi_video(articolo_id: int, tranne=()) -> None:
    for path in cartella(articolo_id).glob('*.mp4'):
        if path.stem not in tranne:
            path.unlink(missing_ok=True)


def video_per_formato(articolo_id: int, formato: str) -> Optional[Path]:
    """Il file del formato se il video e' pronto e il file c'e', altrimenti None."""
    if not _FORMATO.match(str(formato)):
        return None
    info = leggi_info(articolo_id)
    if not info or info.get('stato') != 'pronto' or formato not in (info.get('formati') or {}):
        return None
    path = percorso_formato(articolo_id, formato)
    return path if path.exists() else None


# ---------------------------------------------------------------- coda Redis

def _redis():
    from django_redis import get_redis_connection
    return get_redis_connection('default')


def _chiavi():
    base = settings.VIDEO['CODA_CHIAVE']
    return base, f'{base}:insieme'


def accoda(articolo_id: int) -> bool:
    """Mette l'articolo in coda (una volta sola). False se Redis non risponde: ci pensa il recupero."""
    lista, insieme = _chiavi()
    try:
        r = _redis()
        if r.sadd(insieme, int(articolo_id)):
            r.rpush(lista, int(articolo_id))
        return True
    except Exception as exc:  # Redis giu': il worker lo ritrova col recupero periodico
        logger.warning("Video: impossibile accodare articolo %s (%s), lo recupera il worker", articolo_id, exc)
        return False


def preleva(timeout: int = 30) -> Optional[int]:
    """Prossimo articolo in coda; None allo scadere del timeout. Solleva se Redis non risponde."""
    lista, insieme = _chiavi()
    r = _redis()
    item = r.blpop([lista], timeout=timeout)
    if not item:
        return None
    articolo_id = int(item[1])
    r.srem(insieme, articolo_id)
    return articolo_id


# ---------------------------------------------------------------- anteprima nell'admin

NOMI_EFFETTI = {'ken_burns': 'Ken Burns', 'camera_a_mano': 'camera a mano', 'parallasse': 'parallasse 2.5D'}


def html_anteprima(articolo):
    """Riquadro per la scheda dell'articolo: il video che parte da solo, muto, e due righe sul perche'."""
    from django.utils.html import format_html, format_html_join

    if not articolo or not articolo.pk:
        return '-'
    nota = 'font-size: 12px; color: #666; margin: 4px 0 0;'
    info = leggi_info(articolo.pk)
    if info is None:
        if not articolo.approvato:
            return format_html('<p style="{}">Il video della foto si prepara dopo l\'approvazione.</p>', nota)
        return format_html('<p style="{}">Video in preparazione (ricarica la pagina tra un minuto).</p>', nota)
    stato = info.get('stato')
    if stato == 'in_lavorazione':
        return format_html('<p style="{}">Video in preparazione (ricarica la pagina tra un minuto).</p>', nota)
    if stato == 'saltato':
        return format_html('<p style="{}">Nessun video: {}.</p>', nota, info.get('motivo', ''))
    if stato != 'pronto':
        return format_html('<p style="{}color: #a94442;">Video non riuscito: {}</p>',
                           nota, info.get('errore', stato))
    formati = list(info.get('formati') or {})
    if not formati:
        return '-'
    primo = formati[0]
    try:
        versione = int(percorso_formato(articolo.pk, primo).stat().st_mtime)
    except OSError:
        versione = 0
    link = format_html_join(' · ', '<a href="{}?v={}" target="_blank">{}</a>',
                            ((url_formato(articolo.pk, f), versione, f.replace('x', ':')) for f in formati))
    motivo = info.get('motivo_fallback')
    return format_html(
        '<video src="{}?v={}" autoplay muted loop playsinline preload="metadata" '
        'style="height: 260px; max-width: 100%; border-radius: 4px; background: #000;"></video>'
        '<p style="{}">{} ({}) · {}{}</p>',
        url_formato(articolo.pk, primo), versione, nota,
        NOMI_EFFETTI.get(info.get('effetto'), info.get('effetto')), info.get('variante', ''), link,
        format_html(' · ripiego: {}', motivo) if motivo else '',
    )

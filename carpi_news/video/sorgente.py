"""Da quale file partire: l'originale ad alta risoluzione se c'e', poi la foto locale dell'articolo,
infine la foto remota scaricata in un file temporaneo (senza toccare l'articolo nel database)."""
from __future__ import annotations

import logging
import tempfile
from pathlib import Path
from typing import Optional

import requests

logger = logging.getLogger(__name__)


def trova_sorgente(articolo) -> tuple[Optional[Path], str, bool]:
    """(percorso, origine, temporaneo). Percorso None se l'articolo non ha una foto vera."""
    from home.image_variants import get_article_original_hd_path, get_article_source_image_path

    hd = get_article_original_hd_path(articolo)
    if hd is not None:
        return hd, 'originale_hd', False

    locale = get_article_source_image_path(articolo)
    if locale is not None:
        if 'portico_logo' in locale.name:
            return None, 'logo del sito (nessuna foto)', False
        return locale, 'locale', False

    url = (articolo.foto or '').strip()
    if url.startswith(('http://', 'https://')):
        try:
            r = requests.get(url, timeout=15, headers={'User-Agent': 'Mozilla/5.0'})
            r.raise_for_status()
        except requests.RequestException as exc:
            logger.warning("Video: foto remota non scaricabile per articolo %s: %s", articolo.pk, exc)
            return None, f'foto remota non scaricabile ({exc.__class__.__name__})', False
        tmp = tempfile.NamedTemporaryFile(prefix='video-src-', suffix='.img', delete=False)
        tmp.write(r.content)
        tmp.close()
        return Path(tmp.name), 'remota', True

    return None, 'nessuna foto', False

"""Pubblicazione degli articoli su Threads con l'API ufficiale (graph.threads.net).

Dal 2/12/2026 sostituisce l'applet RSS -> Threads di IFTTT. Ogni articolo approvato esce come
post di testo con la scheda del link (titolo e foto li legge Threads dalla pagina, come
Facebook): il testo apre con il sommario, come il post della Pagina Facebook, e il comune
dell'articolo diventa l'argomento (topic tag) del post.

Token: quello lungo dell'account Threads dura 60 giorni e si rinnova solo prima della scadenza
(e non prima di 24 ore dalla creazione). Il primo viene da THREADS_ACCESS_TOKEN nel .env; ogni
7 giorni, alla prima pubblicazione utile, si rinnova e il nuovo si salva in TokenSocial.
Controllo e rinnovo a mano: python manage.py threads_token [--rinnova].
"""
import logging
import time
from datetime import timedelta
from typing import Optional

import requests
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

logger = logging.getLogger(__name__)

API = "https://graph.threads.net/v1.0"
REFRESH_URL = "https://graph.threads.net/refresh_access_token"
NOME_TOKEN = "threads"
MAX_TESTO = 500           # limite di Threads per il testo di un post
RINNOVO_DOPO = timedelta(days=7)
CACHE_RINNOVO_FALLITO = "threads_rinnovo_fallito"
TIMEOUT = 20


def token_attuale() -> str:
    """Token rinnovato salvato nel database, altrimenti quello del .env."""
    from .models import TokenSocial

    salvato = TokenSocial.objects.filter(nome=NOME_TOKEN).first()
    if salvato and salvato.token:
        return salvato.token
    return getattr(settings, 'THREADS_ACCESS_TOKEN', '') or ''


def rinnova_token(forza: bool = False) -> Optional[str]:
    """Rinnova il token se l'ultimo rinnovo ha piu' di 7 giorni (o se forza=True).

    Restituisce il token da usare. Se il rinnovo fallisce (token del .env creato da meno di
    24 ore, rete...) si continua con quello attuale e si riprova dopo 6 ore."""
    from .models import TokenSocial

    token = token_attuale()
    if not token:
        return None

    salvato = TokenSocial.objects.filter(nome=NOME_TOKEN).first()
    if not forza:
        if salvato and salvato.aggiornato and timezone.now() - salvato.aggiornato < RINNOVO_DOPO:
            return token
        if cache.get(CACHE_RINNOVO_FALLITO):
            return token

    try:
        response = requests.get(
            REFRESH_URL,
            params={'grant_type': 'th_refresh_token', 'access_token': token},
            timeout=TIMEOUT,
        )
        dati = response.json()
    except Exception as e:
        logger.warning(f"Threads: rinnovo del token non riuscito ({e})")
        cache.set(CACHE_RINNOVO_FALLITO, True, 6 * 3600)
        return token

    nuovo = dati.get('access_token')
    if response.status_code != 200 or not nuovo:
        logger.warning(f"Threads: rinnovo del token rifiutato: {str(dati)[:300]}")
        cache.set(CACHE_RINNOVO_FALLITO, True, 6 * 3600)
        return token

    scadenza = None
    if dati.get('expires_in'):
        scadenza = timezone.now() + timedelta(seconds=int(dati['expires_in']))
    TokenSocial.objects.update_or_create(
        nome=NOME_TOKEN, defaults={'token': nuovo, 'scadenza': scadenza},
    )
    cache.delete(CACHE_RINNOVO_FALLITO)
    logger.info(f"Threads: token rinnovato, scade il {scadenza:%d/%m/%Y}" if scadenza else
                "Threads: token rinnovato")
    return nuovo


def link_post(articolo) -> str:
    """Link dell'articolo con l'etichetta per la dashboard delle visite."""
    return (
        f"https://ombradelportico.it/articolo/{articolo.slug}/"
        "?utm_source=threads&utm_medium=post&utm_campaign=share"
    )


def testo_post(articolo) -> str:
    """Sommario (come il post Facebook), poi la domanda per i commenti se ci sta.

    Il titolo lo mostra gia' la scheda del link. Senza sommario resta il titolo."""
    sommario = ' '.join((articolo.sommario or '').split())
    if not sommario:
        return (articolo.titolo or '')[:MAX_TESTO]

    spunto = ' '.join((getattr(articolo, 'spunto_social', '') or '').split())
    if spunto and len(sommario) + len(spunto) + 2 <= MAX_TESTO:
        return f"{sommario}\n\n{spunto}"
    if len(sommario) <= MAX_TESTO:
        return sommario
    taglio = sommario[:MAX_TESTO - 3]
    if ' ' in taglio[-60:]:
        taglio = taglio[:taglio.rfind(' ')]
    return taglio.rstrip(' ,;:') + '...'


def argomento(articolo) -> str:
    """Topic tag di Threads: il comune dell'articolo (1-50 caratteri, niente punti ne' &)."""
    comune = (getattr(articolo, 'comune', '') or '').strip()
    comune = comune.replace('.', '').replace('&', '').strip()
    return comune[:50]


def _errore(response) -> str:
    try:
        err = response.json().get('error', {})
        return f"{response.status_code} {err.get('code', '')} {err.get('message', response.text)}"[:500]
    except Exception:
        return f"{response.status_code} {response.text[:400]}"


def _crea_contenitore(user_id: str, token: str, testo: str, link: str, topic: str):
    dati = {
        'media_type': 'TEXT',
        'text': testo,
        'link_attachment': link,
        'access_token': token,
    }
    if topic:
        dati['topic_tag'] = topic
    return requests.post(f"{API}/{user_id}/threads", data=dati, timeout=TIMEOUT)


def _pubblica_contenitore(user_id: str, token: str, creation_id: str):
    """Pubblica il contenitore; se Threads non l'ha ancora preparato aspetta fino a 30 secondi."""
    response = None
    for tentativo in range(6):
        response = requests.post(
            f"{API}/{user_id}/threads_publish",
            data={'creation_id': creation_id, 'access_token': token},
            timeout=TIMEOUT,
        )
        if response.status_code == 200:
            return response
        time.sleep(5)
        try:
            stato = requests.get(
                f"{API}/{creation_id}",
                params={'fields': 'status,error_message', 'access_token': token},
                timeout=TIMEOUT,
            ).json()
        except Exception:
            stato = {}
        if stato.get('status') in ('ERROR', 'EXPIRED'):
            break
    return response


def pubblica_articolo(articolo) -> tuple[bool, str, str]:
    """Pubblica l'articolo su Threads.

    Returns:
        (riuscito, id del post o messaggio di errore, link pubblicato)
    """
    token = rinnova_token()
    if not token:
        return False, "THREADS_ACCESS_TOKEN mancante nel .env", ""

    user_id = getattr(settings, 'THREADS_USER_ID', '') or 'me'
    testo = testo_post(articolo)
    link = link_post(articolo)
    topic = argomento(articolo)

    try:
        response = _crea_contenitore(user_id, token, testo, link, topic)
        if response.status_code != 200 and topic:
            # Argomento rifiutato: si riprova senza, il post conta piu' del tag
            logger.warning(f"Threads: contenitore rifiutato con argomento '{topic}', riprovo senza: "
                           f"{_errore(response)}")
            response = _crea_contenitore(user_id, token, testo, link, '')
        if response.status_code != 200:
            return False, f"Threads, contenitore: {_errore(response)}", link

        creation_id = response.json().get('id')
        if not creation_id:
            return False, f"Threads, contenitore senza id: {response.text[:300]}", link

        response = _pubblica_contenitore(user_id, token, creation_id)
        if response is None or response.status_code != 200:
            return False, f"Threads, pubblicazione: {_errore(response)}", link

        post_id = response.json().get('id', '')
        logger.info(f"Articolo pubblicato su Threads ({post_id}): {articolo.titolo}")
        return True, post_id, link
    except Exception as e:
        logger.error(f"Errore Threads per '{articolo.titolo}': {e}")
        return False, f"Threads: {e}", link


def profilo(token: Optional[str] = None) -> dict:
    """Nome utente e id dell'account del token (per il comando di controllo)."""
    token = token or token_attuale()
    response = requests.get(
        f"{API}/me", params={'fields': 'id,username', 'access_token': token}, timeout=TIMEOUT,
    )
    if response.status_code != 200:
        return {'errore': _errore(response)}
    return response.json()

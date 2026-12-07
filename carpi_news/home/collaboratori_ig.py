"""Collaboratori Instagram: account invitati a firmare con Ombra carosello, foto e Reel.

Dal 2/12/2026. L'API accetta il parametro `collaborators` (al massimo 3 nomi utente) sui post
con foto, sui caroselli (solo sul contenitore principale, non sulle schede) e sui Reel; non
sulle Storie. L'invitato deve accettare dall'app: finche' non lo fa il post resta solo sul
profilo di Ombra. Gli inviti mandati via API a volte non arrivano come notifica.

Da dove vengono i nomi, in quest'ordine (al massimo 3):
1. `Articolo.ig_collaboratori` (sezione "Reel" dell'admin), scelti a mano per l'articolo;
2. `config_data["ig_collaboratori"]` del monitor d'origine (lista o testo);
3. gli account dell'elenco `CollaboratoreInstagram` legati al monitor d'origine;
4. gli account dell'elenco scelti dall'AI nella stessa chiamata che scrive i punti chiave di
   carosello e video (home/reel_animato.py, punti_per), leggendo la descrizione di ciascuno;
   la scelta si salva in `Articolo.ig_collaboratori_ai`. Se i punti erano gia' scritti a mano
   la scelta si fa con una chiamata a parte alla pubblicazione.
Dall'elenco si invita solo chi ha "Invita in automatico" acceso. I punti 2-4 valgono solo per
le categorie di COLLAB_IG_CATEGORIE (default "Cultura & Eventi" e "Sport"); i nomi scritti a
mano nell'articolo valgono per tutte.

Freno: a ogni post pubblicato si registra un `InvitoCollaboratore` per gli account dell'elenco.
`controlla_inviti` (da pubblica_programmati, al massimo ogni 2 ore, o con il comando
controlla_inviti_instagram) legge l'esito dall'API (/{media}/collaborators, invite_status).
Accettato: il conteggio torna a zero. Rifiutato, o ancora in attesa dopo COLLAB_IG_ORE_ATTESA
ore (default 72): +1. Dal 7/12/2026 il conteggio non ferma piu' nessuno (COLLAB_IG_MAX_SENZA_RISPOSTA
= 0): resta visibile nell'admin. Con un numero maggiore di zero l'account smette di essere invitato
in automatico a quel numero di inviti di fila senza risposta; riaccendendolo dall'admin il conteggio
riparte da zero.
"""
import json
import logging
import re
from datetime import timedelta

import requests
from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)

MAX_COLLABORATORI = 3
PROPRIO_ACCOUNT = 'ombra_del_portico'
_NOME = re.compile(r'^[A-Za-z0-9._]{1,30}$')
GRAPH = "https://graph.facebook.com/v24.0"


def ore_attesa() -> int:
    return int(getattr(settings, 'COLLAB_IG_ORE_ATTESA', 72))


def max_senza_risposta() -> int:
    """Inviti di fila senza risposta che fermano un account; 0 = nessun freno."""
    return int(getattr(settings, 'COLLAB_IG_MAX_SENZA_RISPOSTA', 0) or 0)


def categorie_automatiche() -> set[str]:
    """Categorie in cui si invita in automatico (monitor ed elenco); i nomi scritti a mano valgono sempre."""
    valore = getattr(settings, 'COLLAB_IG_CATEGORIE', ('Cultura & Eventi', 'Sport'))
    if isinstance(valore, str):
        valore = valore.split(',')
    return {v.strip().lower() for v in valore if v.strip()}


def inviti_automatici(articolo) -> bool:
    return (getattr(articolo, 'categoria', '') or '').strip().lower() in categorie_automatiche()


def _nomi(valore) -> list[str]:
    if not valore:
        return []
    if isinstance(valore, (list, tuple)):
        parti = [str(v) for v in valore]
    else:
        parti = re.split(r'[\s,;]+', str(valore))
    nomi = []
    for parte in parti:
        nome = parte.strip().lstrip('@').strip()
        if nome and _NOME.match(nome):
            nomi.append(nome)
    return nomi


def _senza_doppioni(nomi) -> list[str]:
    visti, risultato = set(), []
    for nome in nomi:
        chiave = nome.lower()
        if chiave in visti or chiave == PROPRIO_ACCOUNT:
            continue
        visti.add(chiave)
        risultato.append(nome)
    return risultato


def _candidati() -> list:
    from .models import CollaboratoreInstagram

    try:
        return list(CollaboratoreInstagram.objects.prefetch_related('monitor'))
    except Exception as e:  # tabella non ancora creata, database non raggiungibile...
        logger.warning(f"Collaboratori Instagram non letti: {e}")
        return []


def dal_monitor(articolo, candidati=None) -> list:
    """Account dell'elenco legati al monitor d'origine dell'articolo (invitati o fermati)."""
    monitor_id = getattr(articolo, 'monitor_origine_id', None)
    if monitor_id is None or not inviti_automatici(articolo):
        return []
    if candidati is None:
        candidati = _candidati()
    return [c for c in candidati if any(m.id == monitor_id for m in c.monitor.all())]


def candidati_ai(articolo) -> list[tuple[str, str]]:
    """[(nome utente, descrizione)] tra cui l'AI sceglie i collaboratori; vuoto fuori categoria."""
    if not inviti_automatici(articolo):
        return []
    return [(c.username, ' '.join(c.descrizione.split())) for c in _candidati()
            if c.invita and (c.descrizione or '').strip()]


def _salva_scelta(articolo, nomi) -> None:
    valore = ' '.join(nomi)
    articolo.ig_collaboratori_ai = valore
    if getattr(articolo, 'pk', None):
        type(articolo).objects.filter(pk=articolo.pk).update(ig_collaboratori_ai=valore)


def scelti_ai(articolo, scegli: bool = True):
    """Account scelti dall'AI per l'articolo. Se non sono ancora stati scelti e `scegli` e' vero,
    li fa scegliere ora (con i punti chiave se mancano, altrimenti con una chiamata a parte).
    None se non scelti (scegli falso, AI non disponibile)."""
    if not inviti_automatici(articolo):
        return []
    if getattr(articolo, 'pk', None):
        articolo.ig_collaboratori_ai = type(articolo).objects.filter(pk=articolo.pk).values_list(
            'ig_collaboratori_ai', flat=True).first()
    if getattr(articolo, 'ig_collaboratori_ai', None) is not None:
        return _nomi(articolo.ig_collaboratori_ai)
    if not scegli:
        return None
    candidati = candidati_ai(articolo)
    if not candidati:
        return []
    from .reel_animato import punti_e_tono, punti_per

    punti_per(articolo)     # se scrive i punti ora, sceglie anche i collaboratori
    if getattr(articolo, 'ig_collaboratori_ai', None) is None:
        _, _, scelti = punti_e_tono(articolo, candidati)
        if scelti is None:
            return None
        _salva_scelta(articolo, scelti)
    return _nomi(articolo.ig_collaboratori_ai)


def collaboratori_per(articolo, scegli: bool = True) -> list[str]:
    """Nomi utente da invitare: articolo, monitor, elenco legato al monitor, scelti dall'AI."""
    nomi = _nomi(getattr(articolo, 'ig_collaboratori', ''))
    if inviti_automatici(articolo):
        monitor = getattr(articolo, 'monitor_origine', None)
        if monitor is not None:
            config = getattr(monitor, 'config_data', None) or {}
            if isinstance(config, dict):
                nomi += _nomi(config.get('ig_collaboratori'))
        candidati = _candidati()
        attivi = {c.username.lower() for c in candidati if c.invita}
        nomi += [c.username for c in dal_monitor(articolo, candidati) if c.invita]
        nomi += [n for n in (scelti_ai(articolo, scegli) or []) if n.lower() in attivi]
    return _senza_doppioni(nomi)[:MAX_COLLABORATORI]


def fermati_per(articolo) -> list[str]:
    """Account legati al monitor dell'articolo che non si invitano piu' in automatico."""
    return [c.username for c in dal_monitor(articolo) if not c.invita]


def parametro_collaboratori(articolo) -> str:
    """Valore del parametro `collaborators` (array JSON), vuoto se non ce ne sono."""
    nomi = collaboratori_per(articolo)
    return json.dumps(nomi) if nomi else ''


def registra_inviti(articolo, media_id: str) -> None:
    """Dopo un post Instagram riuscito: un invito per ogni account dell'elenco tra i collaboratori.

    Chi e' stato scritto a mano e non e' nell'elenco non si registra (nessun freno da applicare)."""
    from .models import CollaboratoreInstagram, InvitoCollaboratore

    if not media_id:
        return
    try:
        nomi = {n.lower() for n in collaboratori_per(articolo, scegli=False)}
        if not nomi:
            return
        for c in CollaboratoreInstagram.objects.all():
            if c.username.lower() not in nomi:
                continue
            invito, _ = InvitoCollaboratore.objects.get_or_create(collaboratore=c, articolo=articolo)
            if media_id not in invito.media_ids:
                invito.media_ids = (invito.media_ids or []) + [media_id]
                invito.save(update_fields=['media_ids'])
    except Exception as e:
        logger.warning(f"Inviti Instagram non registrati per l'articolo {getattr(articolo, 'id', '?')}: {e}")


def _stati_dal_post(media_id: str, token: str) -> dict:
    """{username minuscolo: invite_status minuscolo} dei collaboratori di un post."""
    risposta = requests.get(f"{GRAPH}/{media_id}/collaborators",
                            params={'fields': 'username,invite_status', 'access_token': token}, timeout=20)
    if risposta.status_code != 200:
        raise RuntimeError(f"{risposta.status_code} {risposta.text[:200]}")
    return {(d.get('username') or '').lower(): (d.get('invite_status') or '').lower()
            for d in risposta.json().get('data', [])}


def controlla_inviti(token: str = None, adesso=None) -> dict:
    """Aggiorna gli inviti in attesa con l'esito letto da Instagram e applica il freno.

    Returns: conteggio degli stati assegnati in questo giro."""
    from .models import InvitoCollaboratore

    adesso = adesso or timezone.now()
    if token is None:
        from .social_sharing import social_manager
        token = social_manager._get_page_access_token(
            settings.FACEBOOK_ACCESS_TOKEN, settings.FACEBOOK_PAGE_ID)
    if not token:
        logger.warning("Inviti Instagram: token della Pagina non disponibile")
        return {}

    esiti = {}
    for invito in InvitoCollaboratore.objects.filter(stato='attesa').select_related('collaboratore'):
        nome = invito.collaboratore.username.lower()
        stati = []
        try:
            for media_id in invito.media_ids or []:
                stati.append(_stati_dal_post(media_id, token).get(nome))
        except Exception as e:
            logger.warning(f"Inviti Instagram: esito non letto per {invito}: {e}")
            continue

        if 'accepted' in stati:
            nuovo = 'accettato'
        elif stati and all(s is None for s in stati):
            nuovo = 'non_inviato'      # Meta ha tolto i collaboratori e il post e' uscito senza
        elif 'declined' in stati and 'pending' not in stati:
            nuovo = 'rifiutato'
        elif adesso - invito.creato >= timedelta(hours=ore_attesa()):
            nuovo = 'rifiutato' if 'declined' in stati else 'scaduto'
        else:
            nuovo = 'attesa'

        invito.controllato = adesso
        invito.stato = nuovo
        invito.save(update_fields=['stato', 'controllato'])
        if nuovo != 'attesa':
            esiti[nuovo] = esiti.get(nuovo, 0) + 1
            _aggiorna_collaboratore(invito.collaboratore, nuovo, adesso)
    return esiti


def _aggiorna_collaboratore(c, esito: str, adesso) -> None:
    if esito == 'accettato':
        c.senza_risposta = 0
        c.ultimo_accettato = adesso
        c.save(update_fields=['senza_risposta', 'ultimo_accettato', 'aggiornato'])
    elif esito in ('rifiutato', 'scaduto'):
        c.senza_risposta += 1
        campi = ['senza_risposta', 'aggiornato']
        limite = max_senza_risposta()
        if limite > 0 and c.invita and c.senza_risposta >= limite:
            c.invita = False
            riga = (f"Fermato in automatico il {timezone.localtime(adesso):%d/%m/%Y}: "
                    f"{c.senza_risposta} inviti di fila senza risposta.")
            c.note = f"{c.note}\n{riga}".strip()
            campi += ['invita', 'note']
            logger.info(f"Collaboratore Instagram @{c.username} fermato: {riga}")
        c.save(update_fields=campi)

"""Collaboratori Instagram: account invitati a firmare con Ombra carosello, foto e Reel.

Dal 2/12/2026. L'API accetta il parametro `collaborators` (al massimo 3 nomi utente) sui post
con foto, sui caroselli (solo sul contenitore principale, non sulle schede) e sui Reel; non
sulle Storie. L'invitato deve accettare dall'app: finche' non lo fa il post resta solo sul
profilo di Ombra. Gli inviti mandati via API a volte non arrivano come notifica, quindi
conviene avvisare chi deve accettare.

Da dove vengono i nomi:
- `Articolo.ig_collaboratori` (sezione "Reel" dell'admin), scelti a mano per l'articolo;
- `config_data["ig_collaboratori"]` del monitor d'origine (lista o testo), per gli account che
  hanno accettato di co-firmare tutti i pezzi di quella fonte (es. teatro, biblioteca).
Inviare inviti a chi non li ha chiesti rischia il blocco: i fissi solo con il loro consenso.
"""
import json
import re

MAX_COLLABORATORI = 3
PROPRIO_ACCOUNT = 'ombra_del_portico'
_NOME = re.compile(r'^[A-Za-z0-9._]{1,30}$')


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


def collaboratori_per(articolo) -> list[str]:
    """Nomi utente da invitare: prima quelli dell'articolo, poi i fissi del monitor."""
    nomi = _nomi(getattr(articolo, 'ig_collaboratori', ''))
    monitor = getattr(articolo, 'monitor_origine', None)
    if monitor is not None:
        config = getattr(monitor, 'config_data', None) or {}
        if isinstance(config, dict):
            nomi += _nomi(config.get('ig_collaboratori'))

    visti, risultato = set(), []
    for nome in nomi:
        chiave = nome.lower()
        if chiave in visti or chiave == PROPRIO_ACCOUNT:
            continue
        visti.add(chiave)
        risultato.append(nome)
    return risultato[:MAX_COLLABORATORI]


def parametro_collaboratori(articolo) -> str:
    """Valore del parametro `collaborators` (array JSON), vuoto se non ce ne sono."""
    nomi = collaboratori_per(articolo)
    return json.dumps(nomi) if nomi else ''

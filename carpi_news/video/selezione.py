"""Scelta deterministica dell'effetto: effetto forzato -> effetto della categoria -> Ken Burns.

Ogni candidato passa i controlli di qualita'; il primo che li passa vince. Ken Burns non fallisce mai,
ma cambia variante: lento sulle locandine, avvicinamento al volto sui ritratti, panoramica sulle foto
di gruppo, altrimenti verso il volto o il baricentro della saliency. Le metriche arrivano gia'
calcolate (pipeline.analizza).
"""
from __future__ import annotations

EFFETTI = ('ken_burns', 'camera_a_mano', 'parallasse')


def _verifica(effetto: str, qc: dict, cfg: dict) -> str | None:
    """None se l'effetto si puo' usare, altrimenti il motivo."""
    if effetto == 'ken_burns':
        return None
    if qc['testo_frazione'] >= cfg['TESTO_MOLTO']:
        return f"molto testo ({qc['testo_frazione']:.0%} della foto)"
    # ritratto: la parallasse a deformazione piegherebbe il volto; con la foto 3D a strati invece e' il
    # caso migliore (se gli strati non riescono, render_formato ripiega sull'avvicinamento al volto)
    if qc['area_volto'] >= cfg['VOLTO_AREA_RITRATTO'] and not (effetto == 'parallasse' and cfg.get('PARALLASSE_STRATI')):
        return f"ritratto (volto {qc['area_volto']:.0%} della foto)"
    if effetto == 'camera_a_mano' and qc.get('n_volti', 0) >= cfg['GRUPPO_VOLTI']:
        return f"foto di gruppo ({qc['n_volti']} volti): l'avvicinamento taglierebbe le persone ai lati"
    if effetto == 'parallasse':
        if qc['profondita_escursione'] < cfg['PROFONDITA_ESCURSIONE_MIN']:
            return f"profondita' piatta (escursione {qc['profondita_escursione']:.2f})"
        if qc['parallasse_ampiezza'] < cfg['PARALLASSE_AMPIEZZA_MIN']:
            return (f"parallasse troppo debole senza stirare i bordi "
                    f"(ampiezza utile {qc['parallasse_ampiezza']:.4f})")
    return None


def variante_ken_burns(qc: dict, cfg: dict) -> str:
    if qc['testo_frazione'] >= cfg['TESTO_MOLTO']:
        return 'lento_testo'
    if qc['area_volto'] >= cfg['VOLTO_AREA_RITRATTO']:
        return 'push_in_volto'
    if qc.get('n_volti', 0) >= cfg['GRUPPO_VOLTI']:
        return 'gruppo'
    return qc.get('punto_origine', 'saliency')  # 'volto' o 'saliency'


def scegli(categoria: str, qc: dict, cfg: dict, forzato: str | None = None) -> dict:
    if forzato:
        if forzato not in EFFETTI:
            raise ValueError(f"Effetto sconosciuto: {forzato} (ammessi: {', '.join(EFFETTI)})")
        avviso = _verifica(forzato, qc, cfg)
        return {
            'effetto': forzato,
            'variante': variante_ken_burns(qc, cfg) if forzato == 'ken_burns' else 'forzato',
            'catena': [{'effetto': forzato, 'esito': 'forzato', 'avviso': avviso}],
            'motivo_fallback': None,
        }

    candidati = []
    for effetto in (cfg['EFFETTO_PER_CATEGORIA'].get(categoria, 'ken_burns'), 'ken_burns'):
        if effetto in EFFETTI and effetto not in candidati:
            candidati.append(effetto)

    catena, scartati = [], []
    for effetto in candidati:
        motivo = _verifica(effetto, qc, cfg)
        if motivo is None:
            catena.append({'effetto': effetto, 'esito': 'scelto'})
            return {
                'effetto': effetto,
                'variante': variante_ken_burns(qc, cfg) if effetto == 'ken_burns' else 'standard',
                'catena': catena,
                'motivo_fallback': '; '.join(scartati) or None,
            }
        catena.append({'effetto': effetto, 'esito': 'scartato', 'motivo': motivo})
        scartati.append(f'{effetto}: {motivo}')
    raise AssertionError('ken_burns non puo\' essere scartato')  # pragma: no cover

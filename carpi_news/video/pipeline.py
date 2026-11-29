"""Dalla foto dell'articolo ai file mp4: analisi, scelta dell'effetto, render, info.json."""
from __future__ import annotations

import gc
import logging
import os
import subprocess
import time
import traceback
from pathlib import Path

import cv2
import numpy as np
from django.conf import settings
from django.utils import timezone

from . import archivio, effetti, qc as controlli, strati
from .selezione import scegli
from .sorgente import trova_sorgente

logger = logging.getLogger(__name__)

VERSIONE = 1
LATO_MAX_LAVORO = 2560      # oltre non serve: a zoom massimo il 9:16 usa ~2400 px di altezza
DENSITA_MAX_RENDER = 1.35   # pixel di sorgente per pixel d'uscita oltre i quali si rimpicciolisce prima


def _leggi_immagine(path: Path) -> np.ndarray:
    img = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if img is None:  # formati che OpenCV non legge (GIF, AVIF...): passa da Pillow
        from PIL import Image
        with Image.open(path) as im:
            img = cv2.cvtColor(np.asarray(im.convert('RGB')), cv2.COLOR_RGB2BGR)
    return img


def _k(W, H, OW, OH):
    return min(W / OW, H / OH)


def scegli_formati(W: int, H: int, cfg: dict) -> tuple[dict, dict]:
    """Formati da produrre {nome: (OW, OH, upscale)} e scartati {nome: motivo}."""
    prodotti, scartati = {}, {}
    for nome, (OW, OH) in cfg['FORMATI'].items():
        up = 1 / _k(W, H, OW, OH)
        if up <= cfg['UPSCALE_MAX']:
            prodotti[nome] = (OW, OH, round(up, 3))
        else:
            scartati[nome] = (f"foto {W}x{H}: servirebbe ingrandire {up:.2f}x "
                              f"(massimo {cfg['UPSCALE_MAX']:.2f}x)")
    if not prodotti:
        for nome, (OW, OH) in (cfg.get('FORMATO_RIPIEGO') or {}).items():
            prodotti[nome] = (OW, OH, round(1 / _k(W, H, OW, OH), 3))
    return prodotti, scartati


def analizza(img: np.ndarray, modelli, cfg: dict, formati: dict) -> tuple[dict, np.ndarray]:
    """Metriche di qualita' e profondita' normalizzata della foto (gia' senza bande)."""
    H, W = img.shape[:2]
    volti = modelli.volti(img)
    testo = modelli.testo(img)
    raw = modelli.profondita(img)
    escursione = controlli.escursione_profondita(raw)
    d = controlli.normalizza_profondita(raw)
    del raw
    s_unit = controlli.stiramento_unitario(d, img, volti)
    dimensioni = [(OW, OH) for OW, OH, _ in formati.values()] or list(cfg['FORMATI'].values())
    ww_max = max(OW * _k(W, H, OW, OH) for OW, OH in dimensioni)
    amp = controlli.ampiezza_parallasse(s_unit, ww_max, cfg)
    sal = controlli.baricentro_saliency(img, d)
    punto, origine = controlli.punto_interesse(volti, sal)
    gruppo = controlli.volti_del_gruppo(volti, cfg['GRUPPO_RAPPORTO_AREA'])
    return {
        'volti': volti,
        'gruppo': gruppo,
        'n_volti': len(gruppo),
        'area_volto': round(controlli.area_volto(volti), 4),
        'testo_frazione': round(testo, 4),
        'profondita_escursione': round(escursione, 3),
        'stiramento_unitario': round(s_unit, 6),
        'parallasse_ampiezza': round(amp, 4),
        'saliency': [round(v, 3) for v in sal],
        'punto': [round(v, 3) for v in punto],
        'punto_origine': origine,
    }, d


def _movimento(scelta: dict, qc: dict, d: np.ndarray, inq: effetti.Inquadratura, cfg: dict):
    durata = float(cfg['DURATA_S'])
    centro = (0.5, 0.5)
    punto = tuple(qc['punto'])

    def verso(f):
        return (effetti.lerp(centro[0], punto[0], f), effetti.lerp(centro[1], punto[1], f))

    effetto, variante = scelta['effetto'], scelta['variante']
    if effetto == 'camera_a_mano':
        return effetti.camera_a_mano(inq, durata, verso(0.2), verso(0.6), cfg['MANO_ZOOM'],
                                     cfg['MANO_AMPIEZZA_PX'], cfg['MANO_ROTAZIONE_GRADI'])
    if effetto == 'parallasse':
        h, w = d.shape
        x0, x1 = int(max(0, punto[0] - 0.08) * w), int(min(1, punto[0] + 0.08) * w) + 1
        y0, y1 = int(max(0, punto[1] - 0.08) * h), int(min(1, punto[1] + 0.08) * h) + 1
        fuoco = float(np.median(d[y0:y1, x0:x1]))
        amp = max(qc['parallasse_ampiezza'], cfg['PARALLASSE_AMPIEZZA_MIN'])
        return effetti.parallasse(inq, durata, d, verso(0.5), cfg['PARALLASSE_ZOOM'], amp, fuoco,
                                  cfg.get('PARALLASSE_AVVICINAMENTO', 0.0), cfg.get('PARALLASSE_RILIEVO', 0.0))
    if variante == 'push_in_volto':
        return effetti.ken_burns(inq, durata, punto, punto, cfg['PUSH_IN_ZOOM'])
    larga = inq.W / inq.H >= cfg['PANORAMICA_RAPPORTO'] * inq.OW / inq.OH
    alta = inq.H / inq.W >= cfg['PANORAMICA_RAPPORTO'] * inq.OH / inq.OW
    if variante in ('lento_testo', 'gruppo') and (larga or alta):
        # Come il template dei reel con le foto larghe: la finestra scorre da un capo all'altro
        # (della foto per le grafiche, del gruppo per le persone), cosi' non si taglia nessuno.
        if variante == 'gruppo':
            volti = qc.get('gruppo') or qc['volti']
            x0, x1 = min(v['x'] + v['w'] / 2 for v in volti), max(v['x'] + v['w'] / 2 for v in volti)
            y0, y1 = min(v['y'] + v['h'] / 2 for v in volti), max(v['y'] + v['h'] / 2 for v in volti)
        else:
            x0 = y0 = 0.0
            x1 = y1 = 1.0
        if larga:
            y = punto[1] if variante == 'lento_testo' else (y0 + y1) / 2
            da, a = (x0, y), (x1, y)
        else:
            da, a = ((x0 + x1) / 2, y0), ((x0 + x1) / 2, y1)
        return effetti.ken_burns(inq, durata, da, a, cfg['PANORAMICA_ZOOM'])
    if variante == 'lento_testo':
        return effetti.ken_burns(inq, durata, verso(0.3), verso(0.6), cfg['KB_LENTO_ZOOM'])
    if variante == 'gruppo':  # gruppo che sta nella finestra: avvicinamento leggero al centro del gruppo
        volti = qc.get('gruppo') or qc['volti']
        c = (sum(v['x'] + v['w'] / 2 for v in volti) / len(volti), sum(v['y'] + v['h'] / 2 for v in volti) / len(volti))
        return effetti.ken_burns(inq, durata, c, c, cfg['KB_LENTO_ZOOM'])
    return effetti.ken_burns(inq, durata, verso(0.3), punto, cfg['KB_ZOOM'])


def _codifica(frames, OW: int, OH: int, out: Path, cfg: dict) -> None:
    import imageio_ffmpeg
    tmp = out.with_name(f'.{out.stem}.tmp.mp4')
    cmd = [imageio_ffmpeg.get_ffmpeg_exe(), '-y', '-loglevel', 'error',
           '-f', 'rawvideo', '-pix_fmt', 'bgr24', '-s', f'{OW}x{OH}', '-r', str(cfg['FPS']), '-i', '-',
           '-c:v', 'libx264', '-preset', cfg['FFMPEG_PRESET'], '-crf', str(cfg['FFMPEG_CRF']),
           '-pix_fmt', 'yuv420p', '-movflags', '+faststart', '-threads', str(cfg['FFMPEG_THREADS']),
           '-an', str(tmp)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        for f in frames:
            proc.stdin.write(f.tobytes())
        proc.stdin.close()
        err = proc.stderr.read().decode('utf-8', 'replace')
        if proc.wait() != 0:
            raise RuntimeError(f"ffmpeg ha fallito: {err[-800:]}")
    except BaseException:
        proc.kill()
        tmp.unlink(missing_ok=True)
        raise
    os.replace(tmp, out)


def render_formato(img: np.ndarray, d: np.ndarray, OW: int, OH: int, scelta: dict, qc: dict,
                   cfg: dict, out: Path) -> tuple[str, str]:
    """Scrive il video e restituisce (effetto, variante) usati davvero: la foto 3D a strati puo'
    rinunciare, e un ritratto ammesso solo per gli strati ripiega sull'avvicinamento al volto."""
    H, W = img.shape[:2]
    k = _k(W, H, OW, OH)
    if k > DENSITA_MAX_RENDER:  # rimpicciolire prima con INTER_AREA evita l'aliasing del remap
        f = DENSITA_MAX_RENDER / k
        img = cv2.resize(img, (max(1, int(W * f)), max(1, int(H * f))), interpolation=cv2.INTER_AREA)
        d = cv2.resize(d, (img.shape[1], img.shape[0]), interpolation=cv2.INTER_AREA)
    inq = effetti.Inquadratura(img.shape[1], img.shape[0], OW, OH)
    if scelta['effetto'] == 'parallasse' and cfg.get('PARALLASSE_STRATI'):
        # solo con un volto grande in primo piano: sulle 20 foto in parallasse del 29/11/2026 gli strati
        # erano puliti sui ritratti (volto 9-12% della foto) e difettosi sulle scene (palco, piazza)
        livelli = strati.prepara(img, d, cfg) if qc['area_volto'] >= cfg['STRATI_VOLTO_MIN'] else None
        if livelli is not None:
            _codifica(strati.fotogrammi(livelli, inq, float(cfg['DURATA_S']), cfg['FPS'], tuple(qc['punto']),
                                        cfg['PARALLASSE_ZOOM'], cfg), OW, OH, out, cfg)
            return 'parallasse', 'strati'
        if qc['area_volto'] >= cfg['VOLTO_AREA_RITRATTO']:
            scelta = dict(scelta, effetto='ken_burns', variante='push_in_volto')
    mappa = _movimento(scelta, qc, d, inq, cfg)
    n = int(round(cfg['DURATA_S'] * cfg['FPS']))

    def frames():
        for i in range(n):
            mx, my = mappa(i / cfg['FPS'])
            yield cv2.remap(img, mx, my, cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT)

    _codifica(frames(), OW, OH, out, cfg)
    return scelta['effetto'], scelta['variante']


def genera(articolo, modelli, forzato: str | None = None, cfg: dict | None = None) -> dict:
    """Produce i video dell'articolo e scrive info.json. Non solleva: gli errori finiscono nell'info."""
    cfg = cfg or settings.VIDEO
    inizio = time.monotonic()
    info = {'versione': VERSIONE, 'articolo_id': articolo.pk, 'titolo': articolo.titolo,
            'categoria': articolo.categoria, 'creato': timezone.now().isoformat(timespec='seconds')}
    sorgente_tmp = None
    # segnaposto: se il processo muore a meta' (memoria), il worker lo trova e non ci riprova in loop
    archivio.scrivi_info(articolo.pk, dict(info, stato='in_lavorazione'))
    try:
        path, origine, temporaneo = trova_sorgente(articolo)
        sorgente_tmp = path if temporaneo else None
        if path is None:
            info.update(stato='saltato', motivo=origine)
            archivio.scrivi_info(articolo.pk, info)
            return info

        img = _leggi_immagine(path)
        oh, ow = img.shape[:2]
        info['sorgente'] = {'origine': origine, 'file': path.name if not temporaneo else articolo.foto,
                            'larghezza': ow, 'altezza': oh}
        if max(oh, ow) > LATO_MAX_LAVORO:
            f = LATO_MAX_LAVORO / max(oh, ow)
            img = cv2.resize(img, (int(ow * f), int(oh * f)), interpolation=cv2.INTER_AREA)

        scala = ow / img.shape[1]  # da pixel di lavoro a pixel dell'originale
        bande = controlli.rileva_bande(img, cfg['BANDE_RAPPORTO'], cfg['BANDE_MIN'])
        if bande['presenti']:
            img = controlli.ritaglia(img, bande['riquadro'])
        H, W = img.shape[:2]
        # risoluzione utile della foto vera (senza bande) in pixel dell'originale
        Wu, Hu = int(round(W * scala)), int(round(H * scala))
        formati, scartati = scegli_formati(Wu, Hu, cfg)
        info['sorgente'].update(utile_larghezza=Wu, utile_altezza=Hu)
        if not formati:
            info.update(stato='saltato', formati_scartati=scartati,
                        motivo='foto troppo piccola: ' + '; '.join(scartati.values()))
            archivio.rimuovi_video(articolo.pk)
            archivio.scrivi_info(articolo.pk, info)
            return info

        t_qc = time.monotonic()
        metriche, d = analizza(img, modelli, cfg, formati)
        metriche['bande'] = bande
        scelta = scegli(articolo.categoria, metriche, cfg, forzato)
        info.update(effetto=scelta['effetto'], variante=scelta['variante'], catena=scelta['catena'],
                    motivo_fallback=scelta['motivo_fallback'], qc=metriche,
                    formati_scartati=scartati, tempi={'analisi_s': round(time.monotonic() - t_qc, 2)})

        cartella = archivio.cartella(articolo.pk)
        cartella.mkdir(parents=True, exist_ok=True)
        prodotti = {}
        for nome, (OW, OH, up) in formati.items():
            t = time.monotonic()
            # effetto e variante usati davvero (la foto 3D a strati puo' rinunciare)
            info['effetto'], info['variante'] = render_formato(img, d, OW, OH, scelta, metriche, cfg,
                                                               archivio.percorso_formato(articolo.pk, nome))
            prodotti[nome] = {'file': f'{nome}.mp4', 'larghezza': OW, 'altezza': OH, 'upscale': up,
                              'motivo': ('foto sufficiente' if nome in cfg['FORMATI']
                                         else 'ripiego: foto troppo piccola per i formati scelti')}
            info['tempi'][f'render_{nome}_s'] = round(time.monotonic() - t, 2)
        archivio.rimuovi_video(articolo.pk, tranne=prodotti)  # formati di un render precedente
        info.update(stato='pronto', formati=prodotti)
    except Exception as exc:
        logger.error("Video: errore per articolo %s: %s", articolo.pk, exc, exc_info=True)
        info.update(stato='errore', errore=f'{exc.__class__.__name__}: {exc}',
                    traccia=traceback.format_exc(limit=4)[-1500:])
    finally:
        if sorgente_tmp is not None:
            sorgente_tmp.unlink(missing_ok=True)
        info.setdefault('tempi', {})['totale_s'] = round(time.monotonic() - inizio, 2)
        gc.collect()
    archivio.scrivi_info(articolo.pk, info)
    return info

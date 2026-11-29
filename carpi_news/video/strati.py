"""Foto 3D a due strati (dal 29/11/2026): soggetto e sfondo si muovono separatamente.

La parallasse a deformazione (effetti.parallasse) sposta i pixel di un'immagine sola: oltre un paio
di punti percentuali i bordi tra soggetto e sfondo si stirano, e a quell'ampiezza nel reel la foto
sembrava ferma. Qui invece:
1. la profondita' separa il primo piano (soglia di Otsu, bordo sfumato);
2. lo sfondo dietro il primo piano si ricostruisce (cv2.inpaint a bassa risoluzione: viene sfocato,
   ma se ne scopre solo una striscia sottile);
3. il primo piano si avvicina alla camera molto piu' dello sfondo (es. +14% contro +3%), ancorato al
   soggetto, e i due strati scorrono di lato in versi opposti.
Il movimento parte veloce e rallenta (ease-out): si vede dal primo fotogramma, che e' quello che
decide se chi scorre si ferma. Nessun modello in piu' oltre a quello della profondita'.
"""
from __future__ import annotations

import cv2
import numpy as np

from . import effetti

LATO_INPAINT = 480          # lato lungo della ricostruzione dello sfondo (piu' grande = piu' lento)


def ease_out(x: float) -> float:
    """Parte a velocita' piena e arriva fermo (cubica)."""
    x = min(max(x, 0.0), 1.0)
    return 1.0 - (1.0 - x) ** 3


def maschera_primo_piano(d: np.ndarray, frazione_min: float, frazione_max: float):
    """Primo piano = profondita' sopra la soglia di Otsu. None se e' troppo piccolo o troppo grande
    (foto senza un soggetto staccato: meglio la parallasse semplice)."""
    d8 = np.clip(d * 255, 0, 255).astype(np.uint8)
    soglia, m = cv2.threshold(d8, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    frazione = float((m > 0).mean())
    if not frazione_min <= frazione <= frazione_max:
        return None, frazione
    return m, frazione


def bordo_netto(d: np.ndarray, m: np.ndarray, salto: float = 0.12) -> float:
    """Quota del bordo del primo piano che cade su un salto vero di profondita' (escursione locale
    >= `salto` in un intorno dell'1% del lato). Bassa = la soglia taglia una superficie continua
    (pavimento, palco, prato): i due strati la spezzerebbero in due con una cucitura visibile."""
    if m is None or not m.any():
        return 0.0
    lato = max(3, int(max(d.shape) * 0.01)) | 1
    k = np.ones((lato, lato), np.uint8)
    escursione = cv2.dilate(d, k) - cv2.erode(d, k)
    bordo = cv2.morphologyEx(m, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8)) > 0
    # i lati della foto non sono un bordo vero
    bordo[:2, :] = bordo[-2:, :] = False
    bordo[:, :2] = bordo[:, -2:] = False
    if not bordo.any():
        return 0.0
    return float((escursione[bordo] >= salto).mean())


def prepara(img: np.ndarray, d: np.ndarray, cfg: dict):
    """Strati pronti per il render: sfondo ricostruito, primo piano e alfa sfumata (float32 0-1)."""
    H, W = img.shape[:2]
    m, frazione = maschera_primo_piano(d, cfg['STRATI_FRAZIONE_MIN'], cfg['STRATI_FRAZIONE_MAX'])
    if m is None or bordo_netto(d, m) < cfg['STRATI_BORDO_NETTO_MIN']:
        return None
    lato = max(H, W)
    sfuma = max(1.5, lato * 0.0025)
    alfa = cv2.GaussianBlur(m.astype(np.float32) / 255.0, (0, 0), sfuma)

    # sfondo: si ricostruisce la zona del primo piano allargata (il bordo sfumato e l'alone
    # della profondita' non devono finire nello sfondo), a bassa risoluzione
    allarga = max(3, int(lato * 0.02)) | 1
    buco = cv2.dilate(m, np.ones((allarga, allarga), np.uint8))
    f = min(1.0, LATO_INPAINT / lato)
    piccolo = cv2.resize(img, (max(1, int(W * f)), max(1, int(H * f))), interpolation=cv2.INTER_AREA)
    buco_p = cv2.resize(buco, (piccolo.shape[1], piccolo.shape[0]), interpolation=cv2.INTER_NEAREST)
    rifatto = cv2.inpaint(piccolo, buco_p, 7, cv2.INPAINT_TELEA)
    rifatto = cv2.GaussianBlur(rifatto, (0, 0), 2.0)
    rifatto = cv2.resize(rifatto, (W, H), interpolation=cv2.INTER_CUBIC)
    peso = cv2.GaussianBlur(buco.astype(np.float32) / 255.0, (0, 0), sfuma)[..., None]
    sfondo = (img.astype(np.float32) * (1 - peso) + rifatto.astype(np.float32) * peso).astype(np.uint8)

    ys, xs = np.nonzero(m)
    return {'sfondo': sfondo, 'primo': img, 'alfa': alfa, 'frazione': round(frazione, 3),
            'baricentro': (float(xs.mean()) / W, float(ys.mean()) / H)}


def _matrice(inq: effetti.Inquadratura, cx: float, cy: float, s: float) -> np.ndarray:
    """Affine uscita -> sorgente (per WARP_INVERSE_MAP) della finestra di centro (cx, cy) e zoom s."""
    f = inq.k / s
    return np.float32([[f, 0, cx - 0.5 - f * inq.OW / 2], [0, f, cy - 0.5 - f * inq.OH / 2]])


def fotogrammi(strati: dict, inq: effetti.Inquadratura, durata: float, fps: int, ancora, zoom: float,
               cfg: dict):
    """Generatore dei fotogrammi BGR (OW x OH). `ancora`: punto del soggetto (frazioni) che resta
    fermo mentre il primo piano si avvicina; `zoom`: inquadratura di partenza."""
    ax, ay = ancora[0] * inq.W, ancora[1] * inq.H
    c0x, c0y = inq.limita(*effetti._px(inq, (0.5, 0.5)), zoom)
    # partenza un po' spostata verso il soggetto, come l'inquadratura delle altre varianti
    c0x, c0y = inq.limita(effetti.lerp(c0x, ax, 0.35), effetti.lerp(c0y, ay, 0.35), zoom)
    ww = inq.larghezza_finestra / zoom
    z_sfondo, z_primo = cfg['STRATI_ZOOM_SFONDO'], cfg['STRATI_ZOOM_PRIMO']
    orbita = cfg['STRATI_ORBITA'] * ww
    verso = 1.0 if ax >= c0x else -1.0          # si scorre verso il soggetto
    n = int(round(durata * fps))
    flag = cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP
    for i in range(n):
        e = ease_out(i / max(1, n - 1))
        sb = zoom * (1 + z_sfondo * e)
        sf = zoom * (1 + z_primo * e)
        bx, by = inq.limita(c0x + verso * orbita * 0.5 * e, c0y, sb)
        # primo piano: il punto d'ancora resta dove lo mette lo sfondo, il resto cresce intorno
        fx = ax + (bx - ax) * sb / sf - verso * orbita * 0.5 * e
        fy = ay + (by - ay) * sb / sf
        mb, mf = _matrice(inq, bx, by, sb), _matrice(inq, fx, fy, sf)
        sfondo = cv2.warpAffine(strati['sfondo'], mb, (inq.OW, inq.OH), flags=flag, borderMode=cv2.BORDER_REFLECT)
        primo = cv2.warpAffine(strati['primo'], mf, (inq.OW, inq.OH), flags=flag, borderMode=cv2.BORDER_REFLECT)
        a = cv2.warpAffine(strati['alfa'], mf, (inq.OW, inq.OH), flags=flag, borderMode=cv2.BORDER_CONSTANT,
                           borderValue=0)[..., None]
        yield (sfondo * (1 - a) + primo * a).astype(np.uint8)

"""Controlli di qualita' sulla foto, tutti locali e deterministici.

1. bande di riempimento (sfocate o in tinta unita) ai lati -> si anima solo la foto vera;
2. volti (YuNet, in modelli.py) -> ritratto se il volto piu' grande supera VOLTO_AREA_RITRATTO;
3. testo (rilevatore DB PP-OCRv3, in modelli.py) -> locandine, grafiche e comunicati;
4. profondita' piatta: escursione (p95 - p5) / p95 della profondita' inversa grezza;
5. stiramento della parallasse: gradiente dello spostamento pesato sui bordi forti -> ampiezza massima;
6. punto d'interesse: volto piu' grande, altrimenti baricentro della saliency (spectral residual)
   pesata con la profondita' (piu' peso a cio' che e' vicino).
"""
from __future__ import annotations

import cv2
import numpy as np


# ---------------------------------------------------------------- 1. bande

def _bande_1d(varianza: np.ndarray, rapporto: float) -> tuple[float, float]:
    n = len(varianza)
    k = max(3, n // 80)
    v = np.convolve(varianza, np.ones(k) / k, mode='same')
    centro = v[int(n * 0.35):int(n * 0.65)]
    rif = float(np.median(centro)) if len(centro) else 0.0
    if rif <= 1e-6:
        return 0.0, 0.0
    bassa = v < rapporto * rif

    def dal_bordo(mask):
        i = 0
        while i < len(mask) and mask[i]:
            i += 1
        return i / n

    return dal_bordo(bassa), dal_bordo(bassa[::-1])


def _cucitura_dritta(lap_abs: np.ndarray, frazione: float, quota_righe: float = 0.8) -> bool:
    """True se in almeno `quota_righe` delle righe c'e' un salto netto entro +-2% dal bordo della banda.

    Il bordo di una foto incollata e' un salto in ogni riga (anche dove la foto e' liscia, perche'
    sfondo e foto non combaciano); il bordo di un palco buio c'e' solo nelle righe del soggetto.
    """
    h, w = lap_abs.shape
    bordo = int(round(frazione * w))
    toll = max(2, int(0.02 * w))
    soglia = max(4.0, float(np.percentile(lap_abs, 90)) * 0.27)
    fascia = lap_abs[:, max(0, bordo - toll):min(w, bordo + toll + 1)]
    return float(np.mean((fascia > soglia).any(axis=1))) >= quota_righe


def rileva_bande(img_bgr: np.ndarray, rapporto: float, minimo: float) -> dict:
    """Bande di riempimento ai lati (sfocate o in tinta unita) e riquadro della foto vera (x0, y0, x1, y1).

    Una banda conta solo se c'e' da entrambi i lati, quasi simmetrica e con un bordo dritto: i
    riempimenti sono centrati, uno sfondo liscio da una parte sola (bokeh, cielo, palco buio) e' parte
    della foto. Sopra e sotto non si cercano: sulle 200 foto di prova davano solo falsi allarmi
    (sfocato del fuoco, cielo). Taratura del 29/11/2026 su 200 foto di media/images/downloaded e sulle
    stesse incollate con _foto_intera_su_sfondo: 59 bande su 73 trovate, nessun falso allarme.
    """
    h, w = img_bgr.shape[:2]
    scala = 400.0 / max(h, w)
    g = cv2.cvtColor(cv2.resize(img_bgr, (max(8, int(w * scala)), max(8, int(h * scala))),
                                interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    lap = cv2.Laplacian(g, cv2.CV_32F, ksize=3)
    sx, dx = _bande_1d(lap.var(axis=0), rapporto)
    ok = min(sx, dx) >= minimo and abs(sx - dx) <= 0.06 and sx + dx < 0.8
    if ok:
        mappa = np.abs(lap)
        # Il confine di una foto incollata su uno sfondo e' un salto in quasi ogni riga
        ok = _cucitura_dritta(mappa, sx) and _cucitura_dritta(mappa[:, ::-1], dx)
    if not ok:
        sx = dx = 0.0
    m = 2 / 400.0  # un po' di margine verso l'interno per non tenere il bordo della sfocatura
    box = (sx + m if sx else 0.0, 0.0, 1 - dx - m if dx else 1.0, 1.0)
    return {'sinistra': round(sx, 3), 'destra': round(dx, 3), 'presenti': bool(sx),
            'riquadro': [round(v, 4) for v in box]}


def ritaglia(img: np.ndarray, riquadro) -> np.ndarray:
    h, w = img.shape[:2]
    x0, y0, x1, y1 = riquadro
    return img[int(round(y0 * h)):int(round(y1 * h)), int(round(x0 * w)):int(round(x1 * w))]


# ---------------------------------------------------------------- 2. volti

def volto_principale(volti: list[dict]) -> dict | None:
    return max(volti, key=lambda v: v['w'] * v['h']) if volti else None


def volti_del_gruppo(volti: list[dict], rapporto: float) -> list[dict]:
    """Volti grandi almeno `rapporto` del principale: in una foto in posa sono tutti simili, in una
    d'azione restano i protagonisti e non il pubblico o la panchina sullo sfondo."""
    v = volto_principale(volti)
    if not v:
        return []
    minimo = rapporto * v['w'] * v['h']
    return [f for f in volti if f['w'] * f['h'] >= minimo]


def area_volto(volti: list[dict]) -> float:
    v = volto_principale(volti)
    return float(v['w'] * v['h']) if v else 0.0


# ---------------------------------------------------------------- 3. testo

def frazione_poligoni(poligoni, larghezza: int, altezza: int) -> float:
    """Frazione dell'immagine coperta dalle righe di testo trovate dal modello (modelli.testo)."""
    if not len(poligoni):
        return 0.0
    mask = np.zeros((altezza, larghezza), np.uint8)
    for p in poligoni:
        cv2.fillPoly(mask, [np.asarray(p, np.int32)], 1)
    return float(mask.mean())


# ---------------------------------------------------------------- 4. profondita'

def escursione_profondita(raw: np.ndarray) -> float:
    p5, p95 = np.percentile(raw, [5, 95])
    if p95 <= 1e-6:
        return 0.0
    return float((p95 - p5) / p95)


def normalizza_profondita(raw: np.ndarray) -> np.ndarray:
    """0 (lontano) .. 1 (vicino), smussata per ridurre gli strappi ai bordi del soggetto (come fx.py)."""
    lo, hi = np.percentile(raw, [2, 98])
    d = np.clip((raw - lo) / max(hi - lo, 1e-6), 0, 1).astype(np.float32)
    sigma = max(2.0, 6.0 * max(raw.shape) / 1280.0)
    return cv2.GaussianBlur(d, (0, 0), sigma)


# ---------------------------------------------------------------- 5. stiramento

def stiramento_unitario(d: np.ndarray, img_bgr: np.ndarray, volti: list[dict]) -> float:
    """Stiramento per 1 px di spostamento massimo: p99.5 di |grad d| x peso dei bordi.

    Lo spostamento della parallasse e' (d - fuoco) x A px, quindi il suo gradiente e' A x |grad d|.
    Dove la foto e' liscia lo stiramento non si vede: il peso va da 0.15 (zone piatte) a 1 (bordi
    forti e volti). Stiramento per ampiezza A = A x valore restituito.
    """
    h, w = d.shape
    gy, gx = np.gradient(d)
    grad = np.sqrt(gx * gx + gy * gy)
    g = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
    g = cv2.GaussianBlur(g, (0, 0), 1.0)
    sob = cv2.magnitude(cv2.Sobel(g, cv2.CV_32F, 1, 0), cv2.Sobel(g, cv2.CV_32F, 0, 1))
    bordi = np.clip(sob / max(float(np.percentile(sob, 99)), 1e-6), 0, 1)
    peso = 0.15 + 0.85 * bordi
    for v in volti:
        x0, y0 = int(v['x'] * w), int(v['y'] * h)
        peso[y0:y0 + int(v['h'] * h), x0:x0 + int(v['w'] * w)] = 1.0
    return float(np.percentile(grad * peso, 99.5))


def ampiezza_parallasse(s_unitario: float, larghezza_finestra: float, cfg: dict) -> float:
    """Ampiezza (frazione della larghezza inquadrata) ridotta finche' lo stiramento sta sotto soglia."""
    amp = float(cfg['PARALLASSE_AMPIEZZA'])
    if s_unitario <= 1e-9:
        return amp
    a_max_px = float(cfg['PARALLASSE_STIRAMENTO_MAX']) / s_unitario
    return min(amp, a_max_px / max(larghezza_finestra, 1.0))


# ---------------------------------------------------------------- 6. punto d'interesse

def baricentro_saliency(img_bgr: np.ndarray, d: np.ndarray | None) -> tuple[float, float]:
    h, w = img_bgr.shape[:2]
    scala = 320.0 / max(h, w)
    piccola = cv2.resize(img_bgr, (max(8, int(w * scala)), max(8, int(h * scala))), interpolation=cv2.INTER_AREA)
    sal = cv2.saliency.StaticSaliencySpectralResidual_create()
    ok, mappa = sal.computeSaliency(piccola)
    if not ok:
        return 0.5, 0.5
    mappa = cv2.GaussianBlur(mappa.astype(np.float32), (0, 0), 3)
    if d is not None:
        dd = cv2.resize(d, (mappa.shape[1], mappa.shape[0]), interpolation=cv2.INTER_AREA)
        mappa = mappa * (0.3 + 0.7 * dd)
    soglia = np.percentile(mappa, 90)
    pesi = np.where(mappa >= soglia, mappa, 0)
    tot = float(pesi.sum())
    if tot <= 0:
        return 0.5, 0.5
    ys, xs = np.mgrid[0:mappa.shape[0], 0:mappa.shape[1]]
    return (float((pesi * (xs + 0.5)).sum() / tot / mappa.shape[1]),
            float((pesi * (ys + 0.5)).sum() / tot / mappa.shape[0]))


def punto_interesse(volti: list[dict], saliency: tuple[float, float]) -> tuple[tuple[float, float], str]:
    v = volto_principale(volti)
    if v:
        # occhi un po' sopra il centro del riquadro del volto
        return (v['x'] + v['w'] / 2, v['y'] + v['h'] * 0.42), 'volto'
    return saliency, 'saliency'

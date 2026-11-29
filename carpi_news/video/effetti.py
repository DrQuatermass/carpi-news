"""Movimenti di camera su una foto ferma, ripresi da fx.py e generalizzati a qualsiasi formato.

Ogni effetto e' una funzione t -> (map_x, map_y) in coordinate float della sorgente, da passare a
cv2.remap (niente zoompan di ffmpeg: arrotonda e fa tremare). L'inquadratura a zoom 1 e' la finestra
piu' grande del formato d'uscita che sta nella foto; il centro viene sempre tenuto dentro la foto,
anche con la rotazione, cosi' non compaiono bordi riflessi.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import cv2
import numpy as np


def ease(x):
    """Ease-in-out coseno 0..1."""
    return 0.5 - 0.5 * np.cos(np.pi * np.clip(x, 0, 1))


def lerp(a, b, p):
    return a + (b - a) * p


@dataclass
class Inquadratura:
    W: int          # sorgente
    H: int
    OW: int         # uscita
    OH: int

    def __post_init__(self):
        # pixel di sorgente per pixel d'uscita a zoom 1
        self.k = min(self.W / self.OW, self.H / self.OH)
        u = np.arange(self.OW, dtype=np.float32) - self.OW / 2 + 0.5
        v = np.arange(self.OH, dtype=np.float32) - self.OH / 2 + 0.5
        self.gu, self.gv = np.meshgrid(u, v)

    @property
    def larghezza_finestra(self) -> float:
        return self.OW * self.k

    @property
    def upscale(self) -> float:
        """Ingrandimento a zoom 1 (1 = pixel per pixel)."""
        return 1.0 / self.k

    def limita(self, cx, cy, s, rot=0.0):
        """Sposta il centro quanto basta perche' la finestra (ruotata) resti dentro la foto."""
        hx = self.OW * self.k / (2 * s)
        hy = self.OH * self.k / (2 * s)
        c, sn = abs(math.cos(rot)), abs(math.sin(rot))
        ex, ey = hx * c + hy * sn, hx * sn + hy * c
        cx = min(max(cx, ex), self.W - ex) if 2 * ex < self.W else self.W / 2
        cy = min(max(cy, ey), self.H - ey) if 2 * ey < self.H else self.H / 2
        return cx, cy

    def finestra(self, cx, cy, s, rot=0.0):
        cx, cy = self.limita(cx, cy, s, rot)
        # limita() lavora sui bordi dei pixel (la foto va da 0 a W), remap sui centri (da 0 a W-1)
        cx, cy = cx - 0.5, cy - 0.5
        f = self.k / s
        if rot:
            c, sn = math.cos(rot), math.sin(rot)
            mx = cx + (c * self.gu - sn * self.gv) * f
            my = cy + (sn * self.gu + c * self.gv) * f
        else:
            mx = cx + self.gu * f
            my = cy + self.gv * f
        return mx.astype(np.float32, copy=False), my.astype(np.float32, copy=False)


def _px(inq: Inquadratura, punto):
    return punto[0] * inq.W, punto[1] * inq.H


def ken_burns(inq: Inquadratura, durata: float, da, a, zoom):
    """Avvicinamento con spostamento da `da` ad `a` (frazioni della foto), zoom (s0, s1)."""
    (x0, y0), (x1, y1) = _px(inq, da), _px(inq, a)
    s0, s1 = zoom

    def mappa(t):
        p = float(ease(t / durata))
        return inq.finestra(lerp(x0, x1, p), lerp(y0, y1, p), lerp(s0, s1, p))
    return mappa


def camera_a_mano(inq: Inquadratura, durata: float, da, a, zoom, ampiezza_px: float,
                  rotazione_gradi: float, seme: int = 3):
    """Push-in con tremolio: somma di sinusoidi su posizione (+-ampiezza_px d'uscita) e rotazione."""
    rng = np.random.default_rng(seme)
    fr = rng.uniform(0.3, 2.2, (3, 4))
    ph = rng.uniform(0, 2 * np.pi, (3, 4))
    w = np.array([1, .6, .35, .2])
    (x0, y0), (x1, y1) = _px(inq, da), _px(inq, a)
    s0, s1 = zoom
    rot_max = math.radians(rotazione_gradi)

    def rumore(t, j):
        return float((w * np.sin(2 * np.pi * fr[j] * t + ph[j])).sum() / w.sum())

    def mappa(t):
        p = float(ease(t / durata))
        s = lerp(s0, s1, p)
        f = inq.k / s  # da pixel d'uscita a pixel di sorgente
        cx = lerp(x0, x1, p) + ampiezza_px * f * rumore(t, 0)
        cy = lerp(y0, y1, p) + ampiezza_px * f * rumore(t, 1)
        return inq.finestra(cx, cy, s, rot_max * rumore(t, 2))
    return mappa


def parallasse(inq: Inquadratura, durata: float, profondita: np.ndarray, centro, zoom: float,
               ampiezza: float, fuoco: float, avvicinamento: float = 0.0, rilievo: float = 0.0):
    """Parallasse 2.5D: la camera scorre di lato una volta sola (da -1 a +1, con easing) e ogni pixel
    si sposta in proporzione a (profondita' - fuoco): il piano a profondita' `fuoco` resta fermo.

    `ampiezza` e' una frazione della larghezza inquadrata. `avvicinamento`: zoom in piu' a fine video
    (0.08 = da `zoom` a `zoom` * 1.08). `rilievo`: durante l'avvicinamento il primo piano si ingrandisce
    piu' dello sfondo (scala 1 + rilievo * (profondita' - fuoco)), che e' quel che fa sembrare la foto
    in tre dimensioni. Dal 29/11/2026: prima andava avanti e indietro (seno) senza zoom, e a 0.022
    sembrava ferma.
    """
    cx, cy = _px(inq, centro)
    sx, sy = inq.finestra(cx, cy, zoom)
    dd = cv2.remap(profondita, sx, sy, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
    rel = dd - fuoco
    kx = rel * (ampiezza * inq.larghezza_finestra)
    ky = kx * 0.25
    wx, wy = float(sx.mean()), float(sy.mean())   # centro della finestra
    dx, dy = sx - wx, sy - wy

    def mappa(t):
        e = float(ease(t / durata))
        p = lerp(-1.0, 1.0, e)
        scala = (1.0 + avvicinamento * e) * (1.0 + rilievo * e * rel)
        return wx + dx / scala - kx * p, wy + dy / scala - ky * p
    return mappa


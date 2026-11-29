"""Modelli ONNX locali, caricati una volta sola per processo (il worker li tiene in memoria).

- Depth Anything V2 small (onnx-community/depth-anything-v2-small, onnx/model.onnx):
  profondita' inversa relativa (valori alti = vicino). Picco ~560 MB a 518 px.
- YuNet (opencv_zoo, face_detection_yunet_2023mar.onnx): volti, ~230 KB.
- DB PP-OCRv3 (opencv_zoo, text_detection_en_ppocrv3_2023may.onnx): righe di testo, ~2,4 MB.
  L'euristica MSER scambiava per testo mattoni, recinzioni e squadre in posa (prova del 29/11/2026).
"""
from __future__ import annotations

import logging
import os
import threading
from pathlib import Path

import cv2
import numpy as np

logger = logging.getLogger(__name__)

_MEAN = np.array([0.485, 0.456, 0.406], np.float32)
_STD = np.array([0.229, 0.224, 0.225], np.float32)


class ModelliMancanti(RuntimeError):
    pass


class Modelli:
    def __init__(self, cfg: dict):
        import onnxruntime as ort

        cartella = Path(cfg['MODELLI_DIR'])
        depth_path = cartella / cfg['MODELLO_PROFONDITA']
        volti_path = cartella / cfg['MODELLO_VOLTI']
        testo_path = cartella / cfg['MODELLO_TESTO']
        mancanti = [str(p) for p in (depth_path, volti_path, testo_path) if not p.exists()]
        if mancanti:
            raise ModelliMancanti("Modelli video mancanti: " + ", ".join(mancanti)
                                  + " (vedi docs/VIDEO_DEPLOY.md)")

        threads = int(os.getenv('VIDEO_ONNX_THREADS', os.getenv('OMP_NUM_THREADS', '1')) or 1)
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = threads
        opts.inter_op_num_threads = 1
        opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        # Senza arena la memoria torna al sistema tra un job e l'altro (picco uguale, residuo minore)
        opts.enable_cpu_mem_arena = False
        self._depth = ort.InferenceSession(str(depth_path), sess_options=opts,
                                           providers=['CPUExecutionProvider'])
        self._depth_input = self._depth.get_inputs()[0].name
        self._lato = int(cfg.get('PROFONDITA_LATO', 518))
        self._volti_path = str(volti_path)
        self._volti_score = float(cfg['VOLTO_SCORE_MIN'])
        self._testo = cv2.dnn.TextDetectionModel_DB(str(testo_path))
        self._testo.setBinaryThreshold(0.3)
        self._testo.setPolygonThreshold(0.5)
        self._testo.setMaxCandidates(200)
        self._testo.setUnclipRatio(1.5)
        cv2.setNumThreads(threads)
        logger.info("Video: modelli caricati da %s (thread ONNX %s)", cartella, threads)

    def profondita(self, img_bgr: np.ndarray) -> np.ndarray:
        """Profondita' inversa grezza (float32) alla risoluzione dell'immagine."""
        h, w = img_bgr.shape[:2]
        lato = self._lato
        # lato corto = `lato`, lato lungo al massimo il doppio (panorami: meglio un po' deformati che 2 GB)
        if h <= w:
            th, tw = lato, min(w * lato / h, 2 * lato)
        else:
            tw, th = lato, min(h * lato / w, 2 * lato)
        th = max(14, int(round(th / 14)) * 14)
        tw = max(14, int(round(tw / 14)) * 14)
        x = cv2.resize(cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB), (tw, th), interpolation=cv2.INTER_AREA)
        x = (x.astype(np.float32) / 255.0 - _MEAN) / _STD
        x = np.ascontiguousarray(x.transpose(2, 0, 1)[None], dtype=np.float32)
        d = self._depth.run(None, {self._depth_input: x})[0][0]
        return cv2.resize(d.astype(np.float32), (w, h), interpolation=cv2.INTER_CUBIC)

    def volti(self, img_bgr: np.ndarray) -> list[dict]:
        """Volti come dict x, y, w, h (frazioni dell'immagine) e score."""
        h, w = img_bgr.shape[:2]
        scala = min(1.0, 800.0 / max(h, w))
        piccola = cv2.resize(img_bgr, (max(1, int(w * scala)), max(1, int(h * scala))),
                             interpolation=cv2.INTER_AREA) if scala < 1 else img_bgr
        ph, pw = piccola.shape[:2]
        det = cv2.FaceDetectorYN.create(self._volti_path, '', (pw, ph), self._volti_score, 0.3, 50)
        _, faces = det.detect(piccola)
        out = []
        for f in (faces if faces is not None else []):
            x, y, fw, fh = (float(v) for v in f[:4])
            out.append({'x': max(0.0, x / pw), 'y': max(0.0, y / ph), 'w': fw / pw, 'h': fh / ph,
                        'score': round(float(f[-1]), 3)})
        return out

    def testo(self, img_bgr: np.ndarray) -> float:
        """Frazione della foto coperta da righe di testo (lato lungo a 736 px, multipli di 32)."""
        from .qc import frazione_poligoni
        h, w = img_bgr.shape[:2]
        s = 736.0 / max(h, w)
        tw, th = max(32, int(round(w * s / 32)) * 32), max(32, int(round(h * s / 32)) * 32)
        self._testo.setInputParams(1 / 255.0, (tw, th), (122.67891434, 116.66876762, 104.00698793), False)
        poligoni, _ = self._testo.detect(cv2.resize(img_bgr, (tw, th), interpolation=cv2.INTER_AREA))
        return frazione_poligoni(poligoni, tw, th)


_istanza = None
_lock = threading.Lock()


def modelli(cfg: dict) -> Modelli:
    global _istanza
    with _lock:
        if _istanza is None:
            _istanza = Modelli(cfg)
        return _istanza

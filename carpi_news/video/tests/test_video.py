"""Test dell'app video: controlli di qualita', scelta dell'effetto, formati, movimenti, coda, render.

Le fixture sono quattro foto vere ridotte (media/images/downloaded, 29/11/2026):
- ritratto_bande.jpg: ritratto su fondo scuro incollato su bande sfocate (_foto_intera_su_sfondo);
- piazza.jpg: mercato in piazza Matteotti;  - sport.jpg: Carpi-Campobasso;
- locandina.jpg: grafica dell'Emilia Food Fest.
I test con i modelli ONNX veri partono solo se i modelli sono in VIDEO['MODELLI_DIR'].
"""
import json
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock, skipUnless

import cv2
import numpy as np
from django.conf import settings
from django.test import SimpleTestCase, TestCase, override_settings

from video import archivio, effetti, pipeline, qc
from video.selezione import scegli

FIX = Path(__file__).parent / 'fixtures'
CFG = settings.VIDEO


def leggi(nome):
    img = cv2.imread(str(FIX / nome))
    assert img is not None, nome
    return img


def metriche(**kw):
    base = {'testo_frazione': 0.0, 'area_volto': 0.0, 'profondita_escursione': 0.95,
            'parallasse_ampiezza': 0.015, 'punto_origine': 'saliency'}
    base.update(kw)
    return base


def modelli_presenti():
    d = Path(CFG['MODELLI_DIR'])
    return all((d / CFG[k]).exists() for k in ('MODELLO_PROFONDITA', 'MODELLO_VOLTI', 'MODELLO_TESTO'))


class BandeTest(SimpleTestCase):
    def test_ritratto_con_bande_sfocate(self):
        b = qc.rileva_bande(leggi('ritratto_bande.jpg'), CFG['BANDE_RAPPORTO'], CFG['BANDE_MIN'])
        self.assertTrue(b['presenti'])
        # foto 4:5 al centro di un 16:9: bande di (1 - 0.45) / 2 = 0.275 per lato
        self.assertAlmostEqual(b['sinistra'], 0.275, delta=0.02)
        self.assertAlmostEqual(b['destra'], 0.275, delta=0.02)

    def test_foto_senza_bande(self):
        for nome in ('piazza.jpg', 'sport.jpg', 'locandina.jpg'):
            with self.subTest(nome):
                b = qc.rileva_bande(leggi(nome), CFG['BANDE_RAPPORTO'], CFG['BANDE_MIN'])
                self.assertFalse(b['presenti'], b)

    def test_sfondo_liscio_da_un_lato_non_e_banda(self):
        img = leggi('piazza.jpg').copy()
        img[:, :200] = cv2.GaussianBlur(img[:, :200], (0, 0), 25)
        self.assertFalse(qc.rileva_bande(img, CFG['BANDE_RAPPORTO'], CFG['BANDE_MIN'])['presenti'])

    def test_ritaglio(self):
        img = np.zeros((100, 200, 3), np.uint8)
        self.assertEqual(qc.ritaglia(img, (0.25, 0, 0.75, 1)).shape[:2], (100, 100))


class ProfonditaTest(SimpleTestCase):
    def test_escursione_piatta_e_profonda(self):
        self.assertAlmostEqual(qc.escursione_profondita(np.full((50, 50), 3.0, np.float32)), 0.0)
        gradiente = np.tile(np.linspace(0.1, 10, 50, dtype=np.float32), (50, 1))
        self.assertGreater(qc.escursione_profondita(gradiente), 0.8)

    def test_stiramento_nullo_su_profondita_costante(self):
        d = np.full((120, 160), 0.5, np.float32)
        self.assertAlmostEqual(qc.stiramento_unitario(d, leggi('piazza.jpg')[:120, :160], []), 0.0)

    def test_ampiezza_ridotta_dallo_stiramento(self):
        cfg = dict(CFG, PARALLASSE_AMPIEZZA=0.022, PARALLASSE_STIRAMENTO_MAX=0.35)
        # spostamento massimo ammesso 0.35 / 0.01 = 35 px su una finestra di 1000 px -> 0.035,
        # oltre l'ampiezza di partenza: resta 0.022
        self.assertAlmostEqual(qc.ampiezza_parallasse(0.01, 1000, cfg), 0.022)
        # 0.35 / 0.05 = 7 px su 1000 -> 0.007
        self.assertAlmostEqual(qc.ampiezza_parallasse(0.05, 1000, cfg), 0.007)

    def test_baricentro_saliency_sul_soggetto(self):
        img = np.full((300, 400, 3), 120, np.uint8)
        cv2.circle(img, (320, 80), 25, (255, 255, 255), -1)
        x, y = qc.baricentro_saliency(img, None)
        self.assertGreater(x, 0.6)
        self.assertLess(y, 0.45)

    def test_punto_interesse_preferisce_il_volto(self):
        volti = [{'x': 0.1, 'y': 0.1, 'w': 0.1, 'h': 0.2, 'score': 0.9},
                 {'x': 0.6, 'y': 0.2, 'w': 0.2, 'h': 0.3, 'score': 0.9}]
        punto, origine = qc.punto_interesse(volti, (0.5, 0.5))
        self.assertEqual(origine, 'volto')
        self.assertAlmostEqual(punto[0], 0.7)
        self.assertAlmostEqual(qc.area_volto(volti), 0.06)


class SelezioneTest(SimpleTestCase):
    def test_effetto_di_categoria(self):
        self.assertEqual(scegli('Sport', metriche(), CFG)['effetto'], 'camera_a_mano')
        s = scegli('Cultura & Eventi', metriche(), CFG)
        self.assertEqual(s['effetto'], 'parallasse')
        self.assertIsNone(s['motivo_fallback'])
        self.assertEqual(scegli('Cronaca', metriche(), CFG)['effetto'], 'ken_burns')
        self.assertEqual(scegli('Categoria sconosciuta', metriche(), CFG)['effetto'], 'ken_burns')

    def test_locandina_solo_ken_burns_lento(self):
        s = scegli('Sport', metriche(testo_frazione=0.2), CFG)
        self.assertEqual((s['effetto'], s['variante']), ('ken_burns', 'lento_testo'))
        self.assertIn('molto testo', s['motivo_fallback'])

    def test_ritratto_solo_push_in(self):
        cfg = dict(CFG, PARALLASSE_STRATI=False)
        s = scegli('Cultura & Eventi', metriche(area_volto=0.2, punto_origine='volto'), cfg)
        self.assertEqual((s['effetto'], s['variante']), ('ken_burns', 'push_in_volto'))
        self.assertIn('ritratto', s['motivo_fallback'])
        s = scegli('Sport', metriche(area_volto=0.2, punto_origine='volto'), CFG)   # camera a mano: no
        self.assertEqual((s['effetto'], s['variante']), ('ken_burns', 'push_in_volto'))

    def test_ritratto_ammesso_alla_parallasse_con_gli_strati(self):
        s = scegli('Cultura & Eventi', metriche(area_volto=0.2, punto_origine='volto'),
                   dict(CFG, PARALLASSE_STRATI=True))
        self.assertEqual(s['effetto'], 'parallasse')

    def test_parallasse_scartata_per_profondita_piatta(self):
        s = scegli('Cultura & Eventi', metriche(profondita_escursione=0.4), CFG)
        self.assertEqual(s['effetto'], 'ken_burns')
        self.assertIn("profondita' piatta", s['motivo_fallback'])
        self.assertEqual([c['esito'] for c in s['catena']], ['scartato', 'scelto'])

    def test_parallasse_scartata_per_ampiezza_troppo_bassa(self):
        s = scegli('Cultura & Eventi', metriche(parallasse_ampiezza=0.002), CFG)
        self.assertEqual(s['effetto'], 'ken_burns')
        self.assertIn('troppo debole', s['motivo_fallback'])

    def test_ken_burns_verso_il_volto(self):
        self.assertEqual(scegli('Cronaca', metriche(area_volto=0.03, punto_origine='volto'), CFG)['variante'],
                         'volto')

    def test_effetto_forzato_passa_ma_registra_l_avviso(self):
        s = scegli('Cronaca', metriche(testo_frazione=0.3), CFG, forzato='parallasse')
        self.assertEqual(s['effetto'], 'parallasse')
        self.assertIn('molto testo', s['catena'][0]['avviso'])
        with self.assertRaises(ValueError):
            scegli('Cronaca', metriche(), CFG, forzato='dolly')


SCHERMO_INTERO = dict(CFG, FORMATI={'9x16': (1080, 1920), '4x5': (1080, 1350)},
                      FORMATO_RIPIEGO={'16x9': (1280, 720)})


class FormatiTest(SimpleTestCase):
    def test_riquadro_del_template(self):
        # 750x750 col limite di 1.5x: basta un lato corto di 500 px
        self.assertEqual(list(pipeline.scegli_formati(900, 557, CFG)[0]), ['1x1'])
        prodotti, scartati = pipeline.scegli_formati(450, 327, CFG)
        self.assertEqual(prodotti, {})
        self.assertIn('servirebbe ingrandire 2.29x', scartati['1x1'])

    def test_schermo_intero_foto_piccola_ripiega_sul_16x9(self):
        prodotti, scartati = pipeline.scegli_formati(450, 327, SCHERMO_INTERO)
        self.assertEqual(list(prodotti), ['16x9'])
        self.assertIn('servirebbe ingrandire', scartati['9x16'])

    def test_schermo_intero_foto_verticale_grande(self):
        prodotti, scartati = pipeline.scegli_formati(1440, 2560, SCHERMO_INTERO)
        self.assertEqual(set(prodotti), {'9x16', '4x5'})
        self.assertEqual(scartati, {})

    def test_schermo_intero_orizzontale_media_solo_4x5(self):
        # 9:16 da 1600x1200: finestra alta 1200 per 1920 px -> 1.6x, oltre il limite
        prodotti, _ = pipeline.scegli_formati(1600, 1200, SCHERMO_INTERO)
        self.assertEqual(list(prodotti), ['4x5'])


class EffettiTest(SimpleTestCase):
    def _dentro(self, inq, mx, my):
        self.assertGreaterEqual(float(mx.min()), -0.5)
        self.assertLessEqual(float(mx.max()), inq.W - 0.5)
        self.assertGreaterEqual(float(my.min()), -0.5)
        self.assertLessEqual(float(my.max()), inq.H - 0.5)

    def test_ease(self):
        self.assertAlmostEqual(float(effetti.ease(0)), 0.0)
        self.assertAlmostEqual(float(effetti.ease(0.5)), 0.5)
        self.assertAlmostEqual(float(effetti.ease(1)), 1.0)

    def test_ken_burns_resta_nella_foto_anche_verso_l_angolo(self):
        inq = effetti.Inquadratura(1600, 1200, 1080, 1350)
        mappa = effetti.ken_burns(inq, 6.0, (0.5, 0.5), (0.98, 0.02), (1.04, 1.22))
        for t in (0, 3, 6):
            self._dentro(inq, *mappa(t))

    def test_camera_a_mano_ruota_ma_resta_nella_foto(self):
        inq = effetti.Inquadratura(1280, 1600, 1080, 1350)
        mappa = effetti.camera_a_mano(inq, 6.0, (0.1, 0.1), (0.9, 0.9), (1.08, 1.24), 5.0, 0.7)
        for t in np.linspace(0, 6, 13):
            self._dentro(inq, *mappa(t))

    def test_parallasse_ferma_il_piano_a_fuoco(self):
        inq = effetti.Inquadratura(800, 450, 640, 360)
        d = np.tile(np.linspace(0, 1, 800, dtype=np.float32), (450, 1))
        mappa = effetti.parallasse(inq, 6.0, d, (0.5, 0.5), 1.10, 0.02, 0.5)
        mx0, _ = mappa(0)
        mx1, _ = mappa(6.0)  # da un capo all'altro dello scorrimento
        spost = mx1 - mx0
        self.assertLess(abs(float(spost[:, 320].mean())), 0.6)     # al centro d = 0.5 = fuoco
        self.assertGreater(abs(float(spost[:, 5].mean())), 10.0)   # ai lati si muove

    def test_parallasse_avvicina_e_il_primo_piano_cresce_di_piu(self):
        inq = effetti.Inquadratura(800, 450, 640, 360)
        d = np.zeros((450, 800), np.float32)
        d[:, 400:] = 1.0                     # meta' destra vicina, sinistra lontana
        mappa = effetti.parallasse(inq, 6.0, d, (0.5, 0.5), 1.10, 0.0, 0.5, avvicinamento=0.08, rilievo=0.06)
        mx0, my0 = mappa(0)
        mx1, my1 = mappa(6.0)
        larghezza = lambda mx, c: float(mx[180, c + 40] - mx[180, c])   # px di foto in 40 px di video
        self.assertLess(larghezza(mx1, 80), larghezza(mx0, 80))          # ci si avvicina
        self.assertLess(larghezza(mx1, 520), larghezza(mx1, 80))         # il vicino e' piu' ingrandito
        self.assertGreater(float(mx1.min()), -0.5)                       # resta dentro la foto
        self.assertLess(float(mx1.max()), 799.5)


class StratiTest(SimpleTestCase):
    def test_bordo_netto_distingue_soggetto_staccato_da_superficie_continua(self):
        from video import strati
        yy, xx = np.mgrid[0:300, 0:400]
        disco = np.where((xx - 200) ** 2 + (yy - 150) ** 2 < 80 ** 2, 0.9, 0.1).astype(np.float32)
        m, _ = strati.maschera_primo_piano(disco, 0, 1)
        self.assertGreater(strati.bordo_netto(disco, m), 0.95)
        rampa = (yy / 299.0).astype(np.float32)          # pavimento: profondita' continua
        m, _ = strati.maschera_primo_piano(rampa, 0, 1)
        self.assertLess(strati.bordo_netto(rampa, m), 0.2)

    def test_strati_fotogrammi_della_misura_giusta(self):
        from video import strati
        yy, xx = np.mgrid[0:450, 0:800]
        d = np.where((xx - 400) ** 2 + (yy - 225) ** 2 < 120 ** 2, 0.9, 0.1).astype(np.float32)
        img = np.full((450, 800, 3), 90, np.uint8)
        cfg = dict(CFG, STRATI_FRAZIONE_MIN=0.02, STRATI_FRAZIONE_MAX=0.8, STRATI_BORDO_NETTO_MIN=0.95,
                   STRATI_ZOOM_PRIMO=0.16, STRATI_ZOOM_SFONDO=0.04, STRATI_ORBITA=0.04)
        livelli = strati.prepara(img, d, cfg)
        self.assertIsNotNone(livelli)
        inq = effetti.Inquadratura(800, 450, 320, 320)
        f = list(strati.fotogrammi(livelli, inq, 0.5, 10, (0.5, 0.5), 1.1, cfg))
        self.assertEqual(len(f), 5)
        self.assertEqual(f[0].shape, (320, 320, 3))
        self.assertIsNone(strati.prepara(img, np.tile(np.linspace(0, 1, 800, dtype=np.float32), (450, 1)), cfg))


class RenderStratiTest(SimpleTestCase):
    """render_formato: strati solo con volto grande; ritratto senza strati -> avvicinamento al volto."""

    def _render(self, area_volto, prepara):
        img = np.full((450, 800, 3), 90, np.uint8)
        d = np.zeros((450, 800), np.float32)
        cfg = dict(CFG, PARALLASSE_STRATI=True, DURATA_S=0.2)
        q = metriche(area_volto=area_volto, punto=(0.5, 0.4), volti=[], gruppo=[])
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch('video.strati.prepara', side_effect=prepara) as p, \
                mock.patch('video.strati.fotogrammi', return_value=iter([np.zeros((320, 320, 3), np.uint8)])), \
                mock.patch('video.pipeline._codifica'):
            esito = pipeline.render_formato(img, d, 320, 320, {'effetto': 'parallasse', 'variante': 'standard'},
                                            q, cfg, Path(tmp) / 'x.mp4')
        return esito, p.called

    def test_scena_senza_volto_non_prova_gli_strati(self):
        esito, provato = self._render(0.002, lambda *a: {'finto': True})
        self.assertEqual(esito, ('parallasse', 'standard'))
        self.assertFalse(provato)

    def test_ritratto_con_strati(self):
        self.assertEqual(self._render(0.09, lambda *a: {'finto': True})[0], ('parallasse', 'strati'))

    def test_ritratto_senza_strati_ripiega_sul_volto(self):
        self.assertEqual(self._render(0.2, lambda *a: None)[0], ('ken_burns', 'push_in_volto'))
        self.assertEqual(self._render(0.08, lambda *a: None)[0], ('parallasse', 'standard'))


class FintoRedis:
    def __init__(self):
        self.liste, self.insiemi = {}, {}

    def sadd(self, k, v):
        s = self.insiemi.setdefault(k, set())
        nuovo = str(v) not in s
        s.add(str(v))
        return int(nuovo)

    def srem(self, k, v):
        self.insiemi.get(k, set()).discard(str(v))

    def rpush(self, k, v):
        self.liste.setdefault(k, []).append(str(v).encode())

    def blpop(self, keys, timeout=0):
        lista = self.liste.get(keys[0]) or []
        return (keys[0], lista.pop(0)) if lista else None


class ArchivioTest(SimpleTestCase):
    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)

    def test_coda_senza_doppioni(self):
        r = FintoRedis()
        with mock.patch('video.archivio._redis', return_value=r):
            archivio.accoda(7)
            archivio.accoda(7)
            archivio.accoda(9)
            self.assertEqual([archivio.preleva(), archivio.preleva(), archivio.preleva()], [7, 9, None])
            archivio.accoda(7)  # dopo il prelievo si puo' riaccodare
            self.assertEqual(archivio.preleva(), 7)

    def test_redis_giu_non_blocca_il_salvataggio(self):
        with mock.patch('video.archivio._redis', side_effect=ConnectionError('giu')):
            self.assertFalse(archivio.accoda(7))

    def test_video_per_formato(self):
        with override_settings(MEDIA_ROOT=self.media):
            self.assertIsNone(archivio.video_per_formato(5, '9x16'))
            archivio.scrivi_info(5, {'stato': 'pronto', 'formati': {'1x1': {}}})
            self.assertIsNone(archivio.video_per_formato(5, '1x1'))  # info senza file
            archivio.percorso_formato(5, '1x1').write_bytes(b'x')
            self.assertEqual(archivio.video_per_formato(5, '1x1'), archivio.percorso_formato(5, '1x1'))
            self.assertIsNone(archivio.video_per_formato(5, '9x16'))
            self.assertIsNone(archivio.video_per_formato(5, '../info'))
            archivio.scrivi_info(5, {'stato': 'errore', 'formati': {'1x1': {}}})
            self.assertIsNone(archivio.video_per_formato(5, '1x1'))


class FintiModelli:
    """Profondita' sintetica (vicino in basso), nessun volto, nessun testo."""

    def profondita(self, img):
        h, w = img.shape[:2]
        return np.tile(np.linspace(0.5, 8.0, h, dtype=np.float32)[:, None], (1, w))

    def volti(self, img):
        return []

    def testo(self, img):
        return 0.0


class PipelineTest(SimpleTestCase):
    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)

    def _genera(self, nome, categoria, modelli=None, forzato=None, durata=1.0, cfg=None):
        articolo = SimpleNamespace(pk=42, titolo='Prova', categoria=categoria, foto='')
        cfg = dict(cfg or CFG, DURATA_S=durata, FPS=10)
        with override_settings(MEDIA_ROOT=self.media), \
                mock.patch('video.pipeline.trova_sorgente', return_value=(FIX / nome, 'locale', False)):
            info = pipeline.genera(articolo, modelli or FintiModelli(), forzato, cfg)
            salvato = json.loads((Path(self.media) / 'video' / '42' / 'info.json').read_text(encoding='utf-8'))
            file = {p.stem for p in (Path(self.media) / 'video' / '42').glob('*.mp4')}
        return info, salvato, file

    def test_render_nel_riquadro_del_template_e_info(self):
        info, salvato, file = self._genera('piazza.jpg', 'Cronaca')
        self.assertEqual(info['stato'], 'pronto', info.get('errore'))
        self.assertEqual(salvato['effetto'], 'ken_burns')
        self.assertEqual(list(salvato['formati']), ['1x1'])
        self.assertEqual(file, {'1x1'})
        self.assertIn('render_1x1_s', salvato['tempi'])
        cap = cv2.VideoCapture(str(Path(self.media) / 'video' / '42' / '1x1.mp4'))
        self.assertEqual(int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), 750)
        self.assertEqual(int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)), 750)
        self.assertEqual(int(cap.get(cv2.CAP_PROP_FRAME_COUNT)), 10)
        cap.release()

    def test_foto_troppo_piccola_niente_video(self):
        info, salvato, file = self._genera('sport.jpg', 'Sport')  # 495x400
        self.assertEqual(salvato['stato'], 'saltato')
        self.assertIn('foto troppo piccola', salvato['motivo'])
        self.assertEqual(file, set())

    def test_ripiego_16x9_a_schermo_intero_e_pulizia_del_render_precedente(self):
        self._genera('piazza.jpg', 'Cronaca')
        info, salvato, file = self._genera('piazza.jpg', 'Cronaca', cfg=SCHERMO_INTERO)
        self.assertEqual(list(salvato['formati']), ['16x9'])
        self.assertEqual(file, {'16x9'})  # il 1x1 di prima e' stato tolto

    def test_bande_tolte_prima_dell_analisi(self):
        # la fixture e' piccola: alzo il limite d'ingrandimento solo per vedere l'analisi
        info, _, _ = self._genera('ritratto_bande.jpg', 'Cronaca', cfg=dict(CFG, UPSCALE_MAX=3.0))
        self.assertTrue(info['qc']['bande']['presenti'])
        self.assertLess(info['sorgente']['utile_larghezza'], info['sorgente']['larghezza'] * 0.5)

    def test_parallasse_e_camera_a_mano_renderizzano(self):
        for categoria, effetto in (('Cultura & Eventi', 'parallasse'), ('Sport', 'camera_a_mano')):
            with self.subTest(effetto):
                info, _, file = self._genera('piazza.jpg', categoria, forzato=effetto)
                self.assertEqual(info['stato'], 'pronto', info.get('errore'))
                self.assertEqual(info['effetto'], effetto)
                self.assertEqual(file, {'1x1'})

    def test_errore_finisce_nell_info(self):
        class Rotti(FintiModelli):
            def profondita(self, img):
                raise RuntimeError('modello rotto')
        info, salvato, _ = self._genera('piazza.jpg', 'Cronaca', modelli=Rotti())
        self.assertEqual(salvato['stato'], 'errore')
        self.assertIn('modello rotto', salvato['errore'])

    def test_render_interrotto_non_lascia_l_articolo_senza_info(self):
        class Uccisi(FintiModelli):
            def profondita(self, img):
                raise KeyboardInterrupt  # come un kill: non passa dall'except Exception
        articolo = SimpleNamespace(pk=44, titolo='x', categoria='Cronaca', foto='')
        with override_settings(MEDIA_ROOT=self.media), \
                mock.patch('video.pipeline.trova_sorgente', return_value=(FIX / 'piazza.jpg', 'locale', False)):
            with self.assertRaises(KeyboardInterrupt):
                pipeline.genera(articolo, Uccisi())
            self.assertEqual(archivio.leggi_info(44)['stato'], 'in_lavorazione')

    def test_articolo_senza_foto_saltato(self):
        articolo = SimpleNamespace(pk=43, titolo='x', categoria='Cronaca', foto='')
        with override_settings(MEDIA_ROOT=self.media), \
                mock.patch('video.pipeline.trova_sorgente', return_value=(None, 'nessuna foto', False)):
            info = pipeline.genera(articolo, FintiModelli())
        self.assertEqual((info['stato'], info['motivo']), ('saltato', 'nessuna foto'))


@skipUnless(modelli_presenti(), 'modelli ONNX non scaricati')
class ModelliVeriTest(SimpleTestCase):
    """Le quattro fixture con i modelli veri: controlli e scelta come nel worker."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from video.modelli import modelli
        cls.m = modelli(CFG)

    def _analisi(self, nome):
        img = leggi(nome)
        b = qc.rileva_bande(img, CFG['BANDE_RAPPORTO'], CFG['BANDE_MIN'])
        if b['presenti']:
            img = qc.ritaglia(img, b['riquadro'])
        formati, _ = pipeline.scegli_formati(img.shape[1], img.shape[0], CFG)
        return pipeline.analizza(img, self.m, CFG, formati)[0]

    def test_ritratto(self):
        a = self._analisi('ritratto_bande.jpg')
        self.assertGreater(a['area_volto'], CFG['VOLTO_AREA_RITRATTO'])
        self.assertEqual(scegli('Cronaca', a, CFG)['variante'], 'push_in_volto')
        # con la foto 3D a strati accesa il ritratto di Cultura prova gli strati
        self.assertEqual(scegli('Cultura & Eventi', a, dict(CFG, PARALLASSE_STRATI=True))['effetto'], 'parallasse')
        self.assertEqual(scegli('Cultura & Eventi', a, dict(CFG, PARALLASSE_STRATI=False))['variante'],
                         'push_in_volto')

    def test_locandina(self):
        a = self._analisi('locandina.jpg')
        self.assertGreater(a['testo_frazione'], CFG['TESTO_MOLTO'])
        self.assertEqual(scegli('Sport', a, CFG)['variante'], 'lento_testo')

    def test_piazza(self):
        a = self._analisi('piazza.jpg')
        self.assertLess(a['testo_frazione'], CFG['TESTO_MOLTO'])
        self.assertLess(a['area_volto'], CFG['VOLTO_AREA_RITRATTO'])
        self.assertGreater(a['profondita_escursione'], CFG['PROFONDITA_ESCURSIONE_MIN'])
        self.assertIn(scegli('Cultura & Eventi', a, CFG)['effetto'], ('parallasse', 'ken_burns'))

    def test_sport(self):
        a = self._analisi('sport.jpg')
        self.assertLess(a['testo_frazione'], CFG['TESTO_MOLTO'])
        self.assertEqual(scegli('Sport', a, CFG)['effetto'], 'camera_a_mano')


class SignalTest(TestCase):
    """L'articolo va in coda quando diventa approvato o se cambia la foto da approvato, non a ogni salvataggio."""

    def setUp(self):
        from home.models import Articolo
        with mock.patch('home.signals.threading.Thread'):
            self.a = Articolo.objects.create(titolo='Prova video', contenuto='x', categoria='Cronaca',
                                             foto='https://example.com/foto.jpg', approvato=False)

    def _pre_e_post(self, articolo):
        from video.signals import video_accoda_approvato, video_stato_precedente
        from home.models import Articolo
        video_stato_precedente(Articolo, articolo)
        with mock.patch('video.archivio.accoda') as accoda, self.captureOnCommitCallbacks(execute=True):
            video_accoda_approvato(Articolo, articolo, created=False)
        return accoda

    def test_approvazione_accoda(self):
        self.a.approvato = True
        self._pre_e_post(self.a).assert_called_once_with(self.a.pk)

    def test_non_approvato_non_accoda(self):
        self.a.titolo = 'altro'
        self._pre_e_post(self.a).assert_not_called()

    def test_gia_approvato_accoda_solo_se_cambia_la_foto(self):
        type(self.a).objects.filter(pk=self.a.pk).update(approvato=True)
        self.a.approvato = True
        self._pre_e_post(self.a).assert_not_called()
        self.a.foto = 'https://example.com/altra.jpg'
        self._pre_e_post(self.a).assert_called_once_with(self.a.pk)


class GruppoEPanoramicaTest(SimpleTestCase):
    VOLTI = [{'x': 0.05, 'y': 0.4, 'w': 0.05, 'h': 0.08, 'score': 0.9},
             {'x': 0.45, 'y': 0.4, 'w': 0.05, 'h': 0.08, 'score': 0.9},
             {'x': 0.85, 'y': 0.4, 'w': 0.05, 'h': 0.08, 'score': 0.9}]

    def test_volti_del_gruppo_ignora_lo_sfondo(self):
        volti = [{'x': 0, 'y': 0, 'w': 0.08, 'h': 0.08}, {'x': 0, 'y': 0, 'w': 0.07, 'h': 0.07},
                 {'x': 0, 'y': 0, 'w': 0.02, 'h': 0.02}]
        self.assertEqual(len(qc.volti_del_gruppo(volti, 0.5)), 2)

    def test_foto_di_gruppo_niente_camera_a_mano(self):
        s = scegli('Sport', metriche(n_volti=5, area_volto=0.01, punto_origine='volto'), CFG)
        self.assertEqual((s['effetto'], s['variante']), ('ken_burns', 'gruppo'))
        self.assertIn('foto di gruppo', s['motivo_fallback'])

    def _centri(self, variante, W=1600, H=900):
        inq = effetti.Inquadratura(W, H, 750, 750)
        qc_ = metriche(volti=self.VOLTI, n_volti=3, punto=[0.5, 0.45])
        mappa = pipeline._movimento({'effetto': 'ken_burns', 'variante': variante}, qc_, None, inq,
                                    dict(CFG, DURATA_S=6.0))
        return [float(mappa(t)[0].mean()) / W for t in (0, 3, 6)]

    def test_gruppo_largo_scorre_da_un_capo_all_altro(self):
        inizio, meta, fine = self._centri('gruppo')
        self.assertLess(inizio, 0.35)
        self.assertGreater(fine, 0.65)
        self.assertAlmostEqual(meta, 0.5, delta=0.05)

    def test_grafica_larga_scorre_tutta(self):
        inizio, _, fine = self._centri('lento_testo')
        self.assertLess(inizio, 0.35)
        self.assertGreater(fine, 0.65)

    def test_foto_quadrata_non_scorre(self):
        inizio, _, fine = self._centri('lento_testo', W=900, H=900)
        self.assertAlmostEqual(inizio, fine, delta=0.05)

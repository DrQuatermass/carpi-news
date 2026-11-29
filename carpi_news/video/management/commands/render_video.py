"""Rigenera i video e fa il report delle ultime copertine.

    python manage.py render_video 1234 1240            # rifa' questi articoli
    python manage.py render_video --ultimi 30          # ultimi 30 approvati con foto
    python manage.py render_video 1234 --force-effect parallasse
    python manage.py render_video --ultimi 30 --report # solo report da info.json, niente render
    python manage.py render_video --ultimi 30 --contact-sheet /tmp/foglio.jpg

Gira nel processo del comando (carica i modelli ~560 MB): sul server fermare prima i monitor se la
RAM e' poca, oppure usare il worker. Il contact sheet mostra inizio, meta' e fine di ogni video.
"""
from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from PIL import Image, ImageDraw, ImageFont

from home.models import Articolo
from video import archivio
from video.selezione import EFFETTI


class Command(BaseCommand):
    help = "Rigenera i video delle foto e stampa il report (effetto, ripieghi, formati, tempi)"

    def add_arguments(self, parser):
        parser.add_argument('ids', nargs='*', type=int)
        parser.add_argument('--ultimi', type=int, default=0)
        parser.add_argument('--force-effect', choices=EFFETTI)
        parser.add_argument('--report', action='store_true', help='Solo report, senza rigenerare')
        parser.add_argument('--contact-sheet', help='File JPEG del foglio di fotogrammi (uno ogni 10 articoli)')

    def handle(self, *args, **o):
        articoli = self._articoli(o['ids'], o['ultimi'])
        if not articoli:
            raise CommandError("Nessun articolo: passa degli id o --ultimi N")

        if not o['report']:
            from video.modelli import modelli
            from video.pipeline import genera
            m = modelli(settings.VIDEO)
            for i, a in enumerate(articoli, 1):
                info = genera(a, m, o['force_effect'])
                self.stdout.write(f"[{i}/{len(articoli)}] {a.pk} {info.get('stato')} "
                                  f"{info.get('effetto', '')} in {info.get('tempi', {}).get('totale_s')}s")

        righe = [(a, archivio.leggi_info(a.pk)) for a in articoli]
        self._report(righe)
        if o['contact_sheet']:
            for path in self._contact_sheet(righe, Path(o['contact_sheet'])):
                self.stdout.write(f"Contact sheet: {path}")

    def _articoli(self, ids, ultimi):
        if ids:
            trovati = {a.pk: a for a in Articolo.objects.filter(pk__in=ids)}
            return [trovati[i] for i in ids if i in trovati]
        if ultimi:
            out = []
            for a in Articolo.objects.filter(approvato=True).order_by('-data_pubblicazione').iterator():
                if a.has_shareable_image:
                    out.append(a)
                if len(out) >= ultimi:
                    break
            return out
        return []

    def _report(self, righe):
        w = self.stdout.write
        w("")
        w(f"{'id':>6}  {'categoria':<17} {'effetto':<14} {'variante':<14} {'formati':<10} "
          f"{'sorgente':>10} {'s':>5}  note")
        conteggi = {}
        tempi = []
        for a, info in righe:
            if not info:
                w(f"{a.pk:>6}  {a.categoria[:17]:<17} (nessun video)")
                continue
            stato = info.get('stato')
            if stato != 'pronto':
                w(f"{a.pk:>6}  {a.categoria[:17]:<17} {stato.upper():<14} "
                  f"{info.get('motivo') or info.get('errore', '')}")
                conteggi[stato] = conteggi.get(stato, 0) + 1
                continue
            src = info.get('sorgente', {})
            qc = info.get('qc', {})
            note = []
            if info.get('motivo_fallback'):
                note.append('ripiego: ' + info['motivo_fallback'])
            if qc.get('bande', {}).get('presenti'):
                b = qc['bande']
                note.append(f"bande {b['sinistra']:.0%}/{b['destra']:.0%}")
            if info.get('formati_scartati'):
                note.append('scartati: ' + ','.join(info['formati_scartati']))
            note.append(f"testo {qc.get('testo_frazione', 0):.0%} volto {qc.get('area_volto', 0):.0%} "
                        f"prof {qc.get('profondita_escursione', 0):.2f} amp {qc.get('parallasse_ampiezza', 0):.3f}")
            tot = info.get('tempi', {}).get('totale_s', 0)
            tempi.append(tot)
            chiave = f"{info['effetto']}/{info['variante']}"
            conteggi[chiave] = conteggi.get(chiave, 0) + 1
            for f in info['formati']:
                conteggi['formato ' + f] = conteggi.get('formato ' + f, 0) + 1
            w(f"{a.pk:>6}  {a.categoria[:17]:<17} {info['effetto']:<14} {info['variante']:<14} "
              f"{','.join(info['formati']):<10} {src.get('utile_larghezza', 0):>4}x{src.get('utile_altezza', 0):<5} "
              f"{tot:>5.0f}  {' | '.join(note)}")
        w("")
        for k in sorted(conteggi):
            w(f"  {k}: {conteggi[k]}")
        if tempi:
            w(f"  tempo medio {np.mean(tempi):.1f} s, massimo {max(tempi):.1f} s")

    def _contact_sheet(self, righe, dest: Path):
        th = 260
        font = _font(18)
        pronti = [(a, info) for a, info in righe if info and info.get('stato') == 'pronto']
        fogli = []
        for n in range(0, len(pronti), 10):
            strisce = []
            for a, info in pronti[n:n + 10]:
                formato = next(iter(info['formati']))
                frames = _fotogrammi(archivio.percorso_formato(a.pk, formato))
                tiles = [Image.fromarray(cv2.cvtColor(f, cv2.COLOR_BGR2RGB)) for f in frames]
                tiles = [t.resize((int(t.width * th / t.height), th)) for t in tiles]
                etichetta = 420
                striscia = Image.new('RGB', (etichetta + sum(t.width + 8 for t in tiles), th + 8), (245, 242, 236))
                d = ImageDraw.Draw(striscia)
                testo = [f"#{a.pk} {a.categoria}", f"{info['effetto']} / {info['variante']}",
                         f"formato {formato}  ({','.join(info['formati'])})", a.titolo[:44], a.titolo[44:88]]
                if info.get('motivo_fallback'):
                    testo.append(('ripiego: ' + info['motivo_fallback'])[:46])
                for i, riga in enumerate(testo):
                    d.text((10, 10 + i * 26), riga, fill=(30, 30, 30), font=font)
                x = etichetta
                for t in tiles:
                    striscia.paste(t, (x, 4))
                    x += t.width + 8
                strisce.append(striscia)
            larghezza = max(s.width for s in strisce)
            foglio = Image.new('RGB', (larghezza, sum(s.height for s in strisce)), (255, 255, 255))
            y = 0
            for s in strisce:
                foglio.paste(s, (0, y))
                y += s.height
            path = dest if len(pronti) <= 10 else dest.with_name(f"{dest.stem}_{n // 10 + 1}{dest.suffix}")
            path.parent.mkdir(parents=True, exist_ok=True)
            foglio.save(path, 'JPEG', quality=85)
            fogli.append(path)
        return fogli


def _fotogrammi(path: Path):
    cap = cv2.VideoCapture(str(path))
    n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 180
    out = []
    for i in (0, n // 2, n - 1):
        cap.set(cv2.CAP_PROP_POS_FRAMES, i)
        ok, f = cap.read()
        if ok:
            out.append(f)
    cap.release()
    return out


def _font(size):
    from home.facebook_reels import _font_path  # stessi font dei reel, se ci sono
    try:
        return ImageFont.truetype(str(_font_path()), size)
    except Exception:
        return ImageFont.load_default()

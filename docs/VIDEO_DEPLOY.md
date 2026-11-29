# Video dalle foto degli articoli: deploy

App `carpi_news/video/`. All'approvazione l'articolo va in una coda Redis; il servizio `carpi-video`
anima la foto di copertina (6 s) e scrive `media/video/<id>/1x1.mp4` (750x750, il riquadro della
foto nel template di Storie e Reel) con `info.json` (effetto, ripieghi, metriche, tempi).
Nessuna chiamata AI o esterna, nessuna tabella nel database, nessuna migrazione.

Uso negli step successivi: `articolo.video_per_formato("1x1")` -> `Path` oppure `None`.

## 1. Dipendenze (nel venv)

```bash
cd /var/www/carpi-news && git pull origin banners
/var/www/carpi-news/venv/bin/pip list 2>/dev/null | grep -i opencv   # se c'e' opencv-python "normale", va tolto:
# /var/www/carpi-news/venv/bin/pip uninstall -y opencv-python opencv-python-headless
/var/www/carpi-news/venv/bin/pip install "onnxruntime==1.20.1" "opencv-contrib-python-headless==4.10.0.84"
/var/www/carpi-news/venv/bin/python -c "import cv2, onnxruntime; print(cv2.__version__, onnxruntime.__version__, hasattr(cv2, 'saliency'))"
```

Entrambi funzionano con numpy 1.26.4 (quello di requirements.txt). ffmpeg arriva gia' da `imageio-ffmpeg`.

## 2. Modelli (~102 MB, fuori dal repo)

Cartella di default: `/var/www/carpi-news/modelli_video` (o `VIDEO_MODELLI_DIR` nel `.env`, su una riga
sua, senza commenti in coda).

```bash
mkdir -p /var/www/carpi-news/modelli_video && cd /var/www/carpi-news/modelli_video
curl -fL -o depth_anything_v2_small.onnx https://huggingface.co/onnx-community/depth-anything-v2-small/resolve/main/onnx/model.onnx
curl -fL -o face_detection_yunet_2023mar.onnx https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx
curl -fL -o text_detection_en_ppocrv3_2023may.onnx https://github.com/opencv/opencv_zoo/raw/main/models/text_detection_ppocr/text_detection_en_ppocrv3_2023may.onnx
ls -l    # 99060839, 232589, 2423490 byte
chown -R www-data:www-data /var/www/carpi-news/modelli_video
```

## 3. Cartella dei video

```bash
mkdir -p /var/www/carpi-news/carpi_news/media/video /var/www/carpi-news/carpi_news/media/images/originali
chown www-data:www-data /var/www/carpi-news/carpi_news/media/video /var/www/carpi-news/carpi_news/media/images/originali
```

Apache serve gia' `/media/` dal disco: niente da cambiare.

## 4. Prova a mano prima del servizio

Carica i modelli nel processo del comando (picco ~780 MB sul server): con 1,9 GB di RAM fermare prima i monitor.

```bash
sudo systemctl stop carpi-monitors
cd /var/www/carpi-news/carpi_news
sudo -u www-data OMP_NUM_THREADS=1 nice -n 19 ../venv/bin/python manage.py render_video --ultimi 3
sudo systemctl start carpi-monitors
```

## 5. Servizio

```bash
cp /var/www/carpi-news/deploy/carpi-video.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now carpi-video
journalctl -u carpi-video -f          # "Video worker avviato, modelli caricati"
```

Al primo avvio rifa' gli articoli approvati nelle ultime 48 ore senza video (`RECUPERO_ORE`), uno alla volta.

Dopo un deploy che tocca il codice: `systemctl restart gunicorn carpi-monitors carpi-video`
(gunicorn per il signal che accoda e l'anteprima nell'admin, carpi-monitors perche' anche i monitor
salvano articoli e caricano i signal).

Spegnere: `systemctl stop carpi-video` (le approvazioni restano in coda in Redis e il recupero
ritrova le altre). Per non accodare nulla: `VIDEO_ATTIVO=False` nel `.env` + restart di gunicorn.

## 6. Comandi utili

```bash
manage.py render_video 1234                        # rifa' un articolo
manage.py render_video 1234 --force-effect parallasse
manage.py render_video --ultimi 30 --report        # report dai info.json, senza render
manage.py render_video --ultimi 30 --contact-sheet /tmp/foglio.jpg
redis-cli -n 1 llen video:coda                     # quanti in coda (chiave diretta, senza il prefisso 'odp' della cache)
```

## Note

- Un render interrotto (memoria, riavvio) resta in `info.json` come `errore`: il worker non lo
  ritenta da solo, per non ricadere nello stesso esaurimento. Si rifa' con `render_video <id>`.
- Le foto caricate a mano da ora conservano anche l'originale grande in
  `media/images/originali/<nome>.jpg` (il sito continua a usare la versione da 1200 px).
- Soglie e mappa categoria -> effetto: `settings.VIDEO`, con i valori della taratura del 29/11/2026.

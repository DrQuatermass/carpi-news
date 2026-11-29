"""Video di 6 secondi dalle foto degli articoli (Ken Burns, camera a mano, parallasse 2.5D).

Tutto in locale: OpenCV, ffmpeg, Depth Anything V2 small e YuNet in ONNX. Il render gira nel
worker `python manage.py video_worker` (servizio carpi-video.service), mai dentro Gunicorn.

Nessun dato nel database: i file stanno in media/video/<id articolo>/ (1x1.mp4 a 750x750, il
riquadro della foto nel template di Storie e Reel) con un info.json che spiega effetto, ripieghi,
formati e metriche. Negli step successivi: `articolo.video_per_formato("1x1")` -> Path oppure None.
"""

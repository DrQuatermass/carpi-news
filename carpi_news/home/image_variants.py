import logging
import io
from pathlib import Path
from urllib.parse import urlparse

from django.conf import settings
from django.contrib.staticfiles import finders
import requests
from PIL import Image, UnidentifiedImageError

logger = logging.getLogger(__name__)


ARTICLE_IMAGE_VARIANTS = {
    "16x9": (1200, 675),
    "4x3": (1200, 900),
    "1x1": (1200, 1200),
}
ARTICLE_IMAGE_VARIANT_FIELDS = {
    "16x9": "image_16x9",
    "4x3": "image_4x3",
    "1x1": "image_1x1",
}
MAX_IMAGE_SLUG_LENGTH = 80


class ArticleImageVariantError(Exception):
    pass


def _to_rgb(image):
    if image.mode in ("RGBA", "LA", "P"):
        background = Image.new("RGB", image.size, (255, 255, 255))
        if image.mode == "P":
            image = image.convert("RGBA")
        if image.mode in ("RGBA", "LA"):
            background.paste(image, mask=image.split()[-1])
        else:
            background.paste(image)
        return background
    if image.mode != "RGB":
        return image.convert("RGB")
    return image


def _smart_crop_box(image, target_width, target_height):
    try:
        import smartcrop

        result = smartcrop.SmartCrop().crop(image, target_width, target_height)
        top_crop = result.get("top_crop") or {}
        x = int(top_crop["x"])
        y = int(top_crop["y"])
        width = int(top_crop["width"])
        height = int(top_crop["height"])
        return (x, y, x + width, y + height)
    except Exception:
        return None


def _center_crop_box(image_width, image_height, target_ratio):
    source_ratio = image_width / image_height
    if source_ratio > target_ratio:
        crop_width = int(image_height * target_ratio)
        left = (image_width - crop_width) // 2
        return (left, 0, left + crop_width, image_height)

    crop_height = int(image_width / target_ratio)
    # Foto verticale o quasi quadrata: il soggetto (un volto, di solito) sta nella parte alta, e il
    # ritaglio al centro lo decapitava (20/11/2026, ritratto di Andrea Saltini: restava la maglietta).
    # Si toglie poco sopra e molto sotto. Le foto orizzontali restano ritagliate al centro.
    quota_sopra = QUOTA_SOPRA_VERTICALI if source_ratio < RAPPORTO_FOTO_STRETTA else 0.5
    top = int((image_height - crop_height) * quota_sopra)
    return (0, top, image_width, top + crop_height)


RAPPORTO_FOTO_STRETTA = 1.25     # larghezza/altezza sotto cui la foto conta come verticale o quadrata
QUOTA_SOPRA_VERTICALI = 0.2      # del taglio in altezza, quanto si toglie sopra (0.5 = al centro)


def _foto_intera_su_sfondo(img, size):
    """Tutta la foto, non ritagliata, al centro di un riquadro `size`; ai lati la stessa foto
    ingrandita, sfocata e un po' scurita. Per le anteprime social delle foto verticali."""
    from PIL import ImageEnhance, ImageFilter

    target_width, target_height = size
    scala = max(target_width / img.width, target_height / img.height)
    sfondo = img.resize((max(1, round(img.width * scala)), max(1, round(img.height * scala))),
                        Image.Resampling.BILINEAR)
    left = (sfondo.width - target_width) // 2
    top = (sfondo.height - target_height) // 2
    sfondo = sfondo.crop((left, top, left + target_width, top + target_height))
    sfondo = ImageEnhance.Brightness(sfondo.filter(ImageFilter.GaussianBlur(28))).enhance(0.82)
    larghezza = max(1, round(img.width * target_height / img.height))
    intera = img.resize((larghezza, target_height), Image.Resampling.LANCZOS)
    sfondo.paste(intera, ((target_width - larghezza) // 2, 0))
    return sfondo


# Qualità JPEG per la variante social. Il JPEG serve perché Facebook, WhatsApp e
# LinkedIn non renderizzano in modo affidabile le anteprime con og:image WebP.
SOCIAL_JPEG_QUALITY = 85


def _crop_resize(source_path, size):
    """Apre l'immagine, la ritaglia (smart o centrato) e la ridimensiona a `size`.
    Restituisce l'oggetto PIL RGB pronto per il salvataggio nel formato voluto."""
    target_width, target_height = size
    target_ratio = target_width / target_height

    with Image.open(source_path) as img:
        img = _to_rgb(img)
        crop_box = _smart_crop_box(img, target_width, target_height)
        if crop_box is None:
            crop_box = _center_crop_box(img.width, img.height, target_ratio)

        cropped = img.crop(crop_box)
        return cropped.resize((target_width, target_height), Image.Resampling.LANCZOS)


def crop_resize_webp(source_path, output_path, size, quality=82):
    resized = _crop_resize(source_path, size)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    resized.save(output_path, "WebP", quality=quality, method=6)


def crop_resize_social_jpeg(source_path, output_path, size=None, quality=SOCIAL_JPEG_QUALITY):
    """Genera la variante social in JPEG (di default nel formato 16x9 1200x675)."""
    if size is None:
        size = ARTICLE_IMAGE_VARIANTS["16x9"]
    # Foto verticale o quasi quadrata: in 16:9 se ne perderebbe meta'. Nell'anteprima di Facebook,
    # WhatsApp e Telegram va intera, con i lati riempiti dalla foto stessa sfocata.
    with Image.open(source_path) as img:
        img = _to_rgb(img)
        stretta = img.width / img.height < RAPPORTO_FOTO_STRETTA
        resized = _foto_intera_su_sfondo(img, size) if stretta else None
    if resized is None:
        resized = _crop_resize(source_path, size)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    resized.save(output_path, "JPEG", quality=quality, optimize=True, progressive=True)


def get_article_source_image_path(article):
    if article.foto_upload:
        try:
            path = Path(article.foto_upload.path)
            if path.exists():
                return path
        except (ValueError, OSError):
            pass

    if article.foto and str(article.foto).startswith("/media/"):
        path = Path(settings.MEDIA_ROOT) / str(article.foto).replace("/media/", "", 1)
        if path.exists():
            return path

    if article.foto and str(article.foto).startswith("/static/"):
        static_relative_path = str(article.foto).replace("/static/", "", 1)
        found_path = finders.find(static_relative_path)
        if found_path:
            path = Path(found_path)
            if path.exists():
                return path

        static_root = getattr(settings, "STATIC_ROOT", None)
        if static_root:
            path = Path(static_root) / static_relative_path
            if path.exists():
                return path

        path = Path(settings.BASE_DIR) / "home" / "static" / static_relative_path
        if path.exists():
            return path

    return None


ORIGINALI_HD_DIR = Path("images") / "originali"
ORIGINALI_HD_LATO_MAX = 4096


def _original_hd_relpath(upload_name):
    return ORIGINALI_HD_DIR / f"{Path(upload_name).stem}.jpg"


def save_original_hd(image, upload_name):
    """Conserva l'originale ad alta risoluzione di una foto caricata a mano (JPEG 92).

    Il file caricato viene ridotto a 1200 px per il sito; i video della foto (app video) partono
    dalla copia piena, che serve se si attivano i formati a schermo intero (1080x1920). Si tiene a
    parte, col nome del file WebP, solo se l'originale e' piu' grande della versione del sito.
    """
    if max(image.size) <= 1200:
        return None
    img = _to_rgb(image.copy())
    if max(img.size) > ORIGINALI_HD_LATO_MAX:
        img.thumbnail((ORIGINALI_HD_LATO_MAX, ORIGINALI_HD_LATO_MAX), Image.Resampling.LANCZOS)
    path = Path(settings.MEDIA_ROOT) / _original_hd_relpath(upload_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "JPEG", quality=92, optimize=True)
    logger.info("Originale HD conservato: %s (%sx%s)", path.name, *img.size)
    return path


def get_article_original_hd_path(article):
    """Originale HD della foto caricata a mano, se conservato (per le foto remote l'originale
    scaricato e' gia' a piena risoluzione)."""
    if not article.foto_upload:
        return None
    try:
        path = Path(settings.MEDIA_ROOT) / _original_hd_relpath(article.foto_upload.name)
    except (ValueError, TypeError):
        return None
    return path if path.exists() else None


def get_fallback_article_source_image_path():
    static_relative_path = "home/images/portico_logo_nopayoff.png"
    found_path = finders.find(static_relative_path)
    if found_path:
        path = Path(found_path)
        if path.exists():
            return path

    static_root = getattr(settings, "STATIC_ROOT", None)
    if static_root:
        path = Path(static_root) / static_relative_path
        if path.exists():
            return path

    path = Path(settings.BASE_DIR) / "home" / "static" / static_relative_path
    if path.exists():
        return path

    return None


def get_article_variant_path(article, aspect):
    image_slug = (article.slug or "")[:MAX_IMAGE_SLUG_LENGTH].rstrip("-")
    if not image_slug:
        return None
    return Path(settings.MEDIA_ROOT) / "images" / "articles" / f"{image_slug}-{aspect}.webp"


def get_article_social_jpeg_path(article):
    """Path su disco della variante social JPEG (16x9), gemella del webp."""
    image_slug = (article.slug or "")[:MAX_IMAGE_SLUG_LENGTH].rstrip("-")
    if not image_slug:
        return None
    return Path(settings.MEDIA_ROOT) / "images" / "articles" / f"{image_slug}-16x9.jpg"


def missing_article_image_variants(article):
    missing = []
    for aspect, field_name in ARTICLE_IMAGE_VARIANT_FIELDS.items():
        field = getattr(article, field_name, None)
        expected_path = get_article_variant_path(article, aspect)
        if not expected_path:
            missing.append(field_name)
            continue
        if not field or not getattr(field, "name", "") or not expected_path.exists():
            missing.append(field_name)
    return missing


def has_all_article_image_variants(article):
    return not missing_article_image_variants(article)


def generate_article_image_variants(article, source_path=None, force=False, quality=82):
    source_path = Path(source_path) if source_path else get_article_source_image_path(article)
    if not source_path or not source_path.exists():
        logger.info("Nessuna immagine locale per varianti articolo %s", article.pk)
        return {}

    if not article.slug:
        logger.warning("Impossibile generare varianti immagine senza slug per articolo %s", article.pk)
        return {}

    created = {}
    output_dir = Path(settings.MEDIA_ROOT) / "images" / "articles"
    image_slug = article.slug[:MAX_IMAGE_SLUG_LENGTH].rstrip("-")

    for aspect, size in ARTICLE_IMAGE_VARIANTS.items():
        relative_name = f"images/articles/{image_slug}-{aspect}.webp"
        output_path = output_dir / f"{image_slug}-{aspect}.webp"
        field_name = ARTICLE_IMAGE_VARIANT_FIELDS[aspect]

        current = getattr(article, field_name, None)
        if current and current.name and output_path.exists() and not force:
            continue

        try:
            crop_resize_webp(source_path, output_path, size, quality=quality)
        except (OSError, UnidentifiedImageError) as exc:
            raise ArticleImageVariantError(
                f"Impossibile generare variante {aspect} per articolo {article.pk} da {source_path}: {exc}"
            ) from exc
        created[field_name] = relative_name
        logger.info("Variante immagine creata: %s", relative_name)

    if created and article.pk:
        type(article).objects.filter(pk=article.pk).update(**created)
        for field_name, relative_name in created.items():
            getattr(article, field_name).name = relative_name

    # Variante social JPEG (gemella della 16x9): compatibilità anteprime
    # Facebook/WhatsApp/LinkedIn, che non gestiscono bene og:image WebP.
    social_jpeg_path = get_article_social_jpeg_path(article)
    if social_jpeg_path and (force or not social_jpeg_path.exists()):
        try:
            crop_resize_social_jpeg(source_path, social_jpeg_path)
            logger.info("Variante social JPEG creata: %s", social_jpeg_path.name)
        except (OSError, UnidentifiedImageError) as exc:
            logger.warning("JPEG social non generato per articolo %s: %s", article.pk, exc)

    return created


def localize_remote_article_image(article, timeout=15, quality=75):
    image_url = (article.foto or "").strip()
    if not image_url.startswith(("http://", "https://")):
        return None

    if not article.slug:
        logger.warning("Impossibile salvare immagine remota senza slug per articolo %s", article.pk)
        return None

    filename = f"{article.slug[:MAX_IMAGE_SLUG_LENGTH].rstrip('-')}-original.webp"
    output_dir = Path(settings.MEDIA_ROOT) / "images" / "downloaded"
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / filename
    media_url = f"/media/images/downloaded/{filename}"

    if output_path.exists():
        article.foto = media_url
        if article.pk:
            type(article).objects.filter(pk=article.pk).update(foto=media_url)
        return output_path

    headers = {"User-Agent": "Mozilla/5.0"}
    try:
        response = requests.get(image_url, timeout=timeout, headers=headers)
        response.raise_for_status()
    except requests.RequestException as exc:
        logger.warning("Download immagine remota fallito per articolo %s: %s", article.pk, exc)
        return None

    content_type = response.headers.get("content-type", "")
    parsed_path = urlparse(image_url).path.lower()
    if "image" not in content_type and not parsed_path.endswith((".jpg", ".jpeg", ".png", ".webp")):
        logger.warning("URL immagine remota non riconosciuto per articolo %s: %s", article.pk, image_url)
        return None

    try:
        with Image.open(io.BytesIO(response.content)) as img:
            img = _to_rgb(img)
            img.save(output_path, "WebP", quality=quality, method=6)
    except (OSError, UnidentifiedImageError) as exc:
        logger.warning("Immagine remota non processabile per articolo %s: %s", article.pk, exc)
        return None

    article.foto = media_url
    if article.pk:
        type(article).objects.filter(pk=article.pk).update(foto=media_url)
    logger.info("Immagine remota salvata localmente per articolo %s: %s", article.pk, media_url)
    return output_path


def ensure_article_image_variants(article, force=False):
    """Garantisce immagine locale e varianti multi-aspect prima della pubblicazione/social."""
    if not getattr(article, "approvato", False):
        logger.info("Articolo %s non approvato: salto generazione varianti immagine", article.pk)
        return {}

    if has_all_article_image_variants(article) and not force:
        return {}

    source_path = get_article_source_image_path(article)
    if source_path is None:
        source_path = localize_remote_article_image(article)

    if source_path is None:
        source_path = get_fallback_article_source_image_path()

    if source_path is None:
        logger.info("Nessuna immagine locale disponibile per articolo %s", article.pk)
        return {}

    return generate_article_image_variants(article, source_path=source_path, force=force)

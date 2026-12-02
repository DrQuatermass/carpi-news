from datetime import timedelta
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from home.models import Articolo


@override_settings(
    DEBUG=True,  # con DEBUG=False il SEOMiddleware fa redirect a https
    ALLOWED_HOSTS=["testserver"],
    SITE_URL="https://testserver",
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
)
class SpotlightEventiPassatiTests(TestCase):
    """Un evento gia' passato esce dallo spotlight della home e resta nella griglia."""

    def _crea(self, slug, data_evento=None):
        return Articolo.objects.create(
            titolo=slug,
            slug=slug,
            contenuto="<p>Contenuto</p>",
            sommario="Sommario",
            categoria="Cultura & Eventi",
            approvato=True,
            spotlight=True,
            data_evento=data_evento,
            data_pubblicazione=timezone.now() - timedelta(hours=1),
        )

    def setUp(self):
        cache.clear()
        oggi = timezone.localdate()
        with patch("home.signals.threading.Thread") as fake_thread, patch(
            "home.signals._notify_search_engines_background"
        ), patch("home.signals.send_article_approval_notification", return_value=True):
            fake_thread.return_value.start.return_value = None
            self.passato = self._crea("evento-ieri", oggi - timedelta(days=1))
            self.oggi = self._crea("evento-oggi", oggi)
            self.senza_data = self._crea("notizia-senza-evento")

    def test_evento_passato_fuori_dallo_spotlight(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        spotlight = {a.slug for a in response.context["articoli_spotlight"]}
        self.assertEqual(spotlight, {"evento-oggi", "notizia-senza-evento"})
        griglia = {
            item["data"].slug
            for item in response.context["grid_items"]
            if item["type"] == "article"
        }
        self.assertIn("evento-ieri", griglia)

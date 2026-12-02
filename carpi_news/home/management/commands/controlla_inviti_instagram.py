"""Legge da Instagram l'esito degli inviti ai collaboratori e ferma chi non risponde.

Lo fa gia' pubblica_programmati (cron ogni 5 minuti) al massimo ogni 2 ore: questo comando serve
per lanciarlo a mano. Vedi home/collaboratori_ig.py.
"""
from django.core.management.base import BaseCommand

from home.collaboratori_ig import controlla_inviti
from home.models import InvitoCollaboratore


class Command(BaseCommand):
    help = "Aggiorna gli inviti Instagram in attesa (accettati, rifiutati, senza risposta)"

    def handle(self, *args, **options):
        esiti = controlla_inviti()
        self.stdout.write(f"Esiti di questo giro: {esiti or 'nessun cambiamento'}")
        attesa = InvitoCollaboratore.objects.filter(stato='attesa').count()
        self.stdout.write(f"Ancora in attesa: {attesa}")

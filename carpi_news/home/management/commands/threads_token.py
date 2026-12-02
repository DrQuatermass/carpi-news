"""Controlla (e se serve rinnova) il token Threads: account collegato e scadenza."""
from django.core.management.base import BaseCommand

from home.models import TokenSocial
from home.threads import NOME_TOKEN, profilo, rinnova_token, token_attuale


class Command(BaseCommand):
    help = "Mostra account e scadenza del token Threads; con --rinnova lo rinnova subito"

    def add_arguments(self, parser):
        parser.add_argument('--rinnova', action='store_true', help='Rinnova il token adesso')

    def handle(self, *args, **opts):
        if not token_attuale():
            self.stdout.write(self.style.ERROR("Nessun token: imposta THREADS_ACCESS_TOKEN nel .env"))
            return
        if opts['rinnova']:
            rinnova_token(forza=True)
        info = profilo()
        if 'errore' in info:
            self.stdout.write(self.style.ERROR(f"Token non valido: {info['errore']}"))
            return
        self.stdout.write(self.style.SUCCESS(f"Account: @{info.get('username')} (id {info.get('id')})"))
        salvato = TokenSocial.objects.filter(nome=NOME_TOKEN).first()
        if salvato:
            scade = f"{salvato.scadenza:%d/%m/%Y %H:%M}" if salvato.scadenza else "non nota"
            self.stdout.write(f"Token rinnovato il {salvato.aggiornato:%d/%m/%Y %H:%M}, scade: {scade}")
        else:
            self.stdout.write("Token del .env (mai rinnovato: si rinnova alla prima pubblicazione dopo 24 ore)")

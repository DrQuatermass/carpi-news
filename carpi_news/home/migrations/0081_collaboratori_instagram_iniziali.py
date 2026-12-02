"""Primi account dell'elenco Collaboratori Instagram (2/12/2026).

Account ufficiali dai siti degli enti o indicati da Sven; la descrizione la legge l'AI per scegliere
chi invitare (home/collaboratori_ig.py).
"Invita in automatico" acceso: si spegne da solo dopo tre inviti di fila senza risposta.
"""
from django.db import migrations

ACCOUNT = [
    ('teatrocomunalecarpi', 'Teatro Comunale di Carpi', 3514,
     "Teatro Comunale di Carpi: stagione di prosa, musica, danza e spettacoli per ragazzi nel teatro di piazza dei Martiri.",
     ['Teatro Comunale Carpi']),
    ('ac_carpi', 'AC Carpi', 9234,
     "AC Carpi, la squadra di calcio della citta' (biancorossi, stadio Sandro Cabassi): partite, giocatori, allenatore, societa'.",
     ['Carpi Calcio']),
    ('museipalazzopio', 'Musei di Palazzo dei Pio', 2086,
     "Musei di Palazzo dei Pio: Museo della Citta', mostre, visite e iniziative nel Palazzo dei Pio.",
     []),
    ('bibliotecaloriacarpi', 'Biblioteca Arturo Loria', 1974,
     "Biblioteca civica Arturo Loria e il suo auditorium: presentazioni di libri, incontri, letture, corsi.",
     ['Biblioteca Loria']),
    ('ilcastellodeiragazzi', 'Il Castello dei Ragazzi', 2286,
     "Il Castello dei Ragazzi, biblioteca e centro culturale per bambini e ragazzi nel Palazzo dei Pio: letture, laboratori, attivita' per famiglie.",
     []),
    ('terminal.terredargine', "Terminal Terre d'Argine Innovation Lab", 666,
     "Terminal, laboratorio dell'Unione Terre d'Argine per innovazione, giovani, startup e competenze digitali: corsi, eventi, hackathon.",
     ['Terminal']),
    ('fondazionecrcarpi', 'Fondazione CR Carpi', 1564,
     "Fondazione Cassa di Risparmio di Carpi: bandi e contributi, mostre e incontri, Auditorium San Rocco.",
     ['Fondazione CR Carpi']),
    # Il Comune compare in quasi tutto: senza descrizione l'AI non lo propone, si invita a mano
    ('cittadicarpi', 'Comune di Carpi', 14000, "", []),
    ('s.g.lapatria', "Societa' Ginnastica La Patria 1879", None,
     "Societa' Ginnastica La Patria 1879 di Carpi: ginnastica artistica e ritmica, gare, atleti, saggi.",
     []),
    ('fondazionefossoli', 'Fondazione Fossoli', None,
     "Fondazione Fossoli: ex Campo di Fossoli, Museo Monumento al Deportato, Sinagoga, memoria della deportazione, Giorno della Memoria.",
     []),
    # Nomi utente dati da Sven il 2/12/2026
    ('chalet3.0inpiazzetta', 'Chalet 3.0 in Piazzetta', None,
     "Chalet 3.0 in Piazzetta, locale in piazza Garibaldi a Carpi: aperitivi, cene, musica e serate.",
     []),
    ('chalet3.0_alparco', 'Chalet 3.0 al Parco', None,
     "Chalet 3.0 al Parco, locale al parco delle Rimembranze di Carpi: serate estive, dj set, musica all'aperto.",
     []),
    ('casavolontariatocarpi', 'Casa del Volontariato di Carpi', None,
     "Casa del Volontariato di Carpi (via Peruzzi), sede di decine di associazioni: volontariato, raccolte, iniziative solidali.",
     []),
    ('comitatissimo_della_balorda', 'Comitatissimo della Balorda', None,
     "Comitatissimo della Balorda, comitato che organizza la Balorda, festa e corsa podistica non competitiva a Carpi.",
     []),
    ('carpi_lab', 'CarpiLab', None,
     "CarpiLab, associazione di commercianti del centro storico di Carpi: Notte Bianca, Mercoledi' d'estate, eventi in centro.",
     []),
    ('coopernuoto_carpi', 'Coopernuoto Carpi', None,
     "Coopernuoto, gestore delle piscine comunali di Carpi (piscina Campedelli): corsi di nuoto, apertura e orari delle piscine, eventi in piscina.",
     []),
    ('coopernuoto_agonismo', 'Coopernuoto agonismo', None,
     "Squadre agonistiche Coopernuoto Carpi: nuoto, pallanuoto e nuoto sincronizzato, gare, atleti e risultati.",
     []),
    ('centro_polivalente_giliberti', 'Centro Polivalente Giliberti', None,
     "Centro Polivalente Giliberti di Carpi: attivita', feste e incontri nel centro sociale.",
     []),
    ('daniel_bund', 'Daniel Bund', None,
     "Daniel Bund, solo se l'articolo parla di lui o del suo lavoro.",
     []),
    ('andreasaltini', 'Andrea Saltini', None,
     "Andrea Saltini, pittore e poeta carpigiano: sue mostre, opere, performance.",
     []),
]


def carica(apps, schema_editor):
    Collaboratore = apps.get_model('home', 'CollaboratoreInstagram')
    MonitorConfig = apps.get_model('home', 'MonitorConfig')
    for username, nome, follower, descrizione, monitor in ACCOUNT:
        c, creato = Collaboratore.objects.get_or_create(
            username=username,
            defaults={'nome': nome, 'follower': follower, 'descrizione': descrizione,
                      'note': 'Caricato il 2/12/2026.'},
        )
        if creato and monitor:
            c.monitor.set(MonitorConfig.objects.filter(name__in=monitor))


def togli(apps, schema_editor):
    apps.get_model('home', 'CollaboratoreInstagram').objects.filter(
        username__in=[a[0] for a in ACCOUNT]).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('home', '0080_collaboratori_instagram'),
    ]

    operations = [
        migrations.RunPython(carica, togli),
    ]

# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

This is a Django 5.2.5 news aggregation website for the city of Carpi, Italy ("Ombra del Portico"). It's an automated news portal with AI-powered content generation, multi-source monitoring, and an approval workflow system.

## Architecture

- **Django Project Structure**: Standard Django project with main project folder `carpi_news/`
- **Single App Architecture**: `home` app contains all functionality (models, views, templates, static files)
- **Database**: SQLite (db.sqlite3) for local development
- **Universal Monitoring System**: Multi-source news scraping with configurable scrapers
- **AI Integration**: Content generation and polishing with Anthropic Claude API
- **Content Approval System**: Articles require approval before publication
- **Virtual Environment**: Python 3.12.3 with web scraping and AI/ML dependencies

## Data Model

The `Articolo` model in `home/models.py:4` contains:
- `titolo`: Article title (CharField, max 200)
- `contenuto`: Full article content (TextField)
- `sommario`: Article summary (TextField, max 5000, auto-generated if empty)
- `categoria`: Article category (CharField, default 'Generale')
- `slug`: URL slug (SlugField, auto-generated from title)
- `approvato`: Approval status (BooleanField, default False)
- `fonte`: Source URL (URLField, optional)
- `foto`: Image URL (URLField, optional)
- `richieste_modifica`: Text field for AI regeneration requests (TextField, optional)
- `views`: View count (PositiveIntegerField, default 0)
- `data_creazione`: Creation timestamp
- `data_pubblicazione`: Publication timestamp

## Universal Monitoring System (Database-Driven)

The project features a sophisticated multi-source news monitoring system **managed entirely through the database**:

### Core Components
- **`MonitorConfig` Model** (`home/models.py:109`): Database model for monitor configurations
- **`universal_news_monitor.py`**: Universal scraper class supporting HTML scraping, WordPress API, YouTube, GraphQL, and Email
- **`monitor_manager.py`**: Manages multiple concurrent monitors
- **Admin Interface** (`/admin/home/monitorconfig/`): Web UI for creating, editing, and controlling monitors
- **Management Commands**: CLI tools for importing and managing monitors

### System Architecture
All monitor configurations are stored in the database (`MonitorConfig` model) and loaded dynamically at startup. The old `monitor_configs.py` is only used for initial import and can be considered deprecated.

### Supported Sources
- **Carpi Calcio**: HTML scraping with AI content generation and enhanced image selectors
- **Comune Carpi GraphQL**: GraphQL API with automatic image download to media files
- **Comune Carpi WordPress**: WordPress REST API integration (fallback)
- **Eventi Carpi**: GraphQL API for events with AI content generation
- **La Voce di Carpi**: HTML scraping with URL space encoding support
- **ANSA Emilia-Romagna**: RSS feed with keyword filtering for Carpi-related content
- **TempoNews**: HTML scraping for local news
- **YouTube Channels**: Transcript-based article generation
- **Albi pretori Terre d'Argine** (dal 7/11/2026): scraper `albo_italsoft` (`AlboItalsoftScraper`) per la piattaforma Italsoft di `trasparenza.terredargine.it/<ente>/?page_id=740` (enti `carpi`, `unioneterredargine`, `campogalliano`, `novi`, `soliera`). Ogni atto diventa una notizia grezza da rielaborare, con fonte `<albo>#reg-<numero>-<anno>`: il link al dettaglio ha un `pub_token` che cambia a ogni visita. Esclusi di default matrimoni, deposito art.60, cambi di cognome e sequestri art.213 (dati di privati, `tipi_esclusi`). `max_giorni` (1 nei monitor creati) limita l'import agli atti recenti: alzarlo se il monitor resta fermo piu' di un giorno. All'importazione si aggiunge il testo del documento "ATTO" (PyPDF2, `leggi_pdf`): per i `.p7m` si usa il link al PDF gia' estratto dal sito, altrimenti si apre la busta; saltati i file oltre `pdf_max_mb` (10 dal 20/11/2026: l'ordinanza sulla ciclabile di Limidi aveva il testo solo in un allegato da 9 MB) e le scansioni senza testo (molte ordinanze di viabilita' di Carpi). Oltre `pdf_max_caratteri` (15000) si tengono l'inizio e la parte dispositiva (DETERMINA/ORDINA/DELIBERA...), dove stanno decisione e importi. Se nessun documento ha testo (scansioni, file troppo grandi) la grezza si apre con l'avviso "ATTO NON LETTO" (`ALBO_AVVISO_TESTO_NON_LETTO`); premendo "Rielabora con AI" su una di queste l'atto viene riletto dall'albo e, se e' una scansione, trascritto da Claude (`home/albo_scansioni.py`, modello `ANTHROPIC_MODEL`, `APIUsage` operation `albo_lettura_scansione`, circa 3 centesimi per un'ordinanza di due pagine; al massimo 2 scansioni da 30 pagine); se l'atto non e' piu' all'albo resta l'avviso e l'AI scrive una notizia breve senza dedurne il contenuto. Nota per la rielaborazione: `NOTE_FONTE['albo']`. Creazione: `python manage.py crea_monitor_albi [--tutti] [--disattivi]`

- **Teatro Comunale, Biblioteca Loria, Fondazione CR Carpi** (dal 7/11/2026): monitor `wordpress_api` sui post dei tre siti, creati con `python manage.py crea_monitor_cultura [--disattivi]`; note di rielaborazione in `NOTE_MONITOR` (`home/prompt_redazione.py`). I codici `[vc_...]` dei comunicati del teatro li ignora l'AI. Gli spettacoli in calendario del teatro (date dal tipo `tc_events`, testo dalle schede `/spettacoli/` della sitemap) si caricano come grezze, una per spettacolo, con `python manage.py importa_spettacoli_teatro [--esegui]` (rilanciabile senza doppioni, fonte = URL della scheda)

### Legacy Monitors (Being Replaced)
- `carpi_calcio_monitor.py`: Original Carpi Calcio scraper
- `comune_notizie_monitor.py`: Original Comune scraper
- `youtube_transcript.py`: Original YouTube processor

## Content Processing Pipeline

1. **Monitoring**: Automated scraping of configured news sources with keyword filtering
2. **Content Extraction**: HTML parsing, GraphQL/REST API calls, or transcript processing
3. **Keyword Filtering**: Full-content filtering for ANSA articles (Carpi-related keywords only)
4. **Image Processing**:
   - Automatic image extraction with enhanced selectors
   - Download and local storage for Comune Carpi (GraphQL API images)
   - URL encoding fix for spaces (La Voce images)
   - Smart caching system with validation (30min-1hour TTL)
5. **AI Enhancement**: Content polishing and uniformity via `content_polisher.py`
6. **Approval Workflow**: Articles require manual approval before publication (auto-approval configurable per source)
7. **Logging**: Comprehensive logging via `logger_config.py`

## Pubbliredazionali (Sponsored Articles)

The system includes an AI-powered workflow for creating pubbliredazionali (sponsored articles) with conversational interview:

### Workflow
1. **Company Info Input**: User provides company name, website/social profile, interviewee details
2. **Website/Social Analysis**:
   - For websites: Deep scraping of content (headings, paragraphs, metadata)
   - For social profiles (Instagram, Facebook, LinkedIn): Automatic detection and metadata extraction
3. **Web Research**: AI-powered research on company, market, industry trends
4. **Dynamic Interview**: AI agent conducts 3-8 questions based on collected information
5. **Article Generation**: AI creates journalistic pubbliredazionale (500-700 words)
6. **Preview & Payment**: User reviews article, can request regeneration, then proceeds to payment

### Social Media Profile Support

The system recognizes and handles social media profiles differently from regular websites:

**Supported Platforms:**
- Instagram (`instagram.com`)
- Facebook (`facebook.com`, `fb.com`)
- LinkedIn (`linkedin.com`)
- Twitter/X (`twitter.com`, `x.com`)
- TikTok (`tiktok.com`)

**How it works:**
1. **Auto-detection**: System recognizes social profile URLs automatically
2. **Metadata Extraction**: Attempts to extract public information (username, name, bio)
3. **Fallback Strategy**: If scraping fails (common due to anti-bot protection), relies on:
   - Web research (Google search for public information)
   - Interview conversation (primary source of information)
4. **No errors**: Unlike regular websites, social profiles don't trigger "scraping failed" warnings

**Configuration** (Optional):
```env
# .env file - Social Media API tokens (optional, for enhanced extraction)
INSTAGRAM_ACCESS_TOKEN=your-token-here
FACEBOOK_API_ACCESS_TOKEN=your-token-here
LINKEDIN_ACCESS_TOKEN=your-token-here
```

Without API tokens, the system gracefully falls back to interview+web research only.

**Key Files:**
- `home/publiredazionale_agent.py`: Main AI agent for interview and article generation
- `home/social_media_scraper.py`: Social profile information extraction
- `admin_panel/views.py`: Web interface for pubbliredazionale creation

## Management Commands

The project includes Django management commands in `home/management/commands/`:

### Monitor Management (Database-Driven System)
- **`import_monitors.py`**: Import monitor configurations from `monitor_configs.py` to database
- **`start_monitors.py`**: Start active monitors from database
- **`manage_db_monitors.py`**: Manage monitor status (start/stop/status/restart)

### Legacy Commands
- `monitor_playlist.py`: Monitor specific YouTube playlists
- `manage_monitors.py`: Manage and control universal monitors (legacy)
- `update_editorial_images.py`: Update editorial content images

## Common Commands

**Development Server**:
```bash
cd carpi_news
python manage.py runserver
```

**Monitor Management (NEW - Database-Driven)**:
```bash
# First-time setup: Import monitors from monitor_configs.py
python manage.py import_monitors

# Clean lock files (if monitors fail to start with "lock non acquisibile")
python manage.py clean_locks --force

# View monitor status
python manage.py manage_db_monitors status

# Start all active monitors
python manage.py start_monitors

# Start specific monitor
python manage.py start_monitors --monitor "Monitor Name"

# Manage monitors
python manage.py manage_db_monitors start   # Start all active
python manage.py manage_db_monitors stop    # Stop all
python manage.py manage_db_monitors restart # Restart all
```

**Admin Interface**:
- Access at `/admin/home/monitorconfig/` to manage monitors via web UI
- Create, edit, activate/deactivate monitors
- Control individual monitors with Start/Stop/Test/Logs buttons

**Auto-Start Configuration**:
The system can automatically start monitors when Django loads (e.g., with `runserver` or Gunicorn).
This is controlled by the `AUTO_START_MONITORS` environment variable in `.env`:

```bash
# Development: disable auto-start to avoid lock conflicts on Django reload
AUTO_START_MONITORS=False

# Production: enable auto-start for automatic monitoring
AUTO_START_MONITORS=True
```

When `AUTO_START_MONITORS=False`, start monitors manually with:
```bash
python manage.py start_monitors
```

**Database Operations**:
```bash
python manage.py makemigrations
python manage.py migrate
python manage.py createsuperuser
```

**Testing**:
```bash
python manage.py test
```

**Log Cleanup**:
```bash
python cleanup_old_logs.py
```

**Migration to Universal System**:
```bash
python migrate_to_universal.py
```

## Media Files and Image Management

The project uses Django's media files system for storing downloaded images:

- **Media Directory**: `carpi_news/media/images/downloaded/`
- **Apache Configuration**: Serves `/media/` from filesystem
- **Download System**: Automatic download for Comune Carpi GraphQL API images
- **Image Validation**: Smart caching system validates external image URLs
- **URL Encoding**: Automatic fix for image URLs with spaces (La Voce di Carpi)
- **Foto verticali o quasi quadrate** (larghezza/altezza sotto 1,25; dal 20/11/2026, `home/image_variants.py`): le varianti del sito (16:9, 4:3, 1:1) si ritagliano verso l'alto e non al centro, dove tagliavano i volti; il JPEG social delle anteprime (Facebook, WhatsApp, Telegram) mostra la foto intera con i lati riempiti dalla foto stessa sfocata. Il post Instagram parte dalla foto originale, come il Reel. `smartcrop` non e' installato sul server: il ritaglio e' sempre quello di `_center_crop_box`.

**Media files are served by Apache in production:**
```apache
Alias /media /var/www/carpi-news/carpi_news/media
<Directory /var/www/carpi-news/carpi_news/media>
    Require all granted
</Directory>
```

## Monitoring System Status

**Check active monitors:**
```bash
# View running processes
ps aux | grep -E "(monitor|scheduler)" | grep -v grep

# Check lock files
ls -la locks/

# View monitor logs
tail -20 logs/monitors.log

# Check specific monitor status
python manage.py manage_monitors status
```

**Restart monitors (Database-Driven System):**
```bash
# View status
python manage.py manage_db_monitors status

# Restart all
python manage.py manage_db_monitors restart

# Or via admin interface at /admin/home/monitorconfig/
```

**Legacy method (deprecated):**
```bash
# Stop all
pkill -f "universal_news_monitor"
rm -f locks/*.lock

# Start all
nohup python start_universal_monitors.py &
```

## Key Dependencies

- **Django**: 5.2.5 (web framework)
- **anthropic**: 0.64.0 (AI integration)
- **requests**: 2.31.0 (HTTP requests for web scraping)
- **beautifulsoup4**: 4.12.2 (HTML parsing)
- **youtube-transcript-api**: 0.6.1 (YouTube content processing)
- **python-dotenv**: 1.0.0 (environment variables)
- **gunicorn**: 21.2.0 (WSGI server for production)
- **whitenoise**: 6.6.0 (static file serving)
- **psycopg2-binary**: 2.9.9 (PostgreSQL adapter, optional)
- Dependencies managed via `requirements.txt` in carpi_news/ directory

## Views and URLs

- **Home View** (`/`): Displays first 6 approved articles, ordered by publication date
- **Article Detail** (`/articolo/<slug:slug>/`): Shows full article content for approved articles only
- **Admin Interface** (`/admin/`): Django admin for content management

## Logging and Monitoring

- **Centralized Logging**: `logger_config.py` configures logging across all modules
- **Log Directory**: `logs/` contains rotating log files
- **Lock Files**: Prevent concurrent execution of monitors
- **Email Notifications**: `email_notifications.py` for system alerts

## Templates and Frontend

- **Homepage** (`home/templates/homepage.html`): Responsive grid layout
- **Article Detail** (`home/templates/dettaglio_articolo.html`): Full article view
- **Advanced CSS** (`home/static/home/css/style.css`): Modern styling with animations
- All content in Italian language

## Environment Configuration

The project uses environment variables defined in `.env` file (based on `.env.example`):

**Required Variables**:
- `SECRET_KEY`: Django secret key (generate with `generate_secret_key.py`)
- `ANTHROPIC_API_KEY`: Required for AI content processing
- `ANTHROPIC_MODEL`: modello Claude del path Anthropic dei monitor automatici (default `claude-sonnet-5`; rollback `claude-sonnet-4-6`). Rielaborazione, rubriche e pubbliredazionali hanno ciascuno la propria variabile (sotto). Parametri thinking/effort centralizzati in `home/anthropic_params.py`; il fallback Anthropic del chatbot usa Haiku 4.5
- `DEBUG`: Set to False for production
- `ALLOWED_HOSTS`: Comma-separated list of allowed domains

**Optional Variables**:
- `DATABASE_URL`: PostgreSQL connection string (uses SQLite if not set)
- `EMAIL_*`: SMTP configuration for notifications
- `EMAIL_BACKEND`: Override email backend (e.g. `django.core.mail.backends.console.EmailBackend` in locale per non inviare email reali)
- `YOUTUBE_API_KEY` & `YOUTUBE_PLAYLIST_ID`: YouTube integration
- `MONITOR_INTERVAL_*`: Custom intervals for each monitor (seconds)
- `OPENROUTER_API_KEY`: Chiave OpenRouter (necessaria se si usa DeepSeek)
- `AI_ARTICLE_PROVIDER`: Provider di default per gli articoli — `anthropic` (default) | `openrouter`
- `CHATBOT_PROVIDER`: Provider del chatbot — `anthropic` (default) | `openrouter`
- `OPENROUTER_ARTICLE_MODEL`: Modello articoli (default `openai/gpt-5.6-sol`, scelto col confronto a 4 modelli del 22/09/2026)
- `OPENAI_FALLBACK_MODEL`: Modello OpenAI (API dirette, `OPENAI_API_KEY`) usato come fallback sui 529 di Anthropic (default `gpt-5.6-sol`)
- `OPENROUTER_CHATBOT_MODEL`: Modello chatbot (default `openai/gpt-5.6-sol` dal 22/09/2026)
- `OPENROUTER_BASE_URL`: Endpoint OpenRouter (default `https://openrouter.ai/api/v1`)
- `RIELABORA_AI_PROVIDER`: provider della rielaborazione su richiesta (tasto "Rielabora con AI") — `anthropic` (default) | `openrouter` | `monitor` (= provider del monitor d'origine). Vale solo per questo flusso
- `RIELABORA_ANTHROPIC_MODEL`: modello Claude della rielaborazione su richiesta (default `claude-opus-5`, scelto per la qualità di scrittura; ~10 centesimi ad articolo)
- `PUBBLIREDAZIONALI_ANTHROPIC_MODEL`: modello Claude dell'agente pubbliredazionali, intervista + ricerche + articolo (default `claude-opus-5`; ~9 centesimi a pubbliredazionale)
- `RUBRICHE_ANTHROPIC_MODEL`: modello Claude delle rubriche quotidiane via cron, editoriale e "Cosa fare oggi" (default `claude-opus-5`)
- `RUBRICHE_MAX_RICERCHE`: ricerche web massime per rubrica (default `3`; `0` spegne la ricerca)
- `RIELABORA_EMAIL_CONFERMA`: tasto "Rielabora con AI" nelle email di notifica. `False` (default) = un clic, la pagina `/rielabora/<token>/` invia da sola la conferma via JavaScript; `True` = pagina di conferma con tasto e campo "richieste di modifica". In entrambi i casi il GET non avvia nulla (i controlli antispam della posta aprono i link da soli)

**Virtual Environment**: 
```bash
# Activate virtual environment
cd C:\news
venv\Scripts\activate  # Windows
source venv/bin/activate  # Unix/Linux

# Install dependencies
cd carpi_news
pip install -r requirements.txt
```

## AI Provider (Anthropic / OpenRouter-DeepSeek)

Sia la **generazione articoli** sia il **chatbot** possono usare due provider: **Anthropic** (Claude) o **OpenRouter** (qualsiasi slug: GPT-5.6 Sol in produzione dal 22/09/2026 per articoli e chatbot). La selezione è per-componente ed è **guidata da variabili d'ambiente**, senza modifiche al codice.

### Come funziona
- **Articoli** (`home/universal_news_monitor.py` → `generate_ai_article`): il provider di default è `settings.AI_ARTICLE_PROVIDER`. Un singolo monitor può forzare il provider mettendo `"ai_provider": "openrouter"` (o `"anthropic"`) nel suo `config_data` JSON (override per-monitor). Con OpenRouter viene usato `_generate_with_openrouter` (loop Chat Completions con tool `web_search` + finalizzazione forzata, identica al path Anthropic).
- **Chatbot** (`home/chatbot_service.py`): usa `settings.CHATBOT_PROVIDER`.
- **Fallback automatico**: se OpenRouter fallisce o restituisce vuoto, la generazione ricade su **Claude** (nessun blocco della pipeline).
- **Modello per-monitor**: override opzionale con `config_data "ai_openrouter_model"`.

### Attivare DeepSeek (produzione)
Nel `.env` del server:
```env
OPENROUTER_API_KEY=sk-or-...
AI_ARTICLE_PROVIDER=openrouter
CHATBOT_PROVIDER=openrouter
```
Rollback: rimuovere/riportare a `anthropic` queste due variabili + restart gunicorn.

### Rielaborazione su richiesta e fedeltà alla fonte
- Il tasto "Rielabora con AI" (`home/rielaborazione_ai.py`) usa prompt e ricerca web del monitor d'origine ma provider e modello propri: `RIELABORA_AI_PROVIDER` / `RIELABORA_ANTHROPIC_MODEL` (default Claude Opus 5). Override per-monitor del modello Claude: `config_data "ai_anthropic_model"`.
- `SOURCE_FIDELITY_GUARDRAILS` (`home/universal_news_monitor.py`) è aggiunto a ogni system prompt: nessun fatto, numero o virgolettato che non sia nella fonte o nelle ricerche; articolo più breve se la fonte è scarna; incongruenze della fonte prima risolte con le pagine ufficiali (refuso evidente → si scrive la versione giusta senza raccontarlo) e segnalate al lettore solo se restano aperte su date, orari o prezzi (dal 24/11/2026). Dal 24/11/2026 contiene anche `REGOLA_DATI_MANCANTI` (`home/prompt_redazione.py`, aggiunta pure alle rubriche in `rubriche_ai.py`): un dato pratico che manca (prezzi, orari, prenotazione) si cerca sul web; se non si trova si tace, senza frasi come "la scheda non indica..." o "verificate sul posto". "Cosa fare oggi" ha ora le stesse 3 ricerche delle altre rubriche (prima 1).
- Pubbliredazionali: `REGOLA_FEDELTA` e `REGOLA_FEDELTA_RIGENERAZIONE` in `home/publiredazionale_agent.py` sono aggiunte ai prompt di generazione e rigenerazione. Il tono narrativo resta, ma scene, persone, virgolettati e numeri vengono solo da intervista, sito e ricerche; nella rigenerazione la fonte dei fatti nuovi e il feedback del cliente. Se il materiale non basta, articolo piu breve.
- Se Claude declina la richiesta (`stop_reason: refusal`) o risponde 529, la generazione passa al fallback OpenAI (`OPENAI_FALLBACK_MODEL`).

### Rubriche quotidiane (editoriale, Cosa fare oggi)
- `editoriale.py` e `genera_cosa_fare_oggi` generano con `home/rubriche_ai.py` → `genera_con_ricerca`: modello `RUBRICHE_ANTHROPIC_MODEL`, ricerca web con lo stesso strumento dei monitor (`web_search_tool`), regola di fedeltà ai fatti in coda al prompt.
- Costi in `APIUsage` con operation `editoriale_quotidiano` e `cosa_fare_oggi` (ricerche: `web_search_<operation>`). Indicativamente 25 centesimi l'editoriale, 10 "Cosa fare oggi".
- Le pagine lette nelle ricerche finiscono in `Articolo.fonti_web`, il modello in `ai_model_used`.
- "Cosa fare oggi" passa al modello il testo completo di ogni evento (prima solo 200 caratteri di sommario).

### Tracking costi
Le chiamate OpenRouter sono tracciate in `APIUsage` con `api_type='openrouter'` e compaiono nella dashboard costi (`/admin/home/apiusage/dashboard/`). I prezzi indicativi sono in `home/api_usage_tracker.py` (`OPENROUTER_PRICING`) — verificare/aggiornare su openrouter.ai/models.

### Note
- Il chatbot con OpenRouter è single-shot (intent + risposta, ~1,2 centesimi a domanda con Sol); il codice disabilita il reasoning via `extra_body` e OpenRouter accetta `temperature` anche per i modelli GPT-5.x.
- `openai` (SDK) è usato come client OpenRouter-compatibile (già dipendenza per il fallback OpenAI).

## Security Considerations

- Environment variables stored in `.env` file (not committed to git)
- API keys should never be hardcoded in source code
- Web scraping includes proper headers and rate limiting
- Content polishing removes potentially harmful characters and symbols
- Production security settings auto-enabled when DEBUG=False
- Image validation system prevents loading malicious external images
- Keyword filtering prevents processing of irrelevant content

## Production Deployment Notes

- **Gunicorn**: Serves Django via Unix socket (`carpi_news.sock`)
- **Apache**: Reverse proxy with SSL termination (Let's Encrypt)
- **Media Files**: Served directly by Apache for performance
- **Static Files**: Collected via `collectstatic` and served by Apache
- **Monitor Processes**: Auto-start on Django startup, managed via database
- **Monitor Configuration**: All monitors configured via `/admin/home/monitorconfig/`
- **Editorial Scheduler**: Automated daily articles at 8:00 AM
- **Cache System**: Redis/Database caching for image validation (30min-1hour TTL)

## Database-Driven Monitor System (NEW)

The monitoring system is now **fully database-driven**, replacing the old `monitor_configs.py` approach:

### Key Features
- ✅ **Admin Interface**: Manage all monitors via `/admin/home/monitorconfig/`
- ✅ **Dynamic Configuration**: Add/edit monitors without code changes
- ✅ **Individual Control**: Start/Stop/Test each monitor independently
- ✅ **Live Monitoring**: View logs and status in real-time
- ✅ **Auto-Start**: Monitors auto-start when Django loads (configurable via `is_active` flag)

### MonitorConfig Model
All monitor configurations stored in `home_monitorconfig` table with fields:
- Basic: `name`, `base_url`, `scraper_type`, `category`
- Control: `is_active`, `auto_approve`, `last_run`
- SEO: `noindex` ("Fuori dall'indice Google"): gli articoli del monitor (`Articolo.monitor_origine`) restano online ma con noindex, fuori dalle sitemap e senza IndexNow (`Articolo.escluso_da_google`). Dal 7/11/2026 attivo su La Voce (tutte le sezioni), Modena Today Eventi, Gazzetta, TempoNews, ANSA. Articoli precedenti al 28/9/2026 collegati al monitor dal dominio della fonte con `python manage.py collega_monitor_origine [--esegui]`
- AI: `use_ai_generation`, `enable_web_search`, `ai_system_prompt`
- Config: `config_data` (JSON field for type-specific settings)

### Migration from Old System
```bash
# One-time: Import existing monitors from monitor_configs.py
python manage.py import_monitors

# Update existing monitors
python manage.py import_monitors --update

# After import, manage everything via admin interface
```

### Commands Reference
```bash
# Import monitors from monitor_configs.py (first time only)
python manage.py import_monitors [--update] [--delete-existing]

# Start monitors from database
python manage.py start_monitors [--monitor "Name"] [--daemon]

# Manage monitor status
python manage.py manage_db_monitors status|start|stop|restart [--monitor "Name"]
```

## Project Documentation

Additional guides available:
- **`MONITOR_DB_SYSTEM.md`**: Complete guide to database-driven monitor system (NEW)
- `UNIVERSAL_MONITOR_GUIDE.md`: Comprehensive guide to the monitoring system (legacy)
- `YOUTUBE_SETUP_GUIDE.md`: YouTube integration setup
- `POLISHING_SYSTEM_GUIDE.md`: Content polishing system documentation

## Localizzazione articoli e mappa

- Campi `Articolo`: `comune`, `luogo_nome`, `luogo_indirizzo`, `lat`, `lng`, `luogo_preciso`, `luogo_origine` (`testo` | `ai` | `manuale`), `luogo_aggiornato`. Cache delle coordinate in `GeocodeCache`.
- `home/localizzazione.py`: Haiku 4.5 legge l'articolo (comune, frazione, posto, indirizzo), coordinate da Nominatim/OpenStreetMap (max 1 richiesta/s, cache); il comune deve comparire nell'indirizzo trovato, altrimenti centro del comune. Fallback senza AI: parole chiave di `seo_locations.py`. Costi in `APIUsage` operation `localizzazione` (~0,2 centesimi ad articolo).
- Si localizza in un thread all'approvazione (`home/signals.py` → `_localizza_background`). Correzioni a mano nella sezione "Luogo" dell'admin: l'origine diventa `manuale` e l'automatismo non la tocca più; se cambi solo luogo/indirizzo le coordinate si ricercano da sole.
- Arretrato/recupero: `python manage.py localizza_articoli [--tutti] [--solo-testo] [--rifai] [--limit N] [--dry-run]`.
- Pagine: `/comune/<slug>/` (riusa `views.home`), `/mappa/` + `/mappa/dati/` (JSON, cache 10 min; sulla mappa solo `luogo_preciso`, gli altri contati per comune). Leaflet 1.9.4 e markercluster 1.5.3 sono in `home/static/home/vendor/` perché la CSP non ammette script esterni.

## Social sharing & link tracking

Nuovi modelli:
- `ShortLink`: collega `Articolo`, `platform`, `medium` e token `/s/<token>/`, con `clicks_count` e ultimo referer.
- `SocialPublicationLog`: conserva `shared_url`, `short_link`, `instagram_media_id`, storico `instagram_media_ids` e `updated_at` per mappare Story/Reel IG all'articolo corretto anche dopo retry/ripubblicazioni.
- `InstagramAutoDMLog`: traccia trigger IG e invio DM.
- `InstagramOptOut`: utenti IG che hanno risposto `STOP`.

Endpoint:
- `/s/<token>/`: incrementa i click con rate limit cache-based e reindirizza all'articolo con UTM.
- `/instagram/`: smart link in bio, ultimi 7 giorni di contenuti Instagram.
- `/instagram/search/`: ricerca AJAX per titolo/categoria.
- `/webhooks/instagram/`: webhook Meta per reazioni, risposte e commenti.

Convention UTM:
- `utm_source=<platform>`
- `utm_medium=<medium>`
- `utm_campaign=share`

Limiti Meta:
- Instagram Story: Link Sticker non disponibile via Graph API.
- Instagram Reel: link in caption non cliccabile (resta come testo) e nessun commento: su Instagram anche i link nei commenti non sono cliccabili. L'unico link cliccabile e' quello in bio (`/instagram/`).
- Facebook Reel: dal 19/11/2026 esce all'approvazione di ogni articolo con foto (`FACEBOOK_REEL_ENABLED=True` nel `.env`; prima usciva solo dal promemoria degli eventi). Il promemoria delle 7:50 per gli eventi del giorno dopo (`reshare_tomorrow_events`) su Facebook ricondivide il post con il link e non rifà il Reel. Dal 28/11/2026 non rifà nemmeno Reel e post (carosello) di Instagram (`NON_RIPETUTI` nel comando): tornano post e storia Facebook, storia Instagram e Telegram; i contenuti non ripetuti escono solo per gli eventi che non li hanno mai avuti. Il 27/11 i sette eventi del promemoria avevano portato 18 lettori dal post e nessuno da Instagram. Dal 23/11/2026 il promemoria non esce piu' a raffica: gli eventi si distribuiscono a intervalli uguali dalle 7:50 alle 11:50 (`--entro HH:MM`, `--subito` per farli uscire di seguito), i piu' letti sul sito per giorno di vita per primi; il comando resta in esecuzione per tutta la mattina.
- Articoli programmati (dal 24/11/2026): un articolo approvato con `data_pubblicazione` futura resta fuori da home, liste, feed e sitemap ma compare subito nel calendario `/eventi/`; all'approvazione si localizza soltanto. Social, Telegram, motori di ricerca e svuotamento cache li fa `python manage.py pubblica_programmati [--dry-run]` dal cron di www-data ogni 5 minuti, quando la data arriva (finestra 48 ore, solo articoli senza righe in `SocialPublicationLog`). Il promemoria delle 7:50 salta gli articoli non ancora usciti.
- Descrizione del Reel Facebook (dal 24/11/2026, `descrizione_reel` in `home/facebook_reels.py`): titolo, link subito sotto (e' da li' che arrivano quattro lettori su cinque), sommario fino a 400 caratteri, al massimo 3 hashtag (comune + due parole chiave dell'articolo). Prima era solo titolo e link.
- Hashtag Instagram (dal 24/11/2026, `_get_instagram_hashtags`): al massimo 5, il limite di Instagram da dicembre 2025: comune dell'articolo, fino a tre sue parole chiave, categoria. Tolti i fissi #OmbraDelPortico, #CarpiNews, #Modena, #EmiliaRomagna, che occupavano i primi cinque posti. Il testo alternativo (`alt_text`) l'API lo accetta solo per i post con foto, non per Reel e Storie: sul post con foto parte titolo + punti chiave del video (`_testo_alternativo`, senza chiamate AI; se Meta lo rifiuta il post esce senza).
- Testo del post Facebook e dei gruppi (dal 26/11/2026): il post della Pagina apre con il sommario (fino a 500 caratteri) e poi la domanda per i commenti (`spunto_social`), senza il titolo in testa; il testo da incollare nei gruppi (`testo_condivisione`) e' riassunto + link. Il titolo lo mostra gia' la scheda del link: ripeterlo occupava le righe visibili prima di "Altro" (la Voce apre con una frase diversa dal titolo). Senza sommario resta il titolo. Negli articoli c'e' anche `article:publisher` con l'indirizzo della Pagina. I metadati Open Graph, confrontati con Voce e Tempo il 26/11/2026, erano gia' completi.
- Storia e Reel Facebook rimandati (dal 26/11/2026): all'approvazione esce subito solo il post con il link; Storia e Reel dello stesso articolo escono `FACEBOOK_REEL_RITARDO_ORE` dopo, mai tra le 22 e le 7 (si va alle 7). Dal 22/12/2026 il default e' `0.02` (circa un minuto: subito dopo il post, ma passando dalla coda che li fa uscire uno alla volta; `0` = insieme al post senza coda); dal 26/11 al 4/12 era 3 ore, poi in prova a 0.02 nel `.env`. Esito della prova (834 contenuti, 5-21/12): mediana dei Reel Facebook 185-274 visualizzazioni contro 112-125 con le 3 ore e 256-317 prima del rinvio; post con link 55-73 contro 35-39. All'approvazione si crea una riga `SocialPublicationLog` non riuscita con messaggio "Rimandato: esce il GG/MM alle HH:MM" (`_rimanda_reel_facebook`); li fa uscire `pubblica_reel_rimandati`, chiamato da `pubblica_programmati` (cron ogni 5 minuti, un giro alla volta). `retry_failed_social_shares` e `_prepare_publication_slot` saltano le righe "Rimandato". Motivo: post, reel e storia a tre minuti di distanza si dividevano il pubblico (post con link scesi da 90-310 a 50-65 visualizzazioni da quando c'e' un reel per articolo); da verificare dopo una settimana sulle mediane di post (50-65) e reel (310-340). Dal 27/11/2026 i rimandati escono un articolo alla volta, a `FACEBOOK_REEL_DISTANZA_MINUTI` (default 30; `0` = tutti appena arriva l'ora) dal precedente e mai tra le 22 e le 7: dieci articoli approvati insieme davano dieci reel in venti minuti, fermi a 6-17 visualizzazioni (quelli usciti da soli la stessa mattina 76-177). L'ora scritta nel messaggio "Rimandato" e' quindi la prima possibile, non quella certa. I punti chiave ora li scrive il primo che ne ha bisogno, di solito il carosello Instagram (`punti_per`). Instagram non cambia.
- Carosello Instagram (dal 26/11/2026): al posto della foto singola esce un carosello di 5 schede 1080x1350 (`render_instagram_carousel` in `home/instagram_templates.py`, pubblicazione in `_pubblica_carosello_instagram`): copertina con foto, categoria, titolo e "Scorri", una scheda di testo per ciascun punto chiave del video (`Articolo.reel_punti`, senza numeri), scheda finale "Scrivi LINK". Nessuna chiamata AI in piu'. Didascalia, hashtag e luogo come prima; testo alternativo scheda per scheda (se Meta lo rifiuta si riprova senza). Con meno di due punti chiave, schede non generate o rifiuto di Meta esce la foto singola di prima. `INSTAGRAM_CAROSELLO=False` nel `.env` lo spegne. Motivo: i caroselli della Voce fanno 2.400-3.600 visualizzazioni, le foto di Ombra 32-44 (mediane 24-26/11/2026); confronto da fare con le foto della settimana precedente.
- Facebook Reel: dopo la pubblicazione la Pagina scrive il primo commento con il link (`FacebookPageReelManager.commenta_link`, medium `reel_commento`), perche' nei commenti Facebook il link e' cliccabile. Spegnibile con `FACEBOOK_REEL_LINK_COMMENT=False`.
- Gruppi Facebook: Meta non permette alle app di pubblicare nei gruppi (aprile 2024). Condivisione a mano da `/admin/home/gruppofacebook/condividi/` (modelli `GruppoFacebook`, `CondivisioneGruppo`, testo in `home/gruppi_facebook.py`). Dal 25/11/2026 flusso semplificato (migrazione 0076): per ogni articolo un testo e un pulsante "Copia e apri: <gruppo>" per ciascun gruppo di partenza attivo (`GruppoFacebook`: solo `nome`, `url`, `ordine`, `note`, `attivo`). Il clic copia il testo, apre il gruppo con la finestra del post gia' pronta (`url_nuovo_post`, parametro `should_open_composer=true`) e segna la condivisione senza ricaricare; su Facebook si incolla, si scelgono gli altri gruppi con "Aggiungi gruppi" (fino a 10 per post) e si pubblica come Pagina. Tolti comune, parole chiave e l'ordinamento dei gruppi per articolo. Gruppi di partenza iniziali: ViVi Carpi, Sei di Carpi se..., Sei di Carpi Se 2..., Se sei di Carpi.. (gli altri restano nell'elenco, spenti). Link tracciato unico `utm_source=facebook_gruppo&utm_medium=gruppi`; la dashboard locale (`C:\Users\svenr\visite\visite.py`) lo conta come "Gruppi Facebook". Dal 26/11/2026 all'approvazione, insieme al post della Pagina, Facebook viene fatto leggere anche il link breve dei gruppi (`_prepara_anteprima_gruppi` in `home/social_sharing.py`): incollato subito dopo l'uscita dell'articolo dava post senza foto e titolo, perche' la lettura dura circa 8 secondi.
- Storie IG/FB: l'API non permette l'adesivo link; i DM automatici IG restano fermi (accesso avanzato Meta richiede partita IVA).
- Facebook Reel/Story pubblicati via `/video_stories`: si prova a inviare `description`/`text`; se Meta rifiuta, la pubblicazione viene ritentata senza descrizione per non bloccare la pipeline.

Video di Storie e Reel (dal 19/11/2026): reel animato, `home/reel_animato.py` (`ReelAnimatoGenerator`, sottoclasse di `FacebookReelGenerator`). La foto scorre intera, poi titolo e tre punti chiave in sequenza (testo grigio percorso dall'inchiostro; dal 20/11/2026 il titolo e' tutto visibile dal primo fotogramma, in grigio scuro: `titolo_subito`), pulsante solo nella schermata finale; durata secondo i testi (circa 18-30 s), 30 fps. I punti li scrive `ANTHROPIC_MODEL` alla prima generazione (`APIUsage` operation `reel_punti`) e si salvano in `Articolo.reel_punti` (sezione "Reel" dell'admin, una frase per riga: se compilato prima dell'approvazione il reel usa quelle). Due video per articolo (dal 23/11/2026; dal 19/11 era uno solo): Facebook (`media/reels/<slug>.mp4`, pulsante "Leggi su ombradelportico.it", serve Storia e Reel FB) e Instagram (`media/ig_video/<slug>.mp4`, sotto titolo e punti la riga fissa "Scrivi LINK per l'articolo completo", alla fine "Leggi su ombradelportico.it" come su Facebook, serve Storia e Reel IG). Chi arriva dopo sulla stessa piattaforma aspetta e lo riusa per mezz'ora. Testi dell'invito in `home/instagram_templates.py` (`IG_CTA_*`), usati anche dal post con foto e dalla copertina del Reel ("Scrivi LINK" / "per l'articolo completo") e dalle didascalie IG ("Commenta LINK per l'articolo completo..."). L'impaginato tiene logo, foto e testo fuori dalle zone coperte dall'interfaccia dei social (misure su schermate di iPhone nel file). Se la generazione fallisce si ripiega sul reel fermo; `REEL_ANIMATO=False` nel `.env` lo spegne del tutto. Prove senza pubblicare: `python manage.py generate_test_reel --animato [--instagram] [--ultimi N | --id N]` (video in `media/reels_prova/`, con `--instagram` in `media/reels_prova_ig/`).
- Musica di Storie e Reel: `home/reel_musica.py`. Ogni brano di `media/reel_music` ha un tono (raccolto, sobrio, neutro, vivace). Il tono dell'articolo lo sceglie l'AI nella stessa chiamata dei punti chiave e si salva in `Articolo.reel_tono` (modificabile nella sezione "Reel" dell'admin); se manca, la categoria dell'articolo decide i toni ammessi (Cronaca solo sobrio; Attualità e Politica sobrio e neutro; Cultura & Eventi, Sport e Cosa fare oggi neutro e vivace); un titolo di lutto forza il raccolto, uno di cronaca nera il sobrio. I brani vengono da Pixabay e quasi tutti sono registrati al Content ID. Stesso brano su Facebook e Instagram per lo stesso articolo: la prima scelta si salva in `Articolo.reel_brano` (migrazione 0077, visibile nella sezione "Reel" dell'admin). Dal 25/11/2026 i brani ruotano: tra quelli ammessi esce quello usato meno di recente (`reel_brano_scelto`), quindi nessuno torna prima che siano usciti gli altri dello stesso tono (prima decideva un numero ricavato dallo slug). Un file nuovo non elencato in `BRANI` vale come neutro.
- Threads (dal 2/12/2026, `home/threads.py`, al posto dell'applet RSS di IFTTT): all'approvazione esce un post di testo con la scheda del link (sommario + domanda per i commenti se stanno nei 500 caratteri, argomento = comune dell'articolo, link con `utm_source=threads`). Non si ripete nel promemoria delle 7:50 (`NON_RIPETUTI`). `.env`: `THREADS_AUTO_SHARE`, `THREADS_ACCESS_TOKEN` (token lungo dell'account Threads, 60 giorni), `THREADS_USER_ID` (default `me`). Il token si rinnova da solo ogni 7 giorni e il nuovo si salva in `TokenSocial` (migrazione 0078); controllo: `python manage.py threads_token [--rinnova]`.
- Collaboratori Instagram (dal 2/12/2026, `home/collaboratori_ig.py`): fino a 3 account invitati a firmare carosello (solo il contenitore, non le schede), foto singola e Reel con il parametro `collaborators`; non le Storie. Nomi, in quest'ordine: `Articolo.ig_collaboratori` (sezione "Reel" dell'admin, migrazione 0079, da compilare prima di approvare), i fissi del monitor d'origine in `config_data["ig_collaboratori"]`, poi l'elenco `CollaboratoreInstagram` (admin "Collaboratori Instagram", migrazioni 0080-0081): gli account legati al monitor d'origine e quelli scelti dall'AI. La scelta la fa `ANTHROPIC_MODEL` nella stessa chiamata che scrive punti chiave e tono di carosello e video (`punti_per` in `home/reel_animato.py`, operation `reel_punti`), leggendo la `descrizione` di ogni account attivo (senza descrizione non lo propone): solo se l'articolo parla davvero di lui, nel dubbio nessuno. Si salva in `Articolo.ig_collaboratori_ai` (null = non ancora scelti); con i punti gia' scritti a mano si fa una chiamata a parte alla pubblicazione. Le parole chiave dei primi giorni sono state tolte (2/12/2026). Monitor ed elenco valgono solo per le categorie di `COLLAB_IG_CATEGORIE` (default "Cultura & Eventi" e "Sport"); i nomi scritti a mano nell'articolo valgono per tutte. Invitato finche' "Invita in automatico" e' acceso (default). Freno: a ogni post Instagram riuscito si registra un `InvitoCollaboratore` (admin "Inviti Instagram"); `pubblica_programmati` al massimo ogni 2 ore (o `python manage.py controlla_inviti_instagram`) legge l'esito da `/{media}/collaborators` (`invite_status`). Accettato: conteggio a zero. Rifiutato, o in attesa dopo `COLLAB_IG_ORE_ATTESA` ore (72): +1. Dal 7/12/2026 il conteggio non ferma piu' nessuno (`COLLAB_IG_MAX_SENZA_RISPOSTA`, default `0` = nessun freno; prima 3: in cinque giorni nessun invito accettato, fondazionecrcarpi gia' fermato e altri due a un passo). Con un numero maggiore di zero nel `.env` l'account si ferma da solo a quel numero di inviti di fila senza risposta (riga nelle note); riaccendendolo dall'admin il conteggio riparte da zero. Se Meta ha tolto i collaboratori dal post l'invito vale "non inviato" e non conta. Il riquadro "Inviti Instagram" dell'articolo mostra invitati, fermati ed esiti. Caricati il 2/12/2026: teatrocomunalecarpi, ac_carpi, museipalazzopio, bibliotecaloriacarpi, ilcastellodeiragazzi, terminal.terredargine, fondazionecrcarpi, cittadicarpi (senza descrizione: il Comune compare in quasi tutto, si invita solo a mano), s.g.lapatria, fondazionefossoli, chalet3.0inpiazzetta, chalet3.0_alparco, casavolontariatocarpi, comitatissimo_della_balorda, carpi_lab, coopernuoto_carpi, coopernuoto_agonismo, centro_polivalente_giliberti, daniel_bund, andreasaltini. L'invitato deve accettare dall'app; gli inviti via API a volte non arrivano come notifica. Se Meta rifiuta i collaboratori il post esce senza.
- Reel Instagram anche nel feed (`INSTAGRAM_REEL_SHARE_TO_FEED`, default `True`).
- Luogo dal comune dell'articolo su Reel e post con foto di Instagram e su post e Reel di Facebook (parametri `location_id` e `place`; se Meta rifiuta il luogo si riprova senza; le Storie non lo accettano): `home/luoghi_meta.py`. Prima il posto preciso (`LUOGHI`: teatro, stadio, Palazzo dei Pio, biblioteca, cinema, frazioni..., riconosciuto senza AI dal nome in `Articolo.luogo_nome` o dal titolo; non per le rubriche "Cosa fare oggi" ed Editoriale), poi il comune (`PLACE_IDS`; `CARPI_PLACE_ID` resta come alternativa per Carpi). Comune senza identificativo: nessun luogo. Gli identificativi si raccolgono a mano da instagram.com/explore/locations/<id>/ e si verificano su facebook.com/<id>. All'approvazione la condivisione attende fino a 20 secondi che la localizzazione abbia salvato il luogo.

Variabili ambiente:
- `SITE_URL`
- `INSTAGRAM_WEBHOOK_VERIFY_TOKEN`
- `INSTAGRAM_PAGE_ACCESS_TOKEN`
- `INSTAGRAM_AUTO_DM_ACCEPT_ANY_EMOJI`
- `INSTAGRAM_AUTO_DM_TEXT_TRIGGERS`
- `INSTAGRAM_AUTO_DM_STORY_FALLBACK_MINUTES` default `1440` (24 ore)
- `INSTAGRAM_AUTO_DM_REEL_FALLBACK_MINUTES` default `4320` (72 ore)
- `INSTAGRAM_WEBHOOK_HANDLE_SYNC` default `False`; usare `True` solo nei test/manual debug.

## DM automatici IG (`home/views_webhooks.py`, dal 23/11/2026)

- Parte solo con le parole di `INSTAGRAM_AUTO_DM_TEXT_TRIGGERS` (LINK, INFO, LEGGI) in un commento o in una risposta alla Storia. Emoji e reazioni non bastano piu' (`INSTAGRAM_AUTO_DM_ACCEPT_ANY_EMOJI`, default `False`). Meta non manda webhook per i "mi piace".
- L'articolo si trova dall'id del contenuto (`SocialPublicationLog.instagram_media_id(s)`, piattaforme `instagram`, `instagram_story`, `instagram_reel`), poi dalla prima riga della didascalia letta dalla Graph API (= titolo dell'articolo). Ripiego sull'ultimo Reel/Storia solo se Meta non manda l'id. La ricondivisione delle 7:50 conserva gli id dei contenuti precedenti.

## Diagnostica DM IG

Comandi utili:
- `python manage.py test_instagram_dm --fixture story_reaction`: parse fixture senza inviare DM.
- `python manage.py test_instagram_dm --fixture story_reply --handle-fixture`: gestisce fixture con invio DM mockato.
- `python manage.py test_instagram_dm --media-id <ig_media_id> --sender-id <ig_sender_id> --send`: invia davvero un DM di test.
- `python manage.py check_ig_dm_token`: controlla `/debug_token`, validità, scadenza e scope del token DM.
- `python manage.py check_ig_subscriptions`: legge `/{page-id}/subscribed_apps` e stampa i campi webhook sottoscritti.

Note operative:
- Il webhook risponde subito `200` e gestisce gli eventi in background, salvo `INSTAGRAM_WEBHOOK_HANDLE_SYNC=True`.
- Eventi duplicati Meta vengono deduplicati in cache per 24 ore.
- Il rate limit per utente dura 60 secondi ma viene liberato se l'invio DM fallisce.
- Trigger testuali sono matchati per parola intera: `LINK` matcha, `LINKEDIN` non matcha.

## Instagram Webhook Setup

1. App configurata su flusso Instagram API + Facebook Login, use case "Manage Pages" + Instagram Graph. Verificare che `instagram_manage_messages` e `pages_messaging` siano "Ready for testing".
2. Meta Developer dashboard -> app -> Webhooks -> Instagram: subscribe ai campi `messages`, `message_reactions`, `comments`.
3. Callback URL: `https://ombradelportico.it/webhooks/instagram/`.
4. Verify token: valore di `INSTAGRAM_WEBHOOK_VERIFY_TOKEN` in `.env`.
5. Sottoscrivere anche la Pagina Facebook collegata all'account IG: `POST /{page-id}/subscribed_apps?subscribed_fields=messages,message_reactions,messaging_postbacks&access_token=<page_token>`.
6. Permission da richiedere in App Review: `instagram_manage_messages`, `instagram_manage_comments`, `pages_messaging`, `pages_show_list`, `pages_read_engagement`.
7. Durante sviluppo aggiungere utenti come Tester / Instagram Tester in App Roles.
8. Token per inviare DM: Page Access Token dell'IG Business Account in `INSTAGRAM_PAGE_ACCESS_TOKEN`.

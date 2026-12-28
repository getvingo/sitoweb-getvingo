import os
import secrets
from datetime import timedelta

import click
from flask import Flask
from sqlalchemy.exc import IntegrityError, OperationalError
from werkzeug.middleware.proxy_fix import ProxyFix

from .models import db


def _chiave_segreta(app):
    if os.environ.get("DOVIN_SECRET_KEY"):
        return os.environ["DOVIN_SECRET_KEY"]
    percorso = os.path.join(app.instance_path, "secret_key")
    if not os.path.exists(percorso):
        with open(percorso, "w") as f:
            f.write(secrets.token_hex(32))
    with open(percorso) as f:
        return f.read().strip()


def _indirizzo_pubblico():
    """Indirizzo dei link nelle email e negli inviti. 15/12/2026: su Render RENDER_EXTERNAL_URL è getvingo.onrender.com,
    l'indirizzo tecnico: i link vanno sempre sull'indirizzo ufficiale (GETVINGO_SITO_URL, di base getvingo.com)."""
    base = os.environ.get("DOVIN_BASE_URL") or os.environ.get("RENDER_EXTERNAL_URL", "")
    if ".onrender.com" in base:
        base = (os.environ.get("GETVINGO_SITO_URL") or "https://getvingo.com").rstrip("/")
    return base


def create_app(config=None):
    # DOVIN_DATI: cartella di foto, archivio DDT e loghi fuori dal codice (su Google Cloud è lo
    # spazio Cloud Storage montato come cartella); senza, la cartella instance/ accanto al codice
    app = Flask(__name__, instance_relative_config=True, instance_path=os.environ.get("DOVIN_DATI") or None)
    # Dietro un tunnel/proxy HTTPS (Cloudflare, Nginx): usa schema e host pubblici per i link
    app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)
    os.makedirs(app.instance_path, exist_ok=True)
    # installazioni nate con il vecchio nome (MOVINTA): il database si chiamava movinta.db
    vecchio, nuovo = (os.path.join(app.instance_path, n) for n in ("movinta.db", "dovin.db"))
    if os.path.exists(vecchio) and not os.path.exists(nuovo):
        try:
            os.rename(vecchio, nuovo)
        except OSError:  # già rinominato da un altro processo in avvio
            pass
    database = os.environ.get("DOVIN_DATABASE_URL", "sqlite:///" + os.path.join(app.instance_path, "dovin.db"))
    # Postgres sempre con il driver psycopg 3 (indicato esplicitamente: non dipende dalla
    # versione di SQLAlchemy); accetta anche la forma postgres:// usata da molti hosting
    for prefisso in ("postgres://", "postgresql://"):
        if database.startswith(prefisso):
            database = "postgresql+psycopg://" + database[len(prefisso):]
    app.config.update(
        SQLALCHEMY_DATABASE_URI=database,
        # URL pubblico scritto negli adesivi NFC (es. https://portale.dovin.it)
        # su Render, finché non c'è il dominio definitivo, vale l'indirizzo assegnato da Render
        BASE_URL=_indirizzo_pubblico(),
        # demo: l'admin può eliminare anche auto con DDT (in produzione i DDT non si cancellano mai)
        DEMO=os.environ.get("DOVIN_DEMO") == "1",
        # indirizzo ufficiale per Google e per le anteprime dei link (canonical, sitemap)
        SITO_URL=(os.environ.get("GETVINGO_SITO_URL") or "https://getvingo.com").rstrip("/"),
        # chiave Google Maps (Map Tiles API e Places API): mappe realistiche e ricerca dei luoghi
        GOOGLE_MAPS_KEY=os.environ.get("GETVINGO_GOOGLE_MAPS_KEY", ""),
        CSRF_ATTIVO=True,
        MAX_CONTENT_LENGTH=40 * 1024 * 1024,  # fino a qualche foto di danni per invio
        # archivio PDF dei DDT su storage S3 compatibile (senza bucket: cartella instance/archivio-ddt)
        ARCHIVIO_S3_BUCKET=os.environ.get("DOVIN_S3_BUCKET", ""),
        ARCHIVIO_S3_ENDPOINT=os.environ.get("DOVIN_S3_ENDPOINT", ""),  # es. https://<account>.r2.cloudflarestorage.com
        ARCHIVIO_S3_REGIONE=os.environ.get("DOVIN_S3_REGIONE", ""),
        ARCHIVIO_S3_CHIAVE_ID=os.environ.get("DOVIN_S3_CHIAVE_ID", ""),
        ARCHIVIO_S3_SEGRETO=os.environ.get("DOVIN_S3_SEGRETO", ""),
    )
    # cookie della sessione: non leggibili da script, mai inviati da altri siti, solo HTTPS se online
    app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                      SESSION_COOKIE_SECURE=app.config["BASE_URL"].startswith("https://"),
                      PERMANENT_SESSION_LIFETIME=timedelta(days=30))
    if config:
        app.config.update(config)
    # 27/12/2026, scelta di Enrico: per ora la verifica in due passaggi della console è facoltativa. Per renderla
    # obbligatoria: GETVINGO_CONSOLE_2FA=1 su Render
    app.config.setdefault("CONSOLE_2FA_OBBLIGATORIA", os.environ.get("GETVINGO_CONSOLE_2FA") == "1")
    # nei test niente download dei loghi da internet
    app.config.setdefault("MARCHI_SCARICA", not app.config.get("TESTING"))
    if "SECRET_KEY" not in (config or {}):
        app.config["SECRET_KEY"] = _chiave_segreta(app)

    app.config.setdefault("FOTO_DIR", os.path.join(app.instance_path, "foto"))
    os.makedirs(app.config["FOTO_DIR"], exist_ok=True)
    app.config.setdefault("ARCHIVIO_DIR", os.path.join(app.instance_path, "archivio-ddt"))
    db.init_app(app)
    from . import migrazioni
    with app.app_context():
        if migrazioni.aggiorna_schema():
            app.logger.warning("Database aggiornato al portale multi-cliente (copia: *.prima-multi-cliente)")
        if "organizzazione" in db.inspect(db.engine).get_table_names():
            try:
                db.create_all()  # aggiunge le tabelle nuove (es. archivio DDT) ai database esistenti
            except OperationalError:  # creata nello stesso istante da un altro processo del server
                pass
            try:
                migrazioni.aggiungi_colonne()
            except OperationalError:
                pass
            try:
                migrazioni.aggiorna_ruoli()
            except OperationalError:
                pass
            try:  # 13/12/2026: numero progressivo dei dealer
                if migrazioni.numera_dealer():
                    db.session.commit()
            except OperationalError:
                db.session.rollback()
            try:  # 12/12/2026: nome e cognome divisi anche per gli account già creati
                if migrazioni.dividi_cognomi():
                    db.session.commit()
            except OperationalError:
                db.session.rollback()
            try:  # 08/12/2026: pacchetti Start/Pro/Max e ingressi compresi, una volta, anche senza aprire la console
                from .models import Piano
                from . import vendite
                if "piano" in db.inspect(db.engine).get_table_names() and Piano.query.first() is not None \
                        and vendite.aggiorna_pacchetti():
                    db.session.commit()
            except (OperationalError, IntegrityError):
                app.logger.exception("Aggiornamento dei pacchetti non riuscito")
                db.session.rollback()
            # 15/12/2026: a parte (prima un errore dell'aggiornamento qui sopra la faceva saltare senza traccia)
            try:
                if "piano" in db.inspect(db.engine).get_table_names() and vendite.pulisci_nomi_vecchi():
                    db.session.commit()
            except Exception:  # noqa: BLE001 — si riprova alla prima pagina della console (piattaforma.nomi_pacchetti)
                app.logger.exception("Nomi vecchi dei pacchetti non tolti all'avvio")
                db.session.rollback()
            try:  # 15/11/2026: impronta alle auto caricate prima, nell'ordine di caricamento
                from . import impronte
                impronte.assegna_mancanti()
            except (OperationalError, IntegrityError):  # un altro processo del server le ha appena assegnate
                db.session.rollback()
            try:  # 21/12/2026: NFC digitale, il codice adesivo ai veicoli in stock che non ce l'hanno
                from . import adesivi_digitali
                adesivi_digitali.assegna_mancanti()
            except (OperationalError, IntegrityError):
                db.session.rollback()
            try:  # 24/12/2026 sera: i veicoli importati prima riscritti con le regole nuove, una volta per dealer
                from . import fatturate
                fatturate.sistema_importati()
            except Exception:  # noqa: BLE001 — non deve fermare l'avvio: si riprova al prossimo
                app.logger.exception("Veicoli importati non sistemati all'avvio")
                db.session.rollback()


    from . import admin, archivio, auth, filtri, in_arrivo, piattaforma, routes
    app.register_blueprint(auth.bp)
    app.register_blueprint(routes.bp)
    app.register_blueprint(in_arrivo.bp)
    from . import abbinamento
    app.register_blueprint(abbinamento.bp)
    from . import inquadrato
    inquadrato.init_app(app)  # prima l'adesivo, poi le azioni
    app.jinja_env.globals["atteso_in_arrivo"] = in_arrivo.atteso
    app.register_blueprint(admin.bp)

    # pagine d'errore in italiano: chi non può aprire una pagina capisce perché e torna alla sua home
    from werkzeug.exceptions import Forbidden, NotFound
    from flask import render_template as _pagina

    def _errore(e, codice, titolo, spiegazione, predefinita):
        dettaglio = e.description if e.description and e.description != predefinita else ""
        return _pagina("errore.html", codice=codice, titolo=titolo, spiegazione=spiegazione,
                       dettaglio=dettaglio), codice

    @app.errorhandler(403)
    def _vietato(e):
        return _errore(e, 403, "Pagina non disponibile per il tuo account",
                       "Con l'account con cui sei entrato non puoi aprire questa pagina: per esempio un'auto che non è "
                       "da voi, un DDT che non vi riguarda o una pagina riservata alla concessionaria.",
                       Forbidden.description)

    @app.errorhandler(404)
    def _non_trovata(e):
        return _errore(e, 404, "Pagina non trovata",
                       "Il link non porta a nessuna pagina: forse l'auto o il DDT sono stati eliminati.",
                       NotFound.description)
    app.register_blueprint(piattaforma.bp)
    auth.init_app(app)
    from . import funzioni
    funzioni.init_app(app)  # dopo auth: serve g.utente
    from . import console
    console.init_app(app)
    piattaforma.init_app(app)  # l'account della console vede solo la console
    archivio.init_app(app)
    filtri.init_app(app)

    def _nuovo_cliente(azienda, admin_email, admin_password):
        from . import servizi
        try:
            org = servizi.crea_organizzazione(azienda, admin_email, admin_password)
        except servizi.Vietato as e:
            raise click.ClickException(str(e))
        click.echo(f"Cliente “{org.nome}” creato (n. {org.id}). Accesso: {admin_email}")

    # le variabili GETVINGO_* permettono il primo avvio senza domande (job su Google Cloud)
    @app.cli.command("init-db")
    @click.option("--admin-email", prompt=True, envvar="GETVINGO_ADMIN_EMAIL")
    @click.option("--admin-password", prompt=True, hide_input=True, confirmation_prompt=True,
                  envvar="GETVINGO_ADMIN_PASSWORD")
    @click.option("--azienda", prompt="Ragione sociale concessionaria", envvar="GETVINGO_AZIENDA")
    def init_db(admin_email, admin_password, azienda):
        """Crea le tabelle e il primo cliente con il suo amministratore."""
        db.create_all()
        _nuovo_cliente(azienda, admin_email, admin_password)

    @app.cli.command("primo-avvio")
    def primo_avvio():
        """Prima di ogni avvio online: crea le tabelle mancanti e, solo se il portale è vuoto,
        il primo cliente da GETVINGO_AZIENDA / GETVINGO_ADMIN_EMAIL / GETVINGO_ADMIN_PASSWORD."""
        from .models import Organizzazione
        db.create_all()
        if Organizzazione.query.execution_options(tutte_le_organizzazioni=True).first():
            from . import migrazioni
            creati = migrazioni.assicura_vettori_propri()
            click.echo(f"Portale già inizializzato.{' Vettori della concessionaria creati: ' + str(creati) if creati else ''}")
            return
        dati = [os.environ.get(k, "") for k in ("GETVINGO_AZIENDA", "GETVINGO_ADMIN_EMAIL",
                                                 "GETVINGO_ADMIN_PASSWORD")]
        if not all(dati):
            raise click.ClickException("Portale vuoto: imposta GETVINGO_AZIENDA, GETVINGO_ADMIN_EMAIL "
                                       "e GETVINGO_ADMIN_PASSWORD per creare il primo cliente.")
        _nuovo_cliente(*dati)

    @app.cli.command("nuovo-cliente")
    @click.option("--azienda", prompt="Ragione sociale concessionaria")
    @click.option("--admin-email", prompt="Email dell'amministratore")
    @click.option("--admin-password", prompt="Password", hide_input=True, confirmation_prompt=True)
    def nuovo_cliente(azienda, admin_email, admin_password):
        """Aggiunge una concessionaria al portale: dati separati da tutte le altre."""
        _nuovo_cliente(azienda, admin_email, admin_password)

    @app.cli.command("account-console")
    @click.option("--email", prompt="Email del gestore (deve essere in GETVINGO_GESTORI)")
    @click.option("--password", prompt="Password (almeno 10 caratteri)", hide_input=True, confirmation_prompt=True)
    def account_console(email, password):
        """Crea l'account dedicato della console Getvingo (02/12/2026): vede solo la console."""
        from flask import g as _g
        from . import console
        from .auth import gestore
        from .models import Utente
        email = email.strip().lower()
        if not gestore(Utente(email=email, attivo=True)):
            raise click.ClickException("Prima aggiungi l'email a GETVINGO_GESTORI (Render → Environment).")
        if len(password) < 10:
            raise click.ClickException("La password deve avere almeno 10 caratteri.")
        if console._tutte(Utente.query.filter_by(email=email)).first():
            raise click.ClickException("Esiste già un account con questa email.")
        org = console.piattaforma_org()
        _g.org_id = org.id
        u = Utente(org_id=org.id, nome="Getvingo", email=email, ruolo="admin")
        u.imposta_password(password)
        db.session.add(u)
        db.session.commit()
        click.echo(f"Account della console creato: {email}. Entra da /login: vedrai solo la console Getvingo.")

    @app.cli.command("backup")
    @click.option("--cartella", default=None, help="Dove salvare (predefinito: instance/backup)")
    @click.option("--tieni", default=14, help="Quante copie conservare")
    def backup_cmd(cartella, tieni):
        """Copia di sicurezza di database e foto (da lanciare ogni giorno)."""
        from . import backup
        click.echo("Backup salvato: " + backup.esegui(cartella or os.path.join(app.instance_path, "backup"), tieni))

    @app.cli.command("svuota-stock")
    @click.option("--org", "org_id", type=int, default=None, help="Numero della concessionaria (senza: elenco)")
    @click.option("--copia", default=None, help="File JSON della copia di sicurezza (predefinito: instance/)")
    @click.option("--conferma", is_flag=True, help="Cancella davvero (senza: mostra solo cosa sparirebbe)")
    def svuota_cmd(org_id, copia, conferma):
        """Toglie auto, DDT e adesivi di una concessionaria per ripartire con un test (vedi getvingo/svuota.py)."""
        from . import svuota
        from .models import Organizzazione
        if org_id is None:
            for o in Organizzazione.query.order_by(Organizzazione.id):
                click.echo(f"{o.id}\t{o.sigla or '-'}\t{o.nome}")
            return
        org = db.session.get(Organizzazione, org_id)
        if org is None:
            raise click.ClickException(f"Nessuna organizzazione n. {org_id}")
        click.echo(f"{org.nome} ({org.sigla}): " + ", ".join(f"{k} {n}" for k, n in svuota.conta(org_id).items()))
        if not conferma:
            click.echo("Niente cancellato: aggiungi --conferma per svuotare.")
            return
        from datetime import datetime as _dt
        percorso = copia or os.path.join(app.instance_path, _dt.now().strftime(f"svuota-org{org_id}-%Y%m%d-%H%M%S.json"))
        click.echo("Copia di sicurezza: " + svuota.esporta(org_id, percorso))
        tolte = svuota.svuota(org_id)
        click.echo("Tolte: " + ", ".join(f"{k} {n}" for k, n in tolte.items()))

    @app.cli.command("archivia-ddt")
    def archivia_ddt_cmd():
        """Archivia i PDF dei DDT non ancora in archivio (recupero dopo un invio non riuscito)."""
        from . import archivio
        nuovi, dove = archivio.archivia_tutti()
        click.echo(f"DDT archiviati: {nuovi} ({dove})")

    @app.cli.command("aggiorna-loghi")
    def aggiorna_loghi_cmd():
        """Riscarica i loghi delle marche presenti (versione più recente disponibile)."""
        from . import marchi
        from .models import Veicolo
        marche = sorted({v.marca for v in Veicolo.query.execution_options(tutte_le_organizzazioni=True) if v.marca})
        for m in marche:
            click.echo(f"{m}: {'ok' if marchi.assicura(m, forza=True) else 'non trovato (restano le iniziali)'}")

    @app.cli.command("demo")
    def demo_cmd():
        """Database di prova con utenti, sedi, auto e DDT (password: demo). Cancella il db!"""
        from . import demo
        demo.carica()
        click.echo("Demo pronta. Accessi (password: demo): admin@demo.it, ufficio@demo.it, "
                   "autista@demo.it, venditore@demo.it, preparatore@demo.it, responsabile@demo.it, carrozzeria@demo.it, officina@demo.it")

    return app

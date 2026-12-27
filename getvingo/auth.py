import hashlib
import os
import secrets
import time
from datetime import timedelta
from functools import wraps
from urllib.parse import urlsplit

from flask import (Blueprint, Response, abort, current_app, flash, g, redirect, render_template,
                   request, send_from_directory, session, url_for)

from . import accessi, posta, totp
from .models import SessioneChiusa, Utente, adesso, assistenza_aperta, db

bp = Blueprint("auth", __name__)

# Tentativi di accesso falliti per email e per indirizzo: dopo MAX_TENTATIVI in
# FINESTRA secondi l'accesso si blocca per quel tempo (contro chi prova password a raffica).
MAX_TENTATIVI, FINESTRA = 8, 15 * 60
_falliti = {}


def _bloccato(*chiavi):
    ora = time.time()
    for k in chiavi:
        _falliti[k] = [t for t in _falliti.get(k, []) if ora - t < FINESTRA]
    return any(len(_falliti[k]) >= MAX_TENTATIVI for k in chiavi)


def _fallito(*chiavi):
    for k in chiavi:
        _falliti.setdefault(k, []).append(time.time())


def percorso_interno(dest):
    """`dest` se è una pagina del portale, altrimenti "": mai rimandi verso altri siti. I browser tolgono tabulazioni e
    a capo dagli indirizzi e leggono \\ come /, quindi "/<tab>/sito" porterebbe fuori."""
    dest = dest or ""
    if not dest.startswith("/") or dest.startswith("//") or "\\" in dest or any(ord(c) < 32 for c in dest):
        return ""
    try:
        parti = urlsplit(dest)
    except ValueError:
        return ""
    return "" if parti.scheme or parti.netloc else dest


def _email_gestori():
    elenco = current_app.config.get("GESTORI")
    if elenco is None:
        elenco = os.environ.get("GETVINGO_GESTORI", "")
    return {e.strip().lower() for e in elenco.split(",") if e.strip()}


def email_riservata(email):
    """Email dei gestori Getvingo: apre la console, quindi nessun dealer può darla a un suo account."""
    return (email or "").strip().lower() in _email_gestori()


def gestore(utente):
    """Gestore della piattaforma Getvingo (crea e sospende le concessionarie): email elencate in
    GETVINGO_GESTORI, separate da virgola. Si decide da Render, non dal portale."""
    emails = _email_gestori()
    if not (utente and utente.attivo) or getattr(utente, "eliminato", False):
        return False
    if utente.email.lower() in emails:
        return True
    # 03/12/2026 sera: anche i collaboratori creati dalla console (Impostazioni → Team Getvingo)
    org = utente.organizzazione if utente.org_id else None
    return bool(utente.mansione_console and org is not None and org.piattaforma)


def _impronta_sessione(sid):
    return hashlib.sha256(sid.encode()).hexdigest()


def nuova_sessione(**dati):
    """Cambia l'utente della sessione aperta tenendone il codice: "Esci" chiude anche le copie fatte prima."""
    sid = session.get("sid")
    session.clear()
    session.permanent = True
    session.update(sid=sid or secrets.token_urlsafe(18), **dati)


_impronta_finta = []


def _consuma_tempo(password):
    """Email sconosciuta: si fa lo stesso lavoro di una password sbagliata, così il tempo non dice se è registrata."""
    if not _impronta_finta:
        finto = Utente()
        finto.imposta_password(secrets.token_urlsafe(24))
        _impronta_finta.append(finto.password_hash)
    Utente(password_hash=_impronta_finta[0]).verifica_password(password)


def _entra(u):
    """Apre la sessione: la sessione ricorda l'impronta della password, così cambiandola
    si scollegano gli altri dispositivi."""
    session.clear()
    session.permanent = True
    session["sid"] = secrets.token_urlsafe(18)
    session["uid"] = u.id
    session["ph"] = u.password_hash[-16:]
    u.ultimo_accesso_at = adesso()
    db.session.commit()


def utenza_di_prova_in_demo(u):
    """23/12/2026: utenza di prova di una mansione dentro una demo di Getvingo (versione attuale o Beta)."""
    return bool(u is not None and u.email.endswith("@prova.getvingo.invalid") and u.organizzazione is not None
                and u.organizzazione.demo_getvingo and not u.organizzazione.demo_scade)


def init_app(app):
    @app.before_request
    def carica_utente():
        uid = session.get("uid")
        if uid and session.get("sid"):
            if db.session.get(SessioneChiusa, _impronta_sessione(session["sid"])) is not None:
                session.clear()
                uid = None
        elif uid:  # sessioni aperte prima di questa versione
            session["sid"] = secrets.token_urlsafe(18)
        g.org_id = None  # l'utente si cerca tra tutte le organizzazioni
        g.utente = Utente.query.filter_by(id=uid, attivo=True).first() if uid else None
        g.gestore_originale = None
        g.admin_originale = None
        if session.get("vedi_admin"):
            # 22/11/2026: l'amministratore guarda il portale come un utente di prova (Gestione → Vedi come…)
            orig = Utente.query.filter_by(id=session["vedi_admin"], attivo=True).first()
            if (orig is None or orig.ruolo != "admin" or session.get("vedi_admin_ph") != orig.password_hash[-16:]
                    or g.utente is None or not g.utente.email.endswith("@prova.getvingo.invalid")
                    or g.utente.org_id != orig.org_id):
                session.clear()
                g.utente = None
            else:
                g.admin_originale = orig
        if session.get("gestore_uid"):
            # il gestore è entrato in una concessionaria come "Supporto Getvingo": vale finché resta gestore
            orig = Utente.query.filter_by(id=session["gestore_uid"], attivo=True).first()
            # 23/12/2026: nelle demo di Getvingo anche con l'utenza di prova di una mansione (console → Demo)
            if orig is None or not gestore(orig) or session.get("gestore_ph") != orig.password_hash[-16:] \
                    or g.utente is None or not (g.utente.supporto or utenza_di_prova_in_demo(g.utente)):
                session.clear()
                g.utente = None
            elif not assistenza_aperta(g.utente.organizzazione):
                # il cliente ha tolto il consenso: il gestore torna subito al suo account
                nuova_sessione(uid=orig.id, ph=orig.password_hash[-16:])
                flash(f"{g.utente.organizzazione.nome} ha tolto il consenso all'assistenza: sei tornato al tuo account.",
                      "errore")
                g.utente = orig
            else:
                g.gestore_originale = orig
        elif g.utente is not None and g.utente.supporto:  # il supporto si usa solo dal Pannello Getvingo
            session.clear()
            g.utente = None
        if g.utente is not None and not g.utente.organizzazione.attiva and g.gestore_originale is None:
            g.utente = None
        if g.utente is not None and g.gestore_originale is None:
            ph = session.get("ph")
            if ph is None:  # sessioni aperte prima di questa versione: si adottano senza scollegarle
                session["ph"] = g.utente.password_hash[-16:]
            elif ph != g.utente.password_hash[-16:]:  # password cambiata altrove: questa sessione non vale più
                session.clear()
                g.utente = None
        # da qui in poi ogni lettura dal database vede solo i dati di questa organizzazione
        g.org_id = g.utente.org_id if g.utente else None

    @app.before_request
    def verifica_csrf():
        if request.method == "POST" and current_app.config["CSRF_ATTIVO"]:
            inviato = request.form.get("csrf") or request.headers.get("X-CSRF")
            if not session.get("csrf") or inviato != session.get("csrf"):
                if request.path.startswith("/api/"):
                    return {"errore": "Pagina scaduta: ricaricala e riprova."}, 400
                # niente pagina di errore: si torna dov'eri con un avviso chiaro
                flash("La pagina era scaduta: riprova adesso.", "errore")
                return redirect(request.referrer or url_for("main.home"))

    def csrf_token():
        if "csrf" not in session:
            session["csrf"] = secrets.token_hex(16)
        return session["csrf"]

    # funzione globale (non variabile di contesto): così è visibile anche dentro le macro importate
    app.jinja_env.globals["csrf_token"] = csrf_token
    app.jinja_env.globals["gestore"] = lambda: gestore(g.get("utente"))
    # il gestore sta operando dentro una concessionaria (barra "Torna al Pannello Getvingo")
    app.jinja_env.globals["gestore_dentro"] = lambda: g.get("gestore_originale")
    app.jinja_env.globals["admin_originale"] = lambda: g.get("admin_originale")

    @app.after_request
    def intestazioni_sicurezza(risposta):
        risposta.headers.setdefault("X-Content-Type-Options", "nosniff")
        risposta.headers.setdefault("X-Frame-Options", "DENY")
        risposta.headers.setdefault("Referrer-Policy", "same-origin")
        # 14/12/2026, rifacimento fase 8: regole del browser che non toccano script e mappe (quelli inline restano)
        # ma chiudono plugin, <base> estranei, inclusione in altri siti e moduli verso altri indirizzi
        risposta.headers.setdefault("Content-Security-Policy",
                                    "object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'")
        risposta.headers.setdefault("Permissions-Policy",
                                    "camera=(self), microphone=(self), geolocation=(self), payment=(), usb=()")
        if request.is_secure or request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip() == "https":
            risposta.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        # le pagine non restano in memoria: tornando indietro si ricaricano con i dati aggiornati
        # (es. "Nuova auto" non deve riproporre un adesivo appena abbinato)
        # 12/12/2026: anche i PDF e i dati (prima solo le pagine): cambiando chi ritira, l'anteprima mostrava
        # ancora il PDF di prima, rimasto nella memoria del browser
        if risposta.mimetype == "text/html" or (request.endpoint != "static" and risposta.mimetype in (
                "application/pdf", "application/json", "text/csv")):
            risposta.headers.setdefault("Cache-Control", "no-store")
        # 24/12/2026 sera ("perché il sito è così lento?"): CSS e JS hanno la versione nell'indirizzo (?v=, cambia a
        # ogni pubblicazione), quindi il browser li tiene per un anno invece di richiederli a ogni pagina
        if request.endpoint == "static" and request.args.get("v") and risposta.status_code == 200:
            risposta.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        # Google indicizza solo la pagina d'ingresso e la privacy, mai le pagine interne o i link personali
        pubblica = request.endpoint in PAGINE_PUBBLICHE and g.get("utente") is None and request.method in ("GET", "HEAD")
        if not pubblica and request.endpoint not in ("static", "auth.robots", "auth.sitemap", "auth.favicon"):
            risposta.headers.setdefault("X-Robots-Tag", "noindex, nofollow")
        return risposta


# pagine che Google può mostrare nei risultati; tutte le altre hanno "noindex"
PAGINE_PUBBLICHE = {"auth.login", "auth.privacy", "main.home"}


def login_richiesto(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if g.utente is None:
            if request.path == "/":  # getvingo.com: la pagina d'ingresso, senza rimandi (è quella che vede Google)
                return render_template("login.html")
            return redirect(url_for("auth.login", next=request.full_path))
        return view(*args, **kwargs)
    return wrapper


def ruolo_richiesto(*ruoli):
    def decoratore(view):
        @wraps(view)
        @login_richiesto
        def wrapper(*args, **kwargs):
            if g.utente.ruolo not in ruoli:
                abort(403)
            return view(*args, **kwargs)
        return wrapper
    return decoratore


@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form["email"].strip().lower()
        chiavi = ("email:" + email, "ip:" + (request.remote_addr or ""))
        if _bloccato(*chiavi):
            flash("Troppi tentativi sbagliati: riprova tra 15 minuti.", "errore")
            return render_template("login.html"), 429
        u = Utente.query.filter_by(email=email, attivo=True, supporto=False).first()
        giusta = u.verifica_password(request.form["password"]) if u else _consuma_tempo(request.form["password"])
        if giusta and not u.organizzazione.attiva:
            flash("L'accesso della tua azienda a Getvingo è sospeso: contatta Getvingo.", "errore")
            return render_template("login.html")
        if giusta:
            dest = percorso_interno(request.args.get("next"))
            if u.totp_attivo and u.totp_segreto:
                # 02/12/2026: verifica in due passaggi, la sessione si apre solo dopo il codice
                session.clear()
                session.update(attesa_2fa=u.id, attesa_2fa_ph=u.password_hash[-16:], attesa_2fa_at=time.time(),
                               attesa_2fa_dest=dest)
                return redirect(url_for("auth.codice"))
            _entra(u)
            return redirect(dest or url_for("main.home"))
        _fallito(*chiavi)
        flash("Email o password errati.", "errore")
    return render_template("login.html")


@bp.route("/login/codice", methods=["GET", "POST"])
def codice():
    """Secondo passaggio dell'accesso: il codice a 6 cifre dell'app di autenticazione (valido 5 minuti)."""
    uid = session.get("attesa_2fa")
    u = Utente.query.filter_by(id=uid, attivo=True).first() if uid else None
    if (u is None or session.get("attesa_2fa_ph") != u.password_hash[-16:]
            or time.time() - session.get("attesa_2fa_at", 0) > 300):
        session.clear()
        flash("Accesso scaduto: inserisci di nuovo email e password.", "errore")
        return redirect(url_for("auth.login"))
    if request.method == "POST":
        chiave = "2fa:" + str(u.id)
        if _bloccato(chiave):
            flash("Troppi codici sbagliati: riprova tra 15 minuti.", "errore")
            return render_template("login_codice.html"), 429
        if totp.verifica(u.totp_segreto, request.form.get("codice")):
            dest = percorso_interno(session.get("attesa_2fa_dest"))
            _entra(u)
            return redirect(dest or url_for("main.home"))
        _fallito(chiave)
        flash("Codice non corretto: controlla l'app e riprova.", "errore")
    return render_template("login_codice.html")


@bp.route("/password", methods=["GET", "POST"])
@login_richiesto
def cambia_password():
    if g.utente.supporto:
        flash("Stai operando come Supporto Getvingo: la tua password si cambia dopo essere tornato al Pannello.", "errore")
        return redirect(url_for("main.home"))
    if request.method == "POST":
        nuova = request.form.get("nuova", "")
        if not g.utente.verifica_password(request.form.get("attuale", "")):
            flash("La password attuale non è corretta.", "errore")
        elif accessi.controlla_password(nuova, request.form.get("conferma"), g.utente.email, g.utente.nome):
            flash(accessi.controlla_password(nuova, request.form.get("conferma"), g.utente.email, g.utente.nome), "errore")
        else:
            g.utente.imposta_password(nuova)
            g.utente.invito_in_attesa = False
            db.session.commit()
            session["ph"] = g.utente.password_hash[-16:]  # resta collegato solo questo dispositivo
            accessi.avvisa_password_cambiata(g.utente)
            flash("Password cambiata. Gli altri dispositivi collegati con questo account sono stati scollegati.", "ok")
            return redirect(url_for("main.home"))
    return render_template("password.html")


@bp.route("/password-dimenticata", methods=["GET", "POST"])
def password_dimenticata():
    """Chiede l'email e manda il link per sceglierne una nuova. La risposta è sempre la stessa,
    così nessuno può scoprire quali email sono registrate."""
    attiva = posta.configurata()
    if request.method == "POST" and attiva:
        email = request.form.get("email", "").strip().lower()
        chiavi = ("recupero:" + email, "recupero-ip:" + (request.remote_addr or ""))
        if _bloccato(*chiavi):
            flash("Troppe richieste: riprova tra 15 minuti.", "errore")
            return render_template("password_dimenticata.html", attiva=attiva), 429
        _fallito(*chiavi)  # ogni richiesta conta: massimo 8 email ogni 15 minuti
        u = Utente.query.filter_by(email=email, attivo=True, supporto=False).first()
        if u and u.organizzazione.attiva:
            try:
                accessi.invia_recupero(u)
            except posta.ErrorePosta:
                flash("In questo momento non riusciamo a mandare l'email: riprova tra qualche minuto.", "errore")
                return render_template("password_dimenticata.html", attiva=attiva)
        return render_template("password_dimenticata.html", attiva=attiva, inviata=email)
    return render_template("password_dimenticata.html", attiva=attiva)


MAX_RICHIESTE_DEMO = 5   # per indirizzo, nella FINESTRA di 15 minuti


@bp.route("/richiedi-demo", methods=["GET", "POST"])
def richiedi_demo():
    """14/12/2026, rifacimento fase 1 (scelta dell'utente: i dealer nuovi entrano con demo e attivazione da Getvingo,
    niente iscrizione da soli). Dalla pagina di accesso "Non hai un account? Richiedi una demo": la richiesta diventa una
    trattativa "Da contattare" in Proposte della console, con il prossimo passo a oggi; ai gestori arriva un'email se la
    posta è attiva. Campo trappola "sito" contro i programmi automatici; al massimo 5 richieste ogni 15 minuti per indirizzo."""
    from .models import Prospect
    dati = {k: (request.form.get(k) or "").strip() for k in
            ("concessionaria", "nome", "email", "telefono", "comune", "veicoli", "messaggio")}
    if request.method == "POST":
        if request.form.get("sito"):          # trappola: un umano non lo vede né lo compila
            return render_template("richiedi_demo.html", inviata=True, dati={})
        chiave = "demo-ip:" + (request.remote_addr or "")
        _falliti[chiave] = [t for t in _falliti.get(chiave, []) if time.time() - t < FINESTRA]
        if len(_falliti[chiave]) >= MAX_RICHIESTE_DEMO:
            flash("Troppe richieste: riprova tra 15 minuti.", "errore")
            return render_template("richiedi_demo.html", dati=dati), 429
        errori = []
        if len(dati["concessionaria"]) < 2:
            errori.append("il nome della concessionaria")
        if len(dati["nome"]) < 2:
            errori.append("nome e cognome")
        if "@" not in dati["email"] or "." not in dati["email"].split("@")[-1]:
            errori.append("un'email valida")
        if not request.form.get("consenso"):
            errori.append("il consenso a essere ricontattati")
        veicoli = int(dati["veicoli"]) if dati["veicoli"].isdigit() and 0 < int(dati["veicoli"]) < 100000 else None
        if errori:
            flash("Manca " + ", ".join(errori) + ".", "errore")
            return render_template("richiedi_demo.html", dati=dati), 400
        _falliti[chiave].append(time.time())
        oggi = adesso()
        contatto = " · ".join(x for x in (dati["nome"][:80], dati["email"][:120], dati["telefono"][:40]) if x)
        p = Prospect(nome=dati["concessionaria"][:200], comune=dati["comune"][:120], auto_stimate=veicoli,
                     contatto=contatto[:200], fase="da_contattare",
                     prossimo_passo="Ricontattare: demo richiesta dalla pagina di accesso", prossimo_il=oggi.date(),
                     note=(Prospect.NOTA_DAL_SITO + " il " + oggi.strftime("%d/%m/%Y alle %H:%M")
                           + ".\nConsenso a essere ricontattati: sì."
                           + ("\n\n" + dati["messaggio"][:2000] if dati["messaggio"] else "")))
        db.session.add(p)
        db.session.commit()
        elenco = current_app.config.get("GESTORI")
        if elenco is None:
            elenco = os.environ.get("GETVINGO_GESTORI", "")
        if posta.configurata():
            for email in sorted({e.strip().lower() for e in elenco.split(",") if e.strip()}):
                try:
                    posta.invia(email, "Nuova richiesta di demo: " + p.nome, "richiesta_demo", in_sottofondo=True,
                                p=p, dati=dati, link=url_for("piattaforma.vendita", pid=p.id, _external=True))
                except posta.ErrorePosta:
                    current_app.logger.warning("Richiesta di demo %s: email ai gestori non partita", p.id)
        return render_template("richiedi_demo.html", inviata=True, dati={})
    return render_template("richiedi_demo.html", dati=dati)


@bp.route("/imposta-password/<token>", methods=["GET", "POST"])
def imposta_password(token):
    """Pagina aperta dal link dell'email (invito o recupero): si sceglie la password e si entra."""
    u, scopo = accessi.leggi_link(token)
    if u is None:
        return render_template("imposta_password.html", errore=scopo), 410
    if request.method == "POST":
        nuova = request.form.get("nuova", "")
        problema = accessi.controlla_password(nuova, request.form.get("conferma"), u.email, u.nome)
        if problema:
            flash(problema, "errore")
        else:
            primo = u.invito_in_attesa
            u.imposta_password(nuova)
            u.invito_in_attesa = False
            db.session.commit()
            _falliti.pop("email:" + u.email, None)  # sblocca chi si era bloccato provando la vecchia
            if not primo:
                accessi.avvisa_password_cambiata(u)
            _entra(u)
            flash(f"Benvenuto in Getvingo, {u.nome}." if primo else "Password impostata: sei dentro.", "ok")
            return redirect(url_for("main.home"))
    return render_template("imposta_password.html", u=u, scopo=scopo)



@bp.route("/invito", methods=["POST"])
def invito_incolla():
    """22/12/2026: nella pagina di accesso "Hai un link d'invito?": si incolla il link (o il solo codice) e si va avanti."""
    codice = accessi.codice_da_testo(request.form.get("link"))
    if not codice:
        flash("Incolla il link d'invito intero che ti ha mandato l'amministratore.", "errore")
        return redirect(url_for("auth.login", invito=1))
    return redirect(url_for("auth.invito", codice=codice))


@bp.route("/invito/<codice>", methods=["GET", "POST"])
def invito(codice):
    """22/12/2026, richiesta di Enrico: primo accesso con il link d'invito dell'amministratore. Il ruolo e l'azienda
    li ha già scelti lui; qui si scrivono nome, cognome ed email, si sceglie la password e si entra. Poi si accede
    sempre con quelle credenziali. Limite: 8 tentativi ogni 15 minuti per indirizzo."""
    from . import funzioni
    inv, errore = accessi.leggi_invito(codice)
    if inv is None:
        return render_template("invito.html", errore=errore), 410
    org = inv.organizzazione
    dati = {k: (request.form.get(k) or "").strip() for k in ("nome", "cognome", "email")}
    if request.method == "POST":
        chiave_ip = "invito-ip:" + (request.remote_addr or "")
        if _bloccato(chiave_ip):
            flash("Troppi tentativi: riprova tra 15 minuti.", "errore")
            return render_template("invito.html", inv=inv, org=org, dati=dati), 429
        _fallito(chiave_ip)
        email = dati["email"].lower()
        nuova = request.form.get("nuova", "")
        problema = None
        if not (dati["nome"] and dati["cognome"] and email):
            problema = "Scrivi nome, cognome ed email."
        elif "@" not in email or "." not in email.rsplit("@", 1)[-1] or len(email) > 200:
            problema = "L'email non sembra giusta: controllala."
        elif email_riservata(email) or Utente.query.execution_options(tutte_le_organizzazioni=True) \
                .filter_by(email=email).first():
            problema = "Questa email ha già un account Getvingo: accedi con quella, o usa un'altra email."
        elif accessi.controlla_password(nuova, request.form.get("conferma"), email,
                                        f"{dati['nome']} {dati['cognome']}"):
            problema = accessi.controlla_password(nuova, request.form.get("conferma"), email,
                                                  f"{dati['nome']} {dati['cognome']}")
        else:
            g.org_id = org.id  # i controlli sui posti guardano gli account di questa azienda
            if funzioni.base_di(inv.ruolo, org) is None:
                problema = "Il ruolo di questo invito non esiste più: chiedi un nuovo link all'amministratore."
            else:
                problema = funzioni.controlla_posti(org, inv.ruolo)
            g.org_id = None
        if problema:
            flash(problema, "errore")
            return render_template("invito.html", inv=inv, org=org, dati=dati)
        u = Utente(org_id=org.id, email=email, ruolo=funzioni.base_di(inv.ruolo, org), sede_id=inv.sede_id)
        u.imposta_nome(dati["nome"], dati["cognome"])
        funzioni.applica_tipologia(u, inv.ruolo, org)
        u.imposta_password(nuova)
        db.session.add(u)
        db.session.flush()
        inv.usato_at, inv.utente_id = adesso(), u.id
        db.session.commit()
        _falliti.pop(chiave_ip, None)
        _entra(u)
        flash(f"Benvenuto in Getvingo, {u.nome_proprio or u.nome}. Da ora entri con la tua email e questa password.", "ok")
        return redirect(url_for("main.home"))
    return render_template("invito.html", inv=inv, org=org, dati=dati)

@bp.route("/robots.txt")
def robots():
    sito = current_app.config["SITO_URL"]
    if request.host != sito.split("://", 1)[-1]:
        # indirizzi tecnici (es. getvingo.onrender.com): Google non deve indicizzarli, vale solo getvingo.com
        return Response("User-agent: *\nDisallow: /\n", mimetype="text/plain")
    return Response("User-agent: *\nAllow: /$\nAllow: /privacy\nAllow: /static/\nDisallow: /\n\n"
                    f"Sitemap: {sito}/sitemap.xml\n", mimetype="text/plain")


@bp.route("/.well-known/apple-app-site-association")
@bp.route("/apple-app-site-association")
def apple_app_site_association():
    """09/12/2026: link universali dell'app iPhone (app-iphone/): un adesivo toccato con l'app installata apre
    l'app invece di Safari. Spento finché su Render non c'è GETVINGO_APPLE_TEAM_ID (Team ID dell'account Apple
    Developer a pagamento: con l'account gratuito i link universali non si possono attivare)."""
    import json
    import os
    team = (os.environ.get("GETVINGO_APPLE_TEAM_ID") or "").strip()
    if not team:
        abort(404)
    app_id = f"{team}.{os.environ.get('GETVINGO_APPLE_BUNDLE_ID') or 'com.getvingo.app'}"
    dati = {"applinks": {"details": [{"appIDs": [app_id], "components": [{"/": "/t"}, {"/": "/t/*"}]}]}}
    return Response(json.dumps(dati), mimetype="application/json")


@bp.route("/sitemap.xml")
def sitemap():
    sito = current_app.config["SITO_URL"]
    voci = "".join(f"<url><loc>{sito}{p}</loc></url>" for p in ("/", "/privacy"))
    return Response('<?xml version="1.0" encoding="UTF-8"?>'
                    f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{voci}</urlset>',
                    mimetype="application/xml")


@bp.route("/favicon.ico")
def favicon():
    return send_from_directory(current_app.static_folder, "icone/favicon.ico", max_age=7 * 86400)


@bp.route("/privacy")
def privacy():
    return render_template("privacy.html")


@bp.route("/logout", methods=["POST"])
def logout():
    if session.get("sid"):
        scadute = adesso() - current_app.config["PERMANENT_SESSION_LIFETIME"] - timedelta(days=1)
        SessioneChiusa.query.filter(SessioneChiusa.at < scadute).delete(synchronize_session=False)
        db.session.merge(SessioneChiusa(impronta=_impronta_sessione(session["sid"]), at=adesso()))
        db.session.commit()
    session.clear()
    return redirect(url_for("auth.login"))

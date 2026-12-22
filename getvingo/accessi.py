"""Link personali per scegliere la password: invito (utente nuovo) e recupero (password dimenticata).

Il link contiene l'utente e un pezzo dell'impronta della sua password attuale, firmati con la chiave
segreta del portale: scade da solo (invito 7 giorni, recupero 1 ora) e vale una volta sola, perché
appena la password cambia l'impronta non corrisponde più. Nel database non si salva nulla.
"""
import secrets

from flask import current_app, url_for
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from . import posta
from .models import Utente, db

DURATA = {"invito": 7 * 24 * 3600, "recupero": 3600}


def _firmatario():
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="getvingo-password")


def _impronta(utente):
    return utente.password_hash[-16:]


def password_provvisoria():
    """Password casuale mai comunicata a nessuno: l'utente sceglie la sua dal link d'invito."""
    return secrets.token_urlsafe(24)


def crea_link(utente, scopo):
    token = _firmatario().dumps({"u": utente.id, "h": _impronta(utente), "s": scopo})
    percorso = url_for("auth.imposta_password", token=token)
    # mai l'indirizzo della richiesta (un Host falso porterebbe il link altrove): quello pubblico del portale
    base = (current_app.config.get("BASE_URL") or "").rstrip("/")
    return base + percorso if base else url_for("auth.imposta_password", token=token, _external=True)


def leggi_link(token):
    """(utente, scopo) se il link è valido; altrimenti (None, motivo da mostrare)."""
    try:
        dati = _firmatario().loads(token, max_age=max(DURATA.values()))
    except SignatureExpired:
        return None, "Il link è scaduto."
    except BadSignature:
        return None, "Il link non è valido."
    scopo = dati.get("s")
    try:
        _firmatario().loads(token, max_age=DURATA.get(scopo, 0))
    except SignatureExpired:
        return None, "Il link è scaduto." if scopo == "invito" else "Il link è scaduto: valeva un'ora."
    u = Utente.query.execution_options(tutte_le_organizzazioni=True).filter_by(id=dati.get("u")).first()
    if u is None or not u.attivo or u.supporto or not u.organizzazione.attiva:
        return None, "L'account non è attivo: contatta l'amministratore della tua azienda."
    if dati.get("h") != _impronta(u):
        return None, "Il link è già stato usato."
    return u, scopo


def invia_invito(utente, invitato_da=None, messaggio="", solo_link=False):
    """Email di benvenuto con il link per scegliere la password. Ritorna (link, inviata, errore).
    12/12/2026: messaggio personale facoltativo; solo_link = niente email, il link si copia (es. su WhatsApp)."""
    link = crea_link(utente, "invito")
    if solo_link or not posta.configurata():
        return link, False, None
    try:
        posta.invia(utente.email, "Benvenuto in Getvingo: scegli la tua password", "invito",
                    utente=utente, link=link, invitato_da=invitato_da, messaggio=messaggio,
                    azienda=utente.organizzazione.nome, giorni=DURATA["invito"] // 86400)
        return link, True, None
    except posta.ErrorePosta as e:
        return link, False, str(e)


def invia_recupero(utente):
    link = crea_link(utente, "recupero")
    posta.invia(utente.email, "Getvingo: reimposta la tua password", "recupero", utente=utente, link=link)


def avvisa_password_cambiata(utente):
    """Avviso di sicurezza: se non è stato lui, sa subito che deve intervenire."""
    if not posta.configurata():
        return
    try:
        posta.invia(utente.email, "Getvingo: la tua password è stata cambiata", "password_cambiata", utente=utente)
    except posta.ErrorePosta:
        pass  # l'avviso non deve bloccare il cambio password


def nuovo_utente_invitato(nome, email, ruolo, sede_id=None):
    """Utente con password provvisoria (sconosciuta a tutti): entra solo dal link d'invito."""
    u = Utente(nome=nome, email=email, ruolo=ruolo, sede_id=sede_id)
    u.imposta_password(password_provvisoria())
    db.session.add(u)
    return u


# ---------------------------------------------------------------- link d'invito con il ruolo (22/12/2026)
# Diverso dall'invito personale qui sopra: l'account non esiste ancora. L'amministratore sceglie il ruolo (e il partner),
# chi riceve il link scrive i suoi dati e sceglie la password. Il codice è casuale e salvato (InvitoLink).
GIORNI_INVITO_LINK = 7


def crea_invito_link(org, ruolo, sede_id=None, nota="", creato_da=""):
    from datetime import timedelta
    from .models import InvitoLink, adesso
    inv = InvitoLink(org_id=org.id, codice=secrets.token_urlsafe(24), ruolo=ruolo, sede_id=sede_id,
                     nota=(nota or "").strip()[:120], creato_da=creato_da or "",
                     scade_at=adesso() + timedelta(days=GIORNI_INVITO_LINK))
    db.session.add(inv)
    return inv


def link_invito(inv):
    percorso = url_for("auth.invito", codice=inv.codice)
    base = (current_app.config.get("BASE_URL") or "").rstrip("/")
    return base + percorso if base else url_for("auth.invito", codice=inv.codice, _external=True)


def codice_da_testo(testo):
    """Il codice dell'invito da quello che si incolla: il link intero (anche con spazi o testo attorno) o il solo codice."""
    import re
    testo = (testo or "").strip()
    trovato = re.search(r"/invito/([A-Za-z0-9_-]{20,64})", testo)
    if trovato:
        return trovato.group(1)
    return testo if re.fullmatch(r"[A-Za-z0-9_-]{20,64}", testo) else ""


def leggi_invito(codice):
    """(invito, None) se si può usare; altrimenti (None, motivo da mostrare)."""
    from .models import InvitoLink
    inv = InvitoLink.query.execution_options(tutte_le_organizzazioni=True).filter_by(codice=codice or "").first()
    if inv is None:
        return None, "Il link d'invito non è valido: controlla di averlo copiato tutto."
    if inv.usato_at:
        return None, "Questo link d'invito è già stato usato. Se l'account è tuo, accedi con email e password."
    if inv.annullato_at:
        return None, "Questo link d'invito è stato annullato: chiedine uno nuovo all'amministratore della tua azienda."
    if not inv.valido:
        return None, "Il link d'invito è scaduto: chiedine uno nuovo all'amministratore della tua azienda."
    if not inv.organizzazione.attiva:
        return None, "L'accesso della tua azienda a Getvingo è sospeso: contatta Getvingo."
    if inv.sede_id and (inv.sede is None or getattr(inv.sede, "eliminata", False)):
        return None, "Il partner di questo invito non c'è più: chiedi un nuovo link all'amministratore."
    return inv, None

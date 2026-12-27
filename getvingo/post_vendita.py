"""Post vendita dall'adesivo (26/12/2026, richiesta dell'utente): l'adesivo resta sul veicolo e, dopo la consegna, chi
inquadra il QR trova la concessionaria e come contattarla (chiama, WhatsApp, email, prenota). I contatti li scrive
l'amministratore in Gestione → Dati aziendali; senza contatti la pagina resta quella di prima, senza concessionaria.
Getvingo non raccoglie dati del cliente: i pulsanti aprono il telefono, WhatsApp, la posta o il sito del dealer."""
import json
import re
from urllib.parse import quote, urlsplit

from .models import Movimento, Organizzazione, db
from .servizi import Vietato

CAMPI = ("nome", "telefono", "whatsapp", "email", "prenota")


def _dati(org):
    try:
        d = json.loads(org.impostazioni or "{}")
    except (TypeError, ValueError):
        d = {}
    return d if isinstance(d, dict) else {}


def contatti(org):
    salvati = _dati(org).get("post_vendita") or {} if org is not None else {}
    return {k: salvati.get(k, "") for k in CAMPI}


def _numero(testo, nome):
    n = re.sub(r"[\s./()-]", "", testo)
    if n and not re.fullmatch(r"\+?\d{6,15}", n):
        raise Vietato(f"{nome}: scrivi solo il numero, es. 0422 123456 o +39 333 1234567.")
    return " ".join(testo.split())


def salva(org, form):
    """Legge il modulo e salva; le altre impostazioni del dealer (es. la chiave degli adesivi) restano."""
    v = {k: (form.get("pv_" + k) or "").strip()[:200] for k in CAMPI}
    v["telefono"], v["whatsapp"] = _numero(v["telefono"], "Telefono"), _numero(v["whatsapp"], "WhatsApp")
    if v["email"] and not re.fullmatch(r"[^@\s<>\"']+@[^@\s<>\"']+\.[^@\s<>\"']+", v["email"]):
        raise Vietato("Email del post vendita non valida.")
    if v["prenota"]:
        if "://" not in v["prenota"]:
            v["prenota"] = "https://" + v["prenota"]
        u = urlsplit(v["prenota"])
        if u.scheme not in ("http", "https") or "." not in (u.hostname or ""):
            raise Vietato("Link per prenotare non valido: es. https://www.concessionaria.it/officina.")
    dati = _dati(org)
    dati["post_vendita"] = v
    org.impostazioni = json.dumps(dati)


def _internazionale(numero):
    n = re.sub(r"[^\d+]", "", numero)
    if n.startswith("+"):
        return n[1:]
    return n[2:] if n.startswith("00") else "39" + n


def per_veicolo(v, tag):
    """Concessionaria e pulsanti per il cliente, o None: solo dopo la consegna a un cliente finale (mai per un veicolo
    in stock, venduto a un altro rivenditore o passato a un altro dealer) e solo se il dealer ha scritto un contatto."""
    if v is None or v.stato != "consegnato" or v.trasferita_a:
        return None
    ultimo = (Movimento.query.filter(Movimento.valido(), Movimento.veicolo_id == v.id, Movimento.stato == "chiuso")
              .execution_options(tutte_le_organizzazioni=True).order_by(Movimento.arrivo_at.desc(), Movimento.id.desc()).first())
    if ultimo is not None and ultimo.causale == "Vendita":
        return None
    org = db.session.get(Organizzazione, v.org_id)
    c = contatti(org)
    if not org or not org.attiva or not any(c[k] for k in CAMPI[1:]):
        return None
    # nel messaggio il codice dell'adesivo: il dealer trova il veicolo, e non si mostra il telaio
    testo = f"Buongiorno, vi scrivo per il mio veicolo {v.descrizione} (adesivo {tag.codice}). "
    azioni = []
    if c["prenota"]:
        azioni.append(("Prenota in officina", c["prenota"], "chiave"))
    if c["telefono"]:
        azioni.append((f"Chiama {c['telefono']}", "tel:" + re.sub(r"[^\d+]", "", c["telefono"]), "telefono"))
    if c["whatsapp"]:
        azioni.append(("Scrivi su WhatsApp", f"https://wa.me/{_internazionale(c['whatsapp'])}?text={quote(testo)}", "chat"))
    if c["email"]:
        azioni.append(("Scrivi un'email", f"mailto:{quote(c['email'], safe='@.+-_')}?subject={quote('Assistenza ' + v.descrizione)}"
                                          f"&body={quote(testo)}", "email"))
    return {"nome": c["nome"] or org.nome, "azioni": azioni}

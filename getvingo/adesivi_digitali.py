"""NFC digitale e adesivo stampato (21/12/2026, scelte dell'utente).

- **NFC digitale**: ogni veicolo che entra in stock senza adesivo fisico prende subito il codice adesivo progressivo
  della concessionaria (SIGLA-0001, 0002…, stessa serie degli adesivi fisici, `Tag.origine` = "digitale"). Se un
  giorno torna l'adesivo fisico, si scrive con quel codice: il veicolo non cambia identità.
- **Riconoscere il veicolo senza NFC**: foto del telaio (pagina Inquadra, stesso lettore di Nuovo veicolo) oppure
  l'**adesivo stampato** con l'impronta del veicolo, il codice in chiaro e un QR.
- **Codice antifalsificazione**: al codice si aggiungono 6 caratteri di controllo calcolati con una chiave segreta
  della concessionaria (HMAC-SHA256, chiave nelle impostazioni del dealer, mai stampata): un codice inventato o
  ricopiato male non vale. QR = https://getvingo.com/q/SIGLA-0042-K7Q4M2, lo legge anche la fotocamera del telefono.
  Contro le fotocopie: sull'adesivo ci sono l'impronta e le ultime 8 cifre del telaio da confrontare con l'auto, e lo
  stesso codice letto in due posti lontani in pochi minuti fa comparire un avviso (`avviso_copia`).
- Gli adesivi NFC fisici già attaccati continuano a valere come prima.
"""
import hashlib
import hmac
import json
import re
import secrets
from io import BytesIO

from flask import current_app, g, request

from .models import Evento, Organizzazione, Tag, Veicolo, adesso, db

ORIGINE = "digitale"
ALFABETO = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # niente 0/O, 1/I: si leggono e si scrivono senza confondersi
LUNGHEZZA = 6
COPIA_MINUTI, COPIA_KM = 30, 5  # stesso adesivo letto a più di 5 km di distanza entro 30 minuti = forse una copia


# --- codice di controllo ------------------------------------------------------------------------------------------

def _chiave(org, crea=False):
    """Chiave segreta della concessionaria per i codici di controllo: creata la prima volta che si stampa un codice e
    salvata subito nelle impostazioni (una chiave persa renderebbe non validi gli adesivi già stampati)."""
    try:
        dati = json.loads(org.impostazioni or "{}")
    except ValueError:
        dati = {}
    if not dati.get("chiave_adesivi"):
        if not crea:
            return None
        dati["chiave_adesivi"] = secrets.token_hex(32)
        org.impostazioni = json.dumps(dati)
        db.session.commit()
    return dati["chiave_adesivi"].encode()


def controllo(codice, org, crea=True):
    chiave = _chiave(org, crea)
    if chiave is None:
        return None
    firma = hmac.new(chiave, f"{org.id}:{codice.upper()}".encode(), hashlib.sha256).digest()
    n = int.from_bytes(firma[:8], "big")
    out = []
    for _ in range(LUNGHEZZA):
        n, r = divmod(n, len(ALFABETO))
        out.append(ALFABETO[r])
    return "".join(out)


def codice_completo(tag):
    """Il codice da stampare: SIGLA-0042-K7Q4M2."""
    return f"{tag.codice}-{controllo(tag.codice, db.session.get(Organizzazione, tag.org_id))}"


def indirizzo_base():
    base = current_app.config.get("SITO_URL") or ""
    if not base or current_app.config.get("TESTING") or "localhost" in request.host_url or "127.0.0.1" in request.host_url:
        base = request.host_url
    return base.rstrip("/")


def link_qr(tag):
    return f"{indirizzo_base()}/q/{codice_completo(tag)}"


def separa(testo):
    """(codice, controllo) da un codice scritto o da un link /q/: "cdemo 0042 k7q4m2" → ("CDEMO-0042", "K7Q4M2")."""
    t = (testo or "").upper()
    t = t.split("/Q/")[-1]
    t = re.sub(r"[^A-Z0-9]", "", t)
    m = re.fullmatch(r"([A-Z]{2,5})(\d{4,})([A-Z0-9]{%d})" % LUNGHEZZA, t)
    if not m:
        return None, None
    return f"{m[1]}-{m[2]}", m[3]


def verifica(testo):
    """Il Tag (di qualsiasi concessionaria) se codice e controllo tornano, altrimenti None."""
    codice, ctrl = separa(testo)
    if not codice:
        return None
    tag = Tag.query.filter_by(codice=codice).execution_options(tutte_le_organizzazioni=True).first()
    if tag is None:
        return None
    org = db.session.get(Organizzazione, tag.org_id)
    giusto = controllo(codice, org, crea=False)
    if giusto is None:  # mai stampato un codice: nessun codice di controllo può essere giusto
        return None
    # la lettura da foto o la scrittura a mano possono confondere 0/O e 1/I: l'alfabeto non li usa
    ctrl = ctrl.replace("0", "O").replace("1", "I")
    return tag if hmac.compare_digest(giusto, ctrl) else None


# --- codice digitale all'ingresso in stock ------------------------------------------------------------------------

def assegna(v, utente=None):
    """Dà al veicolo il prossimo codice adesivo, se non ne ha già uno. Non conta per il limite degli adesivi fisici."""
    if v.tag is not None or v.trasferita_a:
        return v.tag
    from . import servizi
    org_id = v.org_id or g.org_id
    codice = servizi.nuovi_codici_adesivi(1, org_id=org_id, controlla_limite=False)[0]
    with db.session.no_autoflush:
        t = next(o for o in db.session.new if isinstance(o, Tag) and o.codice == codice)
    t.origine, t.preparato_at, t.preparato_da = ORIGINE, adesso(), utente
    servizi.abbina_tag(t, v, utente)
    return t


def assegna_mancanti():
    """All'avvio: i veicoli in stock senza adesivo (import, fatturati, prima del 21/12/2026) prendono il codice."""
    senza = (Veicolo.query.outerjoin(Tag, Tag.veicolo_id == Veicolo.id)
             .filter(Tag.id.is_(None), Veicolo.stato != "consegnato",
                     (Veicolo.trasferita_a.is_(None)) | (Veicolo.trasferita_a == ""))
             .execution_options(tutte_le_organizzazioni=True).order_by(Veicolo.creato_at, Veicolo.id).all())
    for v in senza:
        assegna(v)
        db.session.flush()
    if senza:
        db.session.commit()
    return len(senza)


# --- etichette stampate prima, libere (24/12/2026 sera, scelta dell'utente) ----------------------------------------
# Si stampa un foglio di etichette che non sono ancora di nessun veicolo: ognuna ha il suo codice (stessa serie degli
# adesivi), il QR firmato e un'impronta riservata. In piazzale si attacca l'etichetta, si inquadra il QR e poi la
# targhetta del telaio: l'etichetta passa a quel veicolo, come un adesivo NFC vergine.

STAMPATO = "stampato"
MAX_ETICHETTE = 50


def crea_etichette_libere(quanti, utente=None):
    """quanti etichette nuove, ognuna con il prossimo codice e la prima impronta libera (riservata)."""
    from . import impronte, servizi
    quanti = max(1, min(MAX_ETICHETTE, int(quanti or 1)))
    codici = servizi.nuovi_codici_adesivi(quanti, controlla_limite=False)
    with db.session.no_autoflush:
        nuovi = {o.codice: o for o in db.session.new if isinstance(o, Tag) and o.codice in codici}
        libere = impronte.liberi(impronte.numeri_usati())
    out = []
    for c in codici:
        t = nuovi[c]
        t.origine, t.preparato_at, t.preparato_da, t.impronta = STAMPATO, adesso(), utente, next(libere)
        out.append(t)
    return out


def libera(tag):
    """Un'etichetta stampata che aspetta il suo veicolo."""
    return tag is not None and tag.origine == STAMPATO and tag.veicolo_id is None and tag.mai_usato


def abbina_etichetta(tag, v, utente, lat=None, lon=None):
    """L'etichetta libera va sul veicolo che ha già il suo codice digitale: il codice di prima non vale più (resta nel
    registro come «sostituito da», non si riusa), il veicolo prende l'impronta dell'etichetta. Un veicolo con
    l'adesivo NFC attaccato non cambia: l'adesivo fisico vince."""
    from . import servizi
    from .servizi import Vietato
    if not libera(tag):
        raise Vietato(f"L'etichetta {tag.codice} è già su un altro veicolo.")
    if v.stato == "consegnato" or v.trasferita_a:
        raise Vietato("Questo veicolo non è più in stock: l'etichetta va su un veicolo in stock.")
    vecchio = v.tag
    if vecchio is not None and vecchio.origine not in (ORIGINE, STAMPATO):
        raise Vietato(f"Questo veicolo ha già l'adesivo NFC {vecchio.codice}: l'etichetta non serve. Usala per un "
                      "veicolo senza adesivo.")
    if vecchio is not None:
        vecchio.veicolo, vecchio.sostituito_da = None, tag.codice
        db.session.flush()  # un veicolo ha un solo adesivo (veicolo_id unico): prima si stacca il vecchio
    servizi.abbina_tag(tag, v, utente)
    servizi.registra_evento(v, "abbinamento", utente, lat, lon)
    return vecchio


# --- copie ----------------------------------------------------------------------------------------------------------

def avviso_copia(v, lat, lon):
    """Messaggio se lo stesso veicolo è stato letto da poco in un posto lontano (adesivo forse fotocopiato)."""
    if v is None or lat is None:
        return None
    from datetime import timedelta
    from .servizi import distanza_m
    prima = (Evento.query.filter(Evento.veicolo_id == v.id, Evento.lat.isnot(None),
                                 Evento.at >= adesso() - timedelta(minutes=COPIA_MINUTI))
             .order_by(Evento.at.desc()).first())
    if prima is None:
        return None
    km = distanza_m(lat, lon, prima.lat, prima.lon) / 1000
    if km < COPIA_KM:
        return None
    minuti = max(1, int((adesso() - prima.at).total_seconds() // 60))
    return (f"Attenzione: questo veicolo è stato letto {minuti} minuti fa a {km:.0f} km da qui. Controlla che "
            "l'impronta e le ultime cifre del telaio sull'adesivo siano quelle dell'auto: potrebbe essere una copia.")


# --- PDF degli adesivi da stampare ----------------------------------------------------------------------------------

LARGO, ALTO = 90, 50  # mm: 2 colonne × 5 righe su un foglio A4


def pdf(tags):
    """Foglio A4 con gli adesivi: impronta del veicolo, QR, codice in chiaro, marca e modello, ultime 8 del telaio."""
    from reportlab.graphics import renderPDF
    from reportlab.graphics.barcode.qr import QrCodeWidget
    from reportlab.graphics.shapes import Drawing
    from reportlab.lib.colors import HexColor
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas

    from . import impronte
    asfalto, grigio, filo, verde = HexColor("#11171D"), HexColor("#5A6672"), HexColor("#C9CEC8"), HexColor("#00A86B")
    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setTitle("Adesivi Getvingo")
    larghezza, altezza = A4
    mx, my = (larghezza - 2 * LARGO * mm) / 2, (altezza - 5 * ALTO * mm) / 2
    for i, t in enumerate(tags):
        if i and i % 10 == 0:
            c.showPage()
        col, riga = i % 2, (i % 10) // 2
        x, y = mx + col * LARGO * mm, altezza - my - (riga + 1) * ALTO * mm
        c.setStrokeColor(filo)
        c.setLineWidth(.4)
        c.setDash(2, 2)
        c.rect(x, y, LARGO * mm, ALTO * mm)  # linea di taglio
        c.setDash()
        v = t.veicolo
        # impronta del veicolo a sinistra (etichetta libera: l'impronta riservata che passerà al veicolo)
        lato = 24 * mm
        numero = v.impronta if v is not None and v.impronta is not None else t.impronta
        if numero is not None:
            _impronta(c, impronte.celle(numero), x + 4 * mm, y + ALTO * mm - 4 * mm - lato, lato, asfalto, verde, filo)
        # 24/12/2026 sera, richiesta dell'utente: il logo ben visibile al centro, tra impronta e QR (la marca del
        # veicolo; sull'etichetta libera quello di Getvingo)
        _logo(c, (v.marca if v is not None else "") or None, x + 31 * mm, y + ALTO * mm - 4 * mm - lato, 25 * mm, lato)
        # QR a destra
        lato_qr = 27 * mm
        w = QrCodeWidget(link_qr(t), barLevel="M")
        b = w.getBounds()
        d = Drawing(lato_qr, lato_qr, transform=[lato_qr / (b[2] - b[0]), 0, 0, lato_qr / (b[3] - b[1]), 0, 0])
        d.add(w)
        renderPDF.draw(d, c, x + LARGO * mm - 3 * mm - lato_qr, y + ALTO * mm - 2.5 * mm - lato_qr)
        # testi in basso
        c.setFillColor(asfalto)
        c.setFont("Courier-Bold", 11.5)
        c.drawString(x + 4 * mm, y + 10 * mm, codice_completo(t))
        c.setFont("Helvetica", 7.5)
        c.setFillColor(grigio)
        nome = (v.descrizione if v is not None else "")[:34]
        telaio = f"Telaio …{v.vin[-8:]}" if v is not None and v.vin else ""
        testo = " · ".join(p for p in (nome, telaio) if p) or "Etichetta libera: inquadra il QR, poi il telaio"
        c.drawString(x + 4 * mm, y + 5.5 * mm, testo)
        if v is not None:  # sull'etichetta libera il logo Getvingo è già grande al centro
            c.setFont("Helvetica-Bold", 7)
            c.drawRightString(x + LARGO * mm - 4 * mm, y + 5.5 * mm, "getvingo")
    if not tags:
        c.setFont("Helvetica", 11)
        c.drawString(20 * mm, altezza - 30 * mm, "Nessun veicolo da stampare.")
    c.save()
    return buf.getvalue()


def _logo(c, marca, x, y, largo, alto):
    """Il logo della marca (o di Getvingo, senza marca) centrato nel riquadro: SVG con svglib, PNG/JPG come immagine.
    Un logo che non si legge non ferma la stampa."""
    import os
    from flask import current_app
    from . import marchi
    percorso = marchi.file(marca) if marca else os.path.join(current_app.root_path, "static", "logo.svg")
    if not percorso:
        return False
    try:
        if percorso.endswith(".svg"):
            from reportlab.graphics import renderPDF
            from svglib.svglib import svg2rlg
            d = svg2rlg(percorso)
            if d is None or not d.width or not d.height:
                return False
            scala = min(largo / d.width, alto / d.height)
            d.width, d.height = d.width * scala, d.height * scala
            d.scale(scala, scala)
            renderPDF.draw(d, c, x + (largo - d.width) / 2, y + (alto - d.height) / 2)
        else:
            from reportlab.lib.utils import ImageReader
            img = ImageReader(percorso)
            w, h = img.getSize()
            scala = min(largo / w, alto / h)
            c.drawImage(img, x + (largo - w * scala) / 2, y + (alto - h * scala) / 2, w * scala, h * scala, mask="auto")
        return True
    except Exception:  # noqa: BLE001 - un logo rovinato non deve impedire di stampare gli adesivi
        current_app.logger.warning("Logo non disegnato sull'adesivo: %s", percorso, exc_info=True)
        return False


def _impronta(c, celle, x, y, lato, scuro, verde, filo):
    passo = lato / 5
    cella = passo * .86
    for k, s in enumerate(celle):
        r, col = divmod(k, 5)
        cx, cy = x + col * passo, y + lato - (r + 1) * passo
        if s == ".":
            c.setStrokeColor(filo)
            c.setLineWidth(.5)
            c.setFillColorRGB(1, 1, 1)
            c.roundRect(cx, cy, cella, cella, cella * .18, stroke=1, fill=1)
        else:
            c.setFillColor(verde if s == "v" else scuro)
            c.roundRect(cx, cy, cella, cella, cella * .18, stroke=0, fill=1)

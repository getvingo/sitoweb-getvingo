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
    t = re.split(r"/[QB]/", t)[-1]  # QR dell'etichetta (/q/) o della bindella delle chiavi (/b/)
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
MAX_ETICHETTE = 100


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

# 26/12/2026, richiesta dell'utente: una riga per veicolo (etichetta + le due facce della sua bindella). Non esiste una
# norma per le bindelle: 56 × 30 mm è la targhetta per chiavi più comune (Kevron ID5), con il cartoncino interno da
# 37 × 21 mm. Tutto quello che serve sta dentro quei 37 × 21: si usa intera (piegata, plastificata e forata) oppure
# si taglia sugli angolini e si infila nella targhetta di plastica.
LARGO, ALTO = 120, 60  # mm: l'etichetta del veicolo
CHIAVI_LARGO, CHIAVI_ALTO = 56, 30  # mm: una faccia della bindella
INSERTO_LARGO, INSERTO_ALTO = 37, 21  # mm: il cartoncino delle targhette di plastica
FORO = 7.5  # mm dal bordo sinistro al centro del foro per l'anello
SPAZIO = 8  # mm tra etichetta e bindella, e tra una riga e l'altra
PER_FOGLIO = 4  # righe (= veicoli) per foglio A4


def link_chiavi(tag):
    """Il QR della bindella: apre dove si trova il veicolo, senza aggiornare la posizione (le chiavi stanno in ufficio)."""
    return f"{indirizzo_base()}/b/{codice_completo(tag)}"


def quante_servono():
    """26/12/2026, richiesta dell'utente (via la scelta 10, 20, 50…): un'etichetta per ogni veicolo non consegnato che
    ha solo il codice digitale (né etichetta né adesivo NFC), tolte quelle già stampate e ancora libere; fogli interi,
    almeno uno."""
    senza = (Veicolo.query.outerjoin(Tag, Tag.veicolo_id == Veicolo.id)
             .filter(Veicolo.stato != "consegnato", (Veicolo.trasferita_a.is_(None)) | (Veicolo.trasferita_a == ""),
                     (Tag.id.is_(None)) | (Tag.origine == ORIGINE)).count())
    pronte = sum(1 for t in Tag.query.filter(Tag.origine == STAMPATO, Tag.veicolo_id.is_(None)) if libera(t))
    fogli = max(1, -(-(senza - pronte) // PER_FOGLIO))
    return min(MAX_ETICHETTE, fogli * PER_FOGLIO)


def pdf(tags):
    """Foglio A4, una riga per veicolo: a sinistra l'etichetta da mettere sul veicolo, a destra la sua bindella delle
    chiavi aperta (sotto il fronte col QR, sopra il retro con l'impronta, capovolto: si piega a metà e le due facce
    combaciano senza stampare fronte-retro)."""
    from reportlab.lib.colors import HexColor
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas

    from . import impronte, marchio
    colori = {"asfalto": HexColor(marchio.ASFALTO), "grigio": HexColor(marchio.GRIGIO_ASFALTO),
              "filo": HexColor(marchio.FILO), "verde": HexColor(marchio.VERDE_VIA_SCURO),
              "via": HexColor(marchio.VERDE_VIA), "riquadro": HexColor(marchio.RIQUADRO), "bianco": HexColor("#FFFFFF")}
    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setTitle("Etichette Getvingo")
    larghezza, altezza = A4
    mx = (larghezza - (LARGO + SPAZIO + CHIAVI_LARGO) * mm) / 2
    my = (altezza - (PER_FOGLIO * ALTO + (PER_FOGLIO - 1) * SPAZIO) * mm) / 2
    for i, t in enumerate(tags):
        if i and i % PER_FOGLIO == 0:
            c.showPage()
        if i % PER_FOGLIO == 0:
            c.setFont("Helvetica", 6.5)
            c.setFillColor(colori["grigio"])
            c.drawString(mx, 6 * mm, "Stampa al 100% (non adattare alla pagina). Ogni riga è un veicolo: a sinistra "
                                     "l'etichetta, a destra la bindella delle chiavi da piegare a metà.")
        y = altezza - my - ALTO * mm - (i % PER_FOGLIO) * (ALTO + SPAZIO) * mm
        v = t.veicolo
        numero = v.impronta if v is not None and v.impronta is not None else t.impronta
        celle = impronte.celle(numero) if numero is not None else None
        _etichetta(c, t, v, celle, mx, y, mm, colori)
        _bindella(c, t, v, celle, mx + (LARGO + SPAZIO) * mm, y, mm, colori)
    if not tags:
        c.setFont("Helvetica", 11)
        c.drawString(20 * mm, altezza - 30 * mm, "Nessun veicolo da stampare.")
    c.save()
    return buf.getvalue()


def _taglio(c, x, y, largo, alto, filo):
    c.setStrokeColor(filo)
    c.setLineWidth(.4)
    c.setDash(2, 2)
    c.rect(x, y, largo, alto)  # linea di taglio
    c.setDash()


def _qr(c, testo, x, y, lato):
    from reportlab.graphics import renderPDF
    from reportlab.graphics.barcode.qr import QrCodeWidget
    from reportlab.graphics.shapes import Drawing
    w = QrCodeWidget(testo, barLevel="M")
    b = w.getBounds()
    d = Drawing(lato, lato, transform=[lato / (b[2] - b[0]), 0, 0, lato / (b[3] - b[1]), 0, 0])
    d.add(w)
    renderPDF.draw(d, c, x, y)


def _testo(c, testo, x, y, largo, font, corpo, minimo=6, centro=False):
    """Una riga che sta nella larghezza: prima si rimpicciolisce fino a minimo, poi si accorcia con i puntini."""
    from reportlab.pdfbase.pdfmetrics import stringWidth
    while corpo > minimo and stringWidth(testo, font, corpo) > largo:
        corpo -= .25
    if stringWidth(testo, font, corpo) > largo:
        while testo and stringWidth(testo + "…", font, corpo) > largo:
            testo = testo[:-1]
        testo = testo.rstrip() + "…"
    c.setFont(font, corpo)
    (c.drawCentredString if centro else c.drawString)(x + largo / 2 if centro else x, y, testo)


def _etichetta(c, t, v, celle, x, y, mm, k):
    """L'etichetta del veicolo (120 × 60 mm): fascia scura con l'impronta grande, al centro marca, modello e telaio,
    a destra il QR; in basso il codice."""
    from . import marchio
    fascia, qr = 42 * mm, 34 * mm
    c.setFillColor(k["asfalto"])
    c.rect(x, y, fascia, ALTO * mm, stroke=0, fill=1)
    c.setFillColor(k["via"])
    c.rect(x + fascia, y, 1.2 * mm, ALTO * mm, stroke=0, fill=1)
    # l'impronta resta sul bianco: gli stessi colori che si vedono sul portale
    c.setFillColor(k["bianco"])
    c.roundRect(x + 4 * mm, y + 20 * mm, 34 * mm, 34 * mm, 3 * mm, stroke=0, fill=1)
    if celle is not None:
        _impronta(c, celle, x + 7.3 * mm, y + 22.9 * mm, 28 * mm, k["asfalto"], k["verde"], k["filo"])
    marchio.logo_pdf(c, x + 6.5 * mm, y + 8 * mm, 6.4 * mm, negativo=True)
    # centro
    cx, cl = x + fascia + 5 * mm, (LARGO - 42 - 34 - 5 - 4 - 1) * mm
    if v is not None:
        _logo(c, v.marca or None, cx, y + 38 * mm, cl, 16 * mm)
        c.setFillColor(k["asfalto"])
        _testo(c, v.marca or "", cx, y + 31.5 * mm, cl, "Helvetica-Bold", 11, 7)
        _testo(c, v.modello or "", cx, y + 27 * mm, cl, "Helvetica", 10, 7)
        if v.vin:
            c.setFillColor(k["grigio"])
            c.setFont("Helvetica", 6.5)
            c.drawString(cx, y + 21.5 * mm, "Telaio, ultime 8")
            c.setFillColor(k["asfalto"])
            _testo(c, v.vin[-8:], cx, y + 16.8 * mm, cl, "Courier-Bold", 13)
    else:
        c.setFillColor(k["asfalto"])
        for n, riga in enumerate(("Attacca,", "inquadra,", "abbina.")):
            _testo(c, riga, cx, y + (47 - n * 6) * mm, cl, "Helvetica-Bold", 15)
        c.setFillColor(k["grigio"])
        for n, riga in enumerate(("1. Attaccala sul veicolo", "2. Inquadra il QR", "3. Inquadra il telaio")):
            _testo(c, riga, cx, y + (28 - n * 4.2) * mm, cl, "Helvetica", 7.5)
    # QR
    qx = x + LARGO * mm - qr - 2 * mm
    _qr(c, link_qr(t), qx, y + ALTO * mm - qr - 3 * mm, qr)
    c.setFillColor(k["grigio"])
    _testo(c, "Inquadra con Getvingo", qx, y + 20 * mm, qr, "Helvetica", 6.5, centro=True)
    # codice
    basso = x + fascia + 5 * mm
    largo = (LARGO - 42 - 5 - 4) * mm
    c.setFillColor(k["riquadro"])
    c.roundRect(basso, y + 4 * mm, largo, 9 * mm, 2 * mm, stroke=0, fill=1)
    c.setFillColor(k["asfalto"])
    _testo(c, codice_completo(t), basso + 2 * mm, y + 7 * mm, largo - 4 * mm, "Courier-Bold", 14, centro=True)
    _taglio(c, x, y, LARGO * mm, ALTO * mm, k["filo"])


def _bindella(c, t, v, celle, x, y, mm, k):
    """La bindella delle chiavi aperta: 56 × 60 mm, piegata a metà 56 × 30. Sotto il fronte (QR: dove si trova il
    veicolo), sopra il retro (impronta) capovolto, così piegando si legge dritto e il foro combacia."""
    _faccia(c, x, y, mm, k, foro_a_destra=False)
    ix, iy = x + (CHIAVI_LARGO - INSERTO_LARGO - 2) * mm, y + (CHIAVI_ALTO - INSERTO_ALTO) / 2 * mm
    _qr(c, link_chiavi(t), ix, iy, INSERTO_ALTO * mm)
    tx, tl = ix + INSERTO_ALTO * mm, (INSERTO_LARGO - INSERTO_ALTO - 1) * mm
    _logo(c, (v.marca if v is not None else "") or None, tx, iy + 11 * mm, tl, 8 * mm)
    c.setFillColor(k["asfalto"])
    if v is not None:
        _testo(c, v.modello or v.marca or "", tx, iy + 7 * mm, tl, "Helvetica-Bold", 7, 5, centro=True)
        _testo(c, v.vin[-8:] if v.vin else "", tx, iy + 3 * mm, tl, "Courier-Bold", 8.5, 5, centro=True)
    else:
        _testo(c, "Chiavi", tx, iy + 7 * mm, tl, "Helvetica-Bold", 7.5, centro=True)
        c.setFillColor(k["grigio"])
        _testo(c, "dov'è il veicolo", tx, iy + 3.5 * mm, tl, "Helvetica", 6, 5, centro=True)
    # retro, ruotato di 180° nella metà di sopra
    c.saveState()
    c.translate(x + CHIAVI_LARGO * mm, y + 2 * CHIAVI_ALTO * mm)
    c.rotate(180)
    _faccia(c, 0, 0, mm, k, foro_a_destra=True)
    ix = 2 * mm
    iy = (CHIAVI_ALTO - INSERTO_ALTO) / 2 * mm
    if celle is not None:
        _impronta(c, celle, ix + 1 * mm, iy + 1.2 * mm, 19 * mm, k["asfalto"], k["verde"], k["filo"])
    _logo(c, None, tx - x - (CHIAVI_LARGO - INSERTO_LARGO - 4) * mm, iy + 11 * mm, tl, 5 * mm)
    c.setFillColor(k["asfalto"])
    codice = t.codice.rsplit("-", 1)
    for n, pezzo in enumerate(codice):
        _testo(c, pezzo, ix + INSERTO_ALTO * mm, iy + (6.8 - n * 3.8) * mm, tl, "Courier-Bold", 9, 5, centro=True)
    c.restoreState()
    # taglio attorno e piega a metà
    _taglio(c, x, y, CHIAVI_LARGO * mm, 2 * CHIAVI_ALTO * mm, k["filo"])
    c.setStrokeColor(k["grigio"])
    c.setLineWidth(.5)
    c.setDash(.8, 1.6)
    c.line(x - 3 * mm, y + CHIAVI_ALTO * mm, x + (CHIAVI_LARGO + 3) * mm, y + CHIAVI_ALTO * mm)
    c.setDash()
    c.setFillColor(k["grigio"])
    c.setFont("Helvetica", 5.5)
    c.drawRightString(x - .8 * mm, y + (CHIAVI_ALTO + 1) * mm, "piega")


def _faccia(c, x, y, mm, k, foro_a_destra):
    """Il fondo di una faccia: la fascia scura con il foro per l'anello e gli angolini del cartoncino 37 × 21."""
    fascia = 15 * mm
    c.setFillColor(k["asfalto"])
    c.rect(x + (CHIAVI_LARGO * mm - fascia if foro_a_destra else 0), y, fascia, CHIAVI_ALTO * mm, stroke=0, fill=1)
    cx = x + ((CHIAVI_LARGO - FORO) if foro_a_destra else FORO) * mm
    c.setFillColor(k["bianco"])
    c.setStrokeColor(k["via"])
    c.setLineWidth(1.4)
    c.circle(cx, y + CHIAVI_ALTO / 2 * mm, 3 * mm, stroke=1, fill=1)
    ix = x + (2 if foro_a_destra else CHIAVI_LARGO - INSERTO_LARGO - 2) * mm
    iy, w, h, a = y + (CHIAVI_ALTO - INSERTO_ALTO) / 2 * mm, INSERTO_LARGO * mm, INSERTO_ALTO * mm, 2 * mm
    c.setStrokeColor(k["filo"])
    c.setLineWidth(.4)
    for px, sx in ((ix, 1), (ix + w, -1)):
        for py, sy in ((iy, 1), (iy + h, -1)):
            c.line(px, py, px - sx * a * .8, py)
            c.line(px, py, px, py - sy * a)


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

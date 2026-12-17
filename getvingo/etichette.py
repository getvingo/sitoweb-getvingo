"""17/12/2026, demo nuove idee: PDF delle etichette da stampare (reportlab).

- **Cornice VIN** 160×70 mm (proposta grafica v2): fondo asfalto, impronta del veicolo a sinistra, finestra sulla
  targhetta al centro con gli angoli verdi, QR firmato a destra, VIN stampato sotto con le ultime 8 in verde, seriale e
  tagli di sicurezza in basso. La finestra va lasciata senza stampa (vinile trasparente con fustella).
- **Bindella delle chiavi** 60×30 mm: QR che apre la scheda corta del veicolo (solo con l'accesso), nome, ultime 8 del
  telaio, colore e seriale.

Due formati: "misura" = una pagina per etichetta grande quanto l'etichetta (stampanti termiche Brother/Zebra/Dymo),
"a4" = foglio A4 con più etichette e il bordo di taglio.
"""
from io import BytesIO

from reportlab.graphics import renderPDF
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import simpleSplit
from reportlab.pdfgen import canvas

from . import impronte

ASFALTO, VERDE, VERDE_SCURO = HexColor("#11171D"), HexColor("#00D68F"), HexColor("#00A86B")
FILO, GRIGIO, BIANCO = HexColor("#C9CEC8"), HexColor("#5A6672"), HexColor("#FFFFFF")

CORNICE = (160 * mm, 70 * mm)
BINDELLA = (60 * mm, 30 * mm)


def _qr(c, testo, x, y, lato):
    w = QrCodeWidget(testo)
    w.barLevel = "M"
    w.barBorder = 0
    x0, y0, x1, y1 = w.getBounds()
    d = Drawing(lato, lato, transform=[lato / (x1 - x0), 0, 0, lato / (y1 - y0), 0, 0])
    d.add(w)
    renderPDF.draw(d, c, x, y)


def _impronta(c, n, x, y, lato):
    """Griglia 5×5 dell'impronta del veicolo (stesse regole di impronte.svg: scura, verde, bianca col filo)."""
    if n is None:
        return
    passo = lato / 5
    cella = passo * 0.86
    for i, t in enumerate(impronte.celle(n)):
        r, col = divmod(i, 5)
        cx, cy = x + col * passo + (passo - cella) / 2, y + lato - (r + 1) * passo + (passo - cella) / 2
        if t == ".":
            c.setFillColor(BIANCO)
            c.setStrokeColor(FILO)
            c.setLineWidth(0.4)
            c.roundRect(cx, cy, cella, cella, cella * 0.22, stroke=1, fill=1)
        else:
            c.setFillColor(ASFALTO if t == "a" else VERDE_SCURO)
            c.roundRect(cx, cy, cella, cella, cella * 0.22, stroke=0, fill=1)


def _logo(c, x, y, corpo, colore):
    c.setFillColor(colore)
    c.setFont("Helvetica-Bold", corpo)
    c.drawString(x, y, "getvingo")
    fine = x + c.stringWidth("getvingo", "Helvetica-Bold", corpo) + corpo * 0.15
    c.setStrokeColor(VERDE if colore == BIANCO else VERDE_SCURO)
    c.setLineWidth(corpo * 0.12)
    for k in range(2):
        c.line(fine + k * corpo * 0.42, y + corpo * 0.32, fine + k * corpo * 0.42 + corpo * 0.28, y + corpo * 0.32)


def cornice(c, x, y, cv, v, link):
    w, h = CORNICE
    c.setFillColor(ASFALTO)
    c.roundRect(x, y, w, h, 4 * mm, stroke=0, fill=1)
    _logo(c, x + 6 * mm, y + h - 10 * mm, 11, BIANCO)
    c.setFillColor(FILO)
    c.setFont("Helvetica-Bold", 6.5)
    c.drawRightString(x + w - 6 * mm, y + h - 9.5 * mm, "VIN VERIFICATO")
    # 1 impronta del veicolo
    t = 30 * mm
    c.setFillColor(BIANCO)
    c.roundRect(x + 6 * mm, y + 22 * mm, t, t, 2 * mm, stroke=0, fill=1)
    _impronta(c, v.impronta, x + 9 * mm, y + 25 * mm, 24 * mm)
    # 2 finestra sulla targhetta (senza stampa) e 3 angoli verdi
    fx, fy, fw, fh = x + 42 * mm, y + 22 * mm, 76 * mm, 30 * mm
    c.setFillColor(BIANCO)
    c.roundRect(fx, fy, fw, fh, 1.5 * mm, stroke=0, fill=1)
    c.setFillColor(FILO)
    c.setFont("Helvetica", 5.5)
    c.drawCentredString(fx + fw / 2, fy + fh / 2 - 2, "finestra trasparente · targhetta del costruttore")
    c.setStrokeColor(VERDE)
    c.setLineWidth(1.4)
    a, s = 5 * mm, 2 * mm
    for px, py, dx, dy in ((fx - s, fy - s, 1, 1), (fx + fw + s, fy - s, -1, 1),
                           (fx - s, fy + fh + s, 1, -1), (fx + fw + s, fy + fh + s, -1, -1)):
        c.line(px, py, px + dx * a, py)
        c.line(px, py, px, py + dy * a)
    # 4 QR firmato
    c.setFillColor(BIANCO)
    c.roundRect(x + w - 36 * mm, y + 22 * mm, t, t, 2 * mm, stroke=0, fill=1)
    _qr(c, link, x + w - 34 * mm, y + 24 * mm, 26 * mm)
    # 5 VIN stampato, ultime 8 in verde
    vin = cv.vin or ""
    c.setFillColor(FILO)
    c.setFont("Helvetica-Bold", 6.5)
    c.drawString(x + 6 * mm, y + 12.5 * mm, "VIN")
    corpo = 15
    larga = c.stringWidth(vin, "Courier-Bold", corpo)
    vx = fx + fw / 2 - larga / 2
    c.setFont("Courier-Bold", corpo)
    c.setFillColor(BIANCO)
    c.drawString(vx, y + 11.5 * mm, vin[:-8])
    c.setFillColor(VERDE)
    c.drawString(vx + c.stringWidth(vin[:-8], "Courier-Bold", corpo), y + 11.5 * mm, vin[-8:])
    # 6 seriale e tagli di sicurezza
    c.setStrokeColor(GRIGIO)
    c.setLineWidth(0.5)
    c.line(x + 6 * mm, y + 8.5 * mm, x + w - 6 * mm, y + 8.5 * mm)
    c.setFillColor(FILO)
    c.setFont("Courier-Bold", 7.5)
    c.drawString(x + 6 * mm, y + 3.5 * mm, cv.seriale)
    c.setFont("Helvetica", 5.5)
    c.drawRightString(x + w - 6 * mm, y + 3.5 * mm, "Se rimosso si strappa e si annulla")
    c.setStrokeColor(BIANCO)
    c.setLineWidth(0.6)
    for k in range(9):
        tx = x + 58 * mm + k * 6 * mm
        c.line(tx, y, tx, y + 2.2 * mm)


def bindella(c, x, y, v, link, seriale=""):
    w, h = BINDELLA
    c.setFillColor(BIANCO)
    c.setStrokeColor(FILO)
    c.setLineWidth(0.5)
    c.roundRect(x, y, w, h, 2.5 * mm, stroke=1, fill=1)
    _qr(c, link, x + 3 * mm, y + 3 * mm, 24 * mm)
    tx, larghezza = x + 30 * mm, 27 * mm
    _logo(c, tx, y + h - 6.5 * mm, 7, ASFALTO)
    c.setFillColor(ASFALTO)
    c.setFont("Helvetica-Bold", 8)
    righe = simpleSplit(f"{v.marca or ''} {v.modello or ''}".strip() or "Veicolo", "Helvetica-Bold", 8, larghezza)[:2]
    ry = y + h - 12 * mm
    for r in righe:
        c.drawString(tx, ry, r)
        ry -= 3.4 * mm
    vin = v.vin or ""
    c.setFont("Courier-Bold", 9)
    c.drawString(tx, y + 8.5 * mm, "…" + vin[-8:])
    c.setFont("Helvetica", 6)
    c.setFillColor(GRIGIO)
    sotto = " · ".join(p for p in ((v.colore or "")[:16], seriale) if p)
    c.drawString(tx, y + 4 * mm, sotto[:34])


def pdf(cornici, bindelle, formato):
    """cornici: [(CorniceVin, Veicolo, link)], bindelle: [(Veicolo, link, seriale)]. Ritorna BytesIO."""
    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setTitle("Etichette Getvingo")
    if formato == "misura":
        for cv, v, link in cornici:
            c.setPageSize(CORNICE)
            cornice(c, 0, 0, cv, v, link)
            c.showPage()
        for v, link, seriale in bindelle:
            c.setPageSize(BINDELLA)
            bindella(c, 0, 0, v, link, seriale)
            c.showPage()
    else:
        pw, ph = A4
        # cornici: 3 per foglio, centrate
        for i, (cv, v, link) in enumerate(cornici):
            k = i % 3
            if k == 0 and i:
                c.showPage()
            cornice(c, (pw - CORNICE[0]) / 2, ph - 15 * mm - (k + 1) * CORNICE[1] - k * 12 * mm, cv, v, link)
        if cornici:
            c.showPage()
        # bindelle: 3 colonne × 8 righe
        bw, bh = BINDELLA
        x0 = (pw - (3 * bw + 2 * 5 * mm)) / 2
        for i, (v, link, seriale) in enumerate(bindelle):
            k = i % 24
            if k == 0 and i:
                c.showPage()
            r, col = divmod(k, 3)
            bindella(c, x0 + col * (bw + 5 * mm), ph - 15 * mm - (r + 1) * bh - r * 4 * mm, v, link, seriale)
        if bindelle:
            c.showPage()
    if not cornici and not bindelle:
        c.showPage()
    c.save()
    buf.seek(0)
    return buf

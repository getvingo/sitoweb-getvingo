"""Riepilogo delle autorizzazioni di un dealer (12/12/2026, richiesta dell'utente: "un file generabile per ogni
concessionaria con il riassunto delle autorizzazioni, per ogni utente cosa può fare e cosa non può fare").

Una sola fonte (righe_utenti) per il PDF da stampare e il file per Excel: per ogni account le attività che può fare
e quelle che non può fare, con il motivo (non nel pacchetto, spenta per la sua tipologia, autorizzazione non data,
solo l'amministratore)."""
import csv
import io
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from . import funzioni
from .models import Utente, adesso

# Comprese per tutti gli account interni, in ogni pacchetto (non si spengono)
SEMPRE_INTERNI = ["Veicoli in stock con la mappa", "Tocco dell'adesivo NFC", "Emettere e chiudere i DDT con le firme"]
# Funzioni che stanno in Gestione: solo l'amministratore
SOLO_ADMIN = {"trasferimento", "import_gestionale", "catalogo", "adesivi_telefono", "strumenti_test"}
# Il venditore non muove le auto e non gestisce lavorazioni, preparazioni e danni (23/11/2026)
NON_VENDITORE = {"lavorazioni", "preparazione", "danni", "ddt_multiplo"}
# Cosa fa sempre un partner lavorazioni
PARTNER = ["Vedere le auto che ha da lui", "Confermare l'arrivo delle auto", "Segnare la fine dei lavori",
           "Preparare il DDT di rientro", "Rispondere ai solleciti"]

VERDE, ROSSO, GRIGIO = colors.HexColor("#007A4E"), colors.HexColor("#B42318"), colors.HexColor("#5A6672")


def _attivita(org, ruolo):
    """(può, non_può) per una tipologia (anche una in più: vale la sua base per le regole fisse)."""
    chiave, ruolo = ruolo, funzioni.base_di(ruolo, org) or ruolo
    if ruolo == "fornitore":
        return [(n, "") for n in PARTNER], [("Tutto il resto del portale del dealer", "vede solo le sue auto")]
    st = funzioni.stato(org)
    spente = set(funzioni.mansioni(org).get(chiave, {}).get("spente", []))
    perm = funzioni.permessi(org, chiave)
    puo = [(n, "compreso per tutti") for n in SEMPRE_INTERNI]
    non = []
    for chiave, area, nome, descr, icona, _ in funzioni.CATALOGO:
        if chiave == "assistente_ia" and not st[chiave]:
            continue  # tolto da tutti i pacchetti per ora: non si elenca
        if not st[chiave]:
            non.append((nome, "non compresa nel pacchetto del dealer"))
        elif ruolo != "admin" and chiave in SOLO_ADMIN:
            non.append((nome, "solo l'amministratore"))
        elif ruolo == "venditore" and chiave in NON_VENDITORE:
            non.append((nome, "non prevista per il venditore"))
        elif chiave in spente:
            non.append((nome, "spenta per questa tipologia"))
        elif chiave in ("statistiche", "file") and not perm.get("statistiche"):
            non.append((nome, "serve l'autorizzazione alle statistiche"))
        else:
            puo.append((nome, area.lower()))
    for chiave, nome, descr, funzione in funzioni.AUTORIZZAZIONI:
        if chiave == "statistiche":
            continue  # già nelle funzioni
        if funzione is not None and (not st[funzione] or funzione in spente):
            non.append((nome, f"{funzioni.NOMI[funzione]} non attiva"))
        elif perm.get(chiave):
            puo.append((nome, "autorizzazione"))
        else:
            non.append((nome, "autorizzazione non data"))
    if ruolo == "admin":
        puo.append(("Gestione del portale (utenti, sedi, partner, vettori, dati aziendali)", "solo l'amministratore"))
    else:
        non.append(("Gestione del portale (utenti, sedi, partner, vettori, dati aziendali)", "solo l'amministratore"))
    return puo, non


def righe_utenti(org, utenti):
    """[(utente, tipologia, per Getvingo, può, non può)] in ordine di tipologia e nome."""
    tipi = funzioni.ordine_tipologie(org)
    ordine = {r: i for i, r in enumerate(["admin"] + [r for r in tipi if r != "admin"])}
    cache = {}
    out = []
    for u in sorted(utenti, key=lambda u: (ordine.get(u.tipo, 99), (u.nome or "").lower())):
        if u.tipo not in cache:
            cache[u.tipo] = _attivita(org, u.tipo)
        puo, non = cache[u.tipo]
        out.append((u, funzioni.nome_ruolo(u.tipo, org), Utente.RUOLI.get(u.ruolo, u.ruolo), puo, non))
    return out


def _dove(u):
    """Partner per cui lavora (account dei partner) o sede di lavoro (dipendenti)."""
    if u.ruolo == "fornitore":
        return u.sede.nome if u.sede else ""
    return u.sede_lavoro.nome if u.sede_lavoro else ""


def _stato(u):
    if not u.attivo:
        return "disattivato"
    return "invito in attesa" if getattr(u, "invito_in_attesa", False) else "attivo"


def csv_riepilogo(org, utenti):
    """Una riga per account e attività (Può / Non può e il motivo): si filtra in Excel."""
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["Account", "Email", "Stato", "Tipologia", "Tipologia per Getvingo", "Mansione", "Dove lavora",
                "Attività", "Può farla", "Nota"])
    for u, tipo, tipo_g, puo, non in righe_utenti(org, utenti):
        dati = [u.nome, u.email, _stato(u), tipo, tipo_g, u.qualifica or "", _dove(u)]
        for nome, nota in puo:
            w.writerow(dati + [nome, "Sì", nota])
        for nome, nota in non:
            w.writerow(dati + [nome, "No", nota])
    return "﻿" + buf.getvalue()


def pdf_riepilogo(org, utenti, pacchetto=None):
    """A4 verticale: intestazione con dealer, pacchetto e data; un blocco per tipologia con i suoi account e Può fare / Non può fare."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=16 * mm, rightMargin=16 * mm, topMargin=16 * mm,
                            bottomMargin=16 * mm, title=f"Autorizzazioni · {org.nome}", author="Getvingo")
    s_tit = ParagraphStyle("t", fontName="Helvetica-Bold", fontSize=18, leading=22, spaceAfter=4)
    s_sotto = ParagraphStyle("s", fontName="Helvetica", fontSize=10, leading=14, textColor=GRIGIO)
    s_nome = ParagraphStyle("n", fontName="Helvetica-Bold", fontSize=12, leading=15)
    s_col = ParagraphStyle("c", fontName="Helvetica-Bold", fontSize=9.5, leading=12)
    s_voce = ParagraphStyle("v", fontName="Helvetica", fontSize=9, leading=12)

    def lista(voci, colore):
        righe = []
        for nome, nota in voci:
            testo = f'<font color="{colore.hexval().replace("0x", "#")}" size="12">•</font> {escape(nome)}'
            if nota:
                testo += f' <font size="8" color="#5A6672">· {escape(nota)}</font>'
            righe.append(Paragraph(testo, s_voce))
        return righe

    storia = [Paragraph(f"Autorizzazioni degli account · {escape(org.nome)}", s_tit),
              Paragraph(f"Pacchetto: {escape(pacchetto or 'nessun pacchetto applicato')} · generato da Getvingo il "
                        f"{adesso():%d/%m/%Y alle %H:%M} · {len(utenti)} account", s_sotto),
              Paragraph("Le autorizzazioni valgono per tipologia: tutti gli account della stessa tipologia possono fare "
                        "le stesse cose. Le cambia Getvingo dalla scheda Funzioni del dealer.", s_sotto),
              Spacer(1, 8 * mm)]
    larghezza = A4[0] - 32 * mm
    s_cella = ParagraphStyle("e", fontName="Helvetica", fontSize=9, leading=11.5)
    gruppi = {}
    for u, tipo, tipo_g, puo, non in righe_utenti(org, utenti):
        gruppi.setdefault(u.tipo, (tipo, tipo_g, puo, non, []))[4].append(u)
    for ruolo, (tipo, tipo_g, puo, non, persone) in gruppi.items():
        titolo = escape(tipo) + (f' <font size="9" color="#5A6672">per Getvingo: {escape(tipo_g)}</font>' if tipo != tipo_g else "")
        titolo += f' <font size="9" color="#5A6672">· {len(persone)} account</font>'
        partner = funzioni.base_di(ruolo, org) == "fornitore"
        righe = [[Paragraph("<b>Account</b>", s_cella), Paragraph("<b>Email</b>", s_cella),
                  Paragraph("<b>" + ("Partner" if partner else "Mansione · sede") + "</b>", s_cella)]]
        for u in persone:
            terza = " · ".join(x for x in (u.qualifica or "", _dove(u), _stato(u)) if x)
            righe.append([Paragraph(escape(u.nome), s_cella), Paragraph(escape(u.email), s_cella),
                          Paragraph(escape(terza), s_cella)])
        account = Table(righe, colWidths=[larghezza * .34, larghezza * .40, larghezza * .26], repeatRows=1)
        account.setStyle(TableStyle([
            ("LINEBELOW", (0, 0), (-1, -1), 0.4, colors.HexColor("#E3E6E1")),
            ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]))
        tabella = Table([[Paragraph("Può fare", s_col), Paragraph("Non può fare", s_col)],
                         [lista(puo, VERDE), lista(non, ROSSO)]],
                        colWidths=[larghezza / 2] * 2)
        tabella.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LINEBELOW", (0, 0), (-1, 0), 0.6, colors.HexColor("#C9CEC8")),
            ("BACKGROUND", (0, 0), (0, 0), colors.HexColor("#E6F4EE")),
            ("BACKGROUND", (1, 0), (1, 0), colors.HexColor("#FDECEA")),
            ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("BOX", (0, 0), (-1, -1), 0.6, colors.HexColor("#C9CEC8")),
        ]))
        storia.append(KeepTogether([Paragraph(titolo, s_nome), Spacer(1, 2 * mm), account, Spacer(1, 3 * mm), tabella]))
        storia.append(Spacer(1, 8 * mm))

    def piede(canvas, documento):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(GRIGIO)
        canvas.drawString(16 * mm, 9 * mm, f"Getvingo · autorizzazioni di {org.nome}")
        canvas.drawRightString(A4[0] - 16 * mm, 9 * mm, f"pagina {documento.page}")
        canvas.restoreState()

    doc.build(storia, onFirstPage=piede, onLaterPages=piede)
    return buf.getvalue()

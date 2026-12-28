import os
import re
from collections import Counter
import time
import uuid
from datetime import date, datetime, time as ora_del_giorno, timedelta
from functools import wraps
from itertools import groupby

from flask import (Blueprint, Response, abort, current_app, flash, g, jsonify, redirect,
                   render_template, request, send_file, send_from_directory, session, url_for)
from sqlalchemy import and_, func, not_, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased

from . import adesivi_digitali
from . import copie
from . import ddt as ddt_pdf_mod
from . import ia
from . import in_arrivo
from . import marchi
from . import uniforma
from . import funzioni
from . import inquadrato
from . import servizi
from . import vin as vin_mod
from .auth import login_richiesto, nuova_sessione, percorso_interno, ruolo_richiesto
from .models import (Azione, Danno, DannoFoto, Ddt, ImportazioneGestionale, Movimento, Preparazione, Sede, Sollecito, Tag, Utente,
                     Veicolo, Vettore, adesso, db)
from .servizi import Vietato

bp = Blueprint("main", __name__)

ORE_RITIRO = [4, 8, 24, 48, 72]
GIORNI_SETTIMANA = ["lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato", "domenica"]


# 23/11/2026, richiesta dell'utente: il venditore "non deve vedere le cose di tutti e le cose legate alla gestione
# delle movimentazioni e dello stock". Pagine e comandi che non gli servono: rispondono "non disponibile".
PAGINE_NON_VENDITORE = {
    "lavorazioni", "lavorazione_completata", "prepara_rientro", "stima_lavorazione", "sollecito", "preparazione",
    "avvia_preparazione", "elimina_preparazione", "scadenza_preparazione", "sede_consegna", "consegna",
    "calendario_completo", "tocco_passo", "sposta", "profilo_guida", "arrivo_da_tap", "abbina", "nuova_auto",
    "modifica_auto", "abbina_esistente", "partenza", "riposiziona", "ddt_multiplo",
    "ddt_multiplo_raccolta", "api_ddt_multiplo", "ddt_modifica", "ddt_presa_in_carico", "ddt_rinnova", "ddt_arrivo",
    "ddt_lavorazione", "ddt_lavorazione_completata", "ddt_annulla", "danni", "risolvi_danno",
    "stato_vetture", "analisi", "situazione_piazzale", "trasferisci_veicolo", "trasferimenti", "decidi_trasferimento",
    "elimina_veicolo", "assistente_ddt",
    "demo_tocco"}


@bp.before_request
def _limiti_del_venditore():
    u = g.get("utente")
    if u is not None and u.ruolo == "venditore" and (request.endpoint or "").split(".")[-1] in PAGINE_NON_VENDITORE:
        abort(403, "Il venditore vede i suoi veicoli e quelli liberi da vendere; movimentazioni, DDT, lavorazioni "
                   "e preparazioni le gestiscono le altre mansioni.")


def serve_permesso(azione, motivo):
    """22/11/2026: la mansione deve avere il permesso (Utente.PERMESSI); i partner passano ai controlli di sempre."""
    if g.utente.interno and not g.utente.puo(azione):
        abort(403, motivo)


def solo_interni(view):
    """Pagine riservate al personale della concessionaria (non ai fornitori)."""
    @wraps(view)
    @login_richiesto
    def wrapper(*args, **kwargs):
        if not g.utente.interno:
            abort(403)
        return view(*args, **kwargs)
    return wrapper


# la posizione rilevata al tocco NFC vale per i passaggi che lo seguono (abbinamento, partenza, arrivo…)
VALIDITA_TOCCO_S = 15 * 60


def _posizione_tocco():
    """Posizione dell'ultimo tocco NFC di questo utente, se recente; altrimenti (None, None)."""
    t = session.get("posizione_tocco") or {}
    if t and time.time() - t.get("at", 0) <= VALIDITA_TOCCO_S:
        return t["lat"], t["lon"]
    return None, None


def _precisione(valore):
    try:
        return float(valore)
    except (TypeError, ValueError):
        return None


def _coord(usa_tocco=True):
    """Lat/lon inviati dal telefono; se il modulo non li ha (il GPS si chiede solo al tocco NFC)
    vale la posizione dell'ultimo tocco recente.
    13/12/2026, richiesta dell'utente: vale solo la posizione esatta (precisione "acc" entro
    servizi.PRECISIONE_MAX_M); quella approssimativa si scarta come se mancasse (g.posizione_imprecisa)."""
    try:
        lat, lon = float(request.form["lat"]), float(request.form["lon"])
    except (KeyError, ValueError):
        return _posizione_tocco() if usa_tocco else (None, None)
    acc = _precisione(request.form.get("acc"))
    if not servizi.posizione_esatta(acc) and not current_app.config["DEMO"]:
        g.posizione_imprecisa = round(acc) if acc is not None else None
        return _posizione_tocco() if usa_tocco else (None, None)
    g.precisione = acc
    return lat, lon


def _offri_annulla(veicolo_id):
    """Dopo un'azione fatta dal telefono compare per pochi secondi "Annulla" (servizi.annullabile_subito)."""
    a = (Azione.query.filter_by(veicolo_id=veicolo_id, utente_id=g.utente.id, ripristinata_at=None)
         .order_by(Azione.id.desc()).first())
    if a is not None and servizi.annullabile_subito(a, g.utente):
        session["annulla"] = a.id


@bp.app_context_processor
def _barra_laterale():
    """Barra laterale da computer (design B1, 22/11/2026): conteggi chiamati solo quando la barra si disegna."""
    from . import dashboard
    return {"stati_vetture": dashboard.stati_vetture}


@bp.app_context_processor
def _assistente():
    """ia_disponibile(): l'assistente (Claude, account Getvingo) è attivo sul server (03/12/2026 sera)."""
    return {"ia_disponibile": ia.disponibile}


@bp.app_context_processor
def _annulla_subito():
    def annulla_subito():
        """(azione, secondi rimasti) da offrire una volta sola nella pagina che segue l'azione, o None."""
        aid = session.pop("annulla", None) if getattr(g, "utente", None) else None
        a = db.session.get(Azione, aid) if aid else None
        if a is None or not servizi.annullabile_subito(a, g.utente):
            return None
        rimasti = servizi.ANNULLA_SUBITO_S - 10 - int((adesso() - a.at).total_seconds())
        return (a, rimasti) if rimasti > 2 else None
    return {"annulla_subito": annulla_subito}


def _movimenti(stato):
    """Movimenti in un certo stato, esclusi quelli con DDT cancellato."""
    return (Movimento.query.join(Ddt, Movimento.ddt_id == Ddt.id).filter(Movimento.stato == stato, Ddt.annullato_at.is_(None)))


def _dati_movimento(conducente_obbligatorio=True, manca_conducente="Indica chi sposta il mezzo."):
    """Legge e valida i campi del modulo di partenza/modifica DDT.
    Restituisce (dati, errore)."""
    dati = {
        "a_sede_id": request.form.get("a_sede_id", type=int),
        "causale": request.form.get("causale", ""),
        "vettore_id": request.form.get("vettore_id", type=int),
        "conducente": request.form.get("conducente", "").strip()[:120],
        "lavorazione": request.form.get("lavorazione", ""),
        "lavorazione_note": request.form.get("lavorazione_note", "").strip()[:300],
        "mezzo": request.form.get("mezzo", ""),
    }
    if not dati["a_sede_id"] or not db.session.get(Sede, dati["a_sede_id"]):
        return None, "Scegli la destinazione."
    if dati["causale"] not in Movimento.CAUSALI + Movimento.CAUSALI_STORICHE:
        return None, "Scegli la causale."
    if not dati["vettore_id"] or not db.session.get(Vettore, dati["vettore_id"]):
        return None, "Scegli il vettore."
    if conducente_obbligatorio and not dati["conducente"]:
        return None, manca_conducente
    if dati["lavorazione"] not in Movimento.LAVORAZIONI:
        return None, "Scegli la lavorazione da fare."
    if dati["lavorazione"] != Movimento.NESSUNA and not dati["lavorazione_note"]:
        return None, "Scrivi i dettagli della lavorazione da fare."
    if dati["mezzo"] not in Movimento.MEZZI:
        return None, "Indica come viaggia l'auto (su strada, bisarca, carro attrezzi…)."
    return dati, None


def _contesto_modulo(escludi_sede_id=None):
    """Opzioni per il modulo movimento, con destinazioni raggruppate per tipo."""
    sedi = (Sede.query.filter(Sede.attiva.is_(True), Sede.id != (escludi_sede_id or 0))
            .order_by(Sede.tipo != "propria", Sede.tipo, Sede.nome).all())
    if g.utente.interno:
        nomi = [u.nome for u in Utente.query.filter_by(attivo=True, supporto=False).order_by(Utente.nome) if u.interno]
    else:
        nomi = [u.nome for u in Utente.query.filter_by(attivo=True, sede_id=g.utente.sede_id)]
    return {
        "gruppi_sedi": [(Sede.TIPI[t], list(s)) for t, s in groupby(sedi, key=lambda s: s.tipo)],
        "vettori": Vettore.query.filter_by(attivo=True).order_by(Vettore.nome).all(),
        "causali": Movimento.CAUSALI,
        "lavorazioni": Movimento.LAVORAZIONI,
        "mezzi": Movimento.MEZZI,
        "nomi_utenti": nomi,
    }


def _ddt_visibile(ddt_id):
    documento = db.get_or_404(Ddt, ddt_id)
    if not servizi.puo_vedere(documento, g.utente):
        abort(403)
    return documento


def _veicolo_visibile(veicolo_id):
    v = db.get_or_404(Veicolo, veicolo_id)
    if not servizi.puo_vedere_veicolo(v, g.utente):
        abort(403)
    return v


def _torna_al_ddt(documento):
    return redirect(url_for("main.ddt_dettaglio", ddt_id=documento.id))


def _da_consegnare():
    """Auto pronte, ferme o in viaggio con l'ultimo DDT: restano visibili fino alla consegna."""
    attive = Veicolo.query.filter(Veicolo.in_stock).order_by(Veicolo.id).all()
    return [v for v in attive if v.da_consegnare]


def _scelta_prep():
    """Slot sceglibili per la preparazione (14/11/2026): dal prossimo giorno lavorativo al decimo."""
    inizio, _ = servizi.intervallo_slot_scelta()
    return _scelta_slot({s: p.veicolo.descrizione for s, p in servizi.slot_occupati_preparazione().items()},
                        servizi.GIORNI_PER_PREPARARE, da=inizio)


def _scelta_slot(occupati, giorni_lavorativi=15, da=None):
    """Giorni e slot di 30 minuti per scegliere un orario. occupati = {inizio: chi lo occupa}, oppure
    {inizio: {sede_id: chi}} quando l'occupazione dipende dalla sede scelta (consegne)."""
    return [{"data": giorno, "breve": GIORNI_SETTIMANA[giorno.weekday()][:3], "mese": MESI[giorno.month - 1][:3],
             "lungo": f"{GIORNI_SETTIMANA[giorno.weekday()]} {giorno.day} {MESI[giorno.month - 1]}",
             "slot": [{"at": s, "occupato": occupati.get(s)} for s in slot]}
            for giorno, slot in servizi.giorni_con_slot(da=da, giorni_lavorativi=giorni_lavorativi)]


def _per_fase(*fasi):
    """Veicoli (non consegnati) nelle fasi indicate, calcolate sul momento."""
    attivi = Veicolo.query.filter(Veicolo.in_stock).order_by(Veicolo.id).all()
    return [v for v in attivi if v.fase in fasi]


def _opzioni(valori, *, attuale=""):
    """Opzioni di un filtro: solo i valori davvero presenti (ordinati, senza vuoti).
    Il valore già scelto resta sempre selezionabile."""
    insieme = sorted({v for v in valori if v}, key=lambda x: str(x).lower())
    if attuale and attuale not in insieme:
        insieme.append(attuale)
    return insieme


def _filtra_veicoli(veicoli, f):
    """Applica i filtri comuni (tipologia, marca, modello, colore, stato, sede) a una lista."""
    out = []
    for v in veicoli:
        if f.get("tipologia") and v.tipologia != f["tipologia"]:
            continue
        if f.get("marca") and (v.marca or "").lower() != f["marca"].lower():
            continue
        if f.get("modello") and (v.modello or "").lower() != f["modello"].lower():
            continue
        if f.get("colore") and (v.colore or "").lower() != f["colore"].lower():
            continue
        if f.get("fase") and v.fase != f["fase"]:
            continue
        if f.get("sede") and str(v.sede_id) != f["sede"]:
            continue
        out.append(v)
    return out


def _filtri_veicoli(veicoli, f):
    """Opzioni presenti per ogni filtro, calcolate sui veicoli già filtrati dagli altri criteri."""
    def senza(chiave):
        return _filtra_veicoli(veicoli, {k: v for k, v in f.items() if k != chiave})
    return {
        "tipologia": [(k, Veicolo.TIPOLOGIE[k]) for k in _opzioni((v.tipologia for v in senza("tipologia")),
                                                                    attuale=f.get("tipologia"))],
        "marca": _opzioni((v.marca for v in senza("marca")), attuale=f.get("marca")),
        "modello": _opzioni((v.modello for v in senza("modello")), attuale=f.get("modello")),
        "colore": _opzioni((v.colore for v in senza("colore")), attuale=f.get("colore")),
        "fase": [(k, n) for k, n in Veicolo.FASI.items()
                 if k in {v.fase for v in senza("fase")} or k == f.get("fase")],
        "sede": sorted({(str(v.sede.id), v.sede.nome) for v in senza("sede") if v.sede}, key=lambda x: x[1]),
    }


CHIAVI_FILTRO = ("tipologia", "marca", "modello", "colore", "fase", "sede")


# ---------------------------------------------------------------- panoramica

RUOLI_PREPARAZIONE = ("preparatore", "consegne", "admin")  # vedono preparazioni e calendario dal telefono


def _eventi_calendario(dal, al, tipi=("preparazione", "lavorazione")):
    """Tutti i calendari di quando le auto saranno pronte (Home da computer e telefono, Calendario completo;
    14/11/2026): preparazioni e fine lavori dei fornitori tra le date dal e al (incluse).
    stato: "previsto" (non ancora pronta), "ritardo" (oltre l'orario o la stima: sta su oggi),
    "anticipo" (finita prima del previsto: sta nel giorno in cui è stata finita)."""
    oggi, ora = adesso().date(), adesso()
    out = []

    def aggiungi(giorno, at, tipo, stato, v, cosa, orario, url, m=None):
        if dal <= giorno <= al:
            out.append({"data": giorno, "at": at, "tipo": tipo, "stato": stato, "v": v, "cosa": cosa, "ora": orario, "url": url,
                        "m": m})

    if "preparazione" in tipi and funzioni.del_dealer("preparazione"):
        for p in Preparazione.query.filter(Preparazione.pronta_entro_at.isnot(None)):
            url = url_for("main.veicolo", veicolo_id=p.veicolo_id)
            if p.completata_at is None:
                rit = p.pronta_entro_at < ora
                aggiungi(max(p.pronta_entro_at.date(), oggi), p.pronta_entro_at, "preparazione", "ritardo" if rit else "previsto",
                         p.veicolo, f"doveva essere pronta {p.pronta_entro_at:%d/%m %H:%M}" if rit else "pronta per la consegna",
                         p.pronta_entro_at.strftime("%H:%M"), url)
            elif p.completata_at < p.pronta_entro_at:
                aggiungi(p.completata_at.date(), p.completata_at, "preparazione", "anticipo", p.veicolo,
                         f"pronta in anticipo · prevista {p.pronta_entro_at:%d/%m %H:%M}", p.completata_at.strftime("%H:%M"), url)
    if "lavorazione" in tipi:
        for _, elenco in servizi.presso_fornitori():
            for v, m in elenco:
                if not (m and m.con_lavorazione) or m.lavorazione_completata_at or not m.lavorazione_prevista_at:
                    continue
                aggiungi(max(m.lavorazione_prevista_at.date(), oggi), m.lavorazione_prevista_at, "lavorazione",
                         "ritardo" if m.giorni_ritardo else "previsto", v,
                         "fine lavori · " + m.sede_arrivo_effettiva.nome + (f" · in ritardo di {m.giorni_ritardo} gg" if m.giorni_ritardo else ""),
                         m.lavorazione_prevista_at.strftime("%H:%M"), url_for("main.veicolo", veicolo_id=v.id))
        finite = (Movimento.query.filter(Movimento.valido(), Movimento.lavorazione_completata_at.isnot(None),
                                         Movimento.lavorazione_completata_at >= datetime.combine(dal, datetime.min.time()))
                  .all())
        for m in finite:
            if m.con_lavorazione and m.lavorazione_prevista_at and m.lavorazione_completata_at < m.lavorazione_prevista_at:
                aggiungi(m.lavorazione_completata_at.date(), m.lavorazione_completata_at, "lavorazione", "anticipo", m.veicolo,
                         f"{m.sede_arrivo_effettiva.nome} · finita in anticipo (prevista {m.lavorazione_prevista_at:%d/%m %H:%M})",
                         "finita", url_for("main.veicolo", veicolo_id=m.veicolo_id))
    if "consegna" in tipi:  # 23/11/2026: appuntamenti di consegna al cliente finale
        for v in Veicolo.query.filter(Veicolo.consegna_prevista_at.isnot(None), Veicolo.in_stock):
            q = v.consegna_prevista_at
            rit = q < ora
            aggiungi(max(q.date(), oggi) if rit else q.date(), q, "consegna", "ritardo" if rit else "previsto", v,
                     (v.cliente_nome or "cliente da indicare") + (f" · {v.consegna_sede.nome}" if v.consegna_sede else "")
                     + ("" if v.da_consegnare else " · non ancora pronta"),
                     q.strftime("%H:%M"), url_for("main.veicolo", veicolo_id=v.id) + "#consegna")
    if "ritiro" in tipi:  # 23/12/2026: ritiri programmati (DDT predisposti), uno per DDT anche se multiplo
        visti = set()
        for m in (Movimento.query.join(Ddt, Movimento.ddt_id == Ddt.id)
                  .filter(Ddt.annullato_at.is_(None), Movimento.stato == "predisposto", Movimento.ritiro_entro_at.isnot(None))):
            if m.ddt_id in visti:
                continue
            visti.add(m.ddt_id)
            q = m.ritiro_entro_at
            aggiungi(q.date(), q, "ritiro", "ritardo" if m.oltre_orario else "previsto", m.veicolo,
                     f"{m.da_sede.nome if m.da_sede else '—'} → {m.a_sede.nome if m.a_sede else '—'}"
                     + (f" · {m.assegnato_a.nome}" if m.assegnato_a else " · da assegnare"),
                     q.strftime("%H:%M"), url_for("main.ddt_dettaglio", ddt_id=m.ddt_id), m=m)
    ordine = {"ritardo": 0, "anticipo": 1, "previsto": 2}
    out.sort(key=lambda e: (e["data"], ordine[e["stato"]], e["tipo"] != "preparazione", e["at"]))
    return out


def _eventi_pronte(tipi=("preparazione", "lavorazione")):
    """Eventi del calendario dal telefono: da un mese fa a due mesi avanti, in forma semplice per il browser."""
    oggi = adesso().date()
    return [{"d": e["data"].isoformat(), "t": e["tipo"], "s": e["stato"], "r": e["stato"] == "ritardo", "n": e["v"].descrizione,
             "o": e["ora"], "c": e["cosa"], "u": e["url"]}
            for e in _eventi_calendario(oggi - timedelta(days=31), oggi + timedelta(days=62), tipi)
            if e["stato"] != "ritardo"]  # 14/11/2026 sera: i ritardi stanno in "Da fare", come da computer


def _home_telefono():
    """Home dal telefono (14/11/2026 sera): "Da fare" è lo stesso del computer (`_da_fare_home`, con la vista
    iniziale per mansione), poi "I tuoi lavori" senza le auto già in Da fare, poi il calendario: per il
    Preparatore solo le preparazioni. Prima c'erano "Da andare a prendere", "Fornitori in ritardo" e
    "In preparazione" per mansione: erano le stesse auto di Da fare."""
    ruolo = g.utente.ruolo
    tipi = ("preparazione",) if ruolo == "preparatore" else ("preparazione", "lavorazione")
    return {"eventi_cal": _eventi_pronte(tipi=tipi), "oggi_iso": adesso().date().isoformat(),
            "cal_solo_prep": ruolo == "preparatore"}


def _da_fare_per_te(quante=5):
    """Home dal telefono (12/11/2026): solo le cose di chi guarda (ritiri assegnati a lui, viaggi che ha in
    corso, passi di preparazione per il Preparatore). Il quadro di tutta la concessionaria resta sotto."""
    voci = []
    for m in _movimenti("predisposto").filter(Movimento.assegnato_a_id == g.utente.id).order_by(Movimento.ritiro_entro_at):
        voci.append({"tipo": "da_ritirare", "titolo": "Ritiro assegnato a te", "v": m.veicolo,
                     "testo": f"da {m.da_sede.nome if m.da_sede else '—'} a {m.a_sede.nome}",
                     "url": url_for("main.tocco_scelta", veicolo_id=m.veicolo_id)})
    for m in _movimenti("aperto").filter(Movimento.partenza_utente_id == g.utente.id).order_by(Movimento.partenza_at):
        voci.append({"tipo": "in_viaggio", "titolo": "In viaggio con te", "v": m.veicolo,
                     "testo": f"verso {m.a_sede.nome} · all'arrivo inquadra l'adesivo",
                     "url": url_for("main.arrivo_da_tap", ddt_id=m.ddt_id)})
    if g.utente.ruolo == "preparatore" and funzioni.del_dealer("preparazione"):
        for prep in (Preparazione.query.filter_by(completata_at=None)
                     .order_by(Preparazione.pronta_entro_at.is_(None), Preparazione.pronta_entro_at).limit(quante)):
            voci.append({"tipo": "preparazione", "titolo": prep.prossima_fase, "v": prep.veicolo,
                         "testo": f"attività {len(prep.fasi) + 1} di {len(Preparazione.FASI)}"
                         + (f" · pronta entro {prep.pronta_entro_at:%d/%m %H:%M}" if prep.pronta_entro_at else ""),
                         "url": url_for("main.tocco_scelta", veicolo_id=prep.veicolo_id)})
    return voci[:quante]


FASCE_DA_FARE = (("adesso", "Adesso", "attenzione"), ("oggi", "Oggi", "orologio"), ("prossimi", "Prossimi giorni", "bandiera"))
REPARTI_DA_FARE = {"posizione": ("Senza DDT", "pin"), "viaggi": ("Viaggio", "camion"), "ritiri": ("Ritiro", "ritiro"), "lavorazioni": ("Lavorazione", "chiave"),
                   "preparazione": ("Preparazione", "brilla"), "consegna": ("Consegna", "bandiera"), "arrivo": ("In arrivo", "camion")}


def _da_fare_home(gruppi, attivi, per_veicolo=False, ids=None):
    """"Da fare" della Home da computer (14/11/2026 sera): solo ciò che chiede un intervento, in tre fasce di
    urgenza (Adesso · Oggi · Prossimi giorni), una voce per auto (la più urgente) con l'azione da fare sulla riga.
    Le preparazioni regolari e le fini previste di oggi non ci sono: stanno in "Pronte oggi".
    "Solo le mie" (di base per tutti; ?mie=0 = tutte): le voci che toccano a chi guarda, per persona (ritiro assegnato, DDT creato o viaggio
    partito da lui, auto di cui è il venditore) o per mansione (Preparatore → preparazioni, Consegne → ritiri e
    consegne, Backoffice e Resp. commerciale → lavorazioni e consegne). Restituisce (fasce, totale, solo_mie)."""
    io, ruolo = g.utente.id, g.utente.ruolo
    ordine_fascia = {"adesso": 0, "oggi": 1, "prossimi": 2}
    voci = {}

    from . import dashboard as _dash

    def aggiungi(reparto, fascia, etichetta, v, testo, url, azione=None, persone=(), ruoli=(), permesso=None):
        if ids is not None and not _dash.della_sede(v, ids):
            return  # 13/12/2026 sera: in Home scelta una sede, solo le sue auto
        if permesso and azione and g.utente.interno and not g.utente.puo(permesso):
            azione = ("Apri la scheda", url)  # 22/11/2026: chi non può farlo vede la voce, non il comando
        # 22/11/2026: "mia" per persona. 24/11/2026, richiesta dell'utente: anche per mansione quando il lavoro non
        # è ancora di una persona precisa (persone vuote): preparatore → preparazioni, consegne → ritiri senza
        # incaricato, auto da spostare e consegne da fissare, backoffice → lavorazioni e consegne
        incaricati = [p for p in persone if p]
        x = {"reparto": reparto, "fascia": fascia, "etichetta": etichetta, "v": v, "testo": testo, "url": url,
             "azione": azione, "mia": io in incaricati or (v.venditore_id == io) or (not incaricati and ruolo in ruoli)}
        # 29/11/2026, richiesta dell'utente: ogni voce apre una schermata che spiega cosa succede e cosa fare
        # (la lavorazione in ritardo apre la pagina del sollecito)
        x["dettaglio"] = (url_for("main.sollecito_pagina", mov_id=v.arrivo_qui.id)
                          if reparto == "lavorazioni" and etichetta == "In ritardo" and v.arrivo_qui
                          else url_for("main.da_fare_dettaglio", veicolo_id=v.id))
        if v.id not in voci or ordine_fascia[fascia] < ordine_fascia[voci[v.id]["fascia"]]:
            voci[v.id] = x

    ora = adesso()
    if in_arrivo.accesa():  # 27/12/2026, Beta: veicoli attesi e non arrivati, o spariti dal file del gestionale
        in_arrivo.da_fare(aggiungi)
    # 13/12/2026, richiesta dell'utente: auto trovata lontana dal suo luogo (spostata senza DDT). Prima di tutto,
    # perché finché non è regolarizzata quel telaio non può avere DDT; è "mia" per chi ha toccato l'adesivo per ultimo
    for v in attivi:
        d = v.fuori_posto
        if not d:
            continue
        chi = v.chi_lha_trovata
        url = url_for("main.regolarizza", veicolo_id=v.id)
        aggiungi("posizione", "adesso", "Spostata senza DDT", v,
                 f"Risulta a {servizi._distanza_leggibile(d)} da {v.sede.nome}"
                 + (f" (rilevata il {v.posizione_at:%d/%m alle %H:%M}" + (f" da {chi.nome})" if chi else ")") if v.posizione_at else "")
                 + ": nessun DDT può partire finché non regolarizzi", url, ("Regolarizza", url),
                 persone=(chi.id,) if chi is not None else (), ruoli=("backoffice",))
    # viaggi oltre l'arrivo stimato di più di un'ora: una voce per DDT (il DDT multiplo non si ripete per ogni auto)
    visti = set()
    for v in gruppi["in_viaggio"]:
        m = v.movimento_aperto
        ritardo = servizi.viaggio_in_ritardo(m) if m else None
        if ritardo is not None and ritardo > 60 and m.ddt_id not in visti:
            visti.add(m.ddt_id)
            altre = [x for x in m.ddt.movimenti if x.veicolo_id != v.id]
            ore, (_, stimato) = ritardo // 60, servizi.arrivo_atteso(m)
            tratta = f"da {m.da_sede.nome} a {m.a_sede.nome}" if m.da_sede else f"verso {m.a_sede.nome}"
            partita = f"partita alle {m.partenza_at:%H:%M}" + (f" del {m.partenza_at:%d/%m}" if m.partenza_at.date() != ora.date() else "")
            tratta += f" con altre {len(altre)} auto" if altre else ""
            testo = (f"DDT {m.ddt.sigla} {tratta}: doveva arrivare da {ore} {'ora' if ore == 1 else 'ore'}" if stimato else
                     f"DDT {m.ddt.sigla} {tratta}: in viaggio da oltre {int((ora - m.partenza_at).total_seconds() // 3600)} ore (arrivo non stimabile: manca la posizione di un luogo)") + f" · {partita}"
            url = url_for("main.ddt_dettaglio", ddt_id=m.ddt.id)
            aggiungi("viaggi", "adesso", "Arrivo in ritardo", v, testo, url, ("Verifica il viaggio", url),
                     persone=(m.partenza_utente_id, m.ddt.creato_da_id), ruoli=("consegne",))
    # ritiri predisposti
    tra_un_giorno = ora + timedelta(hours=24)
    for m in _movimenti("predisposto").order_by(Movimento.ritiro_entro_at):
        url = url_for("main.ddt_dettaglio", ddt_id=m.ddt.id)
        mio = m.assegnato_a_id == io
        chi = "" if mio else (f" · lo ritira {m.assegnato_a.nome}" if m.assegnato_a else " · nessuno incaricato")
        persone, ruoli = ((m.assegnato_a_id,) if m.assegnato_a_id else ()), ("consegne", "backoffice")
        if m.oltre_orario:  # 22/11/2026: niente più "scaduto" né rinnovo, solo in ritardo
            aggiungi("ritiri", "adesso", "Ritiro in ritardo" + (" (tuo)" if mio else ""), m.veicolo, f"DDT {m.ddt.sigla}: andava ritirata entro il {m.ritiro_entro_at:%d/%m alle %H:%M}{chi}",
                     url, ("Apri il DDT", url), persone, ruoli)
        elif m.ritiro_entro_at and m.ritiro_entro_at <= tra_un_giorno:
            aggiungi("ritiri", "oggi", "Ritiro assegnato a te" if mio else "Da ritirare", m.veicolo, f"DDT {m.ddt.sigla}: entro le {m.ritiro_entro_at:%H:%M del %d/%m} presso "
                     f"{m.da_sede.nome if m.da_sede else '—'}{chi}", url, ("Apri il DDT", url), persone, ruoli)
        else:
            aggiungi("ritiri", "prossimi", "Ritiro assegnato a te" if mio else "Da ritirare", m.veicolo, f"DDT {m.ddt.sigla}: presso {m.da_sede.nome if m.da_sede else '—'}"
                     + (f" entro il {m.ritiro_entro_at:%d/%m}" if m.ritiro_entro_at else "") + chi, url, ("Apri il DDT", url), persone, ruoli)
    # lavorazioni: stessa regola della pagina Lavorazioni (ritardo sulla fine prevista)
    for v in attivi:
        url = url_for("main.veicolo", veicolo_id=v.id)
        if v.fase == "da_ritirare" and v.movimento_predisposto is None:
            m = v.arrivo_qui
            aggiungi("lavorazioni", "oggi", "Finita, manca il rientro", v,
                     f"{m.lavorazione if m else 'Lavorazione'} finita presso {v.sede.nome}: prepara il DDT di rientro", url,
                     ("Predisponi rientro", url + "#predisponi"), permesso="predisporre", ruoli=("backoffice", "resp_commerciale"))
        elif v.fase == "lavorazione" and v.arrivo_qui and v.arrivo_qui.con_lavorazione and v.arrivo_qui.giorni_ritardo:
            m = v.arrivo_qui
            rit, s = m.giorni_ritardo, m.ultimo_sollecito
            in_attesa = s is not None and not s.risposta_at
            aggiungi("lavorazioni", "adesso", "In ritardo", v,
                     f"{m.lavorazione} presso {v.sede.nome}: in ritardo di {rit} {'giorno' if rit == 1 else 'giorni'} "
                     f"(fine prevista {m.lavorazione_prevista_at:%d/%m})" + (" · sollecitata, in attesa di risposta" if in_attesa else ""),
                     url, ("Vedi il sollecito" if in_attesa else f"Sollecita {v.sede.nome}", url), permesso="fornitori",
                     ruoli=("backoffice", "resp_commerciale"))
    # preparazioni che chiedono qualcosa: bloccate, in ritardo, senza orario
    for prep in (Preparazione.query.filter_by(completata_at=None).order_by(Preparazione.creata_at)
                 if funzioni.del_dealer("preparazione") else []):
        v, url = prep.veicolo, url_for("main.veicolo", veicolo_id=prep.veicolo_id)
        ruoli = ("preparatore",)
        if servizi.bloccata_da_danni(prep):
            d = v.danni_aperti[0]
            aggiungi("preparazione", "adesso", "Bloccata da un danno", v, f"Ferma prima di “{prep.prossima_fase}”: {d.zona.lower()} da verificare",
                     url, ("Verifica il danno", url_for("main.danno", danno_id=d.id, torna=url_for("main.home"))), ruoli=ruoli)
        elif prep.pronta_entro_at and prep.pronta_entro_at < ora:
            aggiungi("preparazione", "adesso", "In ritardo", v,
                     f"Doveva essere pronta il {prep.pronta_entro_at:%d/%m alle %H:%M} · ora: {prep.prossima_fase}", url,
                     ("Apri la preparazione", url + "#preparazione"), ruoli=ruoli)
        elif not prep.pronta_entro_at:
            aggiungi("preparazione", "prossimi", "Orario da fissare", v, f"Non è in calendario · ora: {prep.prossima_fase}", url,
                     ("Fissa l'orario", url_for("main.preparazione")), ruoli=ruoli + ("backoffice",), permesso="orario_preparazione")
    # 24/11/2026, richiesta dell'utente: le consegne da fissare e quelle fissate che chiedono qualcosa
    da_fissare = url_for("main.consegne") + "#da-fissare"
    ruoli_cons = ("consegne", "backoffice", "resp_commerciale")
    for v in (attivi if funzioni.accesa("consegne") else []):  # 12/12/2026: solo con il calendario consegne
        q = v.consegna_prevista_at
        url = url_for("main.veicolo", veicolo_id=v.id) + "#consegna"
        if q and q < ora:
            aggiungi("consegna", "adesso", "Consegna da confermare", v,
                     f"Fissata il {q:%d/%m alle %H:%M}" + (f" a {v.consegna_sede.nome}" if v.consegna_sede else "")
                     + (f" con {v.cliente_nome}" if v.cliente_nome else "") + ": non risulta consegnata", url,
                     ("Apri la consegna", url), ruoli=ruoli_cons)
        elif q and not v.da_consegnare and q <= tra_un_giorno:
            aggiungi("consegna", "oggi", "Non ancora pronta", v,
                     f"Consegna fissata il {q:%d/%m alle %H:%M}, ma la vettura non è pronta: {_quando_pronta(v)}",
                     url, ("Apri la scheda", url), ruoli=ruoli_cons + ("preparatore",))
        elif not q and v.da_consegnare and not v.verso_consegna:
            aggiungi("consegna", "oggi", "Consegna da fissare", v,
                     "Pronta: fissa giorno e ora della consegna" + (f" con {v.cliente_nome}" if v.cliente_nome else " con il cliente")
                     + (f" · poi va portata a {v.consegna_sede.nome}" if v.consegna_sede and v.sede_id != v.consegna_sede_id else ""),
                     da_fissare, ("Fissa la consegna", da_fissare), ruoli=ruoli_cons, permesso="fissare_consegne")
        elif not q and not v.senza_consegna and v.preparazione_attiva is not None and (v.cliente_nome or v.venditore_id):
            aggiungi("consegna", "prossimi", "Consegna da fissare", v,
                     f"In preparazione, {_quando_pronta(v)}" + (f" · cliente {v.cliente_nome}" if v.cliente_nome else ""),
                     da_fissare, ("Fissa la consegna", da_fissare), ruoli=ruoli_cons, permesso="fissare_consegne")
    # auto pronte: cosa manca per consegnarle
    for v in gruppi["pronta"]:
        url = url_for("main.veicolo", veicolo_id=v.id) + "#consegna"
        ruoli = ("consegne", "backoffice")
        if v.verso_consegna:
            continue
        if not v.consegna_sede:
            aggiungi("consegna", "prossimi", "Sede da indicare", v, "Pronta: indica in quale sede si consegna", url,
                     ("Indica la sede di consegna", url), ruoli=ruoli, permesso="consegnare")
        elif v.sede_id != v.consegna_sede_id:
            q = v.consegna_prevista_at  # 24/11/2026: con la consegna entro un giorno lo spostamento diventa urgente
            aggiungi("consegna", "adesso" if q and q <= tra_un_giorno else "oggi", "Da spostare", v,
                     f"Pronta a {v.sede.nome}, si consegna a {v.consegna_sede.nome}" + (f" il {q:%d/%m alle %H:%M}" if q else ""), url,
                     ("Crea l'ultimo DDT", url), ruoli=ruoli)
        elif not v.targa:
            aggiungi("consegna", "prossimi", "Senza targa", v, "Pronta nella sede di consegna: manca la targa", url,
                     ("Inserisci la targa", url), ruoli=ruoli, permesso="consegnare")

    if per_veicolo:
        return voci
    tutte = list(voci.values())
    # 23/12/2026: lo stesso "Solo le mie · Tutte" di tutta la Home (_solo_mie_home)
    mie = _solo_mie_home()
    elenco = [x for x in tutte if x["mia"]] if mie else tutte
    fasce = [(k, titolo, icona, [x for x in elenco if x["fascia"] == k]) for k, titolo, icona in FASCE_DA_FARE]
    return fasce, {"tutte": len(tutte), "mie": sum(1 for x in tutte if x["mia"]), "mostrate": len(elenco)}, mie



def _gruppi_home():
    """Le auto non consegnate divise per fase, come le usa "Da fare" della Home."""
    tutte = Veicolo.query.filter(Veicolo.in_stock).all()
    gruppi = {k: [] for k in ("in_viaggio", "da_ritirare", "lavorazione", "preparazione", "pronta", "stock")}
    for v in tutte:
        fase = v.fase
        if fase == "in_viaggio":
            gruppi["in_viaggio"].append(v)
        elif fase == "da_ritirare" or v.movimento_predisposto is not None:
            gruppi["da_ritirare"].append(v)
        elif fase in ("lavorazione", "preparazione", "pronta"):
            gruppi[fase].append(v)
        elif v.sede is not None and v.sede.tipo == "propria":
            gruppi["stock"].append(v)
    return tutte, gruppi


def _quando(t):
    return f"{t:%d/%m alle %H:%M}" if t else "—"


def _spiega(x):
    """Schermata dedicata di una voce di "Da fare" (29/11/2026): cosa sta succedendo, i dati che servono
    adesso, perché conta e cosa fare, passo per passo. Ricavata dallo stato attuale dell'auto."""
    v, et, rep = x["v"], x["etichetta"], x["reparto"]
    fatti, passi, perche = [], [], ""
    if rep == "arrivo":
        return in_arrivo.spiega(x)
    if rep == "posizione":
        chi = v.chi_lha_trovata
        fatti = [("Dove dovrebbe essere", v.sede.nome if v.sede else "—"),
                 ("Distanza dell'ultima posizione", servizi._distanza_leggibile(v.fuori_posto or 0)),
                 ("Indirizzo rilevato", v.posizione_indirizzo or "in lettura dalla mappa"),
                 ("Rilevata", (_quando(v.posizione_at) + (f" da {chi.nome}" if chi else "")) if v.posizione_at else "—")]
        passi = ["Se l'auto in realtà è al suo posto (posizione sbagliata): vai lì e inquadra l'adesivo, la posizione si corregge da sola.",
                 "Se è stata davvero spostata: premi Regolarizza e indica dove si trova, quando è stata spostata, chi l'ha "
                 "spostata e perché mancava il DDT.",
                 "Si emette un DDT a posteriori (numero e data di oggi, con la data vera dello spostamento): l'auto risulta "
                 "nel luogo giusto e può ripartire."]
        perche = ("Il luogo scritto non coincide con dove si trova l'auto: un DDT emesso adesso partirebbe dal luogo "
                  "sbagliato. Per questo su questo telaio non si emettono DDT finché non è regolarizzato.")
    elif rep == "viaggi":
        m = v.movimento_aperto
        atteso, stimato = servizi.arrivo_atteso(m)
        altre = [o.veicolo.descrizione for o in m.ddt.movimenti if o.veicolo_id != v.id]
        fatti = [("DDT", m.ddt.sigla), ("Partenza", m.da_sede.nome if m.da_sede else "—"), ("Destinazione", m.a_sede.nome),
                 ("Partita", _quando(m.partenza_at)), ("Arrivo previsto", _quando(atteso) if stimato else "non stimabile: manca la posizione di un luogo"),
                 ("Conducente", m.conducente or "—"), ("Modalità", m.mezzo or "—"), ("Vettore", m.vettore.nome if m.vettore else "—")]
        if altre:
            fatti.append(("Insieme ad", ", ".join(altre)))
        passi = [f"Chiama {m.conducente or 'chi la sta portando'} e chiedi dove si trova.",
                 f"Se è già arrivata a {m.a_sede.nome} ma nessuno ha chiuso il DDT: chi è sul posto inquadra l'adesivo, "
                 "firma e conferma l'arrivo.",
                 "Se c'è stato un problema (guasto, incidente, cambio di programma) scrivilo nel DDT.",
                 "Se il viaggio non è mai partito, l'amministratore annulla la partenza dalla pagina del DDT."]
        perche = "Finché il DDT è aperto l'auto risulta in viaggio: non compare nel piazzale e non si può preparare né consegnare."
    elif rep == "ritiri":
        m = v.movimento_predisposto
        fatti = [("DDT", m.ddt.sigla), ("Dove si trova", m.da_sede.nome if m.da_sede else "—"), ("Va portata a", m.a_sede.nome),
                 ("Da ritirare entro", _quando(m.ritiro_entro_at)), ("Incaricato", m.assegnato_a.nome if m.assegnato_a else "nessuno"),
                 ("Lavorazione", m.lavorazione or "—")]
        if m.assegnato_a_id == g.utente.id:
            passi = [f"Vai a {m.da_sede.nome if m.da_sede else 'prendere l’auto'}.",
                     "Inquadra l'adesivo sul montante della porta: si apre il ritiro assegnato a te.",
                     "Firma col dito e scorri per partire: il DDT parte da solo.",
                     f"All'arrivo a {m.a_sede.nome} inquadra di nuovo l'adesivo e conferma."]
        else:
            passi = ([f"Senti {m.assegnato_a.nome}: il ritiro è suo e solo lui può prenderlo in carico."] if m.assegnato_a else
                     ["Nessuno è incaricato: apri il DDT e assegna il ritiro a una persona."]) + [
                     "Se l'orario non si può rispettare, avvisa chi aspetta l'auto.",
                     "Se il ritiro non serve più, l'amministratore annulla il DDT dalla sua pagina."]
        perche = "L'auto è pronta per essere spostata: ogni ora di attesa ritarda " + ("la preparazione e la consegna." if funzioni.del_dealer("preparazione") else "la consegna.")
    elif rep == "lavorazioni":
        m = v.arrivo_qui
        fatti = [("Fornitore", v.sede.nome if v.sede else "—"), ("Lavorazione", m.lavorazione if m else "—"),
                 ("Dettagli", (m.lavorazione_note or "—") if m else "—"),
                 ("Finita il", _quando(m.lavorazione_completata_at) if m else "—"),
                 ("Note di fine lavori", (m.lavorazione_note_fine or "—") if m else "—")]
        passi = ["Predisponi il DDT di rientro: destinazione, entro quando e chi la riporta.",
                 "La persona incaricata va dal partner, inquadra l'adesivo, firma e parte.",
                 "All'arrivo in sede l'auto entra da sola in preparazione." if funzioni.del_dealer("preparazione")
                 else "All'arrivo in sede inquadra l'adesivo: l'auto torna in stock."]
        perche = "Il lavoro è finito: finché non c'è il rientro l'auto resta ferma dal partner."
    elif rep == "preparazione":
        prep = v.preparazione_attiva
        fatti = [("Sede", v.sede.nome if v.sede else "—"), ("Attività da fare ora", prep.prossima_fase if prep else "—"),
                 ("Attività fatte", f"{len(prep.fasi_fatte)} di 4" if prep else "—"),
                 ("In preparazione dal", _quando(prep.creata_at) if prep else "—"),
                 ("Pronta entro", _quando(prep.pronta_entro_at) if prep and prep.pronta_entro_at else "non fissato")]
        if "danno" in et.lower() and v.danni_aperti:
            d = v.danni_aperti[0]
            fatti += [("Danno", f"{d.zona} · {d.descrizione}"), ("Segnalato", f"{_quando(d.segnalato_at)} da {d.segnalato_da.nome if d.segnalato_da else '—'}")]
            passi = ["Guarda il danno e le sue foto.",
                     "Se va riparato, mandala dal partner con un DDT; se è già sistemato, segna il danno risolto con una foto.",
                     "Con il danno risolto la preparazione riprende e l'auto si può segnare pronta."]
            perche = "Un danno aperto blocca l'ultima attività (Pronta) e la consegna al cliente."
        elif et == "Orario da fissare":
            passi = ["Apri Preparazioni e scegli l'orario: Automatico (primo slot libero) o Scelgo io giorno e ora.",
                     "L'orario va nel calendario e il preparatore lo trova tra le sue cose da fare."]
            perche = "Senza orario la preparazione non è in calendario: nessuno sa quando deve essere pronta."
        else:
            passi = ["Senti il preparatore: cosa manca e quando finisce.",
                     "Ogni attività fatta si segna inquadrando l'adesivo (una volta per ogni attività).",
                     "L'orario fissato non si sposta: se la consegna è vicina, avvisa chi la consegna."]
            perche = "La preparazione è oltre l'orario fissato: la consegna al cliente rischia di slittare."
    else:  # consegna
        fatti = [("Cliente", v.cliente_nome or "—"), ("Venditore", v.venditore.nome if getattr(v, "venditore", None) else "—"),
                 ("Dove si trova", v.sede.nome if v.sede else "—"),
                 ("Sede di consegna", v.consegna_sede.nome if v.consegna_sede else "da indicare"),
                 ("Consegna fissata", _quando(v.consegna_prevista_at) if v.consegna_prevista_at else "non fissata"),
                 ("Targa", v.targa or "manca"), ("A che punto è", _quando_pronta(v))]
        passi = {
            "Consegna da confermare": ["Verifica con chi era in sede se il cliente ha ritirato l'auto.",
                                       "Se l'ha ritirata: inquadra l'adesivo o apri la consegna e conferma.",
                                       "Se non è venuto: fissa un nuovo appuntamento in Consegne."],
            "Non ancora pronta": ["Senti il preparatore per sapere quando sarà pronta.",
                                  "Se non ce la fa, sposta l'appuntamento in Consegne e avvisa il cliente."],
            "Consegna da fissare": ["Chiama il cliente e scegli giorno e ora.",
                                    "Fissa l'appuntamento in Consegne: una consegna per sede alla volta.",
                                    "Se l'auto è in un'altra sede, prima va portata con l'ultimo DDT."],
            "Sede da indicare": ["Scegli in quale sede il cliente ritira l'auto.",
                                 "Se è diversa da dove si trova ora, poi si crea l'ultimo DDT."],
            "Da spostare": ["Crea l'ultimo DDT verso la sede di consegna.",
                            "Chi la porta inquadra l'adesivo, firma e parte; all'arrivo conferma."],
            "Senza targa": ["Inserisci la targa appena arriva dall'immatricolazione.",
                            "Senza targa l'auto non si consegna e non parte un DDT verso il cliente."],
        }.get(et, ["Apri la scheda dell'auto e completa la consegna."])
        perche = "È l'ultimo passo prima che il cliente riceva l'auto."
    return {"fatti": fatti, "passi": passi, "perche": perche}


@bp.route("/da-fare/<int:veicolo_id>")
@solo_interni
def da_fare_dettaglio(veicolo_id):
    """Schermata dedicata di una voce di "Da fare" della Home (29/11/2026, richiesta dell'utente: "non mi servono
    tutti i dati della schermata collegata in questo momento")."""
    v = _veicolo_visibile(veicolo_id)
    tutte, gruppi = _gruppi_home()
    x = _da_fare_home(gruppi, tutte, per_veicolo=True).get(v.id)
    if x is None:
        return render_template("da_fare.html", v=v, x=None)
    return render_template("da_fare.html", v=v, x=x, spiega=_spiega(x), rep=REPARTI_DA_FARE[x["reparto"]])


@bp.route("/lavorazione/<int:mov_id>/sollecito")
@login_richiesto
def sollecito_pagina(mov_id):
    """Schermata dedicata del sollecito (29/11/2026): per la concessionaria la lavorazione in ritardo e il modulo
    per sollecitare; per il fornitore la richiesta e il modulo per rispondere."""
    mov = db.get_or_404(Movimento, mov_id)
    v = mov.veicolo
    if g.utente.interno:
        v = _veicolo_visibile(v.id)
    elif not servizi.puo_gestire_lavorazione(mov, g.utente):
        abort(403)
    solleciti = sorted(mov.solleciti, key=lambda x: x.at, reverse=True)
    return render_template("sollecito.html", m=mov, v=v, solleciti=solleciti, aperto=mov.sollecito_aperto)


def _solo_mie_home():
    """23/12/2026: un solo "Solo le mie · Tutte" per la Home da computer (?mie=1 / ?mie=0). Di base per mansione,
    come era l'agenda dal 22/11/2026: amministratore e preparatore partono da "Tutte", le altre da "Solo le mie"."""
    from . import dashboard
    arg = request.args.get("mie")
    return arg == "1" if arg in ("0", "1") else g.utente.ruolo not in dashboard.RUOLI_TUTTO


def _evento_mio(e):
    """Calendario della Home con "Solo le mie" (23/12/2026): stesse regole di Da fare. Per persona: veicolo che vendo,
    ritiro assegnato a me, lavorazione portata o predisposta da me, passo di preparazione fatto da me; per mansione:
    Preparatore → preparazioni, Consegne → ritiri e consegne, Backoffice e Resp. commerciale → lavorazioni e consegne."""
    from . import dashboard
    io, ruolo, v, tipo = g.utente.id, g.utente.ruolo, e["v"], e["tipo"]
    if v.venditore_id == io:
        return True
    per_mansione = {"preparatore": ("preparazione",), "consegne": ("ritiro", "consegna"),
                    "backoffice": ("lavorazione", "consegna"), "resp_commerciale": ("lavorazione", "consegna")}
    if tipo in per_mansione.get(ruolo, ()):
        return True
    if tipo == "ritiro" and e.get("m") is not None:
        return dashboard._mio_movimento(e["m"], io)
    if tipo == "lavorazione":
        m = v.arrivo_qui
        return bool(m) and dashboard._mio_movimento(m, io)
    if tipo == "preparazione":
        p = v.preparazione_attiva
        return bool(p) and any(f.utente_id == io for f in p.fasi)
    return False


@bp.route("/")
@login_richiesto
def home():
    if not g.utente.interno:
        return _home_fornitore()
    # 18/12/2026, richiesta dell'utente: dal computer ogni mansione entra nella sua pagina (?panoramica=1 = resta qui)
    if funzioni.deve_entrare_altrove(g.utente):
        return redirect(funzioni.ingresso_pc(g.utente))
    if g.utente.venditore:  # 23/11/2026: le sue vetture, le libere da vendere, le sue consegne
        return _pagina_venditore("mie")
    # 22/11/2026: Home "Getvingo Yard" B1 (getvingo-dashboard-B1-specifiche.md): da computer la giornata in tre
    # numeri, stock per marca, agenda, calendario, piazzali, registro, fornitori; dal telefono solo "Da fare per te"
    from . import dashboard
    oggi = adesso().date()
    # 26/12/2026, richiesta dell'utente: niente più scelta della sede in Home (era del 13/12): la situazione di ogni
    # piazzale sta nella sua pagina (situazione_piazzale), da "Stock e piazzali"
    attivi = dashboard.attive()
    # 23/12/2026, richiesta di Enrico ("informazioni doppie e troppe scelte"): un solo "Solo le mie · Tutte" per tutta
    # la Home (Da fare, movimentazioni di oggi, calendario; ?mie=0 / ?mie=1, di base per mansione: _solo_mie_home).
    # Le movimentazioni sono solo quelle di oggi: i giorni dopo stanno nel calendario della settimana.
    solo_mie = _solo_mie_home()
    agenda_oggi = [x for x in dashboard.agenda(oggi, oggi, solo_mie=solo_mie) if x["tipo"] != "preparazione"]
    try:
        cal_dal = date.fromisoformat(request.args.get("dal", ""))
    except ValueError:
        # 22/11/2026: la settimana da lunedì (nel fine settimana quella che viene); si vede lunedì–venerdì,
        # sabato e domenica scorrendo di lato
        cal_dal = oggi - timedelta(days=oggi.weekday()) if oggi.weekday() < 5 else oggi + timedelta(days=7 - oggi.weekday())
    cal_giorni = [cal_dal + timedelta(days=k) for k in range(7)]
    tipi_cal = ("preparazione", "lavorazione", "ritiro") + (("consegna",) if g.utente.puo("fissare_consegne") else ())
    # 24/11/2026 (controllo doppioni): i ritardi stanno solo in "Da fare", come dal telefono.
    # 23/12/2026: i ritiri di oggi sono già in "Movimentazioni di oggi": nel calendario solo dai giorni dopo
    eventi = [e for e in _eventi_calendario(cal_giorni[0], cal_giorni[-1], tipi_cal) if e["stato"] != "ritardo"
              and not (e["tipo"] == "ritiro" and e["data"] <= oggi)
              and (not solo_mie or _evento_mio(e))]
    calendario = [(d, [e for e in eventi if e["data"] == d]) for d in cal_giorni]
    # 23/11/2026, richiesta dell'utente: dal telefono il calendario di lavorazioni e preparazioni per chi ne ha
    # diritto, e per Consegne (e chi fissa le consegne) anche le consegne fissate. Da oggi ai 6 giorni dopo.
    ruolo = g.utente.ruolo
    tipi_tel = ("preparazione", "lavorazione") + \
        (("consegna",) if g.utente.puo("fissare_consegne") else ())
    giorni_tel = [oggi + timedelta(days=k) for k in range(7)]
    eventi_tel = [e for e in _eventi_calendario(giorni_tel[0], giorni_tel[-1], tipi_tel) if e["stato"] != "ritardo"]
    calendario_tel = [(d, [e for e in eventi_tel if e["data"] == d]) for d in giorni_tel]
    marche, n_marche = dashboard.stock_per_marca(attivi)
    # 22/11/2026 notte (scelta dell'utente): in cima urgenze e calendario come nella Home di prima (avviso danni,
    # Pronte oggi, Da fare per urgenza con il pulsante), sotto i dati della dashboard B1
    tutte, gruppi = _gruppi_home()
    da_fare, totale_da_fare, mie_fare = _da_fare_home(gruppi, tutte)
    danni = [d for d in Danno.query.filter(Danno.risolto_at.is_(None), Danno.rimosso.is_(False)).order_by(Danno.segnalato_at.desc())]
    pronte_oggi = [e for e in _eventi_calendario(oggi, oggi) if e["stato"] != "ritardo"]
    # 14/12/2026, richiesta dell'utente: dal telefono niente dashboard, nemmeno per l'amministratore (prima, dal
    # 04/12/2026, poteva scegliere "Per te" o "Dashboard"): solo la home essenziale, la dashboard resta da computer
    return render_template(
        "home.html", da_fare=da_fare, totale_da_fare=totale_da_fare,
        REPARTI_DA_FARE=REPARTI_DA_FARE, danni=danni, pronte_oggi=pronte_oggi,
        ora=adesso(), data_lunga=dashboard.data_lunga(oggi),
        giornata=dashboard.giornata(), marche=marche, n_marche=n_marche, n_attivi=len(attivi),
        solo_mie=solo_mie, agenda=agenda_oggi,
        calendario=calendario, cal_dal=cal_dal, giorni_brevi=dashboard.GIORNI_BREVI, mesi=dashboard.MESI,
        piazzali=dashboard.piazzali(attivi), registro=dashboard.registro_oggi(), fornitori=dashboard.fornitori_30(),
        compiti=dashboard.compiti_telefono(), timedelta=timedelta, calendario_tel=calendario_tel, tipi_tel=tipi_tel)


@bp.route("/piazzali/<int:sede_id>")
@solo_interni
def situazione_piazzale(sede_id):
    """26/12/2026, richiesta dell'utente: la situazione di un piazzale (posti, disponibilità, statistiche dello stock,
    arrivi e partenze, cose da sistemare, elenco dei veicoli), dalla Home "Stock e piazzali"."""
    from . import dashboard, piazzale
    sede = db.get_or_404(Sede, sede_id)
    luoghi = dashboard.piazzali(dashboard.attive())
    if sede.id not in {p["sede"].id for p in luoghi}:
        abort(404)
    mostra = request.args.get("mostra") if request.args.get("mostra") in ("disponibili", "impegnati") else "tutti"
    giorni = request.args.get("giorni", type=int)
    giorni = giorni if giorni in piazzale.PERIODI else 30
    return render_template("situazione_piazzale.html", sede=sede, mostra=mostra, s=piazzale.situazione(sede),
                           flusso=piazzale.ingressi_uscite(sede, giorni), periodi=piazzale.PERIODI)


@bp.route("/analisi")
@solo_interni
def analisi():
    """Tempi dalla vendita alla consegna, fase per fase; fornitori; tratte (stimato e reale).
    22/11/2026: anche il responsabile commerciale, senza la sezione Persone (solo amministratore)."""
    serve_permesso("statistiche", "Le statistiche le vedono amministratore e responsabile commerciale.")
    from . import analisi as analisi_mod, statistiche, dashboard
    from . import periodo as periodo_mod
    per = periodo_mod.leggi(request.args)  # 02/12/2026 notte: oggi, settimana, mese, 3/6/12 mesi, personalizzato
    dati = analisi_mod.calcola(dal=per["dal"], al=per["al"])
    # 22/11/2026: "Statistiche" con dati su tutto; i fornitori esterni (ultimi 30 giorni) spostati qui dalla Home
    calcolate = statistiche.calcola(dal=per["dal"], al=per["al"])
    if g.utente.ruolo != "admin" and not g.utente.supporto:
        calcolate["persone"] = None
    return render_template("analisi.html", a=dati, s=calcolate, fornitori_30=dashboard.fornitori_30(),
                           periodi=analisi_mod.PERIODI, durata=analisi_mod.durata, per=per)


@bp.route("/esporta/<cosa>")
@solo_interni
def esporta(cosa):
    """Generazione file (03/12/2026, pacchetto più completo): veicoli in stock, DDT e auto consegnate del periodo in
    un file che si apre con Excel (CSV con il punto e virgola). Per amministratore e responsabile commerciale."""
    import io
    serve_permesso("statistiche", "I file li scaricano amministratore e responsabile commerciale.")
    from . import periodo as periodo_mod
    per = periodo_mod.leggi(request.args)
    data = lambda d: d.strftime("%d/%m/%Y %H:%M") if d else ""  # noqa: E731
    giorno = lambda d: d.strftime("%d/%m/%Y") if d else ""  # noqa: E731
    righe = []
    if cosa == "veicoli":
        nome = "veicoli-in-stock"
        righe.append(["Telaio", "Targa", "Marca", "Modello", "Versione", "Colore", "Nuovo/Usato", "Km", "Stato",
                      "Dove", "In stock dal"])
        for v in Veicolo.query.filter(Veicolo.in_stock).order_by(Veicolo.marca, Veicolo.modello):
            if g.utente.vede_auto(v):
                righe.append([v.vin, v.targa or "", v.marca, v.modello, v.versione or "", v.colore or "",
                              v.condizione or "", v.km or "", Veicolo.FASI.get(v.fase, v.fase),
                              v.sede.nome if v.sede else "", giorno(v.creato_at)])
    elif cosa == "ddt":
        nome = "ddt"
        righe.append(["DDT", "Emesso il", "Stato", "Telaio", "Auto", "Targa", "Da", "A", "Causale", "Conducente",
                      "Partenza", "Arrivo"])
        elenco = Ddt.query.filter(Ddt.emesso_at >= per["dal"], Ddt.emesso_at < per["al"]).order_by(Ddt.emesso_at)
        for d in elenco:
            for m in (d.movimenti or [d.movimento]):
                righe.append([d.sigla, data(d.emesso_at), d.stato[1], m.veicolo.vin, m.veicolo.descrizione,
                              m.veicolo.targa or "", m.da_sede.nome if m.da_sede else "", m.a_sede.nome if m.a_sede else "",
                              m.causale, m.conducente or "", data(m.partenza_at), data(m.arrivo_at)])
    elif cosa == "consegnate":
        nome = "auto-consegnate"
        righe.append(["Telaio", "Auto", "Targa", "Venduta il", "Consegnata il"])
        for v in Veicolo.query.filter(Veicolo.consegnato_at >= per["dal"], Veicolo.consegnato_at < per["al"]) \
                .order_by(Veicolo.consegnato_at):
            righe.append([v.vin, v.descrizione, v.targa or "", giorno(v.venduta_il), data(v.consegnato_at)])
    else:
        abort(404)
    out = io.StringIO()
    servizi.scrittore_csv(out).writerows(righe)
    nome_file = f"getvingo-{nome}-{adesso():%Y%m%d}.csv"
    return Response("\ufeff" + out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={nome_file}"})


# 11/11/2026: per il momento la barra della Panoramica è solo "Trova" (auto, DDT, adesivi). La chat con
# l'assistente è pronta: basta rimettere True (serve ANTHROPIC_API_KEY)
CHAT_PANORAMICA = False


@bp.route("/api/trova")
@solo_interni
def api_trova():
    """Risultati mentre si scrive nella barra della Panoramica: auto (VIN anche solo le ultime cifre, targa,
    marca, modello, colore), DDT (numero, anche "12/2026"), adesivi NFC (codice). Al massimo 8 per gruppo."""
    q = (request.args.get("q") or "").strip()
    if len(q) < 2:
        return {"auto": [], "ddt": [], "adesivi": []}
    like = f"%{q}%"
    vin_q = vin_mod.normalizza(q)
    auto = Veicolo.query.filter(or_(
        Veicolo.vin.ilike(f"%{vin_q}%"), Veicolo.targa.ilike(f"%{q.replace(' ', '')}%"),
        Veicolo.modello.ilike(like), Veicolo.marca.ilike(like), Veicolo.colore.ilike(like),
        (Veicolo.marca + " " + Veicolo.modello).ilike(like)))
    # prima quelle ancora in stock, poi le consegnate
    auto = sorted((v for v in auto.limit(40).all() if g.utente.vede_auto(v)),
                  key=lambda v: (v.stato == "consegnato", v.marca or "", v.modello or ""))[:8]
    ddt = []
    m = re.fullmatch(r"(?:ddt\s*)?(\d{1,6})(?:\s*/\s*(\d{4}))?", q, re.I)
    if m:
        cerca = Ddt.query.filter_by(numero=int(m.group(1)))
        if m.group(2):
            cerca = cerca.filter_by(anno=int(m.group(2)))
        ddt = cerca.order_by(Ddt.anno.desc()).limit(8).all()
    adesivi = Tag.query.filter(Tag.codice.ilike(like), or_(Tag.origine.is_(None), Tag.origine != "digitale")).order_by(Tag.codice).limit(8).all()
    if g.utente.venditore:  # 23/11/2026: niente DDT né adesivi per il venditore
        ddt, adesivi = [], []

    def voce_auto(v):
        _, stato = v.stato_per(g.utente)
        dove = v.sede.nome if v.sede and v.stato != "in_viaggio" else ""
        return {"url": url_for("main.veicolo", veicolo_id=v.id), "titolo": v.descrizione, "vin": v.vin,
                "targa": v.targa or "", "sotto": " · ".join(x for x in (stato, dove) if x), "fase": v.fase}

    def voce_ddt(d):
        mv = d.movimento
        auto_ddt = f"{len(d.movimenti)} auto" if d.multiplo else mv.veicolo.descrizione
        return {"url": url_for("main.ddt_dettaglio", ddt_id=d.id), "titolo": f"DDT {d.sigla}",
                "sotto": f"{auto_ddt} · {mv.da_sede.nome if mv.da_sede else '—'} → {mv.sede_arrivo_effettiva.nome}"}

    def voce_adesivo(t):
        if t.veicolo:
            return {"url": url_for("main.veicolo", veicolo_id=t.veicolo.id), "titolo": t.codice,
                    "sotto": f"Abbinato a {t.veicolo.descrizione}"}
        return {"url": url_for("admin.tag") if g.utente.ruolo == "admin" else "", "titolo": t.codice,
                "sotto": "Adesivo libero"}
    return {"auto": [voce_auto(v) for v in auto], "ddt": [voce_ddt(d) for d in ddt],
            "adesivi": [voce_adesivo(t) for t in adesivi]}


STATI_FORNITORE = ("corso", "ritardo", "finita")


def _calendario_partner(sede, in_arrivo, lavori, ritiri, dal):
    """Calendario della settimana del partner lavorazioni (22/11/2026, richiesta dell'utente: "in partner
    lavorazioni serve un calendario"): auto in arrivo (arrivo stimato), lavori da finire (fine prevista) e
    ritiri (entro quando passa a prenderla chi è incaricato). Ritardi su oggi."""
    oggi, ora = adesso().date(), adesso()
    giorni = [dal + timedelta(days=k) for k in range(7)]
    per_giorno = {d: [] for d in giorni}

    def metti(at, tipo, titolo, v, sotto, url, ritardo=False):
        d = max(at.date(), oggi) if ritardo else at.date()
        if d in per_giorno:
            per_giorno[d].append({"at": at, "tipo": tipo, "titolo": titolo, "v": v, "sotto": sotto, "url": url,
                                  "ritardo": ritardo, "ora": at.strftime("%d/%m %H:%M" if at.date() != d else "%H:%M")})

    for m in in_arrivo:
        at, _ = servizi.arrivo_atteso(m)
        metti(at, "arrivo", "In arrivo", m.veicolo, f"DDT {m.ddt.sigla} · {m.lavorazione or 'lavorazione da indicare'}",
              url_for("main.arrivo_da_tap", ddt_id=m.ddt_id), ritardo=at < ora)
    for v, m in lavori:
        if m.lavorazione_completata_at or not m.lavorazione_prevista_at:
            continue
        rit = bool(m.giorni_ritardo)
        metti(m.lavorazione_prevista_at, "fine", "Da finire" + (" · in ritardo" if rit else ""), v, m.lavorazione,
              url_for("main.tocco_scelta", veicolo_id=v.id), ritardo=rit)
    for m in ritiri:
        if not m.ritiro_entro_at:
            continue
        chi = m.assegnato_a.nome if m.assegnato_a else "da assegnare"
        metti(m.ritiro_entro_at, "ritiro", "Ritiro", m.veicolo, f"la ritira {chi} · DDT {m.ddt.sigla}",
              url_for("main.ddt_dettaglio", ddt_id=m.ddt_id), ritardo=m.oltre_orario)
    for d in giorni:
        per_giorno[d].sort(key=lambda e: (not e["ritardo"], e["at"]))
    return [(d, per_giorno[d]) for d in giorni]


def _home_fornitore():
    """Home di chi esegue le lavorazioni esterne. In cima le auto in arrivo (da confermare), poi un solo
    elenco di lavorazioni filtrabile per stato: Nei tempi · In ritardo · Completate (prima i ritardi)."""
    sede = g.utente.sede
    if sede is None:
        abort(403, "Il tuo account non è collegato a nessuna sede: contatta la concessionaria.")
    stato = request.args.get("stato", "") if request.args.get("stato") in STATI_FORNITORE else ""
    ids = list(g.utente.sedi_ids)  # 13/12/2026: la sede del partner e le sue sedi secondarie
    in_arrivo = _movimenti("aperto").filter(Movimento.a_sede_id.in_(ids)).order_by(Movimento.partenza_at).all()
    da_ritirare = {m.veicolo_id: m for m in _movimenti("predisposto").filter(Movimento.da_sede_id.in_(ids))}
    # 11/12/2026: ritiri che il partner viene a fare da sé (DDT predisposto verso di lui, assegnato a una sua persona)
    da_prendere = [m for m in _movimenti("predisposto").filter(Movimento.a_sede_id.in_(ids)).order_by(Movimento.ritiro_entro_at)
                   if m.assegnato_a is not None and m.assegnato_a.sede_id == sede.id]
    presenti = [x for _, voci in servizi.presso_fornitori(solo_sede_id=ids) for x in voci]
    # 13/12/2026: auto spostate senza DDT trovate da chi guarda (o in una sua sede): da regolarizzare
    fuori_posto = [v for v in Veicolo.query.filter(Veicolo.stato == "in_sede", Veicolo.sede_id.in_(ids)).all()
                   if v.fuori_posto and servizi.puo_regolarizzare(v, g.utente)]
    lavori = [(v, m) for v, m in presenti if m and m.con_lavorazione]
    ordine = {"ritardo": 0, "corso": 1, "finita": 2}
    lavori.sort(key=lambda x: (ordine[stato_lavorazione(x[1])], -(x[1].giorni_ritardo or 0),
                               x[1].lavorazione_prevista_at or adesso()))
    conteggi = {k: sum(1 for _, m in lavori if stato_lavorazione(m) == k) for k in STATI_FORNITORE}
    visibili = [(v, m) for v, m in lavori if not stato or stato_lavorazione(m) == stato]
    senza_lavoro = [v for v, m in presenti if not (m and m.con_lavorazione)]
    solleciti = [m.sollecito_aperto for _, m in lavori if m.sollecito_aperto]
    rientrate = (Movimento.query.join(Ddt, Movimento.ddt_id == Ddt.id)
                 .filter(Movimento.stato.in_(("aperto", "chiuso")), Ddt.annullato_at.is_(None),
                         Movimento.da_sede_id.in_(ids), Movimento.partenza_at >= adesso() - timedelta(days=30))
                 .order_by(Movimento.partenza_at.desc()).limit(20).all())
    # chi può riportare l'auto (una persona precisa): del fornitore o un dipendente della concessionaria
    noi = sorted((u for u in Utente.query.filter_by(attivo=True, sede_id=sede.id) if not u.eliminato),
                 key=lambda u: (u.id != g.utente.id, u.nome))
    dipendenti = sorted((u for u in Utente.query.filter_by(attivo=True, supporto=False) if u.interno and not u.eliminato),
                        key=lambda u: u.nome)
    # dal telefono (12/11/2026 sera): auto in arrivo, in lavorazione e pronte (da ritirare)
    in_corso_tel = [(v, m) for v, m in lavori if not m.lavorazione_completata_at]
    pronte_tel = [(v, m, da_ritirare.get(v.id)) for v, m in lavori if m.lavorazione_completata_at]
    oggi = adesso().date()
    try:
        cal_dal = date.fromisoformat(request.args.get("dal", ""))
    except ValueError:
        cal_dal = oggi  # il partner vede da oggi in avanti: i ritardi stanno su oggi
    calendario = _calendario_partner(sede, in_arrivo, lavori, list(da_ritirare.values()) + da_prendere, cal_dal)
    return render_template("home_fornitore.html", sede=sede, stato=stato, conteggi=conteggi, in_arrivo=in_arrivo, in_corso_tel=in_corso_tel,
                           calendario=calendario, cal_dal=cal_dal, ora=adesso(), timedelta=timedelta,
                           pronte_tel=pronte_tel, da_prendere=da_prendere,
                           lavori=visibili, da_ritirare=da_ritirare, senza_lavoro=senza_lavoro, fuori_posto=fuori_posto,
                           solleciti=solleciti, rientrate=rientrate, dipendenti=dipendenti, noi=noi)


@bp.route("/lavorazioni")
@solo_interni
def lavorazioni():
    """Auto dai fornitori per una lavorazione vera (il solo trasferimento non compare).
    Filtri: tipo di lavorazione (un pulsante per tipo) e vettura / veicolo commerciale."""
    tipo = request.args.get("lavorazione", "")
    tipologia = request.args.get("tipologia", "") if request.args.get("tipologia") in Veicolo.TIPOLOGIE else ""
    stato = request.args.get("stato", "") if request.args.get("stato") in ("corso", "ritardo", "finita") else ""
    tutte = [(sede, [(v, m) for v, m in voci if m and m.con_lavorazione]) for sede, voci in servizi.presso_fornitori()]
    voci_tutte = [(v, m) for _, voci in tutte for v, m in voci]
    # pulsanti: i tipi presenti con il numero di auto (contato con il filtro vettura/commerciale già applicato)
    conta = {}
    for v, m in voci_tutte:
        if not tipologia or v.tipologia == tipologia:
            conta[m.lavorazione] = conta.get(m.lavorazione, 0) + 1
    tipi = [(l, conta[l]) for l in Movimento.LAVORAZIONI if l in conta]
    fornitori = []
    for sede, voci in tutte:
        voci = [(v, m) for v, m in voci if (not tipo or m.lavorazione == tipo) and (not tipologia or v.tipologia == tipologia)]
        if voci:
            fornitori.append((sede, voci))
    visibili = [m for _, voci in fornitori for _, m in voci]
    # i 4 numeri si contano prima del filtro per stato (toccandoli si filtra)
    riepilogo = {k: sum(1 for m in visibili if stato_lavorazione(m) == k) for k in ("corso", "ritardo", "finita")}
    riepilogo["totale"] = len(visibili)
    if stato:
        fornitori = [(sede, [(v, m) for v, m in voci if stato_lavorazione(m) == stato]) for sede, voci in fornitori]
        fornitori = [(sede, voci) for sede, voci in fornitori if voci]
    modo = "calendario" if request.args.get("modo") == "calendario" and funzioni.accesa("calendario") else "elenco"
    calendario = None
    if modo == "calendario":  # il giorno in cui ogni lavorazione deve finire (o è finita)
        calendario = _calendario([_evento_lavorazione(v, m) for _, voci in fornitori for v, m in voci],
                                 request.args.get("mese"), verso_il_futuro=True)
    return render_template("lavorazioni.html", fornitori=fornitori, tipo=tipo, tipi=tipi, riepilogo=riepilogo,
                           totale=sum(conta.values()), tipologia=tipologia, stato=stato, modo=modo,
                           totale_visibili=sum(len(voci) for _, voci in fornitori),
                           calendario=calendario, tipi_evento=TIPI_EVENTO)


def _evento_lavorazione(v, m):
    """Evento del calendario delle lavorazioni esterne: fine prevista (o fine vera, se già finita)."""
    nota = f"{m.lavorazione} · {m.sede_arrivo_effettiva.nome}"
    if m.lavorazione_completata_at:
        return {"at": m.lavorazione_completata_at, "tipo": "lavoro_finita", "v": v, "nota": nota}
    return {"at": m.lavorazione_prevista_at, "tipo": "fine_prevista", "v": v, "nota": nota,
            "ritardo": bool(m.giorni_ritardo), "giornata": True}


def stato_lavorazione(m):
    """finita (da ritirare) · ritardo (oltre la stima) · corso (in tempo)."""
    return "finita" if m.lavorazione_completata_at else ("ritardo" if m.giorni_ritardo else "corso")


def _torna(predefinito):
    return redirect(percorso_interno(request.form.get("torna")) or predefinito)


def _posizione_fine_lavoro(mov):
    """Posizione del telefono per la fine dei lavori (GPS al clic o tocco recente); in demo il fornitore."""
    lat, lon = _coord()
    if lat is None and current_app.config["DEMO"]:
        sede = mov.sede_arrivo_effettiva
        lat, lon = (sede.lat, sede.lon) if sede.lat is not None else _posizione_simulata(mov.veicolo)
    return lat, lon


def _completa(mov):
    chi = request.form.get("chi_riporta", "")
    if chi == "altro":  # schermata del tocco: "Qualcuno della concessionaria…" scelto dall'elenco
        chi = request.form.get("chi_riporta_altro", "")
    if request.form.get("rientro") == "1":  # nasce anche il DDT di rientro
        inquadrato.richiedi(mov.veicolo)
    rientro = servizi.completa_lavorazione(mov, g.utente, request.form.get("note", ""),
                                           request.form.get("rientro") == "1", *_posizione_fine_lavoro(mov),
                                           chi_riporta=chi)
    if rientro:
        flash(f"DDT di rientro n. {rientro.sigla} pronto: la concessionaria deve solo venire a ritirare.", "ok")


@bp.route("/movimento/<int:mov_id>/lavorazione-completata", methods=["POST"])
@login_richiesto
def lavorazione_completata(mov_id):
    """Il fornitore conferma la fine dei lavori, sul posto (anche per le lavorazioni senza DDT)."""
    mov = db.get_or_404(Movimento, mov_id)
    try:
        _completa(mov)
        db.session.commit()
        _offri_annulla(mov.veicolo_id)
        flash("Lavorazione completata: la concessionaria la vede “da ritirare” e la posizione dell'auto è "
              "aggiornata.", "ok")
    except Vietato as e:
        db.session.rollback()
        flash(str(e), "errore")
    return _torna(url_for("main.veicolo", veicolo_id=mov.veicolo_id))


@bp.route("/movimento/<int:mov_id>/rientro", methods=["POST"])
@login_richiesto
def prepara_rientro(mov_id):
    """Lavori conclusi: il fornitore prepara il DDT di rientro da ritirare (per sé o per la concessionaria)."""
    mov = db.get_or_404(Movimento, mov_id)
    try:
        if not mov.lavorazione_completata_at or not servizi.account_del_luogo(mov.veicolo.sede, g.utente) \
                or g.utente.interno:
            raise servizi.Vietato("Il DDT di rientro da qui lo prepara il partner, a lavori conclusi.")
        inquadrato.richiedi(mov.veicolo)
        rientro = servizi.predisponi_rientro(mov, g.utente, request.form.get("chi_riporta", ""))
        if rientro is None:
            raise servizi.Vietato("Manca una sede della concessionaria verso cui riportarla.")
        db.session.commit()
        flash(f"DDT di rientro n. {rientro.sigla} pronto: va ritirato entro le "
              f"{rientro.movimento.ritiro_entro_at:%H:%M del %d/%m}.", "ok")
    except Vietato as e:
        db.session.rollback()
        flash(str(e), "errore")
    return _torna(url_for("main.home"))


@bp.route("/movimento/<int:mov_id>/stima", methods=["POST"])
@login_richiesto
def stima_lavorazione(mov_id):
    serve_permesso("fornitori", "La fine prevista la cambiano backoffice, responsabile commerciale e amministratore.")
    """Giorni di lavorazione stimati: da qui si calcolano avanzamento e ritardo."""
    mov = db.get_or_404(Movimento, mov_id)
    try:
        giorni = request.form.get("giorni", type=int)
        if request.form.get("fine"):  # fine prevista scelta sul calendario: diventa giorni dall'arrivo
            giorni = servizi.giorni_fino_a(mov, request.form.get("fine"))
        servizi.imposta_stima(mov, g.utente, giorni)
        db.session.commit()
        flash(f"{mov.veicolo.descrizione}: lavorazione stimata in {mov.stima_giorni} giorni, "
              f"pronta il {mov.lavorazione_prevista_at:%d/%m alle %H:%M}.", "ok")
    except Vietato as e:
        db.session.rollback()
        flash(str(e), "errore")
    return _torna(url_for("main.lavorazioni"))


@bp.route("/movimento/<int:mov_id>/sollecito", methods=["POST"])
@solo_interni
def sollecito(mov_id):
    serve_permesso("fornitori", "I partner li sollecitano backoffice, responsabile commerciale e amministratore.")
    """Tempo stimato finito e nessuna fine lavorazione: si chiede al fornitore il motivo del ritardo."""
    mov = db.get_or_404(Movimento, mov_id)
    try:
        servizi.sollecita(mov, g.utente, request.form.get("messaggio", ""))
        db.session.commit()
        flash(f"Sollecito inviato a {mov.sede_arrivo_effettiva.nome}: lo vede appena entra in Getvingo.", "ok")
    except Vietato as e:
        db.session.rollback()
        flash(str(e), "errore")
    return _torna(url_for("main.lavorazioni"))


@bp.route("/sollecito/<int:sollecito_id>/risposta", methods=["POST"])
@login_richiesto
def risposta_sollecito(sollecito_id):
    s = db.get_or_404(Sollecito, sollecito_id)
    try:
        servizi.rispondi_sollecito(s, g.utente, request.form.get("risposta", ""),
                                   request.form.get("nuova_stima", type=int))
        db.session.commit()
        flash("Risposta inviata alla concessionaria.", "ok")
    except Vietato as e:
        db.session.rollback()
        flash(str(e), "errore")
    return _torna(url_for("main.home"))


@bp.route("/preparazione")
@solo_interni
def preparazione():
    vista = request.args.get("vista", "corso")
    tipologia = request.args.get("tipologia", "") if request.args.get("tipologia") in Veicolo.TIPOLOGIE else ""
    del_tipo = lambda v: not tipologia or v.tipologia == tipologia  # filtro vetture / commerciali
    preparazioni = [p for p in Preparazione.query.filter_by(completata_at=None).order_by(Preparazione.creata_at)
                    if del_tipo(p.veicolo)]
    # 16/11/2026: filtro per attività da fare (stato di avanzamento), come i tipi di lavorazione in Lavorazioni
    conta_attivita = Counter(p.prossima_fase for p in preparazioni if p.prossima_fase)
    attivita_tutte = [(f, conta_attivita[f]) for f in Preparazione.FASI if conta_attivita.get(f)]
    attivita = request.args.get("attivita", "") if request.args.get("attivita") in Preparazione.FASI else ""
    if attivita:
        preparazioni = [p for p in preparazioni if p.prossima_fase == attivita]
    in_ritardo = [p for p in preparazioni if p.pronta_entro_at and p.pronta_entro_at < adesso()]
    in_tempo = [p for p in preparazioni if p not in in_ritardo]
    # i numeri in cima filtrano: in tempo / in ritardo (toccandoli di nuovo si torna a tutte)
    stato_prep = request.args.get("stato") if request.args.get("stato") in ("ritardo", "tempo") else None
    pronte = [v for v in _da_consegnare() if del_tipo(v)]
    tutte_consegnate = [v for v in Veicolo.query.filter_by(stato="consegnato").order_by(Veicolo.consegnato_at.desc())
                        if del_tipo(v)]
    fc = {k: request.args.get(k, "").strip() for k in ("q", "sede", "dal", "al")}
    consegnate = _filtra_consegnate(tutte_consegnate, fc)
    conteggi = {"corso": len(preparazioni), "ritardo": len(in_ritardo), "tempo": len(in_tempo), "pronte": len(pronte),
                "consegnate": len(tutte_consegnate)}
    if vista not in ("corso", "pronte", "consegnate"):
        vista = "corso"
    if vista != "corso":
        stato_prep = None
    solo_ritardo = stato_prep == "ritardo"
    da_preparare = [v for v in Veicolo.query.filter_by(stato="in_sede").order_by(Veicolo.marca, Veicolo.modello)
                    if v.fase == "in_sede" and v.sede and v.sede.tipo == "propria" and v.movimento_predisposto is None
                    and not in_arrivo.atteso(v)]
    modo = "calendario" if request.args.get("modo") == "calendario" and funzioni.accesa("calendario") else "elenco"
    if modo != "calendario":
        calendario = None
    elif vista == "consegnate":
        calendario = _calendario([{"at": v.consegnato_at, "tipo": "consegnata", "v": v, "nota": v.sede.nome if v.sede else ""}
                                  for v in consegnate if v.consegnato_at], request.args.get("mese"))
    else:
        calendario = _calendario([e for e in _eventi_preparazione() if del_tipo(e["v"])], request.args.get("mese"),
                                 verso_il_futuro=True)
    return render_template("preparazione.html", vista=vista, conteggi=conteggi,
                           preparazioni={"ritardo": in_ritardo, "tempo": in_tempo}.get(stato_prep, preparazioni),
                           solo_ritardo=solo_ritardo, stato_prep=stato_prep,
                           slot_prep=_scelta_prep(), slot_auto=servizi.slot_automatico(),
                           da_preparare=da_preparare, pronte=pronte, consegnate=consegnate[:500], fc=fc, modo=modo,
                           calendario=calendario, tipi_evento=TIPI_EVENTO, tipologia=tipologia,
                           sedi_consegnate=sorted({(str(v.sede_id), v.sede.nome) for v in tutte_consegnate if v.sede},
                                                  key=lambda x: x[1]),
                           fasi=Preparazione.FASI, attivita=attivita, attivita_tutte=attivita_tutte)


def _filtra_consegnate(veicoli, fc):
    q = fc["q"].lower()
    out = []
    for v in veicoli:
        if q and not (q in f"{v.marca} {v.modello} {v.colore} {v.targa or ''}".lower()
                      or vin_mod.normalizza(q).lower() in v.vin.lower()):
            continue
        if fc["sede"].isdigit() and v.sede_id != int(fc["sede"]):
            continue
        giorno = v.consegnato_at.date() if v.consegnato_at else None
        if fc["dal"] and (giorno is None or giorno < _giorno(fc["dal"], giorno)):
            continue
        if fc["al"] and (giorno is None or giorno > _giorno(fc["al"], giorno)):
            continue
        out.append(v)
    return out


def _giorno(testo, altrimenti):
    try:
        return datetime.strptime(testo, "%Y-%m-%d").date()
    except ValueError:
        return altrimenti


MESI = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto", "settembre",
        "ottobre", "novembre", "dicembre"]


# tipi di evento del calendario: etichetta e classe css
TIPI_EVENTO = {"consegnata": "Consegnata", "pronta_entro": "Pronta entro", "consegna_prevista": "Consegna prevista",
               "fine_prevista": "Lavorazione da finire", "lavoro_finita": "Lavorazione finita"}


def _eventi_preparazione():
    """Calendario della preparazione: solo gli orari entro cui le auto devono essere pronte.
    Gli appuntamenti di consegna al cliente non ci vanno (stanno nella sezione Consegna dell'auto)."""
    eventi = [{"at": p.pronta_entro_at, "tipo": "pronta_entro", "v": p.veicolo, "nota": p.prossima_fase,
               "ritardo": p.pronta_entro_at < adesso()}
              for p in Preparazione.query.filter(Preparazione.completata_at.is_(None),
                                                 Preparazione.pronta_entro_at.isnot(None))]
    return sorted(eventi, key=lambda e: e["at"])


def _calendario(eventi, mese, verso_il_futuro=False):
    """Mese da mostrare (YYYY-MM) in settimane da lunedì a domenica, ogni giorno con i suoi eventi
    in ordine di orario. Senza mese: il corrente se ci sono eventi futuri, altrimenti quello dell'ultimo."""
    import calendar
    try:
        anno, m = (int(x) for x in mese.split("-"))
        date(anno, m, 1)
    except (AttributeError, ValueError):
        rif = adesso() if verso_il_futuro or not eventi else max(e["at"] for e in eventi)
        anno, m = rif.year, rif.month
    per_giorno = {}
    for e in eventi:
        if (e["at"].year, e["at"].month) == (anno, m):
            per_giorno.setdefault(e["at"].day, []).append(e)
    for lista in per_giorno.values():
        lista.sort(key=lambda e: e["at"])
    oggi = adesso().date()
    settimane = [[{"giorno": d, "eventi": per_giorno.get(d, []) if d else [],
                   "oggi": d and date(anno, m, d) == oggi} for d in sett]
                 for sett in calendar.Calendar(firstweekday=0).monthdayscalendar(anno, m)]
    prima = date(anno, m, 1) - timedelta(days=1)
    dopo = date(anno, m, 28) + timedelta(days=7)
    return {"titolo": f"{MESI[m - 1].capitalize()} {anno}", "settimane": settimane,
            "prec": f"{prima.year}-{prima.month:02d}", "succ": f"{dopo.year}-{dopo.month:02d}",
            "totale": sum(len(x) for x in per_giorno.values())}


@bp.route("/piazzale")
def piazzale_vecchio():
    return redirect(url_for("main.piazzale", **request.args))


ZONE_STOCK = [("preparazione", "Zona preparazione", "brilla"), ("pronte", "Pronte per la consegna", "bandiera"),
              ("esterne", "Lavorazioni esterne", "chiave"), ("viaggio", "In viaggio", "camion")]


def _zona_stock(v):
    """In quale zona dello Stock compare l'auto: la sua sede propria, preparazione, fornitori, viaggio.
    13/12/2026, richiesta dell'utente: le auto spostate senza DDT restano in stock, in un gruppo tutto loro in cima."""
    if v.fuori_posto:
        return "fuori"
    if v.fase == "preparazione":
        return "preparazione"
    if v.fase == "pronta":
        return "pronte"
    if v.fase in ("lavorazione", "da_ritirare"):
        return "esterne"
    if v.fase == "in_viaggio":
        return "viaggio"
    return f"sede-{v.sede_id}"


def _carica_insieme():
    """24/12/2026 sera: negli elenchi lunghi adesivo, luogo e danni si leggono per tutti i veicoli insieme."""
    from sqlalchemy.orm import selectinload
    return selectinload(Veicolo.tag), selectinload(Veicolo.sede), selectinload(Veicolo.danni)


def _dati_mappa(risultati):
    """Punti della mappa dello Stock (anche dal telefono, scheda Cerca): auto con la posizione e luoghi."""
    from . import console
    # una sola mappa: da lontano un punto per luogo (sedi e fornitori), avvicinandosi le singole auto
    # 03/12/2026 (furgone di Autosile senza puntino): un'auto ferma senza posizione sua sta sul punto del suo luogo
    auto = []
    for v in risultati:
        lat, lon, stimata = v.lat, v.lon, False
        fuori = bool(v.fuori_posto)
        # 13/12/2026 sera, richiesta dell'utente: spostata senza DDT → sulla mappa solo l'ultima posizione regolare
        # (il suo luogo), non il punto del GPS (03/12: un'auto abbinata con la posizione approssimativa finiva a
        # chilometri dal piazzale e non si vedeva più)
        if (lat is None or fuori) and v.stato == "in_sede" and v.sede is not None and v.sede.lat is not None:
            lat, lon, stimata = v.sede.lat, v.sede.lon, not fuori
        if lat is None:
            continue
        auto.append({"lat": lat, "lon": lon, "fase": v.fase, "stato": Veicolo.FASI[v.fase], "sede": v.sede_id,
                     "titolo": v.descrizione,
                     "sotto": (v.targa or "VIN …" + v.vin[-8:]) + (" · posizione del luogo, non ancora la sua" if stimata else "")
                              + (" · spostata senza DDT: ultima posizione regolare, da regolarizzare" if fuori else ""),
                     "url": url_for("main.veicolo", veicolo_id=v.id), "trova": url_for("main.trova", veicolo_id=v.id),
                     "id": v.id,
                     # 16/12/2026, richiesta dell'utente: fumetto dell'auto come una piccola carta (logo, condizione,
                     # targa e telaio, stato col suo colore e luogo, avviso a parte, due pulsanti)
                     "logo": marchi.url(v.marca), "targa": v.targa or "", "vin8": v.vin[-8:],
                     "cond": "Km 0" if v.condizione == "nuovo" and v.km0 else Veicolo.CONDIZIONI.get(v.condizione or "", ""),
                     # 24/12/2026, richiesta dell'utente: anteprima meno fitta, con i dati principali in griglia
                     "cond_tipo": "km0" if v.condizione == "nuovo" and v.km0 else (v.condizione or ""),
                     "versione": v.versione or "", "colore": v.colore or "", "alim": v.alimentazione or "",
                     "immatricolato": v.immatricolata_il.strftime("%m/%Y") if v.immatricolata_il else "",
                     "km": f"{v.km:,} km".replace(",", ".") if v.km and (v.condizione != "nuovo" or v.km0) else "",
                     "adesivo": v.codice_adesivo,
                     "luogo": v.sede.nome if v.stato == "in_sede" and v.sede is not None else "",
                     "nota": ("Spostata senza DDT: è sull'ultima posizione regolare, da regolarizzare" if fuori else
                              "Importato dal gestionale in questo piazzale: posizione da aggiornare"
                              if stimata and v.posizione_da_aggiornare else
                              "Posizione del luogo: il veicolo non ha ancora la sua" if stimata else "")})
    # tutti i piazzali con la posizione, anche vuoti, più i luoghi dove ci sono auto ferme
    luoghi = {v.sede for v in risultati if v.sede is not None and v.stato == "in_sede"}
    luoghi |= set(Sede.query.filter(Sede.attiva.is_(True), Sede.tipo == "propria", Sede.lat.isnot(None)))
    luoghi = sorted(luoghi, key=lambda x: (x.tipo != "propria", x.nome))
    punti = []
    for sede in luoghi:
        voci = [v for v in risultati if v.sede is sede and v.stato == "in_sede"]
        coord = [(v.lat, v.lon) for v in voci if v.lat is not None]
        if sede.lat is not None:
            centro = (sede.lat, sede.lon)
        elif coord:
            centro = (sum(c[0] for c in coord) / len(coord), sum(c[1] for c in coord) / len(coord))
        else:
            continue
        # 03/12/2026: luoghi allo stesso indirizzo (sede legale e il suo piazzale) sono un punto solo con le auto sommate:
        # prima erano due segnaposto sovrapposti (uno con 0 e uno con 1) e se ne vedeva l'uno o l'altro a seconda dello zoom
        gemello = next((p for p in punti if p["sede"].tipo == "propria" and sede.tipo == "propria"
                        and console.stesso_posto(p["sede"], sede)), None)
        if gemello is not None:
            gemello["n"] += len(voci)
            if len(voci) > gemello["n_id"]:  # toccando il punto si sceglie il luogo con più auto
                gemello.update(id=sede.id, n_id=len(voci))
            continue
        punti.append({"sede": sede, "id": sede.id, "n_id": len(voci), "nome": sede.nome, "n": len(voci),
                      "lat": centro[0], "lon": centro[1], "esterna": sede.esterna})
    piazzali = [{k: v for k, v in p.items() if k not in ("sede", "n_id")} for p in punti]
    return auto, piazzali


@bp.route("/stock")
@solo_interni
def piazzale():
    """Stock: ogni auto non ancora consegnata al cliente, anche se è in preparazione, da un fornitore,
    pronta o in viaggio (sempre con la sua posizione sulla mappa). Esce dallo stock alla consegna."""
    if g.utente.venditore and request.args.get("vista") in ("mie", "libere"):
        # 23/11/2026: le sue vetture e quelle libere; 29/11/2026: senza "vista" anche lui vede tutto lo stock con la mappa
        return _pagina_venditore(request.args.get("vista"))
    # 24/12/2026 sera: adesivo, luogo e danni di tutti i veicoli in tre letture (prima una per veicolo)
    stock = (Veicolo.query.filter(Veicolo.in_stock).options(*_carica_insieme())
             .order_by(Veicolo.marca, Veicolo.modello).all())
    f = {k: request.args.get(k, "").strip() for k in CHIAVI_FILTRO + ("q",)}
    # la sede si sceglie sulla mappa, senza ricaricare: qui non si filtra per sede
    risultati = _filtra_veicoli(stock, {k: v for k, v in f.items() if k != "sede"})
    if f["q"]:
        parole = f["q"].lower().split()
        risultati = [v for v in risultati if all(
            p in " ".join(str(x) for x in (v.marca, v.modello, v.versione, v.colore, v.alimentazione, v.anno, v.vin,
                                          v.targa, v.codice_adesivo, v.sede.nome if v.sede else "")
                          if x).lower()
            or vin_mod.normalizza(p).lower() in v.vin.lower()
            for p in parole)]
    # zone: prima le sedi proprie (auto ferme), poi preparazione, lavorazioni esterne, viaggio
    per_zona = {}
    for v in risultati:
        per_zona.setdefault(_zona_stock(v), []).append(v)
    # 13/12/2026: prima le sedi della concessionaria, poi i luoghi fuori sede (esposizioni, conto visione…)
    sedi_proprie = sorted({v.sede for v in risultati if _zona_stock(v).startswith("sede-")},
                          key=lambda x: (x.tipo != "propria", x.nome))
    gruppi = [{"chiave": "fuori", "titolo": "DDT da regolarizzare", "icona": "attenzione",
               "voci": per_zona["fuori"], "fuori": True}] if "fuori" in per_zona else []
    gruppi += [{"chiave": f"sede-{sd.id}", "titolo": sd.nome + ("" if sd.tipo == "propria" else " · fuori sede"),
                "icona": "piazzale" if sd.tipo == "propria" else "pin", "fuori": sd.tipo != "propria",
                "voci": per_zona[f"sede-{sd.id}"]} for sd in sedi_proprie]
    gruppi += [{"chiave": k, "titolo": t, "icona": ic, "voci": per_zona[k]} for k, t, ic in ZONE_STOCK if k in per_zona]
    auto, piazzali = _dati_mappa(risultati)
    senza_posizione = Sede.query.filter(Sede.attiva.is_(True), Sede.tipo == "propria", Sede.lat.is_(None)).count()
    from . import dashboard  # 22/11/2026: lo stock per marca sta qui (tolto dalla Home)
    marche, n_marche = dashboard.stock_per_marca(stock, quante=12)
    # 23/12/2026, richiesta dell'utente: i veicoli caricati dal gestionale e non ancora localizzati stanno a parte,
    # finché qualcuno non li trova la prima volta (servizi.localizza): non sono ancora in stock né sulla mappa
    # 27/12/2026, Beta: quelli in arrivo hanno la loro lista (in_arrivo.py)
    attese = [k for k in Veicolo.ATTESE if not (k == "arrivo" and in_arrivo.accesa())]
    attesa = (Veicolo.query.filter(Veicolo.stato != "consegnato", Veicolo.attesa.in_(attese))
              .order_by(Veicolo.marca, Veicolo.modello).all())
    da_localizzare = [{"chiave": k, "titolo": t, "voci": [v for v in attesa if v.attesa == k]}
                      for k, t in Veicolo.ATTESE.items()]
    da_localizzare = [x for x in da_localizzare if x["voci"]]
    return render_template("piazzale.html", gruppi=gruppi, da_localizzare=da_localizzare, n_attesa=len(attesa), totale=len(risultati), f=f, marche=marche, n_marche=n_marche,
                           opzioni=_filtri_veicoli(stock, f), auto=auto, piazzali=piazzali,
                           senza_posizione=senza_posizione,
                           filtri_attivi=[k for k in CHIAVI_FILTRO if f[k]])


@bp.route("/veicolo/<int:veicolo_id>/preparazione", methods=["POST"])
@solo_interni
def avvia_preparazione(veicolo_id):
    """Auto che non deve andare da fornitori esterni: direttamente in preparazione."""
    v = db.get_or_404(Veicolo, veicolo_id)
    session.pop("ultimo_tocco", None)  # il tocco è servito ad avviarla: il primo passo vuole un nuovo tocco
    try:
        # 14/11/2026: orario automatico (primo slot libero a 10 giorni lavorativi) o scelto tra 1 e 10 giorni lavorativi
        modo = request.form.get("modo_orario", "")
        pronta = None if modo == "auto" else _data_ora("pronta_entro")
        if modo == "scelgo" or pronta is not None:
            servizi.controlla_slot_scelto(pronta)
        prep = servizi.metti_in_preparazione(v, g.utente, pronta)
        db.session.commit()
        slot = prep.pronta_entro_at if prep else None
        flash(f"{v.descrizione} è in preparazione per la consegna"
              + (f": in calendario {GIORNI_SETTIMANA[slot.weekday()]} {slot:%d/%m} alle {slot:%H:%M}." if slot else "."), "ok")
    except Vietato as e:
        db.session.rollback()
        flash(str(e), "errore")
    return redirect(percorso_interno(request.form.get("torna")) or url_for("main.veicolo", veicolo_id=v.id))


def _data_ora(campo):
    """Valore di un campo datetime-local (YYYY-MM-DDTHH:MM), oppure None."""
    try:
        return datetime.strptime(request.form.get(campo, "").strip(), "%Y-%m-%dT%H:%M")
    except ValueError:
        return None


@bp.route("/preparazione/<int:prep_id>/elimina", methods=["POST"])
@solo_interni
def elimina_preparazione(prep_id):
    """Solo amministratore (14/11/2026): toglie la preparazione, l'auto torna in sede."""
    prep = db.get_or_404(Preparazione, prep_id)
    nome = prep.veicolo.descrizione
    try:
        servizi.elimina_preparazione(prep, g.utente)
        db.session.commit()
        flash(f"Preparazione di {nome} eliminata: l'auto torna in sede.", "ok")
    except Vietato as e:
        db.session.rollback()
        flash(str(e), "errore")
    return redirect(percorso_interno(request.form.get("torna")) or url_for("main.preparazione"))


@bp.route("/preparazione/<int:prep_id>/scadenza", methods=["POST"])
@solo_interni
def scadenza_preparazione(prep_id):
    """Quando l'auto deve essere pronta: si fissa una volta sola (se manca), poi non si sposta."""
    serve_permesso("orario_preparazione", "L'orario della preparazione lo fissano backoffice, preparatore, responsabile commerciale e amministratore.")
    prep = db.get_or_404(Preparazione, prep_id)
    try:
        servizi.controlla_slot_scelto(_data_ora("pronta_entro"))
        servizi.fissa_scadenza(prep, _data_ora("pronta_entro"))
        db.session.commit()
        flash(f"{prep.veicolo.descrizione}: in calendario il {prep.pronta_entro_at:%d/%m alle %H:%M}.", "ok")
    except Vietato as e:
        db.session.rollback()
        flash(str(e), "errore")
    return redirect(percorso_interno(request.form.get("torna")) or url_for("main.preparazione"))


@bp.route("/veicolo/<int:veicolo_id>/consegna/sede", methods=["POST"])
@solo_interni
def sede_consegna(veicolo_id):
    """Auto pronta: in quale sede verrà consegnata al cliente. L'appuntamento con il cliente non si
    fissa qui: lo gestisce il portale delle consegne della concessionaria."""
    serve_permesso("consegnare", "La consegna la gestiscono backoffice, venditori, consegne, responsabile commerciale e amministratore.")
    v = db.get_or_404(Veicolo, veicolo_id)
    try:
        servizi.imposta_consegna(v, g.utente, db.session.get(Sede, request.form.get("sede_id", type=int) or 0))
        db.session.commit()
        flash(f"Consegna presso {v.consegna_sede.nome}."
              + ("" if v.sede_id == v.consegna_sede_id else " Ora emetti l'ultimo DDT per portarla lì."), "ok")
    except Vietato as e:
        db.session.rollback()
        flash(str(e), "errore")
    return redirect(percorso_interno(request.form.get("torna")) or url_for("main.veicolo", veicolo_id=v.id) + "#consegna")


@bp.route("/veicolo/<int:veicolo_id>/consegna", methods=["POST"])
@solo_interni
def consegna(veicolo_id):
    serve_permesso("consegnare", "La consegna la gestiscono backoffice, venditori, consegne, responsabile commerciale e amministratore.")
    v = db.get_or_404(Veicolo, veicolo_id)
    if not v.senza_consegna:  # l'usato esce dallo stock dall'ufficio, anche se non è più qui
        inquadrato.richiedi(v)
    lat, lon = _coord()
    if lat is None and current_app.config["DEMO"] and v.sede is not None:
        lat, lon = v.sede.lat, v.sede.lon
    try:
        if not v.targa and _targa():  # schermata del tocco: targa e consegna in un gesto solo
            if _targa_insolita():
                raise Vietato(_targa_insolita())
            v.targa = _targa()
        servizi.consegna_al_cliente(v, g.utente, lat, lon)
        db.session.commit()
        _offri_annulla(v.id)
        flash(f"{v.descrizione} consegnata: la trovi nell'archivio “Consegnate”.", "ok")
    except Vietato as e:
        db.session.rollback()
        flash(str(e), "errore")
    return redirect(percorso_interno(request.form.get("torna")) or url_for("main.veicolo", veicolo_id=v.id))


# ---------------------------------------------------------------- veicoli

@bp.route("/cerca")
@solo_interni
def cerca():
    f = {k: request.args.get(k, "").strip() for k in CHIAVI_FILTRO + ("q",)}
    base = Veicolo.query
    if f["fase"] != "consegnato":
        base = base.filter(Veicolo.stato != "consegnato")
    # ogni parola scritta deve trovarsi in un dato dell'auto (12/11/2026 sera: prima "Volkswagen Golf" o
    # "golf bianca" non trovavano nulla, e il telaio si trovava solo dalle ultime cifre)
    for parola in f["q"].split():
        like = f"%{parola}%"
        base = base.filter(or_(
            Veicolo.vin.ilike(f"%{vin_mod.normalizza(parola)}%"), Veicolo.vin.ilike(like),
            Veicolo.modello.ilike(like), Veicolo.marca.ilike(like), Veicolo.versione.ilike(like),
            Veicolo.colore.ilike(like), Veicolo.targa.ilike(like)))
    tutti = [v for v in base.order_by(Veicolo.marca, Veicolo.modello, Veicolo.id).limit(500).all() if g.utente.vede_auto(v)]
    if request.args.get("parziale"):  # dal telefono, mentre si scrive: solo le auto trovate
        return render_template("_risultati_telefono.html", f=f, risultati=_filtra_veicoli(tutti, f))
    stock = [v for v in Veicolo.query.filter(Veicolo.in_stock).options(*_carica_insieme()).all()
             if g.utente.vede_auto(v)]
    auto_mappa, luoghi_mappa = _dati_mappa(stock)
    return render_template("cerca.html", f=f, risultati=_filtra_veicoli(tutti, f), auto_mappa=auto_mappa,
                           luoghi_mappa=luoghi_mappa,
                           opzioni=_filtri_veicoli(tutti, f), filtri_attivi=[k for k in CHIAVI_FILTRO if f[k]])


def pulisci_uid(testo):
    """Numero di serie dell'adesivo dal link unico (UID mirror NTAG21x: 14 cifre esadecimali in coda al link,
    a volte seguite da "x" e dal contatore) o dal Web NFC ("04:a2:3b:…"). Vuoto se non è un numero di serie."""
    pulito = re.sub(r"[^0-9A-F]", "", (testo or "").upper().split("X")[0])
    # 24/11/2026: un segnaposto (00000000000000, FFFF…) non è un numero di serie: tutti gli adesivi sarebbero uguali
    return pulito if 8 <= len(pulito) <= 20 and len(set(pulito)) > 1 else ""


TUTTE_ORG = {"tutte_le_organizzazioni": True}


def _tag_attuale(tag):
    """Adesivo passato a un altro dealer insieme all'auto: vale quello nuovo (stesso adesivo fisico)."""
    if tag is not None and tag.trasferito_at:
        nuovo = Tag.query.filter_by(codice_precedente=tag.codice).execution_options(**TUTTE_ORG).first()
        return nuovo or tag
    return tag


def _consegnato_con(tag):
    """Il veicolo già consegnato che ha ancora questo adesivo, altrimenti None."""
    if tag.veicolo_id is not None or not tag.ultimo_veicolo_id:
        return None
    v = db.session.get(Veicolo, tag.ultimo_veicolo_id)
    return v if v is not None and v.stato == "consegnato" else None


def _pagina_pubblica(tag, altra_org=False, dati=True):
    """Tocco senza accesso (29/11/2026, richiesta dell'utente): solo i dati del veicolo, mai la concessionaria,
    la posizione, i DDT, i danni o le persone. Telaio coperto (ultime 4 cifre). Con "Accedi" si torna al tocco.
    27/12/2026: dati=False per i link /t/, che hanno codici in fila e si indovinano: stessa pagina per ogni codice, anche
    inesistente. I dati si vedono solo dal QR stampato (/q/), che ha il codice di controllo."""
    if not dati:
        return render_template("adesivo_pubblico.html", tag=None, v=None, riservato=True, altra_org=altra_org,
                               consegnato=False, assistenza=None,
                               accedi=url_for("auth.login", next=request.full_path.rstrip("?")))
    tag = _tag_attuale(tag)
    v = None
    vid = tag.veicolo_id or tag.ultimo_veicolo_id if tag is not None else None
    if vid:
        v = Veicolo.query.filter_by(id=vid).execution_options(**TUTTE_ORG).first()
    from . import post_vendita
    torna = request.full_path.rstrip("?")
    return render_template("adesivo_pubblico.html", tag=tag, v=v, altra_org=altra_org,
                           consegnato=v is not None and v.stato == "consegnato",
                           assistenza=post_vendita.per_veicolo(v, tag) if not altra_org else None,
                           accedi=url_for("auth.login", next=torna))


@bp.route("/t", methods=["GET"])
@bp.route("/t/", methods=["GET"])
def tap_unico():
    """Link unico per tutti gli adesivi (20/11/2026): https://<portale>/t?uid=<numero di serie>.
    L'adesivo aggiunge da solo il suo numero di serie (UID mirror); un numero mai visto, toccato dal personale
    della concessionaria, diventa un adesivo nuovo col codice progressivo (SIGLA-0001…) e apre "Nuova auto".
    Da lì si prosegue come con i link /t/<codice> (posizione, abbinamento, scheda dell'auto)."""
    uid = pulisci_uid(request.args.get("uid"))
    if not uid:  # 24/11/2026: numero di serie messo dall'app in un altro punto del link (14 cifre esadecimali)
        m = re.search(r"(?<![0-9A-Fa-f])([0-9A-Fa-f]{14})(?![0-9A-Fa-f])", request.query_string.decode("latin-1"))
        uid = pulisci_uid(m.group(1)) if m else ""
    if not uid:  # adesivo scritto senza UID mirror: pagina che lo spiega (non la 404 generica, che confonde)
        return render_template("adesivo_senza_uid.html", link_letto=request.url), 404
    tag = Tag.query.filter_by(uid=uid).execution_options(tutte_le_organizzazioni=True).first()
    if g.utente is None:
        return _pagina_pubblica(tag, dati=False)
    if tag is not None and tag.org_id != g.org_id:
        return _pagina_pubblica(tag, altra_org=True, dati=False)
    if tag is None:
        if not g.utente.interno:
            abort(403, "Adesivo nuovo: lo registra la concessionaria al primo uso.")
        try:
            tag = servizi.primo_adesivo_libero(uid, "link_unico", g.utente)
        except servizi.Vietato as e:
            abort(403, str(e))
        try:
            db.session.commit()
        except IntegrityError:  # doppio tocco nello stesso istante: l'adesivo è già stato registrato
            db.session.rollback()
            tag = Tag.query.filter_by(uid=uid).first_or_404()
    return redirect(url_for("main.tap", codice=tag.codice))


@bp.route("/t/<codice>", methods=["GET", "POST"])
def tap(codice):
    """Punto di ingresso di ogni tocco NFC. Prima si rileva la posizione del telefono (obbligatoria:
    senza non si prosegue) e la si salva sull'auto; poi si va dove serve."""
    if g.utente is None:
        if request.method == "POST":
            return redirect(url_for("main.tap", codice=codice))
        return _pagina_pubblica(None, dati=False)
    tag = Tag.query.filter_by(codice=codice.upper()).first()
    if tag is None:  # auto arrivata da un altro dealer: sull'adesivo c'è ancora il suo link (21/11/2026)
        nuovo = Tag.query.filter_by(codice_precedente=codice.upper()).first()
        if nuovo is not None:
            return redirect(url_for("main.tap", codice=nuovo.codice), code=307)
        altro = Tag.query.filter(or_(Tag.codice == codice.upper(), Tag.codice_precedente == codice.upper())) \
            .execution_options(**TUTTE_ORG).first()
        if altro is not None:  # adesivo di un'altra concessionaria
            return _pagina_pubblica(altro, altra_org=True, dati=False)
        abort(404, "Adesivo non registrato nel sistema.")
    if tag.trasferito_at:
        abort(403, f"Questo adesivo è passato a {tag.trasferito_a} insieme all'auto.")
    if tag.sostituito_da:  # 24/12/2026 sera: codice digitale sostituito da un'etichetta stampata
        return render_template("errore.html", codice=410, titolo="Codice non più valido",
                               spiegazione=f"Questo codice è stato sostituito dall'etichetta {tag.sostituito_da}: "
                                           "usa quella e butta questo adesivo."), 410
    # 26/12/2026: l'adesivo resta sul veicolo anche dopo la consegna. Il personale vede che è stato consegnato e può
    # riprenderlo in stock (permuta); la posizione dell'auto del cliente non si chiede e non si salva.
    v = _consegnato_con(tag)
    if v is not None:
        if not servizi.puo_vedere_veicolo(v, g.utente):
            return _pagina_pubblica(tag, altra_org=True)
        return render_template("adesivo_consegnato.html", tag=tag, v=v)
    lat, lon = _coord(usa_tocco=False)  # il tocco rileva sempre una posizione nuova
    if request.method == "POST" and lat is None and current_app.config["DEMO"]:
        lat, lon = _posizione_simulata(tag.veicolo)
    if request.method == "GET" or lat is None:
        return render_template("tocco.html", tag=tag, errore=request.method == "POST",
                               imprecisa=getattr(g, "posizione_imprecisa", None), precisione_max=servizi.PRECISIONE_MAX_M)
    session["posizione_tocco"] = {"lat": lat, "lon": lon, "at": time.time()}
    v = tag.veicolo
    from . import adesivi_digitali  # 21/12/2026: stesso veicolo letto da poco lontano da qui = adesivo forse copiato
    copia = adesivi_digitali.avviso_copia(v, lat, lon)
    if copia:
        flash(copia, "errore")
    inquadrato.conferma(tag, v)
    if v is not None:  # "fatto" premuto subito dopo questo tocco vale come conferma (vedi tocco_passo)
        session["ultimo_tocco"] = {"veicolo": v.id, "at": time.time()}
    if v is not None and _tocco_aggiorna_posizione(v):
        servizi.registra_evento(v, "tocco", g.utente, lat, lon, precisione=getattr(g, "precisione", None))
        db.session.commit()
    return prosegui_dal_tocco(v, tag)


def prosegui_dal_tocco(v, tag=None):
    """Dove porta un tocco dopo che la posizione è salvata."""
    if g.utente.venditore:  # 23/11/2026: il venditore dal tocco vede la scheda della sua auto (o di una libera)
        if v is None or not servizi.puo_vedere_veicolo(v, g.utente):
            abort(403, "Questa auto è di un altro venditore." if v is not None else "Le auto nuove le carica l'ufficio.")
        return redirect(url_for("main.veicolo", veicolo_id=v.id))
    if _bozza_multiplo().get("raccolta"):
        if v is not None and inquadrato.manca(v):  # riconosciuto dal telaio, serve l'adesivo
            return redirect(url_for("abbinamento.inquadra", veicolo_id=v.id))
        categoria, messaggio = _aggiungi_a_multiplo(v)
        flash(messaggio, categoria)
        return redirect(url_for("main.ddt_multiplo"))
    if v is None:
        if not g.utente.interno:
            abort(403)
        return redirect(url_for("main.abbina", codice=tag.codice))
    # chi prepara le auto (mansione Preparatore): il tocco stesso chiude il passo, con "Annulla" per pochi secondi
    prep = v.preparazione_attiva
    if (prep is not None and g.utente.ruolo == "preparatore" and servizi.puo_vedere_veicolo(v, g.utente)
            and not servizi.bloccata_da_danni(prep)):
        prima = prep.avanzamento
        try:
            servizi.avanza_preparazione(prep, g.utente)
            db.session.commit()
            session.pop("ultimo_tocco", None)
            _offri_annulla(v.id)
            return _dopo_il_passo(v, prep, prima)
        except Vietato as e:
            db.session.rollback()
            flash(str(e), "errore")
    # auto in viaggio: il tocco serve solo a confermare l'arrivo e chiudere il DDT
    if v.movimento_aperto:
        return redirect(url_for("main.arrivo_da_tap", ddt_id=v.movimento_aperto.ddt.id))
    if servizi.puo_vedere_veicolo(v, g.utente):
        return redirect(url_for("main.tocco_scelta", veicolo_id=v.id))
    for m in (v.movimento_predisposto, v.ultimo_arrivo):
        if m and m.ddt and servizi.puo_vedere(m.ddt, g.utente):
            return _torna_al_ddt(m.ddt)
    abort(403, "Questa auto non è in carico alla tua sede.")


@bp.route("/q/<testo>", methods=["GET", "POST"])
def adesivo_stampato(testo):
    """21/12/2026: QR dell'adesivo stampato (SIGLA-0042-K7Q4M2). Il codice di controllo deve tornare con la chiave
    segreta della concessionaria; poi è un tocco come quello dell'NFC (posizione, poi cosa fare)."""
    from . import adesivi_digitali
    tag = adesivi_digitali.verifica(testo)
    if tag is None:
        return render_template("errore.html", codice=404, titolo="Adesivo non valido",
                               spiegazione="Il codice di questo adesivo non è giusto: potrebbe essere una copia o un "
                                           "adesivo rovinato. Riconosci il veicolo inquadrando il telaio."), 404
    if g.utente is None:
        return _pagina_pubblica(tag)
    if tag.org_id != g.org_id:
        return _pagina_pubblica(tag, altra_org=True)
    inquadrato.lettura(tag, "adesivo")
    return tap(tag.codice)


@bp.route("/b/<testo>")
def chiavi(testo):
    """24/12/2026 sera, richiesta dell'utente: il QR della bindella delle chiavi. Mostra dov'è il veicolo (luogo,
    posizione sulla mappa, Trova l'auto) senza aggiornare la posizione: le chiavi stanno in ufficio, non sul veicolo.
    Solo con l'accesso e solo per i veicoli della propria concessionaria."""
    tag = adesivi_digitali.verifica(testo)
    if tag is None:
        return render_template("errore.html", codice=404, titolo="Bindella non valida",
                               spiegazione="Il codice di questa bindella non è giusto: potrebbe essere una copia o "
                                           "un'etichetta rovinata."), 404
    if g.utente is None:
        return redirect(url_for("auth.login", next=request.full_path))
    if tag.org_id != g.org_id:
        return _pagina_pubblica(tag, altra_org=True)
    if tag.sostituito_da:
        nuovo = Tag.query.filter_by(codice=tag.sostituito_da).first()
        if nuovo is not None:
            return redirect(url_for("main.chiavi", testo=adesivi_digitali.codice_completo(nuovo)))
    from . import impronte
    v = tag.veicolo
    if v is not None and not servizi.puo_vedere_veicolo(v, g.utente):
        abort(403, "Questo veicolo non è in carico alla tua sede.")
    consegnato = _consegnato_con(tag)
    if consegnato is not None and servizi.puo_vedere_veicolo(consegnato, g.utente):
        return render_template("adesivo_consegnato.html", tag=tag, v=consegnato, chiavi=True)
    return render_template("chiavi.html", tag=tag, v=v, impronte_visibili=impronte.VISIBILE)


@bp.route("/riconosci", methods=["GET", "POST"])
@login_richiesto
def riconosci():
    """21/12/2026, NFC digitale: al posto del tocco si inquadra il QR dell'adesivo stampato o la targhetta del telaio,
    oppure si scrive il codice dell'adesivo. Il veicolo trovato prosegue come dopo un tocco."""
    from . import adesivi_digitali
    errore = None
    # 28/12/2026, richiesta di Enrico: come con l'NFC si parte dall'adesivo; con la foto del telaio o della targa si
    # cerca soltanto (modo=cerca, dalla pagina Cerca) e si apre la scheda
    solo_qr = inquadrato.obbligatorio()
    cerca = solo_qr and request.values.get("modo") == "cerca" and g.utente.interno
    if request.method == "POST":
        testo = (request.form.get("codice") or "").strip()
        vin = vin_mod.normalizza(request.form.get("vin"))
        if testo:
            tag = adesivi_digitali.verifica(testo)
            if tag is None or tag.org_id != g.org_id:
                errore = "Codice non riconosciuto: controlla di averlo scritto tutto, con i 6 caratteri finali."
            elif "/B/" in testo.upper():  # 24/12/2026 sera: QR della bindella delle chiavi → dov'è, senza tocco
                return redirect(url_for("main.chiavi", testo=adesivi_digitali.codice_completo(tag)))
            else:
                inquadrato.lettura(tag, "adesivo")
                return redirect(url_for("main.tap", codice=tag.codice))
        elif vin_mod.valido(vin):
            v = Veicolo.query.filter_by(vin=vin).first()
            if solo_qr:
                if cerca and v is not None and v.stato != "consegnato" and servizi.puo_vedere_veicolo(v, g.utente):
                    return redirect(url_for("main.veicolo", veicolo_id=v.id))
                errore = (f"Il telaio …{vin[-8:]} non è tra i veicoli in stock. Per inserirlo inquadra un'etichetta libera."
                          if cerca else "Inquadra l'adesivo del veicolo: il telaio si fotografa dopo, solo per un'etichetta nuova.")
                return render_template("riconosci.html", errore=errore, solo_qr=solo_qr, cerca=cerca)
            if v is None or v.stato == "consegnato":
                if not g.utente.interno:
                    abort(403, "Questo telaio non è tra i veicoli in carico.")
                return redirect(url_for("main.nuova_auto", vin=vin))
            tag = v.tag or adesivi_digitali.assegna(v, g.utente)
            db.session.commit()
            inquadrato.lettura(tag, "telaio")
            return redirect(url_for("main.tap", codice=tag.codice))
        else:
            errore = "Telaio non valido: servono 17 caratteri (lettere I, O e Q non ammesse)."
    return render_template("riconosci.html", errore=errore, solo_qr=solo_qr, cerca=cerca)


@bp.route("/demo/tocco")
@login_richiesto
def demo_tocco():
    """Solo in demo: gli adesivi da "toccare" dal computer, senza NFC né GPS."""
    if not current_app.config["DEMO"]:
        abort(404)
    tag = Tag.query.order_by(Tag.codice).all()
    visibili = [t for t in tag if t.veicolo and t.veicolo.stato != "consegnato"
                and servizi.puo_vedere_veicolo(t.veicolo, g.utente)]
    gruppi = [("Ferme: “Inizia spostamento”", [t for t in visibili if t.veicolo.stato == "in_sede"]),
              ("In viaggio: “Arrivato a destinazione”", [t for t in visibili if t.veicolo.stato == "in_viaggio"])]
    if g.utente.interno:
        gruppi.append(("Adesivi liberi: abbina un'auto", [t for t in tag if t.veicolo is None]))
    return render_template("demo_tocco.html", gruppi=gruppi)


@bp.route("/veicolo/<int:veicolo_id>/trova")
@login_richiesto
def trova(veicolo_id):
    """Trova l'auto in piazzale (12/11/2026 sera): freccia e distanza dal telefono all'ultima posizione nota."""
    v = _veicolo_visibile(veicolo_id)
    return render_template("trova.html", v=v)


@bp.route("/veicolo/<int:veicolo_id>/dati")
@login_richiesto
def dati_auto(veicolo_id):
    """Anagrafica dell'auto (13/11/2026 notte): tutti i dati del mezzo in una pagina, dal telefono si apre toccando
    la carta dell'auto dopo il tocco dell'adesivo."""
    v = _veicolo_visibile(veicolo_id)
    storico = sorted((m for m in v.movimenti if m.ddt and not m.ddt.annullato_at and servizi.puo_vedere(m.ddt, g.utente)),
                     key=lambda m: m.ddt.emesso_at, reverse=True)
    return render_template("veicolo_dati.html", v=v, storico=storico, torna=request.args.get("torna", ""))


@bp.route("/veicolo/<int:veicolo_id>/tocco")
@login_richiesto
def tocco_scelta(veicolo_id):
    """Dopo il tocco su un'auto ferma: dati dell'auto in alto, poi le azioni. Se è in preparazione,
    l'avanzamento: ogni passo si aggiorna solo con un tocco NFC (un tocco = un passo)."""
    v = _veicolo_visibile(veicolo_id)
    if g.utente.venditore:
        return redirect(url_for("main.veicolo", veicolo_id=v.id))
    ddt = sorted({m.ddt for m in v.movimenti if m.ddt and not m.ddt.annullato_at and servizi.puo_vedere(m.ddt, g.utente)},
                 key=lambda d: d.emesso_at, reverse=True)
    prep = v.preparazione_attiva
    fatto = request.args.get("fatto", type=int)  # passo appena chiuso: la grafica lo anima
    if prep is None and fatto is not None and v.fase in ("pronta", "in_sede"):
        prep = v.ultima_preparazione  # ultimo passo appena fatto: si mostra il 100%
    puo_spostare = servizi.puo_emettere(v, g.utente) or servizi.puo_emettere_ultimo_ddt(v, g.utente)
    lat, lon = _posizione_tocco()
    # ritiro predisposto: se è assegnato a chi ha toccato si prende in carico da qui
    predisposto = v.movimento_predisposto
    ritiro = predisposto if predisposto and servizi.puo_prendere_in_carico(predisposto, g.utente) else None
    distanza_ritiro = None
    if ritiro and lat is not None and not current_app.config["DEMO"] and ritiro.da_sede and ritiro.da_sede.lat is not None:
        distanza_ritiro = servizi.distanza_m(lat, lon, ritiro.da_sede.lat, ritiro.da_sede.lon)
    # il partner che ha l'auto: "Lavori finiti" sulla stessa schermata
    arrivo = v.arrivo_qui
    fine_lavori = arrivo if arrivo and servizi.puo_completare_lavorazione(arrivo, g.utente) else None
    return render_template("tocco_scelta.html", v=v, ddt=ddt, prep=prep, fatto=fatto,
                           da=request.args.get("da", type=int), tocco_valido=_tocco_valido(v),
                           puo_spostare=puo_spostare and not ritiro,
                           proposte=_destinazioni_proposte(v) if puo_spostare and not ritiro else [],
                           usate=_usate_da_me(),
                           profilo_mancante=servizi.profilo_guida_mancante(g.utente) if puo_spostare else [],
                           lavorazioni=Movimento.LAVORAZIONI[1:],
                           ritiro=ritiro, distanza_ritiro=distanza_ritiro, raggio=servizi.RAGGIO_ARRIVO_M,
                           fine_lavori=fine_lavori, **(_chi_riporta(v.sede) if fine_lavori else {}),
                           puo_consegnare=servizi.puo_consegnare(v, g.utente) and not v.senza_consegna,
                           puo_predisporre=servizi.puo_predisporre(v, g.utente) and not ritiro,
                           dopo_tocco=lat is not None,
                           no_preparazione=servizi.motivo_no_preparazione(v, g.utente))


ORDINE_PROPOSTE = ("propria", "carrozzeria", "officina", "allestitore", "altro", "esposizione", "concessionario",
                   "rivenditore", "cliente")


def _destinazioni_proposte(v):
    """Tutte le destinazioni dalla più probabile (servizi.destinazioni_ordinate): la schermata del tocco ne
    mostra 4, le altre con "Vedi tutte"."""
    return servizi.destinazioni_ordinate(v, g.utente)


@bp.route("/calendario")
@solo_interni
def calendario_completo():
    """Calendario completo (14/11/2026): il mese con preparazioni e fine lavori dei fornitori insieme,
    per organizzare gli spostamenti. Stati: previsto, in ritardo (su oggi), pronta/finita in anticipo."""
    oggi = adesso().date()
    try:
        anno, mese = map(int, request.args.get("mese", "").split("-"))
        primo = date(anno, mese, 1)
    except ValueError:
        primo = oggi.replace(day=1)
    dopo = (primo.replace(day=28) + timedelta(days=4)).replace(day=1)
    eventi = _eventi_calendario(primo, dopo - timedelta(days=1))
    per_giorno = {}
    for e in eventi:
        per_giorno.setdefault(e["data"], []).append(e)
    inizio = primo - timedelta(days=primo.weekday())
    settimane, giorno = [], inizio
    while giorno < dopo or giorno.weekday() != 0:
        if giorno.weekday() == 0:
            settimane.append([])
        settimane[-1].append({"data": giorno, "nel_mese": giorno.month == primo.month, "oggi": giorno == oggi,
                              "voci": per_giorno.get(giorno, [])})
        giorno += timedelta(days=1)
    prima = (primo - timedelta(days=1)).replace(day=1)
    return render_template("calendario.html", settimane=settimane, titolo=f"{MESI[primo.month - 1].capitalize()} {primo.year}",
                           prec=f"{prima.year}-{prima.month:02d}", succ=f"{dopo.year}-{dopo.month:02d}",
                           conta={k: sum(1 for e in eventi if e["stato"] == k) for k in ("previsto", "ritardo", "anticipo")})


@bp.route("/miei-ddt")
@bp.route("/miei-ddt/chiusi", endpoint="miei_ddt_chiusi")
@solo_interni
def miei_ddt():
    """Terza scheda del telefono (13/11/2026): i DDT legati a chi guarda. 29/11/2026, richiesta dell'utente: nella
    pagina solo quelli in corso; i chiusi di recente in una pagina secondaria che si apre con un pulsante."""
    elenco = _ddt_miei(40)
    in_corso = [d for d in elenco if d.movimento.stato in ("predisposto", "aperto")]
    chiusi = [d for d in elenco if d not in in_corso][:25]
    return render_template("miei_ddt.html", in_corso=in_corso, chiusi=chiusi,
                           solo_chiusi=request.endpoint == "main.miei_ddt_chiusi")


def _ddt_miei(quanti=15):
    """DDT legati a chi guarda: emessi, presi in carico, assegnati o ricevuti da lui (scheda Cerca dal telefono)."""
    me = g.utente.id
    legati = [Ddt.creato_da_id == me, Movimento.partenza_utente_id == me,
              Movimento.assegnato_a_id == me, Movimento.arrivo_utente_id == me]
    if g.utente.venditore:  # 23/11/2026 sera: anche i DDT delle sue auto vendute
        legati.append(Movimento.veicolo_id.in_(db.session.query(Veicolo.id).filter(Veicolo.venditore_id == me)))
    movimenti = (Movimento.query.join(Ddt, Movimento.ddt_id == Ddt.id)
                 .filter(Ddt.annullato_at.is_(None), or_(*legati))
                 .order_by(Ddt.emesso_at.desc()).limit(quanti * 3).all())
    visti, elenco = set(), []
    for m in movimenti:
        if m.ddt_id not in visti:
            visti.add(m.ddt_id)
            elenco.append(m.ddt)
    return elenco[:quanti]


def _usate_da_me():
    """Id delle destinazioni già usate da chi guarda (etichetta "la usi spesso")."""
    righe = (db.session.query(Movimento.a_sede_id).filter(Movimento.partenza_utente_id == g.utente.id)
             .distinct().all())
    return {r[0] for r in righe}


def _chi_riporta(sede):
    """Chi può riportare l'auto dal fornitore (una persona precisa) e chi proporre: l'ultima persona scelta."""
    noi = sorted((u for u in Utente.query.filter_by(attivo=True, sede_id=sede.id) if not u.eliminato),
                 key=lambda u: (u.id != g.utente.id, u.nome))
    dipendenti = sorted((u for u in Utente.query.filter_by(attivo=True, supporto=False) if u.interno and not u.eliminato),
                        key=lambda u: u.nome)
    ultimo = (Movimento.query.filter(Movimento.da_sede_id == sede.id, Movimento.assegnato_a_id.isnot(None))
              .order_by(Movimento.id.desc()).first())
    ids = {u.id for u in noi + dipendenti}
    proposto = ultimo.assegnato_a_id if ultimo and ultimo.assegnato_a_id in ids else g.utente.id
    return {"noi": noi, "dipendenti": dipendenti, "chi_proposto": proposto}


def _tocco_valido(v):
    """True se l'adesivo di quest'auto è stato appena toccato e il tocco non è ancora stato usato."""
    tocco = session.get("ultimo_tocco") or {}
    return (tocco.get("veicolo") == v.id
            and time.time() - tocco.get("at", 0) <= servizi.MINUTI_CONFERMA_TOCCO * 60)


def _dopo_il_passo(v, prep, da):
    """Torna alla schermata del tocco animando il passo appena chiuso (da = % prima del passo)."""
    return redirect(url_for("main.tocco_scelta", veicolo_id=v.id, fatto=len(prep.fasi) - 1, da=da))


@bp.route("/veicolo/<int:veicolo_id>/tocco/passo", methods=["POST"])
@solo_interni
def tocco_passo(veicolo_id):
    """Chiude il passo in corso della preparazione. Vale solo subito dopo un tocco dell'adesivo e il
    tocco si consuma: per il passo successivo serve un nuovo tocco."""
    v = _veicolo_visibile(veicolo_id)
    prep = v.preparazione_attiva
    if prep is None:
        return redirect(url_for("main.tocco_scelta", veicolo_id=v.id))
    if not _tocco_valido(v):
        flash("Inquadra l'adesivo dell'auto: ogni attività della preparazione si conferma così.", "errore")
        return redirect(url_for("main.tocco_scelta", veicolo_id=v.id))
    prima = prep.avanzamento
    try:
        servizi.avanza_preparazione(prep, g.utente)
        db.session.commit()
    except Vietato as e:
        db.session.rollback()
        flash(str(e), "errore")
        return redirect(url_for("main.tocco_scelta", veicolo_id=v.id))
    session.pop("ultimo_tocco", None)
    return _dopo_il_passo(v, prep, prima)


@bp.route("/veicolo/<int:veicolo_id>/sposta", methods=["GET", "POST"])
@login_richiesto
def sposta(veicolo_id):
    """Si sceglie solo la destinazione: vettore, modalità, conducente e firma vengono dal profilo di
    guida; il DDT si emette e l'auto parte con un tocco."""
    v = _veicolo_visibile(veicolo_id)
    if not (servizi.puo_emettere(v, g.utente) or servizi.puo_emettere_ultimo_ddt(v, g.utente)):
        flash("Quest'auto ora non si può spostare da qui.", "errore")
        return redirect(url_for("main.veicolo", veicolo_id=v.id))
    inquadrato.richiedi(v)
    if servizi.profilo_guida_mancante(g.utente):
        return redirect(url_for("main.profilo_guida", poi=url_for("main.sposta", veicolo_id=v.id)))
    if request.method == "POST":
        nuova = request.form.get("nuova_destinazione") is not None
        # con una destinazione nuova lat/lon del modulo sono quelli del suo indirizzo, non del telefono
        lat, lon = _posizione_tocco() if nuova else _coord()
        telefono = (lat, lon)  # la posizione vera, per il rientro dal fornitore (entro 200 m)
        if lat is None:  # il telefono non ha ancora risposto: vale la posizione appena rilevata al tocco
            lat, lon = v.lat, v.lon
        try:
            if nuova and not g.utente.interno:  # 17/12/2026: il partner resta nella rete del dealer
                raise Vietato("Da partner scegli una sede del dealer o uno dei suoi partner.")
            if nuova:
                sede = servizi.destinazione_scritta(request.form["nuova_destinazione"], request.form.get("tipo"))
            else:
                sede = db.session.get(Sede, request.form.get("a_sede_id", type=int) or 0)
            causale = None
            if request.form.get("a_sede_causale"):  # concessionario/rivenditore: luogo e causale insieme
                sid, _, causale = request.form["a_sede_causale"].partition("|")
                sede = db.session.get(Sede, int(sid) if sid.isdigit() else 0)
            documento = servizi.parti_col_tocco(v, sede, g.utente, lat, lon, causale=causale, posizione=telefono,
                                                lavorazione=request.form.get("lavorazione", ""),
                                                lavorazione_note=request.form.get("lavorazione_note", ""),
                                                firma=servizi.firma_valida(request.form.get("firma")))
        except Vietato as e:
            db.session.rollback()
            flash(str(e), "errore")
            return _torna(url_for("main.sposta", veicolo_id=v.id))
        db.session.commit()
        inquadrato.usato(v)
        _offri_annulla(v.id)
        m = documento.movimento
        flash(f"DDT n. {documento.sigla} emesso verso {m.a_sede.nome}. Buon viaggio."
              + ("" if m.lavorazione else " Indica la lavorazione prima dell'arrivo."), "ok")
        return _torna_al_ddt(documento)
    preferite, gruppi = servizi.destinazioni_rapide(v, g.utente)
    # partenza fissa: il luogo in cui l'auto è arrivata l'ultima volta, confrontato col tocco appena fatto
    distanza = None
    if v.sede is not None and v.sede.lat is not None and v.lat is not None:
        distanza = servizi.distanza_m(v.lat, v.lon, v.sede.lat, v.sede.lon)
    return render_template("sposta.html", v=v, preferite=preferite, gruppi=gruppi, distanza=distanza,
                           raggio=servizi.RAGGIO_ARRIVO_M, arrivo=v.ultimo_arrivo)


@bp.route("/profilo-guida", methods=["GET", "POST"])
@login_richiesto
def profilo_guida():
    """Vettore, modalità di trasporto e firma di chi guida: si impostano una volta e valgono per ogni
    partenza col tocco."""
    vettori = Vettore.query.filter_by(attivo=True).order_by(Vettore.nome).all()
    poi = percorso_interno(request.values.get("poi"))
    if request.method == "POST":
        vettore = db.session.get(Vettore, request.form.get("vettore_id", type=int) or 0) \
            or servizi.vettore_predefinito(g.utente)
        mezzo = request.form.get("mezzo", "")
        firma = servizi.firma_valida(request.form.get("firma")) or g.utente.firma
        if vettore is None or not vettore.attivo:
            flash("Scegli il vettore.", "errore")
        elif mezzo not in Movimento.MEZZI:
            flash("Scegli come sposti di solito le auto.", "errore")
        else:
            g.utente.vettore, g.utente.mezzo, g.utente.firma = vettore, mezzo, firma
            db.session.commit()
            flash("Profilo di guida salvato.", "ok")
            return redirect(poi or url_for("main.home"))
    # il vettore viene dall'azienda per cui si lavora: la concessionaria o il proprio fornitore
    predefinito = servizi.vettore_predefinito(g.utente)
    db.session.commit()
    vettore_id = g.utente.vettore_id or predefinito.id
    vettori = Vettore.query.filter_by(attivo=True).order_by(Vettore.proprio.desc(), Vettore.nome).all()
    return render_template("profilo_guida.html", vettori=vettori, mezzi=Movimento.MEZZI, poi=poi,
                           vettore_id=vettore_id, mezzo=g.utente.mezzo or Movimento.MEZZI[0])


def _posizione_simulata(v):
    """Demo senza GPS: l'auto resta dov'era (o nella sua sede, o nella prima sede propria)."""
    if v is not None and v.lat is not None:
        return v.lat, v.lon
    sede = (v.sede if v is not None and v.sede and v.sede.lat is not None else
            Sede.query.filter(Sede.tipo == "propria", Sede.lat.isnot(None)).first())
    return (sede.lat, sede.lon) if sede else (None, None)


def _tocco_aggiorna_posizione(v):
    """Chi inquadra l'adesivo aggiorna la posizione se l'auto è sua da gestire (o gli sta arrivando)."""
    if servizi.puo_vedere_veicolo(v, g.utente):
        return True
    m = v.movimento_aperto
    return m is not None and servizi.puo_vedere(m.ddt, g.utente)


@bp.route("/arrivo/<int:ddt_id>")
@login_richiesto
def arrivo_da_tap(ddt_id):
    """Schermata unica mostrata al tocco di un'auto in viaggio: si può solo confermare l'arrivo."""
    d = db.get_or_404(Ddt, ddt_id)
    m = d.movimento
    if m.stato != "aperto" or d.annullato_at:
        return _torna_al_ddt(d) if servizi.puo_vedere(d, g.utente) else redirect(url_for("main.home"))
    lat, lon = _posizione_tocco()
    distanza = None  # dalla posizione del tocco: si sa subito se si è nel raggio, prima di premere
    if lat is not None and m.a_sede and m.a_sede.lat is not None and not current_app.config["DEMO"]:
        distanza = servizi.distanza_m(lat, lon, m.a_sede.lat, m.a_sede.lon)
    return render_template("arrivo.html", d=d, m=m, raggio=servizi.RAGGIO_ARRIVO_M, lavorazioni=Movimento.LAVORAZIONI,
                           puo_arrivo=servizi.puo_confermare_arrivo(m, g.utente),
                           dopo_tocco=lat is not None, distanza=distanza)


@bp.route("/abbina/<codice>", methods=["GET", "POST"])
@solo_interni
def abbina(codice):
    tag = Tag.query.filter_by(codice=codice).first_or_404()
    if tag.veicolo is not None:
        return redirect(url_for("main.veicolo", veicolo_id=tag.veicolo_id))
    sedi = Sede.query.filter_by(attiva=True, tipo="propria").order_by(Sede.nome).all()

    if request.method == "POST":
        vin = vin_mod.normalizza(request.form.get("vin"))
        if not vin_mod.valido(vin):
            flash("VIN non valido: servono 17 caratteri (lettere I, O, Q non ammesse).", "errore")
            return render_template("abbina.html", tag=tag, sedi=sedi, form=request.form)
        if servizi.blocco_telaio(tag, vin):
            flash(servizi.blocco_telaio(tag, vin), "errore")
            return render_template("abbina.html", tag=tag, sedi=sedi, form=request.form)
        veicolo = Veicolo.query.filter_by(vin=vin).first()
        if veicolo and veicolo.tag and adesivi_digitali.libera(tag) and veicolo.stato != "consegnato":
            return _metti_etichetta(tag, veicolo)  # 24/12/2026 sera: etichetta stampata prima su un veicolo già in stock
        if veicolo and veicolo.tag:
            flash(f"Questo VIN è già abbinato all'adesivo {veicolo.tag.codice}.", "errore")
            return render_template("abbina.html", tag=tag, sedi=sedi, form=request.form)
        if veicolo is None:
            # se arriva dal gestionale (import) esiste già: lo si completa
            veicolo = Veicolo(vin=vin)
            db.session.add(veicolo)
        for campo in ("marca", "modello", "versione", "colore"):
            valore = " ".join(request.form.get(campo, "").split())
            if valore:
                setattr(veicolo, campo, valore)
        veicolo.anno = _anno_scelto() or veicolo.anno
        veicolo.alimentazione = _alimentazione() or veicolo.alimentazione
        vin_mod.completa(veicolo)  # marca, modello e anno non scritti: quelli che il VIN dice con certezza
        uniforma.auto(veicolo)  # scritte tutte allo stesso modo
        if _manca_dato_auto(veicolo):
            flash(_manca_dato_auto(veicolo), "errore")
            return render_template("abbina.html", tag=tag, sedi=sedi, form=request.form)
        # 12/12/2026, richiesta dell'utente: marca e modello devono esistere, altrimenti non si prosegue
        sconosciuto = uniforma.controlla_marca_modello(veicolo.marca, veicolo.modello, vin, veicolo.id)
        if sconosciuto:
            db.session.rollback()
            flash(sconosciuto, "errore")
            return render_template("abbina.html", tag=tag, sedi=sedi, form=request.form)
        if request.form.get("tipologia") in Veicolo.TIPOLOGIE:
            veicolo.tipologia = request.form["tipologia"]
        if request.form.get("condizione") not in Veicolo.CONDIZIONI:
            flash("Indica se l'auto è nuova, usata o importata.", "errore")
            return render_template("abbina.html", tag=tag, sedi=sedi, form=request.form)
        if _manca_km(request.form["condizione"]):
            flash(_manca_km(request.form["condizione"]), "errore")
            return render_template("abbina.html", tag=tag, sedi=sedi, form=request.form)
        if _manca_targa(request.form["condizione"]):
            db.session.rollback()
            flash(_manca_targa(request.form["condizione"]), "errore")
            return render_template("abbina.html", tag=tag, sedi=sedi, form=request.form)
        veicolo.condizione = request.form["condizione"]
        veicolo.km = _km() if veicolo.condizione in Veicolo.CON_KM else None
        if _targa_insolita():
            flash(_targa_insolita(), "errore")
            return render_template("abbina.html", tag=tag, sedi=sedi, form=request.form)
        if _targa():
            veicolo.targa = _targa()
        veicolo.stato, veicolo.consegnato_at = "in_sede", None
        veicolo.sede_id = request.form.get("sede_id", type=int)
        servizi.abbina_tag(tag, veicolo, g.utente)
        servizi.registra_evento(veicolo, "abbinamento", g.utente, *_coord())
        db.session.commit()
        marchi.assicura(veicolo.marca)  # marca nuova: il logo si scarica da solo
        inquadrato.segna(veicolo)  # l'adesivo è stato appena inquadrato
        flash("Auto in stock, abbinata all'adesivo.", "ok")
        return redirect(url_for("main.tocco_scelta", veicolo_id=veicolo.id))

    form = {}
    if tag.primo_vin:  # abbinamento definitivo: l'adesivo torna solo sul suo telaio
        form["vin"] = tag.primo_vin
        flash(f"Questo adesivo è legato per sempre al telaio {tag.primo_vin}: si può riabbinare solo a quello.", "errore")
    lat, lon = _posizione_tocco()
    vicine = [s for s in sedi if s.lat is not None]
    if lat is not None and vicine:  # il piazzale si propone dalla posizione del tocco
        form["sede_id"] = min(vicine, key=lambda s: servizi.distanza_m(lat, lon, s.lat, s.lon)).id
    return render_template("abbina.html", tag=tag, sedi=sedi, form=form, sede_da_posizione="sede_id" in form)


ANNO_MINIMO = 1950


def _anno_scelto():
    """Anno modello dal modulo (dal VIN o scelto), se plausibile."""
    a = request.form.get("anno", type=int)
    return a if a and ANNO_MINIMO <= a <= adesso().year + 1 else None


def _manca_dato_auto(v):
    """Dal 13/11/2026 versione, anno e colore sono obbligatori come marca e modello."""
    mancano = [n for n, val in (("marca", v.marca), ("modello", v.modello), ("versione", v.versione),
                                ("anno", v.anno), ("alimentazione", v.alimentazione), ("colore", v.colore)) if not val]
    return f"Completa i dati dell'auto: manca {', '.join(mancano)}." if mancano else None


def _alimentazione():
    a = request.form.get("alimentazione", "")
    return a if a in Veicolo.ALIMENTAZIONI else ""


def _km():
    """Chilometri dal modulo (23/11/2026): "45.300" o "45 300 km" → 45300; None se vuoto o non valido."""
    cifre = "".join(ch for ch in request.form.get("km", "") if ch.isdigit())
    return int(cifre) if cifre and int(cifre) <= Veicolo.KM_MASSIMI else None


def _manca_km(condizione):
    """Usate e importate: i km sono obbligatori."""
    if condizione in Veicolo.CON_KM and _km() is None:
        return f"Scrivi i km dell'auto {Veicolo.CONDIZIONI[condizione].lower()}."
    return None


def _manca_targa(condizione):
    """12/12/2026, scelta dell'utente: all'ingresso in stock la targa è obbligatoria per le usate."""
    if condizione == "usato" and not _targa():
        return "Scrivi la targa dell'auto usata."
    return None


def _targa():
    return "".join(ch for ch in request.form.get("targa", "").upper() if ch.isalnum())[:12]


# targa italiana dal 1994: due lettere, tre cifre, due lettere (senza I, O, Q, U)
TARGA_ITALIANA = re.compile(r"[A-HJ-NPR-TV-Z]{2}[0-9]{3}[A-HJ-NPR-TV-Z]{2}")


def _targa_insolita():
    """Messaggio se la targa scritta non ha il formato italiano e nessuno ha confermato che è giusta così
    (targa estera o di vecchio formato). La targa non si cambia più: meglio un controllo in più."""
    t = _targa()
    if t and not TARGA_ITALIANA.fullmatch(t) and not request.form.get("targa_ok"):
        return (f"La targa {t} non ha il formato italiano (es. GH123AB): controllala oppure spunta "
                "“È giusta così” se è estera o di vecchio formato.")
    return None


@bp.route("/piazzale/nuova", methods=["GET", "POST"])
@solo_interni
def nuova_auto():
    """Auto nuova in stock: entra solo abbinata al suo adesivo NFC (scelto tra quelli liberi)."""
    sedi = Sede.query.filter_by(attiva=True, tipo="propria").order_by(Sede.nome).all()
    # 09/12/2026: abbinamento definitivo, si scelgono solo adesivi mai stati su un telaio
    liberi = Tag.query.filter(Tag.veicolo_id.is_(None), or_(Tag.primo_vin.is_(None), Tag.primo_vin == ""),
                              Tag.trasferito_at.is_(None)).order_by(Tag.codice).all()
    if request.method == "POST":
        vin = vin_mod.normalizza(request.form.get("vin"))
        sede = db.session.get(Sede, request.form.get("sede_id", type=int) or 0)
        scelto = (request.form.get("tag") or "").strip().upper()
        # 21/12/2026, NFC digitale: senza adesivo fisico scelto il veicolo prende il prossimo codice adesivo
        tag = Tag.query.filter_by(codice=scelto, veicolo_id=None).first() if scelto else None
        condizione = request.form.get("condizione", "")
        if condizione not in Veicolo.CONDIZIONI:
            flash("Indica se l'auto è nuova, usata o importata.", "errore")
        elif _manca_km(condizione):
            flash(_manca_km(condizione), "errore")
        elif _manca_targa(condizione):
            flash(_manca_targa(condizione), "errore")
        elif scelto and tag is None:
            flash(f"L'adesivo {scelto} non è libero: scegline un altro o lascia il codice digitale.", "errore")
        elif not vin_mod.valido(vin):
            flash("VIN non valido: servono 17 caratteri (lettere I, O, Q non ammesse).", "errore")
        elif servizi.blocco_telaio(tag, vin):
            flash(servizi.blocco_telaio(tag, vin), "errore")
        elif (gia := Veicolo.query.filter_by(vin=vin).first()) is not None and (gia.tag is not None or gia.stato == "consegnato"):
            # 21/12/2026: un veicolo caricato dal file dei fatturati è in stock senza adesivo: qui lo si abbina
            flash("Questo VIN è già in Getvingo.", "errore")
        elif sede is None or sede.tipo != "propria":
            flash("Scegli in quale sede si trova.", "errore")
        elif _targa_insolita():
            flash(_targa_insolita(), "errore")
        else:
            # se arriva dal gestionale (import) l'anagrafica esiste già: la si completa
            v = Veicolo.query.filter_by(vin=vin).first() or Veicolo(vin=vin)
            db.session.add(v)
            v.sede, v.stato, v.consegnato_at = sede, "in_sede", None
            v.condizione = condizione
            v.km = _km() if condizione in Veicolo.CON_KM else None
            v.targa = _targa() or v.targa
            if request.form.get("tipologia") in Veicolo.TIPOLOGIE:
                v.tipologia = request.form["tipologia"]
            for k in ("marca", "modello", "versione", "colore"):
                if request.form.get(k, "").strip():
                    setattr(v, k, " ".join(request.form[k].split()))
            v.anno = _anno_scelto() or v.anno
            v.alimentazione = _alimentazione() or v.alimentazione
            vin_mod.completa(v)  # marca, modello e anno non scritti: quelli che il VIN dice con certezza
            uniforma.auto(v)
            errore = _manca_dato_auto(v) or uniforma.controlla_marca_modello(v.marca, v.modello, vin, v.id)
            if errore:
                db.session.rollback()
                flash(errore, "errore")
                return render_template("abbina.html", tag=None, sedi=sedi, tag_liberi=liberi, form=request.form)
            if tag is not None:
                servizi.abbina_tag(tag, v, g.utente)
            else:
                from . import adesivi_digitali
                tag = adesivi_digitali.assegna(v, g.utente)
            servizi.registra_evento(v, "inserimento", g.utente, *_coord())
            db.session.commit()
            marchi.assicura(v.marca)  # marca nuova: il logo si scarica da solo
            flash(f"{v.descrizione} è in stock" + (f" con l'adesivo {v.codice_adesivo}." if v.codice_adesivo else ". Quando attacchi l'etichetta, "
                  "inquadra il suo QR per abbinarla."), "ok")
            return redirect(url_for("main.veicolo", veicolo_id=v.id))
        return render_template("abbina.html", tag=None, sedi=sedi, tag_liberi=liberi, form=request.form)
    # 21/12/2026: da Inquadra con un telaio non ancora in stock, il VIN arriva già scritto
    vin_letto = vin_mod.normalizza(request.args.get("vin"))
    return render_template("abbina.html", tag=None, sedi=sedi, tag_liberi=liberi, form={"vin": vin_letto} if vin_letto else {})


@bp.route("/stock/fatturati", methods=["GET", "POST"])
@solo_interni
def carica_fatturate():
    """21/12/2026, richiesta dell'utente: Excel con i veicoli fatturati in un periodo -> in stock con i dati compilati
    da soli (fatturate.py). Prima l'anteprima riga per riga, poi "Metti in stock"."""
    from . import fatturate
    serve_permesso("modificare_auto", "I veicoli li caricano backoffice, responsabile commerciale e amministratore.")
    # 22/12/2026: sedi e piazzali del dealer; quale per ogni veicolo lo dice il file (colonna Sede)
    sedi = Sede.query.filter_by(attiva=True, tipo="propria").order_by(Sede.sede_legale.desc(), Sede.nome).all()
    def pagina(**k):
        # 24/12/2026, richiesta dell'utente: archivio delle importazioni fatte (data, ora, chi, file)
        archivio = (ImportazioneGestionale.query.order_by(ImportazioneGestionale.at.desc()).limit(50).all()
                    if "voci" not in k else [])
        return render_template("fatturati.html", sedi=sedi, tipi=fatturate.FILE_TIPI, archivio=archivio,
                               ALIMENTAZIONI=Veicolo.ALIMENTAZIONI, **k)
    if request.method == "GET":
        return pagina()
    if not sedi:
        flash("Prima aggiungi una sede in Gestione → Sedi e piazzali.", "errore")
        return pagina()
    def anteprima(righe, scelte=None, nomi=None, colonne=None, file=None, **altro):
        """Il passo 2: l'anteprima riga per riga, salvata per la conferma (anche dopo un'importazione parziale)."""
        scelte = scelte or {}
        voci = fatturate.prepara(righe, sedi, scelte)
        conta = Counter(v["esito"] for v in voci)
        mancano = fatturate.non_nel_file(righe)
        arrivi = in_arrivo.tutti().count() if in_arrivo.accesa() else 0  # un file nuovo li aggiorna
        codice = (fatturate.salva_anteprima({"righe": righe, "scelte": scelte, "nomi": nomi or {},
                                             "colonne": colonne or {}, "file": file or []})
                  if conta["entra"] + conta["scegli"] or mancano or arrivi else "")
        return pagina(voci=voci, conta=conta, codice=codice, colonne=colonne or {}, nomi=nomi or {}, scelte=scelte,
                      scegliere=fatturate.da_scegliere(voci), non_nel_file=mancano, solo_aggiorna=bool(arrivi),
                      dubbi=fatturate.dubbi_raggruppati(voci), **altro)

    if request.form.get("azione") in ("conferma", "riprendi"):
        salvato = fatturate.leggi_anteprima(request.form.get("codice"))
        if salvato is None:
            flash("L'anteprima è scaduta o è già stata usata: carica di nuovo i file.", "errore")
            return pagina()
        # 23/12/2026: le sedi scelte per le ubicazioni non riconosciute e le date di consegna dei veicoli che il file
        # non ha più, decise nell'anteprima
        scelte = dict(salvato.get("scelte") or {})
        scelte.update({k[6:]: v for k, v in request.form.items() if k.startswith("ubic__") and v})
        # 24/12/2026 sera: i dati da confermare scritti o scelti nell'anteprima (colore, alimentazione, modello…)
        scelte.update({k: v.strip()[:80] for k, v in request.form.items() if k.startswith("dato__")})
        resto = {"nomi": salvato.get("nomi"), "colonne": salvato.get("colonne"), "file": salvato.get("file") or []}
        if request.form.get("azione") == "riprendi":  # 24/12/2026: torna all'anteprima per i veicoli rimasti
            return anteprima(salvato["righe"], scelte, **resto)
        # 24/12/2026, richiesta dell'utente: "Importa" su una riga importa solo quel veicolo e l'anteprima resta
        solo = vin_mod.normalizza(request.form.get("solo"))
        consegne = {}
        for k, val in request.form.items():
            if solo or not (k.startswith("consegna_") and k[9:].isdigit() and val):
                continue
            try:
                giorno = date.fromisoformat(val)
            except ValueError:
                continue
            if giorno <= adesso().date():
                consegne[int(k[9:])] = giorno
        # 23/12/2026, richiesta dell'utente: si importano solo i veicoli spuntati nell'anteprima
        scelti = {solo} if solo else (set(request.form.getlist("vin")) if request.form.get("con_spunte") else None)
        voci, conta, consegnati = fatturate.applica(salvato["righe"], sedi, g.utente, scelte, consegne, scelti)
        aggiornati, spariti = (in_arrivo.aggiorna_dal_file(salvato["righe"], sedi) if in_arrivo.accesa() and not solo
                               else (0, 0))
        if conta["entra"] or consegnati:  # 24/12/2026: nell'archivio, con data, ora, chi e i file
            fatturate.archivia(salvato, g.utente, voci, consegnati, solo=bool(solo))
        db.session.commit()
        for marca in {v["dati"]["marca"] for v in voci if v.get("nuovo") and v["dati"].get("marca")}:
            marchi.assicura(marca)  # marca nuova: il logo si scarica da solo
        n = conta["entra"]
        if solo:
            fatto_ora = next((v for v in voci if v.get("nuovo")), None)
            if fatto_ora:
                d = fatto_ora["dati"]
                flash(f"{d['marca']} {d['modello']} …{solo[-8:]} importato, in stock a {fatto_ora['sede']} con la "
                      "posizione da aggiornare." if fatto_ora.get("diretto") else
                      f"{d['marca']} {d['modello']} …{solo[-8:]} importato, in arrivo dal costruttore.", "ok")
            else:
                flash("Questo veicolo non si può importare: controlla il motivo nell'anteprima.", "errore")
            return anteprima(salvato["righe"], scelte, **resto)
        flash(f"{n} {'veicolo importato' if n == 1 else 'veicoli importati'}"
              + (", in stock nella loro sede con la posizione da aggiornare" if n and not in_arrivo.accesa() else "")
              + (f", {aggiornati} in arrivo aggiornati" if aggiornati else "")
              + (f", {spariti} in arrivo da verificare perché non più nel file" if spariti else "")
              + (f", {len(consegnati)} segnati consegnati" if consegnati else "") + ".", "ok")
        # 24/12/2026: se ne restano da importare (senza spunta), si può tornare all'anteprima per loro
        # 24/12/2026 sera: anche quelli senza sede scelta (prima restavano fuori e si doveva ricaricare il file)
        rimasti = conta["escluso"] + sum(1 for v in voci if v.get("motivo") == "sede non scelta")
        codice = fatturate.salva_anteprima({"righe": salvato["righe"], "scelte": scelte, **resto}) if rimasti else ""
        return pagina(voci=voci, conta=conta, fatto=True, consegnati=consegnati, codice_riprendi=codice,
                      rimasti=rimasti, nomi=resto["nomi"], colonne=resto["colonne"])
    righe, colonne, nomi, caricati = [], {}, {}, []
    for tipo in fatturate.FILE_TIPI:
        file = request.files.get("file_" + tipo)
        if not file or not file.filename:
            continue
        contenuto = file.read()
        try:
            lette, col = fatturate.leggi(file.filename, contenuto)
        except fatturate.FileNonValido as e:
            flash(f"{fatturate.FILE_TIPI[tipo]}: {e}", "errore")
            return pagina()
        for r in lette:
            r["_file"] = tipo
        righe += lette
        colonne[tipo], nomi[tipo] = col, file.filename
        caricati.append(fatturate.file_in_attesa(tipo, file.filename, contenuto))
    if not righe and not nomi:
        flash("Scegli almeno un file: quello dei veicoli nuovi o quello degli usati e importati.", "errore")
        return pagina()
    return anteprima(righe, {}, nomi, colonne, caricati)


@bp.route("/stock/fatturati/archivio/<int:voce_id>/<tipo>")
@solo_interni
def archivio_importazione(voce_id, tipo):
    """24/12/2026: scarica il file del gestionale com'era al momento dell'importazione (copia fissa)."""
    from . import fatturate
    serve_permesso("modificare_auto", "I veicoli li caricano backoffice, responsabile commerciale e amministratore.")
    voce = db.get_or_404(ImportazioneGestionale, voce_id)  # solo della propria concessionaria (filtro unico)
    trovato = fatturate.file_archiviato(voce, tipo)
    if trovato is None:
        abort(404)
    return send_file(trovato[0], as_attachment=True, download_name=trovato[1])


@bp.route("/veicolo/<int:veicolo_id>/modifica", methods=["GET", "POST"])
@solo_interni
def modifica_auto(veicolo_id):
    """Tutti i dati dell'auto, con gli stessi campi dell'ingresso in stock (tranne dove si trova:
    quello cambia solo con un DDT o con "Correggi la posizione" dell'amministratore)."""
    serve_permesso("modificare_auto", "I dati dell'auto li modificano backoffice, responsabile commerciale e amministratore.")
    v = _veicolo_visibile(veicolo_id)
    puo_posizione = servizi.puo_correggere_posizione(v, g.utente)
    sedi = (Sede.query.filter(Sede.attiva.is_(True), Sede.tipo.in_(("propria",) + Sede.FORNITORI))
            .order_by(Sede.tipo != "propria", Sede.nome).all() if puo_posizione else [])

    qui = v.arrivo_qui if v.sede is not None and v.sede.esterna else None
    # arrivata dal fornitore con un DDT: la lavorazione è quella del DDT (se resta lì non si chiede)
    con_ddt_id = v.sede_id if qui is not None and not qui.senza_ddt else None

    def pagina(form):
        return render_template("veicolo_modifica.html", v=v, form=form, puo_posizione=puo_posizione, sedi=sedi,
                               con_ddt_id=con_ddt_id,
                               lavorazioni=[l for l in Movimento.LAVORAZIONI if l != Movimento.NESSUNA])

    if request.method == "GET":
        form = {"sede_id": v.sede_id, "lat": v.lat if v.lat is not None else "",
                "lon": v.lon if v.lon is not None else "", "vin": v.vin, "condizione": v.condizione, "km0": v.km0, "km": v.km if v.km is not None else "", "tipologia": v.tipologia, "targa": v.targa or "",
                "marca": v.marca or "", "modello": v.modello or "", "versione": v.versione or "",
                "colore": v.colore or "", "anno": v.anno or "", "alimentazione": v.alimentazione or "", "in_stock_dal": v.creato_at.date().isoformat() if v.creato_at else "",
                "immatricolata_il": v.immatricolata_il.isoformat() if v.immatricolata_il else "",
                "lavorazione": qui.lavorazione if qui and qui.senza_ddt else "",
                "lavorazione_note": qui.lavorazione_note if qui and qui.senza_ddt else ""}
        return pagina(form)
    f = request.form
    vin = vin_mod.normalizza(f.get("vin"))
    pulito = {k: " ".join(f.get(k, "").split()) for k in ("marca", "modello", "versione", "colore")}
    try:
        giorno = date.fromisoformat(f.get("in_stock_dal", ""))
    except ValueError:
        giorno = None
    errore = None
    if not vin_mod.valido(vin):
        errore = "VIN non valido: servono 17 caratteri (lettere I, O, Q non ammesse)."
    elif Veicolo.query.filter(Veicolo.vin == vin, Veicolo.id != v.id).first():
        errore = "Questo VIN è già di un'altra auto in Getvingo."
    elif f.get("condizione") not in Veicolo.CONDIZIONI:
        errore = "Indica se l'auto è nuova, usata o importata."
    elif _manca_km(f["condizione"]):
        errore = _manca_km(f["condizione"])
    elif not all(pulito.values()) or not _anno_scelto() or not _alimentazione():
        errore = "Marca, modello, versione, anno, alimentazione e colore sono obbligatori."
    elif giorno is None or giorno > adesso().date():
        errore = "In stock dal: scegli una data valida, non nel futuro."
    elif _targa_insolita():
        errore = _targa_insolita()
    elif not _targa() and v.stato == "consegnato":
        errore = "L'auto è consegnata: la targa non si può togliere."
    sposta = puo_posizione and f.get("sede_id")  # senza sede nel modulo la posizione non cambia
    sede = Sede.query.filter_by(id=f.get("sede_id", type=int)).first() if sposta else None
    if not errore and sposta and not servizi.luogo_ammesso(sede):
        errore = "Scegli una sede della concessionaria o un partner lavorazioni."
    if errore:
        flash(errore, "errore")
        return pagina(f)
    if sposta:  # solo amministratore: niente DDT, niente traccia
        lat, lon = f.get("lat", type=float), f.get("lon", type=float)
        if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            lat = lon = None
        try:
            servizi.correggi_posizione(v, g.utente, sede, lat, lon, lavorazione=f.get("lavorazione"),
                                       lavorazione_note=f.get("lavorazione_note", ""))
        except Vietato as e:
            db.session.rollback()
            flash(str(e), "errore")
            return pagina(f)
    v.vin, v.condizione, v.targa = vin, f["condizione"], _targa()
    v.km0 = v.condizione == "nuovo" and bool(f.get("km0"))  # 24/12/2026
    v.km = _km() if v.condizione in Veicolo.CON_KM or v.km0 else None
    try:  # 23/12/2026: data di immatricolazione, facoltativa
        imm = date.fromisoformat(f.get("immatricolata_il", ""))
        v.immatricolata_il = imm if imm <= adesso().date() else v.immatricolata_il
    except ValueError:
        v.immatricolata_il = None
    if f.get("tipologia") in Veicolo.TIPOLOGIE:
        v.tipologia = f["tipologia"]
    v.marca, v.modello = pulito["marca"], pulito["modello"]
    v.versione, v.colore = pulito["versione"][:120], pulito["colore"][:80]
    v.anno, v.alimentazione = _anno_scelto(), _alimentazione()
    uniforma.auto(v)
    if v.creato_at is None or giorno != v.creato_at.date():
        v.creato_at = datetime.combine(giorno, v.creato_at.time() if v.creato_at else datetime.min.time())
    db.session.commit()
    marchi.assicura(v.marca)  # marca nuova: il logo si scarica da solo
    flash("Dati dell'auto aggiornati.", "ok")
    return redirect(url_for("main.veicolo", veicolo_id=v.id))


@bp.route("/veicolo/<int:veicolo_id>/dati", methods=["POST"])
@solo_interni
def modifica_dati_auto(veicolo_id):
    """Scorciatoie sul posto: nuova/usata se manca, targa se manca (sezione Consegna).
    Tutti i dati insieme si cambiano da "Modifica dati" (modifica_auto)."""
    v = db.get_or_404(Veicolo, veicolo_id)
    if request.form.get("condizione") in Veicolo.CONDIZIONI:  # nuova o usata: si indica una volta sola
        if not v.condizione:
            if _manca_km(request.form["condizione"]):
                flash(_manca_km(request.form["condizione"]), "errore")
                return redirect(url_for("main.veicolo", veicolo_id=v.id))
            v.condizione = request.form["condizione"]
            v.km = _km() if v.condizione in Veicolo.CON_KM else None
            db.session.commit()
            flash(f"{v.descrizione}: {Veicolo.CONDIZIONI[v.condizione].lower()}.", "ok")
        return redirect(url_for("main.veicolo", veicolo_id=v.id))
    if v.targa:
        flash("La targa è già stata inserita e non si può cambiare.", "errore")
    elif not _targa():
        flash("Scrivi la targa.", "errore")
    elif _targa_insolita():
        flash(_targa_insolita(), "errore")
    else:
        v.targa = _targa()
        db.session.commit()
        flash(f"Targa {v.targa} aggiunta.", "ok")
    return _torna(url_for("main.veicolo", veicolo_id=v.id))


@bp.route("/api/veicolo/<int:veicolo_id>/indirizzo-posizione", methods=["POST"])
@login_richiesto
def api_indirizzo_posizione(veicolo_id):
    """12/12/2026: il browser ha letto dalla mappa l'indirizzo dell'ultima posizione rilevata e lo salva, così si
    scrive al posto di quello del luogo. Vale solo se la posizione è ancora quella (lat/lon uguali)."""
    v = db.get_or_404(Veicolo, veicolo_id)
    if not g.utente.interno and v.sede_id not in g.utente.sedi_ids:
        abort(403)
    dati = request.get_json(silent=True) or {}
    testo = " ".join(str(dati.get("indirizzo") or "").split())[:300]
    try:
        lat, lon = float(dati.get("lat")), float(dati.get("lon"))
    except (TypeError, ValueError):
        return jsonify(ok=False), 400
    if not testo or v.lat is None or abs(v.lat - lat) > 1e-6 or abs(v.lon - lon) > 1e-6:
        return jsonify(ok=False), 409
    v.posizione_indirizzo = testo
    db.session.commit()
    return jsonify(ok=True)


@bp.route("/api/marca-modello")
@solo_interni
def api_marca_modello():
    """12/12/2026: controllo mentre si compila Nuova auto. ok = marca e modello esistono; altrimenti il messaggio e,
    per l'amministratore, la possibilità di aggiungere il modello al catalogo."""
    marca, modello = (request.args.get("marca") or "").strip(), (request.args.get("modello") or "").strip()
    if not marca or not modello:
        return jsonify(ok=None)
    marca, modello = uniforma.valore("marca", marca, None), uniforma.valore("modello", modello, None, marca=marca)
    errore = uniforma.controlla_marca_modello(marca, modello, request.args.get("vin"))
    marche, _ = uniforma.marche_e_modelli_noti()
    return jsonify(ok=errore is None, messaggio=errore, marca=marca, modello=modello,
                   aggiungi=bool(errore) and g.utente.ruolo == "admin" and uniforma.chiave(marca) in marche)


@bp.route("/api/catalogo/aggiungi", methods=["POST"])
@ruolo_richiesto("admin")
def api_catalogo_aggiungi():
    """12/12/2026: l'amministratore aggiunge al catalogo un modello che non c'era (da Nuova auto, con un tocco)."""
    from .models import CatalogoAuto
    dati = request.get_json(silent=True) or {}
    marca = uniforma.valore("marca", " ".join(str(dati.get("marca") or "").split())[:60], None)
    modello = " ".join(str(dati.get("modello") or "").split())[:80]
    if not marca or not modello or uniforma.chiave(marca) not in uniforma.marche_e_modelli_noti()[0]:
        return jsonify(ok=False, messaggio="Marca non riconosciuta."), 400
    db.session.add(CatalogoAuto(marca=marca, modello=modello, versione=""))
    db.session.commit()
    uniforma.svuota_cache_catalogo()
    return jsonify(ok=True, modello=modello)


@bp.route("/api/veicolo")
@solo_interni
def api_veicolo():
    """Dati per precompilare l'abbinamento: quelli già noti (es. importati dal gestionale) e, per ciò che
    manca, quelli che il VIN dice con certezza (vin.decodifica: marca, tipo, modello dove la marca lo
    codifica). `fonti` dice da dove viene ogni dato (GESTIONALE / DAL VIN); anno e Paese sono solo informativi."""
    vin = vin_mod.normalizza(request.args.get("vin"))
    d = vin_mod.decodifica(vin)
    v = Veicolo.query.filter_by(vin=vin).first()
    dati, fonti = {}, {}
    if v is not None:
        for k in ("marca", "modello", "versione", "colore", "targa"):
            if getattr(v, k):
                dati[k], fonti[k] = getattr(v, k), "GESTIONALE"
        if v.tipologia:
            dati["tipologia"], fonti["tipologia"] = v.tipologia, "GESTIONALE"
        if v.anno:
            dati["anno"], fonti["anno"] = v.anno, "GESTIONALE"
        if v.alimentazione:
            dati["alimentazione"], fonti["alimentazione"] = v.alimentazione, "GESTIONALE"
    for k in ("marca", "modello", "tipologia"):
        if k not in dati and d[k] and (k != "tipologia" or d[k] in Veicolo.TIPOLOGIE):
            dati[k], fonti[k] = d[k], "DAL VIN"
    if "alimentazione" not in dati and d["alimentazione"]:
        dati["alimentazione"], fonti["alimentazione"] = d["alimentazione"], "DAL VIN"
    if "anno" not in dati and d["anno_modello"]:
        dati["anno"], fonti["anno"] = d["anno_modello"], "DAL VIN"
    # 22/11/2026: VIN di un'auto già in stock con il suo adesivo -> niente nuovo inserimento, si prosegue con quella
    esistente = _auto_esistente(v) if v is not None and v.tag is not None else None
    if not dati and not d["avvisi"] and not esistente:
        return {}, 404
    return {"vin": vin, **dati, "fonti": fonti, "da_vin": fonti.get("marca") == "DAL VIN", "esistente": esistente,
            "logo": marchi.url(dati["marca"]) if dati.get("marca") else None,
            "anno_modello": d["anno_modello"], "paese": d["paese"], "avvisi": d["avvisi"], "proposta": d["proposta"]}


def _auto_esistente(v):
    """Riassunto dell'auto già in Getvingo per la pagina Nuova auto: dove si trova e cosa si può fare da lì."""
    m = v.movimento_aperto
    return {"id": v.id, "nome": v.descrizione, "adesivo": v.codice_adesivo, "fase": "In arrivo" if in_arrivo.atteso(v) else Veicolo.FASI.get(v.fase, ""),
            "dettagli": " · ".join(x for x in (v.versione, v.colore, v.alimentazione, v.targa) if x),
            "dove": v.sede.nome if v.sede else "", "marca": v.marca or "", "logo": marchi.url(v.marca) if v.marca else None,
            "puo_spostare": bool(servizi.puo_emettere(v, g.utente) or servizi.puo_emettere_ultimo_ddt(v, g.utente)),
            "puo_preparare": not servizi.motivo_no_preparazione(v, g.utente),
            # 24/12/2026 sera: un'etichetta stampata prima va solo su un veicolo in stock senza adesivo NFC fisico
            "etichetta_ok": v.stato != "consegnato" and v.tag.origine in ("digitale", "stampato"),
            "ddt": {"sigla": m.ddt.sigla, "url": url_for("main.ddt_dettaglio", ddt_id=m.ddt.id)} if m and m.ddt else None}


def _metti_etichetta(tag, v):
    """24/12/2026 sera, scelta dell'utente («etichette stampate prima»): l'etichetta libera inquadrata va sul veicolo
    del telaio fotografato; il suo codice digitale di prima non vale più."""
    try:
        vecchio = adesivi_digitali.abbina_etichetta(tag, v, g.utente, *_coord())
        db.session.commit()
    except Vietato as e:
        db.session.rollback()
        flash(str(e), "errore")
        return redirect(url_for("main.abbina", codice=tag.codice))
    session["ultimo_tocco"] = {"veicolo": v.id, "at": time.time()}
    inquadrato.segna(v)  # l'etichetta è stata appena inquadrata
    if in_arrivo.atteso(v):
        flash("Il veicolo resta in arrivo: la tua posizione non è in una sede. Inquadralo di nuovo quando è in piazzale.", "errore")
    flash(f"Etichetta {tag.codice} abbinata a {v.descrizione} …{v.vin[-8:]}"
          + (f": l'adesivo {vecchio.codice} non vale più, buttalo." if vecchio is not None and vecchio.origine == "stampato" else "."),
          "ok")
    return redirect(url_for("main.tocco_scelta", veicolo_id=v.id))


@bp.route("/abbina/<codice>/esistente", methods=["POST"])
@solo_interni
def abbina_esistente(codice):
    """VIN letto sulla pagina Nuova auto che è già in stock con un altro adesivo (22/11/2026): chi è davanti
    all'auto prosegue con quella. La lettura del VIN sul posto vale come tocco dell'auto (stessa posizione del
    tocco appena fatto): Vedi i dati, Crea DDT (Dove la porti?) o Metti in preparazione."""
    vin = vin_mod.normalizza(request.form.get("vin"))
    v = Veicolo.query.filter_by(vin=vin).first() if vin_mod.valido(vin) else None
    if v is None or v.tag is None:
        flash("Quest'auto non è ancora in Getvingo: caricala come nuova.", "errore")
        return redirect(url_for("main.abbina", codice=codice))
    azione = request.form.get("azione")
    if azione == "etichetta":  # 24/12/2026 sera: l'etichetta libera passa a questo veicolo
        tag = Tag.query.filter_by(codice=codice).first_or_404()
        return _metti_etichetta(tag, v)
    session["ultimo_tocco"] = {"veicolo": v.id, "at": time.time()}
    scheda = url_for("main.tocco_scelta", veicolo_id=v.id)
    if azione == "dati":
        return redirect(url_for("main.dati_auto", veicolo_id=v.id, torna=scheda))
    if azione == "prepara":
        try:
            servizi.metti_in_preparazione(v, g.utente)
            db.session.commit()
            session.pop("ultimo_tocco", None)  # come dal tocco: il primo passo vuole un nuovo tocco
            flash(f"{v.descrizione} è in preparazione per la consegna.", "ok")
        except Vietato as e:
            db.session.rollback()
            flash(str(e), "errore")
    return redirect(scheda)


@bp.route("/api/versioni")
@solo_interni
def api_versioni():
    """Versioni tra cui scegliere per marca e modello (le più usate prima): prima quelle dello stesso anno,
    poi le altre del modello. Non esiste un catalogo pubblico delle versioni per anno: l'elenco cresce
    con le auto caricate; una versione nuova si scrive una volta e poi si sceglie."""
    marca, modello = request.args.get("marca", "").strip(), request.args.get("modello", "").strip()
    anno = request.args.get("anno", type=int)
    if not marca or not modello:
        return {"catalogo": [], "anno": [], "altre": [], "colori": []}
    # prima le versioni del catalogo delle vetture (Gestione), nella scrittura del catalogo
    del_catalogo = uniforma.opzioni_catalogo(uniforma.da_catalogo("marca", marca) or marca,
                                             uniforma.da_catalogo("modello", modello, marca) or modello)["versioni"]
    k_catalogo = {uniforma.chiave(x) for x in del_catalogo}
    k_marca, k_modello = uniforma.chiave(marca), uniforma.chiave(modello)
    stesso, altre, colori = Counter(), Counter(), Counter()
    for vv in Veicolo.query.with_entities(Veicolo.marca, Veicolo.modello, Veicolo.versione, Veicolo.anno, Veicolo.colore):
        if uniforma.chiave(vv.marca) != k_marca:
            continue
        if vv.colore:
            colori[uniforma.formatta(vv.colore, "colore")] += 1
        if uniforma.chiave(vv.modello) != k_modello or not vv.versione:
            continue
        (stesso if anno and vv.anno == anno else altre)[uniforma.formatta(vv.versione)] += 1
    prima = [x for x, _ in stesso.most_common() if uniforma.chiave(x) not in k_catalogo]
    return {"catalogo": del_catalogo, "anno": prima,
            "altre": [x for x, _ in altre.most_common() if x not in prima and uniforma.chiave(x) not in k_catalogo],
            "colori": [x for x, _ in colori.most_common(30)]}


@bp.route("/api/catalogo")
@solo_interni
def api_catalogo():
    """Marche del catalogo delle vetture e modelli della marca scritta: suggerimenti per i campi dell'auto."""
    marca = request.args.get("marca", "").strip()
    o = uniforma.opzioni_catalogo(uniforma.da_catalogo("marca", marca) or marca if marca else None)
    return {"marche": o["marche"], "modelli": o["modelli"]}


@bp.route("/api/formatta")
@solo_interni
def api_formatta():
    """Come verrà salvato un dato dell'auto (stesse regole di uniforma): per correggerlo mentre si scrive."""
    campo = request.args.get("campo", "")
    if campo not in ("marca", "modello", "versione", "colore"):
        return {"testo": request.args.get("testo", "")}
    return {"testo": uniforma.valore(campo, request.args.get("testo", ""), marca=request.args.get("marca") or None,
                                     modello=request.args.get("modello") or None)}


@bp.route("/veicolo/<int:veicolo_id>/note", methods=["POST"])
@solo_interni
def note_interne(veicolo_id):
    """Note interne della concessionaria sull'auto (cliente, venditore, appunti): non vanno sul DDT
    e i fornitori non le vedono."""
    serve_permesso("note_interne", "Le note interne le scrivono backoffice, venditori, responsabile commerciale e amministratore.")
    v = _veicolo_visibile(veicolo_id)
    v.cliente_nome = " ".join(request.form.get("cliente_nome", "").split())[:200]
    vid = request.form.get("venditore_id", type=int)
    if g.utente.venditore:  # 23/11/2026: il venditore scrive le note solo delle sue auto e resta il venditore
        if v.venditore_id != g.utente.id:
            abort(403, "Le note le scrive il venditore dell'auto.")
        vid = g.utente.id
    venditore = db.session.get(Utente, vid) if vid else None
    v.venditore = venditore if venditore is not None and venditore.interno else None
    v.note_interne = request.form.get("note_interne", "").strip()[:2000]
    venduta = request.form.get("venduta_il", "").strip()
    try:  # data di vendita: serve alle analisi (dalla vendita alla consegna)
        v.venduta_il = datetime.strptime(venduta, "%Y-%m-%d").date() if venduta else None
    except ValueError:
        pass
    db.session.commit()
    flash("Note interne salvate: restano nel portale, non vanno sul DDT.", "ok")
    return redirect(url_for("main.veicolo", veicolo_id=v.id) + "#note-interne")


def _lavoro_fatto(v):
    """Ultima lavorazione presso un fornitore già conclusa e rientrata (14/11/2026 sera): in preparazione e
    da pronta la scheda la mostra completata, con i suoi dati. None se l'auto è ancora dal fornitore."""
    if v.sede and v.sede.esterna:
        return None
    validi = [m for m in v.movimenti if m.ddt_id is None or (m.ddt and not m.ddt.annullato_at)]
    andate = sorted((m for m in validi if m.stato == "chiuso" and m.arrivo_at and m.con_lavorazione
                     and m.sede_arrivo_effettiva and m.sede_arrivo_effettiva.esterna),
                    key=lambda m: m.arrivo_at, reverse=True)
    if not andate:
        return None
    m = andate[0]
    sede = m.sede_arrivo_effettiva
    rientro = min((r for r in validi if r.da_sede_id == sede.id and r.partenza_at and r.partenza_at >= m.arrivo_at),
                  key=lambda r: r.partenza_at, default=None)
    fine = m.lavorazione_completata_at or (rientro.partenza_at if rientro else None)
    oltre = None  # giorni lavorativi oltre la fine prevista (negativo/0 = nei tempi)
    if fine and m.lavorazione_prevista_at:
        oltre = (max(1, servizi.giorni_lavorativi_tra(m.lavorazione_prevista_at, fine))
                 if fine > m.lavorazione_prevista_at else 0)
    return {"m": m, "fornitore": sede.nome, "fine": fine, "rientro": rientro,
            "giorni": servizi.giorni_lavorativi_tra(m.arrivo_at, fine) if fine else None, "oltre": oltre}


@bp.route("/veicolo/<int:veicolo_id>")
@login_richiesto
def veicolo(veicolo_id):
    v = _veicolo_visibile(veicolo_id)
    if g.utente.venditore:  # 23/11/2026: scheda del venditore, senza DDT né azioni di movimentazione
        return render_template("veicolo_venditore.html", v=v, quando_pronta=_quando_pronta)
    mov = v.movimento_aperto
    ultimo = v.arrivo_qui
    valori = {"conducente": g.utente.nome if g.utente.ruolo != "admin" else "",
              "vettore_id": servizi.ultimo_vettore_id(g.utente)}
    if v.sede and v.sede.esterna and ultimo:
        valori.update(a_sede_id=ultimo.da_sede_id, causale="Reso lavorazione",
                      lavorazione=Movimento.NESSUNA)
    venditori = sorted((u for u in Utente.query.filter_by(attivo=True, supporto=False) if u.interno),
                       key=lambda u: (u.ruolo != "venditore", u.nome)) if g.utente.interno else []
    simili = Veicolo.query.filter(Veicolo.marca == v.marca, Veicolo.modello == v.modello,
                                  Veicolo.id != v.id, Veicolo.in_stock).count()
    # 22/11/2026: DDT in uscita verso un dealer Getvingo -> nella scheda "Proponi il trasferimento"
    uscita_dealer = (servizi.ddt_uscita_dealer(v) if g.utente.ruolo == "admin" and not v.trasferita_a
                     else (None, None))
    return render_template(
        "veicolo.html", v=v, mov=mov, lavoro_fatto=_lavoro_fatto(v), uscita_dealer=uscita_dealer, proposta=servizi.proposta_aperta(v), predisposto=v.movimento_predisposto, ultimo=ultimo, venditori=venditori,
        slot_prep=_scelta_prep(), slot_auto=servizi.slot_automatico(),
        preparazione=v.preparazione_attiva, ultima_prep=v.ultima_preparazione, simili=simili,
        puo_emettere=servizi.puo_emettere(v, g.utente),
        assegnabili=servizi.assegnabili(v, tutti=True), lavorazione_in_corso=servizi.lavorazione_in_corso(v),
        puo_ultimo_ddt=servizi.puo_emettere_ultimo_ddt(v, g.utente),
        sedi_consegna=Sede.query.filter_by(attiva=True, tipo="propria").order_by(Sede.nome).all(),
        puo_predisporre=servizi.puo_predisporre(v, g.utente),
        puo_consegnare=servizi.puo_consegnare(v, g.utente), consegna_diretta=servizi.consegna_diretta(v),
        puo_lavorazione=ultimo is not None and servizi.puo_completare_lavorazione(ultimo, g.utente),
        puo_presa=v.movimento_predisposto is not None
        and servizi.puo_prendere_in_carico(v.movimento_predisposto, g.utente),
        storico=sorted((m for m in v.movimenti if m.ddt and not m.ddt.annullato_at
                        and servizi.puo_vedere(m.ddt, g.utente)),
                       key=lambda m: m.ddt.emesso_at, reverse=True),
        valori=valori, ore_ritiro=ORE_RITIRO, ia_attiva=ia.disponibile(),
        **_contesto_modulo(escludi_sede_id=v.sede_id),
    )


@bp.route("/veicolo/<int:veicolo_id>/predisponi")
@login_richiesto
def predisponi(veicolo_id):
    """11/12/2026, richiesta dell'utente: il DDT da ritirare si predispone anche dal telefono (pagina sua,
    stesso modulo della scheda da computer, invio a partenza con azione=predisponi)."""
    v = _veicolo_visibile(veicolo_id)
    if servizi.lavorazione_in_corso(v):
        flash(f"Il DDT da ritirare si predispone quando {v.sede.nome} conferma la fine dei lavori.", "errore")
        return redirect(url_for("main.veicolo", veicolo_id=v.id))
    if not servizi.puo_predisporre(v, g.utente):
        flash("Per quest'auto ora non puoi predisporre un DDT da ritirare.", "errore")
        return redirect(url_for("main.veicolo", veicolo_id=v.id))
    valori = {"conducente": "", "vettore_id": servizi.ultimo_vettore_id(g.utente)}
    if v.sede and v.sede.esterna and v.arrivo_qui:
        valori.update(a_sede_id=v.arrivo_qui.da_sede_id, causale="Reso lavorazione", lavorazione=Movimento.NESSUNA)
    torna = request.args.get("torna", "")
    torna = torna if torna.startswith("/") and not torna.startswith("//") else url_for("main.veicolo", veicolo_id=v.id)
    return render_template("predisponi.html", v=v, valori=valori, ore_ritiro=ORE_RITIRO, torna=torna,
                           assegnabili=servizi.assegnabili(v, tutti=True), **_contesto_modulo(escludi_sede_id=v.sede_id))


@bp.route("/veicolo/<int:veicolo_id>/partenza", methods=["POST"])
@login_richiesto
def partenza(veicolo_id):
    v = _veicolo_visibile(veicolo_id)
    predisponi = request.form.get("azione") == "predisponi"
    if not predisponi or not g.utente.interno:  # l'ufficio predispone da ovunque: l'adesivo lo inquadra chi ritira
        inquadrato.richiedi(v)
    dati, errore = _dati_movimento(conducente_obbligatorio=not predisponi)
    if errore:
        flash(errore, "errore")
        return _torna(url_for("main.veicolo", veicolo_id=v.id))
    try:
        assegnato = db.session.get(Utente, request.form.get("assegnato_id", type=int) or 0) if predisponi else None
        documento = servizi.crea_movimento(
            v, dati, g.utente, firma_conducente=servizi.firma_valida(request.form.get("firma")),
            predisponi_ore=request.form.get("ore_ritiro", 24, type=int) if predisponi else None,
            assegnato=assegnato, **dict(zip(("lat", "lon"), _coord())))
    except Vietato as e:
        db.session.rollback()
        flash(str(e), "errore")
        return _torna(url_for("main.veicolo", veicolo_id=v.id))
    db.session.commit()
    inquadrato.usato(v)
    if predisponi:
        flash(f"DDT n. {documento.sigla} predisposto: va ritirato entro le "
              f"{documento.movimento.ritiro_entro_at:%H:%M del %d/%m}.", "ok")
    else:
        flash(f"DDT n. {documento.sigla} emesso. Buon viaggio.", "ok")
    return _torna_al_ddt(documento)


@bp.route("/veicolo/<int:veicolo_id>/riposiziona", methods=["POST"])
@solo_interni
def riposiziona(veicolo_id):
    v = db.get_or_404(Veicolo, veicolo_id)
    lat, lon = _coord()
    if lat is None:
        flash("Posizione GPS non disponibile: attiva la localizzazione e riprova.", "errore")
    else:
        servizi.registra_evento(v, "riposizionamento", g.utente, lat, lon)
        db.session.commit()
        flash("Posizione aggiornata.", "ok")
    return redirect(url_for("main.veicolo", veicolo_id=v.id))


@bp.route("/veicolo/<int:veicolo_id>/regolarizza", methods=["GET", "POST"])
@login_richiesto
def regolarizza(veicolo_id):
    """13/12/2026, richiesta dell'utente: auto spostata senza DDT. Si dice dove si trova davvero (un luogo entro
    200 m dall'ultima posizione rilevata), quando è stata spostata, chi l'ha spostata e perché mancava il DDT:
    nasce il DDT a posteriori e il telaio torna movimentabile (servizi.regolarizza_spostamento)."""
    v = _veicolo_visibile(veicolo_id)
    if not v.fuori_posto:
        flash(f"{v.descrizione} risulta al suo posto: non c'è niente da regolarizzare.", "ok")
        return redirect(url_for("main.veicolo" if g.utente.interno else "main.tocco_scelta", veicolo_id=v.id))
    if not servizi.puo_regolarizzare(v, g.utente):
        abort(403, "Lo spostamento lo regolarizza la concessionaria o chi ha in carico il luogo.")
    vicini = servizi.luoghi_vicini(v)
    if not g.utente.interno:
        vicini = [(d, x) for d, x in vicini if x.id in g.utente.sedi_ids]
    dal = servizi.ultimo_momento_al_posto(v)
    form = request.form if request.method == "POST" else {}
    if request.method == "POST":
        luogo = next((x for _, x in vicini if x.id == request.form.get("a_sede_id", type=int)), None)
        try:
            quando = datetime.strptime(request.form.get("spostata_il", ""), "%Y-%m-%dT%H:%M")
        except ValueError:
            quando = None
        try:
            documento = servizi.regolarizza_spostamento(
                v, g.utente, luogo, quando, request.form.get("conducente"), request.form.get("mezzo"),
                request.form.get("motivo"), lavorazione=request.form.get("lavorazione") or None,
                lavorazione_note=request.form.get("lavorazione_note", ""))
        except Vietato as e:
            db.session.rollback()
            flash(str(e), "errore")
        else:
            db.session.commit()
            flash(f"DDT n. {documento.sigla} emesso a posteriori: {v.descrizione} ora risulta a {v.sede.nome} "
                  "e può ripartire con un DDT normale.", "ok")
            return _torna_al_ddt(documento)
    return render_template("regolarizza.html", v=v, vicini=vicini, dal=dal, chi=v.chi_lha_trovata,
                           raggio=servizi.RAGGIO_ARRIVO_M, mezzi=Movimento.MEZZI, form=form,
                           lavorazioni=Movimento.LAVORAZIONI[1:], ora=adesso())


# ---------------------------------------------------------------- DDT

# "In corso" = tutti tranne gli arrivati (che hanno la loro scheda) e i cancellati
FILTRI_STATO = {"tutti": "In corso", "predisposto": "Da ritirare", "aperto": "In viaggio",
                "a_lavorazione": "Arrivati a destinazione", "in_sede": "Arrivati in sede",
                "chiuso": "Arrivati", "archiviati": "Archiviati", "annullati": "Annullati"}
# 16/11/2026: i DDT arrivati in tre schede. A destinazione = arrivati da un partner per una lavorazione; in sede =
# rientrati da un partner in una sede della concessionaria; Arrivati = tutti gli altri (es. auto acquistate che
# arrivano dall'esterno, trasferimenti tra sedi)
ARRIVI = ("a_lavorazione", "in_sede", "chiuso", "archiviati")  # Archiviati = in sede + Arrivati insieme


def _tipo_arrivo(m):
    """Scheda dei DDT arrivati in cui cade il movimento chiuso m."""
    if m.a_sede and m.a_sede.tipo in Sede.FORNITORI:
        return "a_lavorazione"
    if m.da_sede and m.da_sede.tipo in Sede.FORNITORI and m.a_sede and m.a_sede.tipo == "propria":
        return "in_sede"
    return "chiuso"


def _data(campo):
    try:
        return datetime.strptime(request.args.get(campo, ""), "%Y-%m-%d")
    except ValueError:
        return None


@bp.route("/ddt")
@login_richiesto
def archivio_ddt():
    f = {k: request.args.get(k, "").strip() for k in
         ("q", "vin", "mezzo", "tipologia", "conducente", "creato_da", "destinazione", "lavorazione", "dal", "al")}
    stato = request.args.get("stato", "tutti")
    if stato not in FILTRI_STATO or (stato == "annullati" and g.utente.ruolo != "admin"):
        stato = "tutti"

    # niente DISTINCT sui DDT: Postgres non sa confrontare la colonna JSON dati_fissi.
    # I filtri scelgono gli id, i DDT si caricano a parte (una volta sola ciascuno)
    query = Ddt.query.join(Movimento, Movimento.ddt_id == Ddt.id).join(Veicolo)
    if not g.utente.interno:
        sid = list(g.utente.sedi_ids) or [-1]  # 13/12/2026: anche le sedi secondarie del partner
        query = query.filter(or_(Movimento.da_sede_id.in_(sid), Movimento.a_sede_id.in_(sid),
                                 Movimento.arrivo_sede_id.in_(sid)))
    elif g.utente.venditore:  # 23/11/2026 sera: le sue auto vendute e le movimentazioni fatte da lui
        me = g.utente.id
        query = query.filter(or_(Veicolo.venditore_id == me, Ddt.creato_da_id == me, Movimento.partenza_utente_id == me,
                                 Movimento.assegnato_a_id == me, Movimento.arrivo_utente_id == me))
    visibili = query  # base per contare gli stati e calcolare le opzioni presenti
    if stato == "annullati":
        query = query.filter(Ddt.annullato_at.isnot(None))
    else:
        query = query.filter(Ddt.annullato_at.is_(None))
        if stato == "tutti":
            query = query.filter(Movimento.stato != "chiuso")
        elif stato in ARRIVI:
            da, a = aliased(Sede), aliased(Sede)
            query = query.filter(Movimento.stato == "chiuso").outerjoin(da, Movimento.da_sede_id == da.id) \
                .outerjoin(a, Movimento.a_sede_id == a.id)
            tipo_a, tipo_da = func.coalesce(a.tipo, ""), func.coalesce(da.tipo, "")
            a_fornitore = tipo_a.in_(Sede.FORNITORI)
            rientro = and_(tipo_da.in_(Sede.FORNITORI), tipo_a == "propria")
            query = query.filter(a_fornitore if stato == "a_lavorazione" else
                                 and_(not_(a_fornitore), rientro) if stato == "in_sede" else
                                 not_(a_fornitore) if stato == "archiviati" else
                                 and_(not_(a_fornitore), not_(rientro)))
        else:
            query = query.filter(Movimento.stato == stato)
    if f["q"]:
        like = f"%{f['q']}%"
        query = query.filter(or_(
            Veicolo.vin.ilike(f"%{vin_mod.normalizza(f['q'])}"), Veicolo.modello.ilike(like),
            Veicolo.marca.ilike(like), Movimento.conducente.ilike(like),
            Ddt.numero == (int(f["q"]) if f["q"].isdigit() else -1)))
    if f["vin"]:
        query = query.filter(Veicolo.vin.ilike(f"%{vin_mod.normalizza(f['vin'])}%"))
    if f["mezzo"]:
        like = f"%{f['mezzo']}%"
        query = query.filter(or_(Veicolo.marca.ilike(like), Veicolo.modello.ilike(like),
                                 Veicolo.colore.ilike(like)))
    if f["tipologia"] in Veicolo.TIPOLOGIE:
        query = query.filter(Veicolo.tipologia == f["tipologia"])
    if f["conducente"]:
        query = query.filter(Movimento.conducente.ilike(f"%{f['conducente']}%"))
    if f["creato_da"].isdigit():
        query = query.filter(Ddt.creato_da_id == int(f["creato_da"]))
    if f["destinazione"].isdigit():
        query = query.filter(Movimento.a_sede_id == int(f["destinazione"]))
    if f["lavorazione"] in Movimento.LAVORAZIONI:
        query = query.filter(Movimento.lavorazione == f["lavorazione"])
    if _data("dal"):
        query = query.filter(Ddt.emesso_at >= _data("dal"))
    if _data("al"):
        query = query.filter(Ddt.emesso_at < _data("al") + timedelta(days=1))

    def _ddt_di(q):
        return Ddt.query.filter(Ddt.id.in_(q.with_entities(Ddt.id).statement))

    elenco = _ddt_di(query).order_by(Ddt.anno.desc(), Ddt.numero.desc()).limit(300).all()
    avanzati = [k for k in f if k != "q" and f[k]]
    tutti = _ddt_di(visibili).all()
    attivi = [d for d in tutti if not d.annullato_at]
    conteggi = {"tutti": sum(1 for d in attivi if d.movimento.stato != "chiuso"), "annullati": len(tutti) - len(attivi)}
    for d in attivi:
        k = _tipo_arrivo(d.movimento) if d.movimento.stato == "chiuso" else d.movimento.stato
        conteggi[k] = conteggi.get(k, 0) + 1
        if k in ("in_sede", "chiuso"):
            conteggi["archiviati"] = conteggi.get("archiviati", 0) + 1
    return render_template(
        "ddt_archivio.html", elenco=elenco, f=f, stato=stato, filtri_stato=FILTRI_STATO,
        f_attivi={k: v for k, v in f.items() if v}, avanzati=avanzati, conteggi=conteggi,
        autori=sorted({(str(d.creato_da.id), d.creato_da.nome) for d in tutti}, key=lambda x: x[1]),
        destinazioni=sorted({(str(d.movimento.a_sede.id), d.movimento.a_sede.nome) for d in tutti},
                            key=lambda x: x[1]),
        lavorazioni=_opzioni((d.movimento.lavorazione for d in tutti), attuale=f["lavorazione"]),
        tipologie=[(k, Veicolo.TIPOLOGIE[k]) for k in _opzioni((d.movimento.veicolo.tipologia for d in tutti),
                                                                 attuale=f["tipologia"])])


@bp.route("/ddt/<int:ddt_id>")
@login_richiesto
def ddt_dettaglio(ddt_id):
    d = _ddt_visibile(ddt_id)
    m = d.movimento
    attivo = d.annullato_at is None
    return render_template(
        "ddt_dettaglio.html", d=d, m=m, mittente=servizi.dati_ddt(d)[0],
        # auto che chi guarda può aprire (14/11/2026 sera: si apre toccando la carta dell'auto, niente pulsante "Auto")
        apribili={x.veicolo_id for x in (d.movimenti or [m]) if servizi.puo_vedere_veicolo(x.veicolo, g.utente)},
        puo_modificare=servizi.puo_modificare(d, g.utente),
        puo_presa=attivo and not d.multiplo and servizi.puo_prendere_in_carico(m, g.utente),
        puo_arrivo=attivo and servizi.puo_confermare_arrivo(m, g.utente),
        puo_lavorazione=attivo and not d.multiplo and servizi.puo_completare_lavorazione(m, g.utente),
        puo_annullare=attivo and g.utente.ruolo == "admin",
        puo_rinnovare=attivo and m.stato == "predisposto" and servizi.puo_modificare(d, g.utente),
        nome_suggerito=m.conducente or g.utente.nome, raggio=servizi.RAGGIO_ARRIVO_M, lavorazioni=Movimento.LAVORAZIONI,
        copie=_copie_archivio(d))


def _copie_archivio(d):
    """Le copie in archivio del DDT per la sezione "Copie in archivio" (solo personale interno). Con ?verifica=1 si
    rilegge ogni copia e si confronta l'impronta (integra / diversa / mancante)."""
    if not g.utente.interno:
        return None
    from . import archivio
    verifica = request.args.get("verifica") == "1"
    dest = archivio.destinazione() if verifica else None
    return {"righe": [(x, archivio.verifica(x, dest) if verifica else None) for x in d.archiviazioni],
            "verificate": verifica, "dove": archivio.destinazione().descrizione().split(" ")[0]}


@bp.route("/ddt/<int:ddt_id>/archivio/<int:riga_id>")
@login_richiesto
def ddt_copia_archivio(ddt_id, riga_id):
    """09/12/2026, richiesta dell'utente: aprire dal portale la copia PDF fissa salvata in archivio (non il PDF rifatto
    adesso), per verificare cosa c'è davvero. Solo personale interno che vede il DDT."""
    from . import archivio
    d = _ddt_visibile(ddt_id)
    if not g.utente.interno:
        abort(403)
    riga = next((x for x in d.archiviazioni if x.id == riga_id), None) or abort(404)
    dati = archivio.destinazione().leggi(riga.chiave)
    if dati is None:
        abort(404, "La copia non è più nell'archivio.")
    nome = f"DDT_{d.numero:05d}_{d.anno}_archivio_{riga.at:%Y%m%d-%H%M%S}.pdf"
    return Response(dati, mimetype="application/pdf", headers={"Content-Disposition": f'inline; filename="{nome}"'})


# ---------------------------------------------------------------- DDT multiplo

DURATA_BOZZA = 2 * 3600  # secondi: dopo, la raccolta con gli adesivi si spegne da sola


def _bozza_multiplo():
    """Bozza del DDT multiplo in sessione: {sede, auto, raccolta, at}. Scaduta = vuota."""
    bozza = session.get("multiplo") or {}
    if bozza and time.time() - bozza.get("at", 0) > DURATA_BOZZA:
        session.pop("multiplo", None)
        return {}
    return bozza


def _salva_bozza(**campi):
    bozza = dict(_bozza_multiplo(), **campi, at=time.time())
    session["multiplo"] = bozza
    return bozza


def _candidati_multiplo():
    """Auto che l'utente può far partire adesso, per sede di partenza."""
    candidati = [v for v in Veicolo.query.filter_by(stato="in_sede").order_by(Veicolo.marca, Veicolo.modello, Veicolo.id)
                 if v.sede is not None and servizi.puo_emettere(v, g.utente)]
    per_sede = {}
    for v in candidati:
        per_sede.setdefault(v.sede, []).append(v)
    # le sedi della concessionaria compaiono anche vuote: la partenza la sceglie l'utente
    if g.utente.interno:
        for sede in Sede.query.filter_by(attiva=True, tipo="propria"):
            per_sede.setdefault(sede, [])
    elif g.utente.sede is not None:
        per_sede.setdefault(g.utente.sede, [])
    return sorted(per_sede.items(), key=lambda x: (-len(x[1]), x[0].nome))


def _aggiungi_a_multiplo(v):
    """Aggiunge l'auto toccata alla bozza. Ritorna (categoria flash, messaggio)."""
    if v is None:
        return "errore", "Questo adesivo non è ancora abbinato a un'auto."
    nome = f"{v.descrizione} …{v.vin[-8:]}"
    if not (v.sede is not None and servizi.puo_emettere(v, g.utente)):
        return "errore", f"{nome} non può partire adesso (non è in sede, ha già un DDT o non è tua)."
    bozza = _bozza_multiplo()
    auto = list(bozza.get("auto", []))
    if v.id in auto:
        return "ok", f"{nome} è già nel DDT multiplo."
    if auto and bozza.get("sede") not in (None, v.sede.id):
        return "errore", (f"{nome} è a {v.sede.nome}: le auto del DDT partono tutte da "
                          f"{db.session.get(Sede, bozza['sede']).nome}.")
    _salva_bozza(sede=v.sede.id, auto=auto + [v.id])
    return "ok", f"Aggiunta {nome} · {len(auto) + 1} auto nel DDT multiplo."


@bp.route("/ddt/multiplo", methods=["GET", "POST"])
@login_richiesto
def ddt_multiplo():
    """Un solo DDT per più auto che partono insieme (si crea solo da qui, dalla pagina DDT).
    Le auto si spuntano dall'elenco oppure si aggiungono toccando i loro adesivi."""
    serve_permesso("ddt_multiplo", "Il DDT multiplo lo creano backoffice, consegne, responsabile commerciale e amministratore.")
    per_sede = _candidati_multiplo()
    bozza = _bozza_multiplo()
    if request.method == "POST":
        sede_id = request.form.get("da_sede_id", type=int)
        scelti = request.form.getlist("veicolo", type=int)
        _salva_bozza(sede=sede_id, auto=scelti)
        dati, errore = _dati_movimento(manca_conducente="Indica il responsabile dello spostamento.")
        disponibili = {v.id: v for sede, auto in per_sede if sede.id == sede_id for v in auto}
        veicoli = [disponibili[i] for i in scelti if i in disponibili]
        if errore:
            flash(errore, "errore")
        elif len(veicoli) != len(set(scelti)):
            flash("Alcune auto scelte non sono più disponibili in questa sede: ricontrolla l'elenco.", "errore")
        elif senza := [v for v in veicoli if inquadrato.manca(v, inquadrato.VALIDITA_MULTIPLO_S)]:
            flash("Inquadra prima l'adesivo di: " + ", ".join(f"{v.descrizione} …{v.vin[-8:]}" for v in senza) + ".", "errore")
        else:
            try:
                documento = servizi.crea_ddt_multiplo(
                    veicoli, dati, g.utente, firma_conducente=servizi.firma_valida(request.form.get("firma")),
                    **dict(zip(("lat", "lon"), _coord())))
                db.session.commit()
                session.pop("multiplo", None)
                inquadrato.usato(*veicoli)
                flash(f"DDT multiplo n. {documento.sigla} emesso per {len(veicoli)} auto. Buon viaggio.", "ok")
                return _torna_al_ddt(documento)
            except Vietato as e:
                db.session.rollback()
                flash(str(e), "errore")
        bozza = _bozza_multiplo()
    sedi_ids = [sede.id for sede, _ in per_sede]
    sede_id = request.args.get("sede", type=int) or bozza.get("sede")
    if sede_id not in sedi_ids:
        sede_id = sedi_ids[0] if sedi_ids else None
    valori = {k: request.form.get(k, "") for k in servizi.CAMPI_MODIFICABILI}
    for k in ("a_sede_id", "vettore_id"):
        valori[k] = request.form.get(k, type=int)
    if not valori["vettore_id"]:
        valori["vettore_id"] = servizi.ultimo_vettore_id(g.utente)
    valori["conducente"] = valori["conducente"] or g.utente.nome
    return render_template("ddt_multiplo.html", per_sede=per_sede, sede_id=sede_id,
                           scelti=set(bozza.get("auto", [])), raccolta=bool(bozza.get("raccolta")),
                           valori=valori, minimo=servizi.MIN_MULTIPLO, **_contesto_modulo())


@bp.route("/ddt/multiplo/raccolta", methods=["POST"])
@login_richiesto
def ddt_multiplo_raccolta():
    """Accende o spegne l'aggiunta delle auto toccando gli adesivi."""
    accendi = request.form.get("azione") == "avvia"
    _salva_bozza(raccolta=accendi, sede=request.form.get("da_sede_id", type=int) or _bozza_multiplo().get("sede"),
                 auto=request.form.getlist("veicolo", type=int))
    if accendi:
        flash("Raccolta attiva: inquadra l'adesivo sul montante della porta di ogni auto da caricare.", "ok")
    return redirect(url_for("main.ddt_multiplo"))


@bp.route("/api/ddt-multiplo", methods=["POST"])
@login_richiesto
def api_ddt_multiplo():
    """Tiene la bozza allineata alla pagina (sede e spunte) e, su Android, riceve gli adesivi
    letti dalla pagina stessa senza uscirne (Web NFC)."""
    dati = request.get_json(silent=True) or {}
    if dati.get("codice"):
        tag = Tag.query.filter_by(codice=str(dati["codice"]).upper()).first()
        if tag is None:
            return {"ok": False, "messaggio": "Adesivo non registrato nel sistema."}
        try:
            lat, lon = float(dati["lat"]), float(dati["lon"])
        except (KeyError, TypeError, ValueError):
            return {"ok": False, "messaggio": "Senza la posizione non si può proseguire: attiva la localizzazione."}
        acc = _precisione(dati.get("acc"))
        if not servizi.posizione_esatta(acc) and not current_app.config["DEMO"]:
            return {"ok": False, "messaggio": f"Posizione approssimativa: serve quella esatta (entro {servizi.PRECISIONE_MAX_M} m)."}
        if tag.veicolo is not None and _tocco_aggiorna_posizione(tag.veicolo):
            servizi.registra_evento(tag.veicolo, "tocco", g.utente, lat, lon, precisione=acc)
            db.session.commit()
        if tag.veicolo is not None:
            inquadrato.conferma(tag, tag.veicolo)
        categoria, messaggio = _aggiungi_a_multiplo(tag.veicolo)
        flash(messaggio, categoria)
        return {"ok": categoria == "ok", "messaggio": messaggio}
    _salva_bozza(sede=dati.get("sede"), auto=[int(x) for x in dati.get("auto", []) if str(x).isdigit()])
    return {"ok": True}


def _partenze_partner():
    """16/12/2026, richiesta dell'utente: i veicoli che il partner può far partire adesso con un DDT nuovo,
    per sede (principale e secondarie). Stesse regole del tocco: servizi.puo_emettere."""
    ids = list(g.utente.sedi_ids) or [-1]
    veicoli = (Veicolo.query.filter(Veicolo.stato == "in_sede", Veicolo.sede_id.in_(ids))
               .order_by(Veicolo.marca, Veicolo.modello, Veicolo.id).all())
    per_sede = {}
    for v in veicoli:
        if servizi.puo_emettere(v, g.utente) or servizi.puo_emettere_ultimo_ddt(v, g.utente):
            per_sede.setdefault(v.sede, []).append(v)
    return sorted(per_sede.items(), key=lambda x: (x[0].e_secondaria_partner, x[0].nome))


@bp.route("/ddt/nuovo")
@login_richiesto
def ddt_nuovo():
    """16/12/2026, richiesta dell'utente ("creazione nuovo DDT anche per i partner esterni"): il partner sceglie il
    veicolo che è da lui e poi la destinazione (main.sposta), senza dover inquadrare l'adesivo. Il personale della
    concessionaria continua a partire dal tocco (scelta del 13/11/2026) o dal DDT multiplo."""
    if g.utente.interno:
        return redirect(url_for("main.ddt_multiplo") if g.utente.puo("ddt_multiplo") else url_for("main.archivio_ddt"))
    if not g.utente.puo("emettere_ddt"):
        abort(403, "Il tuo account non è autorizzato a emettere DDT nuovi: chiedi alla concessionaria.")
    per_sede = _partenze_partner()
    totale = sum(len(a) for _, a in per_sede)
    multiplo = funzioni.accesa("ddt_multiplo") and any(len(a) >= servizi.MIN_MULTIPLO for _, a in per_sede)
    return render_template("ddt_nuovo.html", per_sede=per_sede, totale=totale, multiplo=multiplo)


@bp.route("/ddt/<int:ddt_id>/modifica", methods=["GET", "POST"])
@login_richiesto
def ddt_modifica(ddt_id):
    documento = _ddt_visibile(ddt_id)
    if not servizi.puo_modificare(documento, g.utente):
        abort(403, "Il DDT lo modifica solo chi l'ha emesso; dopo l'arrivo solo l'ufficio.")
    m = documento.movimento
    if request.method == "POST":
        dati, errore = _dati_movimento(conducente_obbligatorio=m.stato != "predisposto")
        if errore:
            flash(errore, "errore")
        else:
            assegnato = (db.session.get(Utente, request.form.get("assegnato_id", type=int) or 0)
                         if m.stato == "predisposto" else None)
            try:
                rev = servizi.modifica_ddt(documento, dati, g.utente, assegnato=assegnato)
            except Vietato as e:
                db.session.rollback()
                flash(str(e), "errore")
                return redirect(url_for("main.ddt_modifica", ddt_id=documento.id))
            db.session.commit()
            flash(f"DDT aggiornato (revisione {rev.numero})." if rev else "Nessuna modifica.", "ok")
            return _torna_al_ddt(documento)
    valori = {k: getattr(m, k) for k in servizi.CAMPI_MODIFICABILI}
    valori["assegnato_id"] = m.assegnato_a_id
    # 11/12/2026: nel DDT da ritirare si cambia anche chi lo ritira (anche il fornitore di destinazione)
    assegnabili = servizi.assegnabili(m.veicolo, tutti=True) if m.stato == "predisposto" else None
    return render_template("ddt_modifica.html", d=documento, m=m, valori=valori, assegnabili=assegnabili,
                           **_contesto_modulo(escludi_sede_id=m.da_sede_id))


def _azione_ddt(ddt_id, funzione, messaggio):
    """Esegue un'azione sul DDT gestendo permessi ed errori in modo uniforme."""
    documento = _ddt_visibile(ddt_id)
    if documento.annullato_at:
        flash("Questo DDT è annullato.", "errore")
        return _torna_al_ddt(documento)
    try:
        funzione(documento)
        db.session.commit()
        flash(messaggio, "ok")
    except Vietato as e:
        db.session.rollback()
        flash(str(e), "errore")
    return _torna_al_ddt(documento)


@bp.route("/ddt/<int:ddt_id>/presa-in-carico", methods=["POST"])
@login_richiesto
def ddt_presa_in_carico(ddt_id):
    def presa(d):
        inquadrato.richiedi(d.movimento.veicolo)
        lat, lon = _coord()
        if lat is None and current_app.config["DEMO"]:  # demo senza GPS: come se fosse sul posto
            da = d.movimento.da_sede
            lat, lon = (da.lat, da.lon) if da is not None and da.lat is not None else _posizione_simulata(d.movimento.veicolo)
        # 22/11/2026: sempre la firma col dito (niente più firma salvata del profilo di guida)
        servizi.prendi_in_carico(d.movimento, g.utente, request.form.get("conducente", "").strip()[:120],
                                 servizi.firma_valida(request.form.get("firma")), lat, lon,
                                 mezzo=request.form.get("mezzo", "") or (g.utente.mezzo or ""))
    risposta = _azione_ddt(ddt_id, presa, "Presa in carico confermata. Buon viaggio.")
    m = db.session.get(Ddt, ddt_id).movimento
    if m.stato == "aperto":
        inquadrato.usato(m.veicolo)
        _offri_annulla(m.veicolo_id)
    return risposta


@bp.route("/ddt/<int:ddt_id>/rinnova", methods=["POST"])
@login_richiesto
def ddt_rinnova(ddt_id):
    documento = _ddt_visibile(ddt_id)
    if not servizi.puo_modificare(documento, g.utente):
        abort(403)
    ore = request.form.get("ore", 24, type=int)
    return _azione_ddt(ddt_id, lambda d: servizi.rinnova_ritiro(d.movimento, ore),
                       f"Tempo di ritiro rinnovato di {ore} ore.")


@bp.route("/ddt/<int:ddt_id>/arrivo", methods=["POST"])
@login_richiesto
def ddt_arrivo(ddt_id):
    def arriva(d):
        # DDT multiplo: le auto viaggiano insieme e arrivano insieme
        in_viaggio = [m for m in d.movimenti or [d.movimento] if m.stato == "aperto"] or [d.movimento]
        if inquadrato.manca_all_arrivo(d):
            raise inquadrato.ServeAdesivo(d.movimento.veicolo_id)
        posizione = _coord()
        if current_app.config["DEMO"] and posizione[0] is None:  # demo senza GPS: come se fosse sul posto
            dest = d.movimento.a_sede
            posizione = (dest.lat, dest.lon) if dest.lat is not None else _posizione_simulata(d.movimento.veicolo)
        for m in in_viaggio:
            servizi.registra_arrivo(m, g.utente, *posizione, altrove_id=request.form.get("arrivo_sede_id", type=int),
                                    note=request.form.get("note", ""),
                                    firma=servizi.firma_valida(request.form.get("firma")))
    documento = db.get_or_404(Ddt, ddt_id)
    risposta = _azione_ddt(ddt_id, arriva, "Arrivo confermato e DDT chiuso: posizione delle auto aggiornata."
                           if documento.multiplo else "Arrivo confermato e DDT chiuso: posizione dell'auto aggiornata.")
    if all(m.stato == "chiuso" for m in documento.movimenti or [documento.movimento]):
        # DDT completo: la copia firmata parte per email alle due parti e chi conferma la scarica sul telefono
        try:
            copie.invia(documento)
        except Exception:  # l'invio non deve mai bloccare la chiusura del DDT
            current_app.logger.exception("Copie del DDT %s non inviate", documento.sigla)
        session["scarica_ddt"] = documento.id
    if documento.multiplo:
        return risposta
    m = documento.movimento
    if m.stato == "chiuso":
        _offri_annulla(m.veicolo_id)
    if m.stato == "chiuso" and request.form.get("danno") == "1":
        return redirect(url_for("main.nuovo_danno", veicolo_id=m.veicolo_id, movimento=m.id))
    # rientro in sede: si va dritti alla preparazione (dal telefono quella pagina non c'è: si apre il veicolo)
    if m.stato == "chiuso" and m.veicolo.fase == "preparazione" and g.utente.interno:
        if funzioni.da_computer():
            return redirect(url_for("main.preparazione"))
        return redirect(url_for("main.tocco_scelta", veicolo_id=m.veicolo_id))
    return risposta


@bp.route("/ddt/<int:ddt_id>/lavorazione", methods=["POST"])
@login_richiesto
def ddt_lavorazione(ddt_id):
    """Lavorazione lasciata da indicare alla partenza col tocco: la completa chi ha in mano l'auto,
    in qualsiasi momento prima della chiusura del DDT."""
    def indica(d):
        if d.movimento.stato != "aperto" or d.movimento.lavorazione:
            raise Vietato("La lavorazione di questo DDT è già indicata: si cambia da “Modifica DDT”.")
        servizi.indica_lavorazione(d, g.utente, request.form.get("lavorazione", ""),
                                   request.form.get("lavorazione_note", ""))
    risposta = _azione_ddt(ddt_id, indica, "Lavorazione indicata: ora il DDT si può chiudere all'arrivo.")
    if request.form.get("da") == "arrivo":
        return redirect(url_for("main.arrivo_da_tap", ddt_id=ddt_id))
    return risposta


@bp.route("/ddt/<int:ddt_id>/lavorazione-completata", methods=["POST"])
@login_richiesto
def ddt_lavorazione_completata(ddt_id):
    def completa(d):
        # DDT multiplo: la lavorazione si chiude auto per auto
        scelto = request.form.get("movimento_id", type=int)
        _completa(next((m for m in d.movimenti if m.id == scelto), d.movimento))
    risposta = _azione_ddt(ddt_id, completa, "Lavorazione completata: la concessionaria la vede “da ritirare”.")
    return _torna(risposta.location) if request.form.get("torna") else risposta


@bp.route("/ddt/<int:ddt_id>/annulla", methods=["POST"])
@login_richiesto
def ddt_annulla(ddt_id):
    """L'amministratore annulla il DDT: resta in archivio con chi, quando e perché."""
    documento = _ddt_visibile(ddt_id)
    try:
        servizi.annulla_ddt(documento, g.utente, request.form.get("motivo"))
        db.session.commit()
    except Vietato as e:
        db.session.rollback()
        flash(str(e), "errore")
        return _torna_al_ddt(documento)
    flash(f"DDT {documento.sigla} annullato: resta in archivio, tra gli annullati.", "ok")
    return _torna_al_ddt(documento)


@bp.route("/ddt/<int:ddt_id>/anteprima")
@login_richiesto
def ddt_anteprima(ddt_id):
    """Il DDT come foglio da leggere sul telefono; da qui si scarica il PDF o lo si condivide."""
    d = _ddt_visibile(ddt_id)
    mittente, destinatario, vettore = servizi.dati_ddt(d)
    return render_template("ddt_anteprima.html", d=d, m=d.movimento, mittente=mittente,
                           destinatario=destinatario, vettore=vettore)


@bp.route("/ddt/<int:ddt_id>.pdf")
@login_richiesto
def ddt_pdf(ddt_id):
    documento = _ddt_visibile(ddt_id)
    nome = f"DDT_{documento.numero}_{documento.anno}.pdf"
    return Response(ddt_pdf_mod.pdf(documento), mimetype="application/pdf",
                    headers={"Content-Disposition": f'{"attachment" if request.args.get("scarica") else "inline"}; '
                                                    f'filename="{nome}"'})


# ---------------------------------------------------------------- firma fornitore

@bp.route("/mia-firma", methods=["GET", "POST"])
@login_richiesto
def mia_firma():
    """Il fornitore imposta la firma predefinita della sua sede (usata come mittente e destinatario)."""
    sede = g.utente.sede
    if sede is None:
        abort(403)
    if request.method == "POST":
        firma = servizi.firma_valida(request.form.get("firma"))
        timbro = servizi.timbro_valido(request.form.get("timbro"))
        if not firma and not timbro and not sede.firma:
            flash("Firma non valida: disegnala nel riquadro.", "errore")
        else:
            sede.firma = firma or sede.firma
            sede.timbro = timbro or sede.timbro
            db.session.commit()
            flash(f"Firma di {sede.nome} salvata: vale per tutti i suoi utenti.", "ok")
            return redirect(url_for("main.profilo"))
    return render_template("mia_firma.html", sede=sede)


@bp.route("/profilo")
@login_richiesto
def profilo():
    """Il mio profilo: chi sono, profilo di guida con la firma da conducente, password e, per i
    fornitori, la firma della loro azienda. Tutto ciò che riguarda me in un posto solo."""
    u = g.utente
    guida = {"vettore": u.vettore.nome if u.vettore else None, "mezzo": u.mezzo or None, "firma": bool(u.firma)}
    guida["mancano"] = [n for n, ok in (("vettore", guida["vettore"]), ("modalità di trasporto", guida["mezzo"])) if not ok]
    return render_template("profilo.html", u=u, guida=guida)


# ---------------------------------------------------------------- assistente IA

@bp.route("/api/assistente/ddt", methods=["POST"])
@login_richiesto
def assistente_ddt():
    """Frase detta o scritta -> campi del modulo di partenza già compilati."""
    dati = request.get_json(silent=True) or {}
    v = db.session.get(Veicolo, int(dati.get("veicolo_id") or 0))
    if v is None or not servizi.puo_emettere(v, g.utente):
        return jsonify(errore="Non puoi emettere un DDT per questa auto."), 403
    try:
        return jsonify(campi=ia.compila_ddt(dati.get("testo", ""), v, g.utente))
    except ia.ErroreIA as e:
        return jsonify(errore=str(e)), 503


@bp.route("/api/vin/leggi-foto", methods=["POST"])
@solo_interni
def api_vin_foto():
    """03/12/2026 sera: foto dell'etichetta, del parabrezza o del libretto -> VIN letto da Claude (account
    Getvingo), già controllato con la cifra di controllo. Senza chiave risponde 503 e il telefono usa l'OCR."""
    if not ia.disponibile():
        return jsonify(errore="Assistente non attivo.", attivo=False), 503
    f = request.files.get("foto")
    if f is None:
        return jsonify(errore="Manca la foto."), 400
    try:
        esito = ia.leggi_vin(f.read(), (f.mimetype or "").lower())
    except ia.ErroreIA as e:
        return jsonify(errore=str(e)), 503
    # 28/12/2026 (Beta), richiesta di Enrico: ricerca più veloce, basta la foto della targa di un veicolo già in Getvingo
    from . import console
    targa = re.sub(r"[^A-Z0-9]", "", esito["dati"].get("targa", "").upper())
    if not esito["vin"] and targa and console.e_beta(g.utente.organizzazione):
        trovati = [v for v in Veicolo.query.filter(Veicolo.targa == targa, Veicolo.stato != "consegnato").limit(2)
                   if servizi.puo_vedere_veicolo(v, g.utente)]
        if len(trovati) == 1:
            esito["vin_da_targa"] = trovati[0].vin
        else:
            esito["nota"] = f"Ho letto la targa {targa}, ma non è tra i veicoli in stock."
    current_app.logger.info("VIN da foto con l'assistente: %s (%s)", "letto" if esito["vin"] else "non letto", esito["dove"])
    return jsonify(esito)


@bp.route("/api/assistente/chat", methods=["POST"])
@solo_interni
def assistente_chat():
    dati = request.get_json(silent=True)
    storia = dati.get("messaggi") if isinstance(dati, dict) else None
    if not isinstance(storia, list) or not all(isinstance(m, dict) for m in storia):
        return jsonify(errore="Scrivi o di' una domanda."), 400
    # BETA 23/12/2026: nella Beta l'assistente c'è solo col pacchetto Max (o tutto acceso) e prepara anche le azioni
    from . import console
    org = g.utente.organizzazione
    beta = console.e_beta(org)
    if beta and (org.piano or "").lower() not in ("",) and not (org.piano or "").lower().startswith("max"):
        return jsonify(errore="Chiedi a Getvingo è compreso nel pacchetto Max."), 403
    try:
        risposta, ids, ddt_ids, azioni = ia.chat(storia, g.utente, azioni=beta)
    except ia.ErroreIA as e:
        return jsonify(errore=str(e)), 503
    ddt = []
    for did in ddt_ids:
        d = db.session.get(Ddt, did)
        if d and d.movimento:
            m = d.movimento
            ddt.append({"numero": d.sigla, "tratta": f"{m.da_sede.nome if m.da_sede else '—'} → {m.sede_arrivo_effettiva.nome}",
                        "veicolo": m.veicolo.descrizione, "url": url_for("main.ddt_dettaglio", ddt_id=d.id)})
    veicoli = []
    for vid in ids:
        v = db.session.get(Veicolo, vid)
        if v:
            veicoli.append({"descrizione": v.descrizione, "vin": v.vin[-8:],
                            "url": url_for("main.veicolo", veicolo_id=v.id),
                            "mappa": (f"https://www.google.com/maps/dir/?api=1&destination={v.lat},{v.lon}"
                                      "&travelmode=walking") if v.lat is not None and v.stato != "consegnato" else None})
    return jsonify(risposta=risposta, veicoli=veicoli, ddt=ddt, azioni=azioni)


# ---------------------------------------------------------------- danni

TIPI_FOTO = {b"\xff\xd8\xff": "jpg", b"\x89PNG": "png", b"RIFF": "webp"}


def _salva_foto(files):
    """Salva le foto caricate (JPEG/PNG/WebP, già ridotte dal telefono). Restituisce i nomi."""
    nomi = []
    for f in files:
        if not f or not f.filename:
            continue
        dati = f.read()
        estensione = next((e for firma, e in TIPI_FOTO.items() if dati.startswith(firma)), None)
        if estensione is None or len(dati) > 12 * 1024 * 1024:
            raise Vietato("Le foto devono essere immagini JPEG, PNG o WebP.")
        nome = f"{uuid.uuid4().hex}.{estensione}"
        with open(os.path.join(current_app.config["FOTO_DIR"], nome), "wb") as uscita:
            uscita.write(dati)
        nomi.append(nome)
    return nomi


@bp.route("/danni")
@solo_interni
def danni():
    vista = request.args.get("vista", "aperti")
    base = Danno.query.filter(Danno.rimosso.is_(False))
    aperti = base.filter(Danno.risolto_at.is_(None)).order_by(Danno.segnalato_at.desc()).all()
    risolti = base.filter(Danno.risolto_at.isnot(None)).order_by(Danno.risolto_at.desc()).limit(100).all()
    return render_template("danni.html", vista="risolti" if vista == "risolti" else "aperti",
                           aperti=aperti, risolti=risolti)


@bp.route("/veicolo/<int:veicolo_id>/danno", methods=["GET", "POST"])
@login_richiesto
def nuovo_danno(veicolo_id):
    v = _veicolo_visibile(veicolo_id)
    mov = db.session.get(Movimento, request.values.get("movimento", type=int) or 0)
    if mov is not None and mov.veicolo_id != v.id:
        mov = None
    if request.method == "POST":
        da_script = request.headers.get("X-Dovin") == "1"  # invio con foto ridotte dal telefono
        try:
            foto = _salva_foto(request.files.getlist("foto"))
            servizi.segnala_danno(v, g.utente, request.form.get("zona", ""), request.form.get("descrizione", ""),
                                  foto, movimento=mov)
            db.session.commit()
            flash("Danno segnalato: compare come avviso nella panoramica.", "ok")
            vai = url_for("main.tocco_scelta", veicolo_id=v.id) if g.utente.interno else url_for("main.home")
            return jsonify(vai=vai) if da_script else redirect(vai)
        except Vietato as e:
            db.session.rollback()
            if da_script:
                return jsonify(errore=str(e)), 400
            flash(str(e), "errore")
    return render_template("danno_nuovo.html", v=v, mov=mov, zone=Danno.ZONE)


@bp.route("/danno/<int:danno_id>")
@login_richiesto
def danno(danno_id):
    """Scheda completa del danno: le foto si vedono solo qui, non negli elenchi."""
    d = db.get_or_404(Danno, danno_id)
    if d.rimosso or not servizi.puo_vedere_veicolo(d.veicolo, g.utente):
        abort(404)
    return render_template("danno.html", d=d, torna=request.args.get("torna") or url_for("main.danni"))


@bp.route("/danno/<int:danno_id>/risolvi", methods=["POST"])
@solo_interni
def risolvi_danno(danno_id):
    danno = db.get_or_404(Danno, danno_id)
    da_script = request.headers.get("X-Dovin") == "1"  # invio con foto ridotte dal telefono
    vai = request.form.get("torna") or url_for("main.danni")
    try:
        foto = _salva_foto(request.files.getlist("foto"))
        servizi.risolvi_danno(danno, g.utente, request.form.get("nota", ""), foto)
        db.session.commit()
        flash("Danno risolto: la foto di conferma è nella scheda del danno.", "ok")
    except Vietato as e:
        db.session.rollback()
        if da_script:
            return jsonify(errore=str(e)), 400
        flash(str(e), "errore")
        vai = url_for("main.danno", danno_id=danno.id)
    return jsonify(vai=vai) if da_script else redirect(vai)


@bp.route("/marchi/<path:nome>")
@login_richiesto
def logo_marca(nome):
    """Loghi in instance/marchi: caricati in Gestione (ufficiali/org-N/, solo per quel dealer) o scaricati per le
    marche nuove."""
    m = re.match(r"ufficiali/org-(\d+)/", nome)
    if m and int(m.group(1)) != g.org_id:
        abort(404)
    risposta = send_from_directory(os.path.join(current_app.instance_path, "marchi"), nome, max_age=86400)
    risposta.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'"  # SVG inerti
    return risposta


@bp.route("/foto/<nome>")
@login_richiesto
def foto(nome):
    f = DannoFoto.query.filter_by(file=nome).first_or_404()
    if not servizi.puo_vedere_veicolo(f.danno.veicolo, g.utente):
        abort(403)
    return send_from_directory(current_app.config["FOTO_DIR"], f.file, max_age=86400)


@bp.route("/veicolo/<int:veicolo_id>/elimina", methods=["POST"])
@solo_interni
def elimina_veicolo(veicolo_id):
    v = db.get_or_404(Veicolo, veicolo_id)
    nome = v.descrizione
    try:
        foto = servizi.elimina_veicolo(v, g.utente, demo=current_app.config["DEMO"])
        db.session.commit()
    except Vietato as e:
        db.session.rollback()
        flash(str(e), "errore")
        return redirect(url_for("main.veicolo", veicolo_id=veicolo_id))
    for f in foto:
        try:
            os.remove(os.path.join(current_app.config["FOTO_DIR"], f))
        except OSError:
            pass
    flash(f"{nome} eliminata.", "ok")
    return redirect(url_for("main.piazzale"))


@bp.route("/vedi-come/torna", methods=["POST"])
@login_richiesto
def vedi_come_torna():
    """Fine di "Vedi il portale come…": si torna all'amministratore."""
    orig = g.get("admin_originale")
    if orig is None:
        return redirect(url_for("main.home"))
    nuova_sessione(uid=orig.id, ph=orig.password_hash[-16:])
    flash("Sei tornato al tuo account di amministratore.", "ok")
    return redirect(url_for("admin.indice") + "#test")


@bp.route("/vetture/<chiave>")
@solo_interni
def stato_vetture(chiave):
    """Pagine dedicate della barra laterale (22/11/2026, richiesta dell'utente): In viaggio, Da ritirare, Consegnate
    (con il calendario delle consegne fatte). Dai fornitori e In preparazione portano a Lavorazioni e Preparazioni."""
    from . import dashboard
    if chiave == "in-viaggio":
        return render_template("stato_vetture.html", chiave=chiave, righe=dashboard.in_viaggio(), adesso_=adesso())
    if chiave == "da-ritirare":
        return render_template("stato_vetture.html", chiave=chiave, righe=dashboard.da_ritirare(), adesso_=adesso())
    if chiave == "consegnate" and not funzioni.accesa("consegne"):
        abort(404)
    if chiave == "consegnate":
        tutte, numeri = dashboard.consegnate()
        mese = request.args.get("mese") or adesso().strftime("%Y-%m")
        calendario = _calendario([{"at": v.consegnato_at, "tipo": "consegnata", "v": v, "nota": v.sede.nome if v.sede else ""}
                                  for v in tutte], mese)
        anno, m = (int(x) for x in mese.split("-")) if re.fullmatch(r"\d{4}-\d{2}", mese) else (adesso().year, adesso().month)
        del_mese = [v for v in tutte if v.consegnato_at.year == anno and v.consegnato_at.month == m]
        return render_template("stato_vetture.html", chiave=chiave, righe=del_mese, numeri=numeri, calendario=calendario,
                               tipi_evento=TIPI_EVENTO, adesso_=adesso())
    abort(404)


@bp.route("/veicolo/<int:veicolo_id>/trasferisci", methods=["POST"])
@solo_interni
def trasferisci_veicolo(veicolo_id):
    """Veicolo venduto a un altro dealer Getvingo (solo amministratore, dopo il DDT in uscita verso di lui): si propone
    il trasferimento, o si ritira la proposta. Entra nel suo stock solo quando lui accetta (27/12/2026)."""
    v = db.get_or_404(Veicolo, veicolo_id)
    try:
        if request.form.get("azione") == "ritira":
            servizi.ritira_trasferimento(v, g.utente)
            testo = "Proposta ritirata: il veicolo resta nel vostro stock."
        else:
            p = servizi.proponi_trasferimento(v, g.utente)
            testo = f"Proposta inviata a {p.a_nome}: il veicolo resta nel vostro stock finché non l'accetta."
        db.session.commit()
        flash(testo, "ok")
    except Vietato as e:
        db.session.rollback()
        flash(str(e), "errore")
    return redirect(url_for("main.veicolo", veicolo_id=veicolo_id) + "#trasferisci")


@bp.route("/trasferimenti")
@solo_interni
def trasferimenti():
    """Veicoli proposti da altri dealer Getvingo: l'amministratore li accetta o li rifiuta."""
    if g.utente.ruolo != "admin":
        abort(403)
    return render_template("trasferimenti.html", proposte=servizi.trasferimenti_in_arrivo())


@bp.route("/trasferimenti/<int:proposta_id>", methods=["POST"])
@solo_interni
def decidi_trasferimento(proposta_id):
    p = servizi.trasferimento_in_arrivo(proposta_id)
    if p is None:
        abort(404)
    try:
        if request.form.get("azione") == "accetta":
            nuovo = servizi.accetta_trasferimento(p, g.utente)
            db.session.commit()
            flash(f"{nuovo.descrizione} è nel vostro stock, con il suo adesivo.", "ok")
            return redirect(url_for("main.veicolo", veicolo_id=nuovo.id))
        servizi.rifiuta_trasferimento(p, g.utente)
        db.session.commit()
        flash(f"Proposta di {p.da_nome} rifiutata.", "ok")
    except Vietato as e:
        db.session.rollback()
        flash(str(e), "errore")
    return redirect(url_for("main.trasferimenti"))


# ---------------------------------------------------------------- correzioni dell'admin

@bp.route("/azione/<int:azione_id>/ripristina", methods=["POST"])
@login_richiesto
def ripristina_azione(azione_id):
    azione = db.get_or_404(Azione, azione_id)
    try:
        servizi.ripristina(azione, g.utente)
        db.session.commit()
        flash(f"Fatto: “{azione.nome}” di {azione.utente.nome} è stato annullato.", "ok")
    except Vietato as e:
        db.session.rollback()
        flash(str(e), "errore")
    return redirect(percorso_interno(request.form.get("torna")) or url_for("main.home"))


# --------------------------------------------------------------------------------------------------------------
# Consegne al cliente finale (23/11/2026, richiesta dell'utente) e pagine del venditore
# --------------------------------------------------------------------------------------------------------------
GIORNI_SETT = ("lun", "mar", "mer", "gio", "ven", "sab", "dom")


def _settimana_da(arg):
    oggi = adesso().date()
    try:
        return date.fromisoformat(arg or "")
    except ValueError:
        return oggi - timedelta(days=oggi.weekday()) if oggi.weekday() < 5 else oggi + timedelta(days=7 - oggi.weekday())


def _quando_pronta(v):
    """Per chi vende: a che punto è l'auto e quando sarà pronta, senza i dettagli delle movimentazioni."""
    if v.stato == "consegnato":
        return f"consegnata il {v.consegnato_at:%d/%m}" if v.consegnato_at else "consegnata"
    if in_arrivo.atteso(v):
        return "in arrivo" + (f", previsto il {v.arrivo_previsto_il:%d/%m}" if v.arrivo_previsto_il else ", giorno da indicare")
    if v.fase == "pronta" or v.verso_consegna:
        return "pronta per la consegna"
    prep = v.preparazione_attiva
    if prep is not None:
        return f"in preparazione · pronta entro il {prep.pronta_entro_at:%d/%m alle %H:%M}" if prep.pronta_entro_at else "in preparazione"
    m = v.arrivo_qui
    if v.fase in ("lavorazione", "da_ritirare") and m is not None and m.lavorazione_prevista_at:
        return f"in lavorazione · fine lavori prevista il {m.lavorazione_prevista_at:%d/%m}, poi la preparazione"
    return {"in_sede": "in stock", "in_viaggio": "in viaggio", "lavorazione": "in lavorazione",
            "da_ritirare": "in lavorazione"}.get(v.fase, Veicolo.FASI.get(v.fase, ""))


@bp.route("/consegne")
@solo_interni
def consegne():
    """Calendario delle consegne al cliente finale: la settimana con gli appuntamenti e le auto da fissare."""
    if not (g.utente.puo("fissare_consegne") or g.utente.venditore):
        abort(403, "Le consegne le gestiscono consegne, backoffice, responsabile commerciale e amministratore.")
    dal = _settimana_da(request.args.get("dal"))
    giorni = [dal + timedelta(days=k) for k in range(6)]  # lunedì–sabato
    inizio, fine = datetime.combine(giorni[0], ora_del_giorno(0)), datetime.combine(giorni[-1] + timedelta(days=1), ora_del_giorno(0))
    fissate = [v for v in Veicolo.query.filter(Veicolo.consegna_prevista_at >= inizio, Veicolo.consegna_prevista_at < fine)
               .order_by(Veicolo.consegna_prevista_at) if g.utente.vede_auto(v) and (not g.utente.venditore or v.venditore_id == g.utente.id)]
    per_giorno = [(d, [v for v in fissate if v.consegna_prevista_at.date() == d]) for d in giorni]
    candidati = [v for v in Veicolo.query.filter(Veicolo.in_stock, Veicolo.consegna_prevista_at.is_(None))
                 if (v.da_consegnare or v.preparazione_attiva is not None) and not v.senza_consegna
                 and (not g.utente.venditore or v.venditore_id == g.utente.id)]
    candidati.sort(key=lambda v: (not v.da_consegnare, v.preparazione_attiva.pronta_entro_at if v.preparazione_attiva and v.preparazione_attiva.pronta_entro_at else adesso() + timedelta(days=999)))
    prossime = [v for v in Veicolo.query.filter(Veicolo.in_stock, Veicolo.consegna_prevista_at >= adesso())
                .order_by(Veicolo.consegna_prevista_at).limit(30) if not g.utente.venditore or v.venditore_id == g.utente.id]
    sedi = [s for s in Sede.query.filter_by(tipo="propria", attiva=True).order_by(Sede.nome) if not s.sede_legale]
    return render_template("consegne.html", per_giorno=per_giorno, dal=dal, candidati=candidati, prossime=prossime,
                           sedi=sedi, orari=servizi.ORARI_CONSEGNA, giorni_sett=GIORNI_SETT, oggi=adesso().date(),
                           quando_pronta=_quando_pronta, timedelta=timedelta,
                           modifica=g.utente.puo("fissare_consegne"))


@bp.route("/veicolo/<int:veicolo_id>/consegna/appuntamento", methods=["POST"])
@solo_interni
def appuntamento_consegna(veicolo_id):
    v = _veicolo_visibile(veicolo_id)
    vai = request.form.get("torna") or url_for("main.consegne")
    try:
        if request.form.get("azione") == "togli":
            servizi.togli_consegna(v, g.utente)
            msg = f"{v.descrizione}: appuntamento di consegna tolto."
        else:
            try:
                quando = datetime.combine(date.fromisoformat(request.form.get("giorno", "")),
                                          ora_del_giorno.fromisoformat(request.form.get("ora", "")))
            except ValueError:
                quando = None
            sede = db.session.get(Sede, request.form.get("sede_id", type=int)) if request.form.get("sede_id") else None
            servizi.fissa_consegna(v, g.utente, quando, sede)
            msg = f"{v.descrizione}: consegna fissata il {quando:%d/%m alle %H:%M} a {v.consegna_sede.nome}."
        db.session.commit()
        flash(msg, "ok")
    except Vietato as e:
        db.session.rollback()
        flash(str(e), "errore")
    return redirect(vai)


def _pagina_venditore(vista):
    """Home e Vetture del venditore (23/11/2026): le sue vetture e quelle libere da vendere, con a che punto sono
    e quando saranno pronte; le consegne fissate per i suoi clienti. Niente DDT, piazzali, lavorazioni."""
    io = g.utente.id
    attive = Veicolo.query.filter(Veicolo.in_stock).order_by(Veicolo.marca, Veicolo.modello).all()
    mie = [v for v in attive if v.venditore_id == io]
    libere = [v for v in attive if v.venditore_id is None]
    q = request.args.get("q", "").strip().lower()
    if q:
        def trova(v):
            testo = " ".join(str(x) for x in (v.marca, v.modello, v.versione, v.colore, v.alimentazione, v.anno, v.vin, v.targa) if x).lower()
            return all(p in testo for p in q.split())
        mie, libere = [v for v in mie if trova(v)], [v for v in libere if trova(v)]
    consegnate = (Veicolo.query.filter(Veicolo.venditore_id == io, Veicolo.stato == "consegnato",
                                       Veicolo.consegnato_at >= adesso() - timedelta(days=30))
                  .order_by(Veicolo.consegnato_at.desc()).all())
    fissate = sorted((v for v in mie if v.consegna_prevista_at), key=lambda v: v.consegna_prevista_at)
    from . import dashboard
    return render_template("venditore.html", vista=vista, mie=mie, libere=libere, consegnate=consegnate, fissate=fissate,
                           registro=dashboard.registro_oggi() if vista == "mie" else [],
                           q=request.args.get("q", ""), quando_pronta=_quando_pronta)


@bp.route("/veicolo/<int:veicolo_id>/venditore", methods=["POST"])
@solo_interni
def prendi_vettura(veicolo_id):
    """Il venditore prende un'auto libera ("è mia") o la lascia libera; l'ufficio usa le note interne."""
    v = _veicolo_visibile(veicolo_id)
    if not g.utente.venditore:
        abort(403)
    if request.form.get("azione") == "lascia" and v.venditore_id == g.utente.id:
        v.venditore_id = None
        flash(f"{v.descrizione} è di nuovo tra i veicoli liberi.", "ok")
    elif v.venditore_id is None:
        v.venditore_id = g.utente.id
        flash(f"{v.descrizione} ora è tra i tuoi veicoli.", "ok")
    db.session.commit()
    return redirect(percorso_interno(request.form.get("torna")) or url_for("main.veicolo", veicolo_id=v.id))

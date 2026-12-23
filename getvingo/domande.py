"""Strumenti dell'assistente "Chiedi a Getvingo" (22/12/2026, richiesta di Enrico: "Cerca nella Home in cui fare
domande su qualsiasi cosa inerente alle informazioni caricate nel portale").

Ogni strumento legge i dati della concessionaria attiva (il filtro per organizzazione di models.py vale anche qui)
e restituisce dizionari piccoli in JSON: Claude li usa per rispondere, niente dati inventati. Gli id dei veicoli e
dei DDT citati tornano alla pagina come carte cliccabili sotto la risposta.

Strumenti: cerca_veicoli · dettaglio_veicolo · cerca_ddt · lavorazioni · preparazioni_e_consegne · danni ·
luoghi · attivita_recenti · numeri_del_periodo.
"""
from datetime import date, datetime, timedelta

from sqlalchemy import or_

from . import vin as vin_mod
from .models import (Danno, Ddt, Evento, Movimento, Preparazione, Sede, Utente, Veicolo, adesso, db)

MAX_VOCI = 40


# ---------------------------------------------------------------- aiuti

def _data(testo, fine=False):
    """'2026-12-01' → datetime (inizio o fine del giorno). Vuoto o sbagliato → None."""
    try:
        d = date.fromisoformat((testo or "").strip()[:10])
    except ValueError:
        return None
    return datetime.combine(d, datetime.max.time() if fine else datetime.min.time())


def _gg(d):
    return d.strftime("%d/%m/%Y %H:%M") if isinstance(d, datetime) else (d.strftime("%d/%m/%Y") if d else None)


def _nome(u):
    return u.nome if u is not None else None


def _contiene(testo, *campi):
    t = (testo or "").lower().strip()
    return not t or any(t in (c or "").lower() for c in campi)


def _veicolo_breve(v, utente):
    _, stato = v.stato_per(utente)
    voce = {"id": v.id, "veicolo": v.descrizione, "versione": v.versione or None, "colore": v.colore or None,
            "telaio_ultime_8": v.vin[-8:], "vin": v.vin, "targa": v.targa or None,
            "condizione": v.condizione or None, "stato": stato,
            "dove": v.sede.nome if v.sede and v.stato != "in_viaggio" else None,
            "in_stock_dal": _gg(v.creato_at)}
    if v.stato == "consegnato":
        voce["consegnato_il"] = _gg(v.consegnato_at)
    if v.cliente_nome:
        voce["cliente"] = v.cliente_nome
    if v.consegna_prevista_at and v.stato != "consegnato":
        voce["consegna_prevista"] = _gg(v.consegna_prevista_at)
    m = v.arrivo_qui
    if m is not None and v.fase == "lavorazione":
        voce["lavorazione"] = m.lavorazione
        voce["giorni_dal_partner"] = m.giorno_lavorazione
        if m.giorni_ritardo:
            voce["giorni_di_ritardo"] = m.giorni_ritardo
    return voce


def _ddt_breve(d):
    m = d.movimento
    return {"ddt_id": d.id, "numero": d.sigla, "emesso": _gg(d.emesso_at),
            "veicolo_id": m.veicolo_id, "veicolo": m.veicolo.descrizione, "telaio_ultime_8": m.veicolo.vin[-8:],
            "da": m.da_sede.nome if m.da_sede else None, "a": m.sede_arrivo_effettiva.nome,
            "causale": m.causale, "stato": Movimento.STATI.get(m.stato, m.stato),
            "conducente": m.conducente or None, "lavorazione": m.lavorazione if m.con_lavorazione else None,
            "partito": _gg(m.partenza_at), "arrivato": _gg(m.arrivo_at),
            "annullato": bool(d.annullato_at)}


def _riassumi(voci, chiave):
    conti = {}
    for v in voci:
        k = v.get(chiave) or "—"
        conti[k] = conti.get(k, 0) + 1
    return dict(sorted(conti.items(), key=lambda x: -x[1]))


# ---------------------------------------------------------------- strumenti

def cerca_veicoli(utente, testo="", stato="", condizione="", tipologia="", luogo="", entrati_dal="", entrati_al="",
                  consegnati_dal="", consegnati_al="", includi_consegnati=False):
    q = Veicolo.query
    if consegnati_dal or consegnati_al or stato == "consegnato":
        includi_consegnati = True
    if not includi_consegnati:
        q = q.filter(Veicolo.stato != "consegnato")
    if (d := _data(entrati_dal)):
        q = q.filter(Veicolo.creato_at >= d)
    if (d := _data(entrati_al, True)):
        q = q.filter(Veicolo.creato_at <= d)
    if (d := _data(consegnati_dal)):
        q = q.filter(Veicolo.consegnato_at >= d)
    if (d := _data(consegnati_al, True)):
        q = q.filter(Veicolo.consegnato_at <= d)
    if tipologia:
        q = q.filter(Veicolo.tipologia == tipologia)
    if condizione:
        q = q.filter(Veicolo.condizione == condizione)
    parole = [p.lower() for p in (testo or "").split() if p]
    trovati = []
    for v in q.order_by(Veicolo.creato_at.desc()).all():
        campo = " ".join(x or "" for x in (v.marca, v.modello, v.versione, v.colore, v.vin, v.targa, v.cliente_nome,
                                           v.alimentazione, v.sede.nome if v.sede else "",
                                           v.tag.codice if v.tag else "")).lower()
        if parole and not all(p in campo or (len(p) >= 4 and vin_mod.normalizza(p).lower() in v.vin.lower())
                              for p in parole):
            continue
        if stato and v.fase != stato:
            continue
        if luogo and not _contiene(luogo, v.sede.nome if v.sede else "", v.sede.comune if v.sede else ""):
            continue
        trovati.append(_veicolo_breve(v, utente))
    esito = {"trovati": len(trovati), "veicoli": trovati[:MAX_VOCI]}
    if len(trovati) > 5:
        esito["per_stato"] = _riassumi(trovati, "stato")
        esito["per_veicolo"] = dict(list(_riassumi(trovati, "veicolo").items())[:15])
        esito["per_luogo"] = _riassumi(trovati, "dove")
    if len(trovati) > MAX_VOCI:
        esito["nota"] = f"Mostrati i primi {MAX_VOCI} (i più recenti): i conteggi valgono per tutti."
    return esito


def dettaglio_veicolo(utente, veicolo_id=0, telaio=""):
    v = db.session.get(Veicolo, veicolo_id) if veicolo_id else None
    if v is None and telaio:
        t = vin_mod.normalizza(telaio)
        v = Veicolo.query.filter(Veicolo.vin.ilike(f"%{t}")).order_by(Veicolo.creato_at.desc()).first()
    if v is None:
        return {"errore": "Veicolo non trovato"}
    voce = _veicolo_breve(v, utente)
    voce.update(alimentazione=v.alimentazione or None, anno=v.anno, km=v.km,
                adesivo=v.tag.codice if v.tag else None,
                venditore=_nome(v.venditore), sede_di_consegna=v.consegna_sede.nome if v.consegna_sede else None,
                note_interne=v.note_interne or None, trasferito_a=v.trasferita_a or None)
    if v.lat is not None and v.stato != "consegnato":
        voce["posizione_aggiornata"] = _gg(v.posizione_at)
    movimenti = sorted((m for m in v.movimenti if m.ddt and not m.ddt.annullato_at), key=lambda m: m.ddt.emesso_at)
    voce["ddt"] = [_ddt_breve(m.ddt) for m in movimenti][-15:]
    voce["lavorazioni_fatte"] = [{"lavorazione": m.lavorazione, "presso": m.sede_arrivo_effettiva.nome,
                                  "finita": _gg(m.lavorazione_completata_at), "giorni": m.giorni_lavorazione}
                                 for m in movimenti if m.lavorazione_completata_at]
    prep = sorted(v.preparazioni, key=lambda p: p.creata_at)
    if prep:
        p = prep[-1]
        voce["preparazione"] = {"iniziata": _gg(p.creata_at), "finita": _gg(p.completata_at),
                                "prossimo_passo": p.prossima_fase, "avanzamento_pct": p.avanzamento,
                                "pronta_entro": _gg(p.pronta_entro_at)}
    voce["danni"] = [{"zona": d.zona, "descrizione": d.descrizione, "segnalato": _gg(d.segnalato_at),
                      "da": _nome(d.segnalato_da), "risolto": _gg(d.risolto_at)}
                     for d in v.danni if not d.rimosso]
    eventi = sorted(v.eventi, key=lambda e: e.at)[-8:]
    voce["ultimi_movimenti_registrati"] = [{"quando": _gg(e.at), "chi": _nome(e.utente), "come": e.come} for e in eventi]
    return voce


def cerca_ddt(utente, numero=0, testo="", dal="", al="", stato="", luogo=""):
    q = Ddt.query.filter(Ddt.annullato_at.is_(None))
    if numero:
        q = q.filter(Ddt.numero == numero)
    if (d := _data(dal)):
        q = q.filter(Ddt.emesso_at >= d)
    if (d := _data(al, True)):
        q = q.filter(Ddt.emesso_at <= d)
    voci = []
    for d in q.order_by(Ddt.emesso_at.desc()).limit(500).all():
        m = d.movimento
        if m is None or not utente.vede_auto(m.veicolo):
            continue
        if stato and m.stato != stato:
            continue
        if luogo and not _contiene(luogo, m.da_sede.nome if m.da_sede else "", m.sede_arrivo_effettiva.nome):
            continue
        if testo and not _contiene(testo, m.veicolo.descrizione, m.veicolo.vin, m.veicolo.targa, m.conducente,
                                   m.causale, m.lavorazione):
            continue
        voci.append(_ddt_breve(d))
    esito = {"trovati": len(voci), "ddt": voci[:MAX_VOCI]}
    if len(voci) > 5:
        esito["per_destinazione"] = _riassumi(voci, "a")
        esito["per_stato"] = _riassumi(voci, "stato")
    return esito


def lavorazioni(utente, quali="in_corso", partner="", dal="", al=""):
    """quali: in_corso · in_ritardo · finite (nel periodo dal/al sulla data di fine)."""
    q = Movimento.query.filter(Movimento.lavorazione != Movimento.NESSUNA, Movimento.lavorazione != "")
    if quali == "finite":
        q = q.filter(Movimento.lavorazione_completata_at.isnot(None))
        if (d := _data(dal)):
            q = q.filter(Movimento.lavorazione_completata_at >= d)
        if (d := _data(al, True)):
            q = q.filter(Movimento.lavorazione_completata_at <= d)
    else:
        q = q.filter(Movimento.stato == "chiuso", Movimento.lavorazione_completata_at.is_(None))
    voci, per_partner = [], {}
    for m in q.all():
        if m.ddt is not None and m.ddt.annullato_at:
            continue
        v = m.veicolo
        if quali != "finite" and (v.stato != "in_sede" or v.sede_id != m.sede_arrivo_effettiva.id):
            continue  # già ripartita: la lavorazione aperta è vecchia
        nome = m.sede_arrivo_effettiva.nome
        if partner and not _contiene(partner, nome):
            continue
        ritardo = m.giorni_ritardo if quali != "finite" else None
        if quali == "in_ritardo" and not ritardo:
            continue
        voci.append({"veicolo_id": v.id, "veicolo": v.descrizione, "telaio_ultime_8": v.vin[-8:],
                     "partner": nome, "lavorazione": m.lavorazione, "note": m.lavorazione_note or None,
                     "arrivata": _gg(m.arrivo_at), "giorni_lavorativi": m.giorni_lavorazione,
                     "fine_prevista": _gg(m.lavorazione_prevista_at), "giorni_di_ritardo": ritardo or None,
                     "finita": _gg(m.lavorazione_completata_at),
                     "sollecito_aperto": bool(m.sollecito_aperto) if quali != "finite" else None})
        s = per_partner.setdefault(nome, {"veicoli": 0, "giorni_totali": 0})
        s["veicoli"] += 1
        s["giorni_totali"] += m.giorni_lavorazione or 0
    for s in per_partner.values():
        s["giorni_medi"] = round(s.pop("giorni_totali") / s["veicoli"], 1) if s["veicoli"] else None
    voci.sort(key=lambda x: -(x["giorni_di_ritardo"] or 0))
    return {"trovate": len(voci), "lavorazioni": voci[:MAX_VOCI], "per_partner": per_partner}


def preparazioni_e_consegne(utente, quali="preparazioni_in_corso", dal="", al=""):
    """quali: preparazioni_in_corso · pronte · consegne_previste (dal/al sulla data prevista) · consegnate (dal/al)."""
    voci = []
    if quali == "preparazioni_in_corso":
        for p in Preparazione.query.filter(Preparazione.completata_at.is_(None)).all():
            v = p.veicolo
            if v.stato == "consegnato":
                continue
            voci.append({"veicolo_id": v.id, "veicolo": v.descrizione, "telaio_ultime_8": v.vin[-8:],
                         "dove": v.sede.nome if v.sede else None, "iniziata": _gg(p.creata_at),
                         "prossimo_passo": p.prossima_fase, "avanzamento_pct": p.avanzamento,
                         "pronta_entro": _gg(p.pronta_entro_at),
                         "in_ritardo": bool(p.pronta_entro_at and p.pronta_entro_at < adesso())})
    elif quali == "pronte":
        voci = [_veicolo_breve(v, utente) for v in Veicolo.query.filter(Veicolo.stato != "consegnato").all()
                if v.fase == "pronta"]
    elif quali == "consegne_previste":
        q = Veicolo.query.filter(Veicolo.stato != "consegnato", Veicolo.consegna_prevista_at.isnot(None))
        if (d := _data(dal)):
            q = q.filter(Veicolo.consegna_prevista_at >= d)
        if (d := _data(al, True)):
            q = q.filter(Veicolo.consegna_prevista_at <= d)
        voci = [_veicolo_breve(v, utente) for v in q.order_by(Veicolo.consegna_prevista_at).all()]
    elif quali == "consegnate":
        q = Veicolo.query.filter(Veicolo.stato == "consegnato")
        if (d := _data(dal)):
            q = q.filter(Veicolo.consegnato_at >= d)
        if (d := _data(al, True)):
            q = q.filter(Veicolo.consegnato_at <= d)
        voci = [_veicolo_breve(v, utente) for v in q.order_by(Veicolo.consegnato_at.desc()).all()]
    esito = {"trovati": len(voci), "veicoli": voci[:MAX_VOCI]}
    if len(voci) > 5 and "veicolo" in (voci[0] if voci else {}):
        esito["per_veicolo"] = dict(list(_riassumi(voci, "veicolo").items())[:15])
    return esito


def danni(utente, quali="aperti", dal="", al=""):
    q = Danno.query.filter(Danno.rimosso.isnot(True))
    if quali == "aperti":
        q = q.filter(Danno.risolto_at.is_(None))
    elif quali == "risolti":
        q = q.filter(Danno.risolto_at.isnot(None))
    if (d := _data(dal)):
        q = q.filter(Danno.segnalato_at >= d)
    if (d := _data(al, True)):
        q = q.filter(Danno.segnalato_at <= d)
    voci = [{"veicolo_id": d.veicolo_id, "veicolo": d.veicolo.descrizione, "telaio_ultime_8": d.veicolo.vin[-8:],
             "zona": d.zona, "descrizione": d.descrizione, "rilevato": Danno.CONTESTI.get(d.contesto, d.contesto),
             "segnalato": _gg(d.segnalato_at), "da": _nome(d.segnalato_da), "risolto": _gg(d.risolto_at),
             "nota_risoluzione": d.nota_risoluzione or None}
            for d in q.order_by(Danno.segnalato_at.desc()).all() if utente.vede_auto(d.veicolo)]
    return {"trovati": len(voci), "danni": voci[:MAX_VOCI]}


def luoghi(utente, tipo=""):
    """Sedi, piazzali e destinazioni esterne attive con i veicoli che ci sono adesso."""
    ferme = {}
    for v in Veicolo.query.filter(Veicolo.stato == "in_sede").all():
        ferme[v.sede_id] = ferme.get(v.sede_id, 0) + 1
    voci = []
    for s in Sede.query.filter(Sede.attiva.is_(True), Sede.eliminata.isnot(True)).order_by(Sede.nome).all():
        if tipo and s.tipo != tipo:
            continue
        voci.append({"nome": s.nome, "tipo": Sede.TIPI.get(s.tipo, s.tipo) if hasattr(Sede, "TIPI") else s.tipo,
                     "comune": s.dove, "indirizzo": s.indirizzo_completo if hasattr(s, "indirizzo_completo") else None,
                     "veicoli_adesso": ferme.get(s.id, 0), "posti": s.posti})
    return {"luoghi": voci}


def attivita_recenti(utente, persona="", dal="", al="", testo=""):
    """Chi ha fatto cosa: tocchi, partenze, arrivi, inserimenti in stock."""
    q = Evento.query
    da = _data(dal) or (adesso() - timedelta(days=7))
    q = q.filter(Evento.at >= da)
    if (d := _data(al, True)):
        q = q.filter(Evento.at <= d)
    voci = []
    for e in q.order_by(Evento.at.desc()).limit(400).all():
        if persona and not _contiene(persona, _nome(e.utente)):
            continue
        if testo and not _contiene(testo, e.veicolo.descrizione, e.veicolo.vin):
            continue
        voci.append({"quando": _gg(e.at), "chi": _nome(e.utente), "veicolo_id": e.veicolo_id,
                     "veicolo": e.veicolo.descrizione, "telaio_ultime_8": e.veicolo.vin[-8:], "cosa": e.come})
    return {"trovate": len(voci), "attivita": voci[:MAX_VOCI]}


def numeri_del_periodo(utente, dal="", al=""):
    """Numeri di un periodo: ingressi in stock, consegne, DDT, lavorazioni finite, danni; più lo stock di oggi."""
    inizio = _data(dal) or datetime.combine(date.today().replace(day=1), datetime.min.time())
    fine = _data(al, True) or adesso()
    entrati = Veicolo.query.filter(Veicolo.creato_at >= inizio, Veicolo.creato_at <= fine).all()
    consegnati = Veicolo.query.filter(Veicolo.consegnato_at >= inizio, Veicolo.consegnato_at <= fine).all()
    ddt = Ddt.query.filter(Ddt.annullato_at.is_(None), Ddt.emesso_at >= inizio, Ddt.emesso_at <= fine).count()
    finite = Movimento.query.filter(Movimento.lavorazione_completata_at >= inizio,
                                    Movimento.lavorazione_completata_at <= fine).all()
    prep = Preparazione.query.filter(Preparazione.completata_at >= inizio, Preparazione.completata_at <= fine).all()
    durate = [(p.completata_at - p.creata_at).total_seconds() / 86400 for p in prep if p.creata_at]
    attivi = Veicolo.query.filter(Veicolo.stato != "consegnato").all()
    per_stato = {}
    for v in attivi:
        per_stato[Veicolo.FASI[v.fase]] = per_stato.get(Veicolo.FASI[v.fase], 0) + 1
    return {"periodo": f"{_gg(inizio.date())} – {_gg(fine.date())}",
            "entrati_in_stock": len(entrati), "entrati_per_condizione": _riassumi(
                [{"c": v.condizione or "non indicata"} for v in entrati], "c"),
            "consegnati": len(consegnati),
            "consegnati_per_veicolo": dict(list(_riassumi([{"v": v.descrizione} for v in consegnati], "v").items())[:10]),
            "ddt_emessi": ddt, "lavorazioni_finite": len(finite),
            "giorni_medi_dai_partner": round(sum(m.giorni_lavorazione or 0 for m in finite) / len(finite), 1) if finite else None,
            "preparazioni_finite": len(prep),
            "giorni_medi_di_preparazione": round(sum(durate) / len(durate), 1) if durate else None,
            "danni_segnalati": Danno.query.filter(Danno.rimosso.isnot(True), Danno.segnalato_at >= inizio,
                                                  Danno.segnalato_at <= fine).count(),
            "stock_oggi": len(attivi), "stock_oggi_per_stato": per_stato}


# ---------------------------------------------------------------- definizioni per Claude

_S, _B, _I = {"type": "string"}, {"type": "boolean"}, {"type": "integer"}
_DATA = {"type": "string", "description": "Data AAAA-MM-GG, stringa vuota se non serve"}


def _strumento(nome, descrizione, proprieta):
    return {"name": nome, "strict": True, "description": descrizione,
            "input_schema": {"type": "object", "properties": proprieta, "required": list(proprieta),
                             "additionalProperties": False}}


STRUMENTI = [
    _strumento("cerca_veicoli",
               "Cerca veicoli (in stock, e se richiesto consegnati). Testo libero su marca, modello, versione, colore, "
               "telaio anche solo ultime cifre, targa, cliente, luogo, codice adesivo. Restituisce stato, luogo, date "
               "e, con più di 5 risultati, i conteggi per stato, modello e luogo (usali per le domande 'quanti').",
               {"testo": _S, "stato": {"type": "string", "enum": [""] + list(Veicolo.FASI)},
                "condizione": {"type": "string", "enum": ["", "nuovo", "usato", "importato"]},
                "tipologia": {"type": "string", "enum": ["", "vettura", "commerciale"]},
                "luogo": {"type": "string", "description": "Parte del nome o del comune del luogo; vuoto per tutti"},
                "entrati_dal": _DATA, "entrati_al": _DATA, "consegnati_dal": _DATA, "consegnati_al": _DATA,
                "includi_consegnati": _B}),
    _strumento("dettaglio_veicolo",
               "Tutto su un veicolo: dati, posizione, DDT, lavorazioni fatte, preparazione, danni, cliente, venditore, "
               "note interne, ultimi tocchi. Per id (da cerca_veicoli) o per telaio (anche solo le ultime cifre).",
               {"veicolo_id": _I, "telaio": _S}),
    _strumento("cerca_ddt",
               "Cerca DDT per numero, periodo di emissione, stato (predisposto = da ritirare, aperto = in viaggio, "
               "chiuso = arrivato), luogo di partenza o arrivo, testo (veicolo, telaio, conducente, causale).",
               {"numero": _I, "testo": _S, "dal": _DATA, "al": _DATA,
                "stato": {"type": "string", "enum": ["", "predisposto", "aperto", "chiuso"]}, "luogo": _S}),
    _strumento("lavorazioni",
               "Lavorazioni presso i partner (carrozzerie, officine, allestitori): in corso, in ritardo rispetto alla "
               "fine prevista, oppure finite in un periodo; con giorni lavorativi e medie per partner.",
               {"quali": {"type": "string", "enum": ["in_corso", "in_ritardo", "finite"]}, "partner": _S,
                "dal": _DATA, "al": _DATA}),
    _strumento("preparazioni_e_consegne",
               "Preparazioni alla consegna in corso (passo successivo, scadenza), veicoli pronti, consegne previste "
               "in un periodo, veicoli consegnati in un periodo.",
               {"quali": {"type": "string", "enum": ["preparazioni_in_corso", "pronte", "consegne_previste", "consegnate"]},
                "dal": _DATA, "al": _DATA}),
    _strumento("danni", "Danni segnalati sui veicoli: aperti, risolti o tutti, per periodo di segnalazione.",
               {"quali": {"type": "string", "enum": ["aperti", "risolti", "tutti"]}, "dal": _DATA, "al": _DATA}),
    _strumento("luoghi", "Sedi, piazzali, partner e altre destinazioni con quanti veicoli ci sono adesso e i posti.",
               {"tipo": _S}),
    _strumento("attivita_recenti",
               "Chi ha fatto cosa sui veicoli (tocchi dell'adesivo, partenze, arrivi, inserimenti in stock). "
               "Senza 'dal' guarda gli ultimi 7 giorni.",
               {"persona": _S, "dal": _DATA, "al": _DATA, "testo": _S}),
    _strumento("numeri_del_periodo",
               "Numeri di un periodo (di base il mese in corso): entrati in stock, consegnati, DDT, lavorazioni e "
               "preparazioni finite con i giorni medi, danni; più lo stock di oggi per stato.",
               {"dal": _DATA, "al": _DATA}),
]

# ---------------------------------------------------------------- azioni (BETA 23/12/2026)
# Richiesta di Enrico: "Chiedi a Getvingo" per svolgere qualsiasi attività. L'assistente NON scrive niente da solo:
# prepara la pagina giusta già sul veicolo (pulsante sotto la risposta) e la persona conferma lì, con le stesse regole,
# firme e posizione di sempre (un DDT non può partire senza firma né GPS). Solo nella Beta (ia.chat(azioni=True)).
AZIONI = {
    "sposta": "Sposta il veicolo con un DDT (Dove la porti?)",
    "predisponi_ritiro": "Predisponi un ritiro (DDT da ritirare, assegnato a una persona)",
    "segnala_danno": "Segnala un danno",
    "consegna": "Fissa o fai la consegna al cliente",
    "preparazione": "Preparazione alla consegna (passi, scadenza)",
    "modifica_dati": "Modifica i dati del veicolo",
    "trova": "Trova il veicolo nel piazzale (freccia e distanza)",
    "regolarizza": "Regolarizza uno spostamento senza DDT",
    "stampa_adesivo": "Stampa l'adesivo con QR del veicolo",
    "scheda": "Apri la scheda del veicolo",
    "nuovo_veicolo": "Metti in stock un veicolo nuovo (serve il telaio)",
    "ddt_multiplo": "DDT multiplo (più veicoli insieme)",
    "pagina": "Apri una pagina del portale",
}
PAGINE = {"home": ("main.home", "Home"), "stock": ("main.piazzale", "Veicoli in stock"),
          "lavorazioni": ("main.lavorazioni", "Lavorazioni"), "preparazioni": ("main.preparazione", "Preparazioni"),
          "ddt": ("main.archivio_ddt", "DDT"), "danni": ("main.danni", "Danni"), "consegne": ("main.consegne", "Consegne"),
          "statistiche": ("main.analisi", "Statistiche"), "gestione": ("admin.indice", "Gestione"),
          "profilo": ("main.profilo", "Il mio profilo")}


def prepara_azione(utente, azione="", veicolo_id=0, telaio="", pagina=""):
    from flask import url_for
    from . import funzioni, servizi
    if azione not in AZIONI:
        return {"errore": "azione sconosciuta"}
    def pronta(titolo, url, sotto=""):
        return {"azione_pronta": {"titolo": titolo, "url": url, "sotto": sotto}}
    if azione == "pagina":
        ep, nome = PAGINE.get(pagina, (None, None))
        if ep is None:
            return {"errore": "pagina sconosciuta", "pagine": list(PAGINE)}
        if pagina == "gestione" and utente.ruolo != "admin":
            return {"errore": "Gestione è solo per l'amministratore"}
        try:
            return pronta(f"Apri {nome}", url_for(ep))
        except Exception:  # noqa: BLE001 — pagina spenta per questo dealer
            return {"errore": f"{nome} non è disponibile"}
    if azione == "ddt_multiplo":
        if not funzioni.accesa("ddt_multiplo"):
            return {"errore": "il DDT multiplo non è nel pacchetto"}
        return pronta("Fai un DDT multiplo", url_for("main.ddt_multiplo"))
    if azione == "nuovo_veicolo":
        t = vin_mod.normalizza(telaio)
        return pronta("Metti in stock un veicolo nuovo", url_for("main.nuova_auto", vin=t or None),
                      f"telaio {t}" if t else "inquadra o scrivi il telaio")
    v = db.session.get(Veicolo, veicolo_id) if veicolo_id else None
    if v is None and telaio:
        t = vin_mod.normalizza(telaio)
        v = Veicolo.query.filter(Veicolo.vin.ilike(f"%{t}")).order_by(Veicolo.creato_at.desc()).first()
    if v is None or not servizi.puo_vedere_veicolo(v, utente):
        return {"errore": "Veicolo non trovato: cercalo prima con cerca_veicoli"}
    nome = f"{v.descrizione} …{v.vin[-8:]}"
    scheda = url_for("main.veicolo", veicolo_id=v.id)
    if azione == "scheda":
        return pronta(f"Apri {nome}", scheda)
    if v.stato == "consegnato":
        return {"errore": "il veicolo è già consegnato"}
    if azione == "sposta":
        if v.fuori_posto:
            return {"errore": "spostato senza DDT: prima va regolarizzato", "azione_possibile": "regolarizza"}
        if not (servizi.puo_emettere(v, utente) or servizi.puo_emettere_ultimo_ddt(v, utente)):
            return {"errore": "da qui non si può far partire questo veicolo (in viaggio, in preparazione o non sei del luogo da cui parte)"}
        return pronta(f"Sposta {nome}", url_for("main.sposta", veicolo_id=v.id), "scegli dove portarlo e firma")
    if azione == "predisponi_ritiro":
        if not utente.puo("predisporre"):
            return {"errore": "la tua mansione non predispone i ritiri"}
        return pronta(f"Predisponi il ritiro di {nome}", url_for("main.predisponi", veicolo_id=v.id))
    if azione == "segnala_danno":
        if not funzioni.accesa("danni"):
            return {"errore": "i danni non sono nel pacchetto"}
        return pronta(f"Segnala un danno su {nome}", url_for("main.nuovo_danno", veicolo_id=v.id))
    if azione == "consegna":
        if not funzioni.accesa("consegne"):
            return {"errore": "le consegne non sono nel pacchetto"}
        return pronta(f"Consegna di {nome}", scheda + "#consegna")
    if azione == "preparazione":
        if not funzioni.accesa("preparazione"):
            return {"errore": "le preparazioni non sono nel pacchetto"}
        return pronta(f"Preparazione di {nome}", scheda + "#preparazione")
    if azione == "modifica_dati":
        if not utente.puo("modificare_auto"):
            return {"errore": "la tua mansione non modifica i dati dei veicoli"}
        return pronta(f"Modifica i dati di {nome}", url_for("main.modifica_auto", veicolo_id=v.id))
    if azione == "trova":
        return pronta(f"Trova {nome}", url_for("main.trova", veicolo_id=v.id), "freccia e distanza dal telefono")
    if azione == "regolarizza":
        if not v.fuori_posto:
            return {"errore": "il veicolo non risulta spostato senza DDT"}
        return pronta(f"Regolarizza lo spostamento di {nome}", url_for("main.regolarizza", veicolo_id=v.id))
    if azione == "stampa_adesivo":
        return pronta(f"Stampa l'adesivo di {nome}", url_for("main.stampa_adesivi", veicolo=v.id), "PDF A4")
    return {"errore": "azione non disponibile"}


STRUMENTI_AZIONI = STRUMENTI + [
    _strumento("prepara_azione",
               "Prepara un'azione nel portale: sotto la risposta compare un pulsante che apre la pagina giusta, già sul "
               "veicolo; la persona conferma lì (firme e posizione come sempre). Non fa niente da solo. Azioni: "
               + "; ".join(f"{k} = {d}" for k, d in AZIONI.items())
               + ". Per le azioni su un veicolo passa veicolo_id (da cerca_veicoli) o il telaio; per 'pagina' scegli "
               "pagina tra " + ", ".join(PAGINE) + " (altrimenti stringa vuota).",
               {"azione": {"type": "string", "enum": list(AZIONI)}, "veicolo_id": _I, "telaio": _S, "pagina": _S}),
]


FUNZIONI = {"prepara_azione": prepara_azione, "cerca_veicoli": cerca_veicoli, "dettaglio_veicolo": dettaglio_veicolo, "cerca_ddt": cerca_ddt,
            "lavorazioni": lavorazioni, "preparazioni_e_consegne": preparazioni_e_consegne, "danni": danni,
            "luoghi": luoghi, "attivita_recenti": attivita_recenti, "numeri_del_periodo": numeri_del_periodo}


def esegui(nome, argomenti, utente):
    f = FUNZIONI.get(nome)
    if f is None:
        return {"errore": f"strumento sconosciuto {nome}"}
    try:
        return f(utente, **argomenti)
    except Exception as e:  # un errore di uno strumento non deve far cadere la risposta
        db.session.rollback()
        return {"errore": f"non riesco a leggere questi dati ({type(e).__name__})"}


def citati(esito):
    """Id dei veicoli e dei DDT presenti in un esito, per le carte sotto la risposta."""
    veicoli, ddt = [], []
    def visita(x):
        if isinstance(x, dict):
            vid = x.get("veicolo_id") or (x.get("id") if "telaio_ultime_8" in x else None)
            if vid and vid not in veicoli:
                veicoli.append(vid)
            if x.get("ddt_id") and x["ddt_id"] not in ddt:
                ddt.append(x["ddt_id"])
            for y in x.values():
                visita(y)
        elif isinstance(x, list):
            for y in x:
                visita(y)
    visita(esito)
    return veicoli, ddt

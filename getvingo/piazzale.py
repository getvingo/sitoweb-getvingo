"""Situazione di un piazzale (26/12/2026, richiesta dell'utente): i numeri della pagina che si apre dalla Home,
"Stock e piazzali". Conta solo i veicoli fermi in quel luogo adesso, come la riga della Home."""
from collections import Counter
from datetime import datetime, timedelta

from sqlalchemy import or_

from .models import Ddt, Movimento, Veicolo, adesso, db
from .statistiche import _conteggio

PERIODI = (7, 30, 90)  # giorni di ingressi e uscite che si possono scegliere
PER_GIORNO = 60  # righe mostrate al massimo per un giorno (un caricamento dal gestionale può averne centinaia)
VECCHIO = 90  # giorni in stock oltre i quali un veicolo va guardato
FASCE = ["meno di 30 giorni", "30–60 giorni", "60–90 giorni", "oltre 90 giorni"]


def giorni_in_stock(v, ora=None):
    return max(0, ((ora or adesso()) - v.creato_at).days) if v.creato_at else 0


def disponibile(v):
    """Da vendere: senza venditore, senza cliente, senza data di vendita né consegna fissata, e non già in preparazione o
    pronto per la consegna."""
    if v.fase in ("preparazione", "pronta"):
        return False
    return not (v.venditore_id or v.venduta_il or (v.cliente_nome or "").strip() or v.consegna_prevista_at)


def _movimenti(*filtri):
    return (Movimento.query.outerjoin(Ddt, Movimento.ddt_id == Ddt.id)
            .filter(or_(Ddt.id.is_(None), Ddt.annullato_at.is_(None)), *filtri))


def ingressi_uscite(sede, quanti=30):
    """26/12/2026, richiesta dell'utente: ingressi e uscite del piazzale giorno per giorno, ognuno col suo DDT.
    Ingressi = arrivi con DDT + veicoli entrati in stock qui (senza DDT); uscite = partenze con DDT + consegne al
    cliente dal piazzale (senza DDT). Un veicolo entrato in stock conta nel luogo del suo primo DDT, se è ripartito."""
    from .dashboard import GIORNI_BREVI
    oggi = adesso().date()
    primo = oggi - timedelta(days=quanti - 1)
    dal = datetime.combine(primo, datetime.min.time())
    voci = []

    def aggiungi(at, verso, v, dove, m=None):
        if v is not None:
            voci.append({"at": at, "verso": verso, "v": v, "dove": dove, "ddt": m.ddt if m else None,
                         "ora": "" if m is None and (at.hour, at.minute) == (0, 0) else at.strftime("%H:%M")})

    arrivato_a = db.func.coalesce(Movimento.arrivo_sede_id, Movimento.a_sede_id)
    for m in _movimenti(arrivato_a == sede.id, Movimento.stato == "chiuso", Movimento.arrivo_at >= dal):
        aggiungi(m.arrivo_at, "ingresso", m.veicolo, "da " + (m.da_sede.nome if m.da_sede else "luogo non indicato"), m)
    for m in _movimenti(Movimento.da_sede_id == sede.id, Movimento.stato != "predisposto", Movimento.partenza_at >= dal):
        dove = m.sede_arrivo_effettiva
        aggiungi(m.partenza_at, "uscita", m.veicolo, "verso " + (dove.nome if dove else "luogo non indicato"), m)
    nuovi = Veicolo.query.filter(Veicolo.creato_at >= dal, or_(Veicolo.attesa.is_(None), Veicolo.attesa == "")).all()
    partito_da = {}
    if nuovi:
        for vid, da in (db.session.query(Movimento.veicolo_id, Movimento.da_sede_id)
                        .join(Veicolo, Veicolo.id == Movimento.veicolo_id)
                        .filter(Veicolo.creato_at >= dal, Movimento.da_sede_id.isnot(None))
                        .order_by(Movimento.id)):
            partito_da.setdefault(vid, da)
    for v in nuovi:
        if partito_da.get(v.id, v.sede_id) == sede.id:
            aggiungi(v.creato_at, "ingresso", v, "entrato in stock")
    for v in Veicolo.query.filter(Veicolo.stato == "consegnato", Veicolo.sede_id == sede.id, Veicolo.consegnato_at >= dal):
        aggiungi(v.consegnato_at, "uscita", v, f"passato a {v.trasferita_a}" if v.trasferita_a else "consegnato al cliente")

    per_giorno = {}
    for x in voci:
        per_giorno.setdefault(x["at"].date(), []).append(x)
    giorni = []
    for k in range(quanti):
        d = primo + timedelta(days=k)
        qui = sorted(per_giorno.get(d, []), key=lambda x: x["at"], reverse=True)
        dentro = sum(1 for x in qui if x["verso"] == "ingresso")
        giorni.append({"data": d, "nome": GIORNI_BREVI[d.weekday()], "oggi": d == oggi, "festivo": d.weekday() >= 5,
                       "ingressi": dentro, "uscite": len(qui) - dentro, "voci": qui[:PER_GIORNO],
                       "altre": max(0, len(qui) - PER_GIORNO)})
    massimo = max([max(d["ingressi"], d["uscite"]) for d in giorni] or [0])
    for d in giorni:
        d["alto_in"] = round(100 * d["ingressi"] / massimo) if massimo else 0
        d["alto_out"] = round(100 * d["uscite"] / massimo) if massimo else 0
    ingressi, uscite = sum(d["ingressi"] for d in giorni), sum(d["uscite"] for d in giorni)
    return {"giorni": giorni, "massimo": massimo, "ingressi": ingressi, "uscite": uscite, "saldo": ingressi - uscite,
            "quanti": quanti, "ddt": len({x["ddt"].id for x in voci if x["ddt"] is not None})}


def situazione(sede):
    from .routes import _carica_insieme, _dati_mappa
    ora = adesso()
    qui = (Veicolo.query.filter(Veicolo.in_stock, Veicolo.stato == "in_sede", Veicolo.sede_id == sede.id)
           .options(*_carica_insieme()).order_by(Veicolo.marca, Veicolo.modello, Veicolo.id).all())
    righe = [{"v": v, "giorni": giorni_in_stock(v, ora), "disponibile": disponibile(v)} for v in qui]
    giorni = [r["giorni"] for r in righe]
    fasce = Counter(FASCE[0 if n < 30 else 1 if n < 60 else 2 if n < 90 else 3] for n in giorni)

    in_arrivo = (_movimenti(Movimento.a_sede_id == sede.id, Movimento.stato.in_(("aperto", "predisposto")))
                 .order_by(Movimento.partenza_at.desc()).all())
    in_partenza = _movimenti(Movimento.da_sede_id == sede.id, Movimento.stato == "predisposto").order_by(
        Movimento.ritiro_entro_at).all()
    attesi = Veicolo.query.filter(Veicolo.stato != "consegnato", Veicolo.attesa == "arrivo", Veicolo.sede_id == sede.id).all()
    giorni_attesi = [v.arrivo_previsto_il for v in attesi if v.arrivo_previsto_il]
    # sulla mappa solo chi ha la sua posizione: gli altri finirebbero tutti sullo stesso punto
    con_posizione = [v for v in qui if v.lat is not None and not v.fuori_posto]

    condizioni = Counter("Km 0" if v.condizione == "nuovo" and v.km0 else
                         {"nuovo": "Nuovi", "usato": "Usati", "importato": "Importati"}.get(v.condizione, "Da indicare")
                         for v in qui)
    n, posti = len(qui), sede.posti
    return {
        "righe": righe, "n": n, "posti": posti, "liberi": posti - n if posti else None,
        "pct": round(100 * n / posti) if posti else None,
        "disponibili": sum(1 for r in righe if r["disponibile"]),
        "media": round(sum(giorni) / n) if n else 0, "vecchi": sum(1 for x in giorni if x >= VECCHIO),
        "in_arrivo": in_arrivo, "in_partenza": in_partenza, "costruttore": len(attesi),
        "primo_arrivo": min(giorni_attesi) if giorni_attesi else None,
        "stato": _conteggio(Counter(Veicolo.FASI[v.fase] for v in qui)),
        "eta": _conteggio(fasce, FASCE),
        # 26/12/2026, richiesta dell'utente: sempre tutte e quattro, anche a zero (gli importati non si vedevano)
        "condizione": _conteggio(condizioni, ["Nuovi", "Km 0", "Usati", "Importati"]
                                 + (["Da indicare"] if condizioni["Da indicare"] else [])),
        "tipologia": _conteggio(Counter("Commerciali" if v.tipologia == "commerciale" else "Vetture" for v in qui)),
        "marca": _conteggio(Counter(v.marca or "Marca non indicata" for v in qui))[:6],
        "alimentazione": _conteggio(Counter(v.alimentazione or "Da indicare" for v in qui)),
        "mappa": _dati_mappa(con_posizione)[0] if con_posizione else [], "senza_posizione": n - len(con_posizione),
        "fasi": Counter(v.fase for v in con_posizione),
        "danni": [v for v in qui if v.danni_aperti],
        "senza_ddt": [v for v in qui if v.fuori_posto],
        "da_aggiornare": [v for v in qui if v.posizione_da_aggiornare],
        "senza_etichetta": sum(1 for v in qui if not v.etichetta_abbinata),
    }

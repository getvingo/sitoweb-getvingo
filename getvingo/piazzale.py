"""Situazione di un piazzale (26/12/2026, richiesta dell'utente): i numeri della pagina che si apre dalla Home,
"Stock e piazzali". Conta solo i veicoli fermi in quel luogo adesso, come la riga della Home."""
from collections import Counter
from datetime import timedelta

from sqlalchemy import or_

from .models import Ddt, Movimento, Veicolo, adesso, db
from .statistiche import _conteggio

GIORNI = 30  # arrivi, partenze e consegne degli ultimi giorni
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


def situazione(sede):
    from .routes import _carica_insieme
    ora = adesso()
    dal = ora - timedelta(days=GIORNI)
    qui = (Veicolo.query.filter(Veicolo.in_stock, Veicolo.stato == "in_sede", Veicolo.sede_id == sede.id)
           .options(*_carica_insieme()).order_by(Veicolo.marca, Veicolo.modello, Veicolo.id).all())
    righe = [{"v": v, "giorni": giorni_in_stock(v, ora), "disponibile": disponibile(v)} for v in qui]
    giorni = [r["giorni"] for r in righe]
    fasce = Counter(FASCE[0 if n < 30 else 1 if n < 60 else 2 if n < 90 else 3] for n in giorni)

    in_arrivo = (_movimenti(Movimento.a_sede_id == sede.id, Movimento.stato.in_(("aperto", "predisposto")))
                 .order_by(Movimento.partenza_at.desc()).all())
    in_partenza = _movimenti(Movimento.da_sede_id == sede.id, Movimento.stato == "predisposto").order_by(
        Movimento.ritiro_entro_at).all()
    costruttore = Veicolo.query.filter(Veicolo.stato != "consegnato", Veicolo.attesa == "arrivo",
                                       Veicolo.sede_id == sede.id).count()
    arrivato_a = db.func.coalesce(Movimento.arrivo_sede_id, Movimento.a_sede_id)

    n, posti = len(qui), sede.posti
    return {
        "righe": righe, "n": n, "posti": posti, "liberi": posti - n if posti else None,
        "pct": round(100 * n / posti) if posti else None,
        "disponibili": sum(1 for r in righe if r["disponibile"]),
        "media": round(sum(giorni) / n) if n else 0, "vecchi": sum(1 for x in giorni if x >= VECCHIO),
        "in_arrivo": in_arrivo, "in_partenza": in_partenza, "costruttore": costruttore,
        "stato": _conteggio(Counter(Veicolo.FASI[v.fase] for v in qui)),
        "eta": _conteggio(fasce, FASCE),
        "condizione": _conteggio(Counter(
            "Km 0" if v.condizione == "nuovo" and v.km0 else Veicolo.CONDIZIONI.get(v.condizione or "", "Da indicare")
            for v in qui)),
        "tipologia": _conteggio(Counter("Commerciali" if v.tipologia == "commerciale" else "Vetture" for v in qui)),
        "marca": _conteggio(Counter(v.marca or "Marca non indicata" for v in qui))[:8],
        "alimentazione": _conteggio(Counter(v.alimentazione or "Da indicare" for v in qui)),
        "arrivati": _movimenti(arrivato_a == sede.id, Movimento.stato == "chiuso", Movimento.arrivo_at >= dal).count(),
        "partiti": _movimenti(Movimento.da_sede_id == sede.id, Movimento.stato != "predisposto",
                              Movimento.partenza_at >= dal).count(),
        "consegnati": Veicolo.query.filter(Veicolo.stato == "consegnato", Veicolo.sede_id == sede.id,
                                           Veicolo.consegnato_at >= dal).count(),
        "danni": [v for v in qui if v.danni_aperti],
        "senza_ddt": [v for v in qui if v.fuori_posto],
        "da_aggiornare": [v for v in qui if v.posizione_da_aggiornare],
        "senza_etichetta": sum(1 for v in qui if not v.etichetta_abbinata),
    }

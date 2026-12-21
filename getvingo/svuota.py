"""Svuota una concessionaria per ripartire con un test (22/11/2026, richiesta dell'utente): toglie auto, DDT
(con revisioni e registro dell'archivio), adesivi NFC e tutto ciò che è legato alle auto (movimenti, storico,
azioni, danni con foto, preparazioni, solleciti). Restano utenti, sedi, fornitori, vettori, dati aziendali,
catalogo e giorni chiusi. Dopo, i DDT ripartono dal n. 1 e gli adesivi da SIGLA-0001.
Prima di cancellare salva una copia di tutte le righe tolte in un file JSON.
Comando: flask svuota-stock --org <id> [--conferma]"""
import json
from datetime import date, datetime

from sqlalchemy import inspect, text

from .models import (Azione, Danno, DannoFoto, Ddt, DdtArchivio, DdtRevisione, Evento, Movimento, Organizzazione,
                     Preparazione, PreparazioneFase, Sollecito, Tag, Veicolo, db)

# 18/12/2026 sera: le nuove idee sono state tolte dal codice ma le loro tabelle restano nel database (senza modello)
# finché non si tolgono a parte. Le loro righe rimandano a veicoli, persone e sedi: se ce ne sono, si cancellano prima
# del resto, altrimenti su Postgres lo svuotamento si fermerebbe sulle chiavi esterne. Nomi fissi, mai dall'esterno.
TABELLE_ORFANE = ("lettura_cornice", "cornice_vin", "verbale_consegna", "inventario", "ingresso_ddt", "riepilogo_giornata")

# ordine di cancellazione: prima chi rimanda agli altri
ORDINE = (DannoFoto, Danno, PreparazioneFase, Preparazione, Azione, Evento, Sollecito, DdtRevisione, DdtArchivio,
          Ddt, Movimento, Tag, Veicolo)
TUTTE = {"tutte_le_organizzazioni": True}


def _righe(modello, org_id):
    return modello.query.filter(modello.org_id == org_id).execution_options(**TUTTE)


def _orfane_presenti():
    tabelle = set(inspect(db.session.connection()).get_table_names())
    return [t for t in TABELLE_ORFANE if t in tabelle]


def _righe_orfane(tabella, org_id):
    return [dict(r._mapping) for r in db.session.execute(text(f"SELECT * FROM {tabella} WHERE org_id = :org"), {"org": org_id})]


def togli_orfane_di(tabella, id_):
    """18/12/2026 sera: prima di eliminare UN veicolo, una persona o un luogo toglie le righe delle tabelle rimaste
    delle idee che rimandano a lui (e prima ancora quelle che rimandano a queste), seguendo le chiavi esterne vere del
    database. Senza, su Postgres l'eliminazione si fermerebbe. Ritorna quante righe ha tolto."""
    presenti = _orfane_presenti()
    if not presenti:
        return 0
    ins = inspect(db.session.connection())
    tolte = 0
    for t in presenti:
        for fk in ins.get_foreign_keys(t):
            if fk.get("referred_table") != tabella or len(fk.get("constrained_columns") or []) != 1:
                continue
            col = fk["constrained_columns"][0]  # nome dal database, non dall'esterno
            for (rid,) in db.session.execute(text(f"SELECT id FROM {t} WHERE {col} = :v"), {"v": id_}).all():
                tolte += togli_orfane_di(t, rid)
            tolte += db.session.execute(text(f"DELETE FROM {t} WHERE {col} = :v"), {"v": id_}).rowcount or 0
    return tolte


def conta(org_id):
    return {m.__tablename__: _righe(m, org_id).count() for m in ORDINE}


def _valore(x):
    return x.isoformat() if isinstance(x, (datetime, date)) else x


def esporta(org_id, percorso):
    """Copia di sicurezza: ogni riga che verrà tolta, colonna per colonna."""
    copia = {"organizzazione": org_id, "fatta_il": datetime.now().isoformat(), "tabelle": {}}
    for m in ORDINE:
        colonne = [c.key for c in inspect(m).mapper.column_attrs]
        copia["tabelle"][m.__tablename__] = [{k: _valore(getattr(r, k)) for k in colonne} for r in _righe(m, org_id)]
    for t in _orfane_presenti():
        copia["tabelle"][t] = [{k: _valore(x) for k, x in r.items()} for r in _righe_orfane(t, org_id)]
    with open(percorso, "w", encoding="utf-8") as f:
        json.dump(copia, f, ensure_ascii=False)
    return percorso


def svuota(org_id):
    """Cancella tutto in una sola transazione (o tutto o niente)."""
    if db.session.get(Organizzazione, org_id) is None:
        raise ValueError(f"Nessuna organizzazione n. {org_id}")
    # movimento ↔ DDT si rimandano a vicenda: prima si stacca il DDT dal movimento
    _righe(Movimento, org_id).update({Movimento.ddt_id: None}, synchronize_session=False)
    tolte = {}
    for t in _orfane_presenti():
        n = db.session.execute(text(f"DELETE FROM {t} WHERE org_id = :org"), {"org": org_id}).rowcount
        if n:
            tolte[t] = n
    for m in ORDINE:
        tolte[m.__tablename__] = _righe(m, org_id).delete(synchronize_session=False)
    # 22/11/2026: anche partner, vettore e luoghi "(prova)" delle vetture di prova (prova.carica)
    from . import prova
    db.session.expire_all()
    tolte["prova"] = prova.togli_luoghi_e_persone_di_prova(org_id)
    db.session.commit()
    return tolte

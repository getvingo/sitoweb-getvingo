"""Console Getvingo (02/12/2026): i conti del gestore della piattaforma.

Solo numeri per concessionaria (scelta dell'utente: niente dettaglio per persona). Ogni lettura dei dati dei
clienti passa da `_tutte`, che toglie il filtro automatico per organizzazione: si usa SOLO qui e nelle pagine
della console, mai per mostrare dati di un cliente a un altro.
"""
import json
import logging
import os
from collections import defaultdict, deque
from datetime import date, timedelta

from flask import current_app, g
from sqlalchemy import extract, func

from .models import (AzioneGestore, Azienda, Danno, Ddt, DdtArchivio, Evento, Movimento, Organizzazione, Pagamento,
                     Preparazione, Prospect, RichiestaAccesso, Sede, Tag, Utente, Veicolo, Vettore, adesso, db)

# ---------------------------------------------------------------- ipotesi delle analisi (modificabili)
IPOTESI_BASE = {
    "minuti_ddt": 12,       # tempo per compilare a mano un DDT (carta o gestionale)
    "minuti_ricerca": 6,    # tempo medio per trovare un'auto in piazzale senza Getvingo (ogni tocco = una ricerca evitata)
    "costo_ora": 30,        # costo orario di una persona (€)
}
ETICHETTE_IPOTESI = {
    "minuti_ddt": "Minuti per compilare un DDT a mano",
    "minuti_ricerca": "Minuti per trovare un'auto senza Getvingo",
    "costo_ora": "Costo di un'ora di lavoro (€)",
}


def _tutte(q):
    return q.execution_options(tutte_le_organizzazioni=True)


def piattaforma_org():
    """L'organizzazione interna di Getvingo (account della console). Creata al primo bisogno."""
    org = _tutte(Organizzazione.query.filter_by(piattaforma=True)).first()
    if org is None:
        org = Organizzazione(nome="Getvingo (console)", piattaforma=True, attiva=True)
        db.session.add(org)
        db.session.flush()
    return org


def ipotesi():
    org = _tutte(Organizzazione.query.filter_by(piattaforma=True)).first()
    try:
        salvate = json.loads(org.impostazioni or "{}") if org else {}
    except ValueError:
        salvate = {}
    return {k: salvate.get(k, v) for k, v in IPOTESI_BASE.items()}


def salva_ipotesi(valori):
    org = piattaforma_org()
    dati = {k: max(0, float(valori.get(k, v))) for k, v in IPOTESI_BASE.items()}
    org.impostazioni = json.dumps(dati)


def clienti(tutti=True):
    q = Organizzazione.query.filter(Organizzazione.piattaforma.isnot(True))
    if not tutti:
        q = q.filter(Organizzazione.attiva.is_(True))
    return _tutte(q.order_by(Organizzazione.nome)).all()


def registra(cosa, cliente_id=None):
    """Registro delle azioni del gestore (chi, quando, su chi, cosa)."""
    utente = g.get("utente")
    db.session.add(AzioneGestore(gestore=(utente.email if utente else ""), cliente_id=cliente_id, cosa=cosa[:300]))


# ---------------------------------------------------------------- conteggi per organizzazione (una query ciascuno)

def _per_org(colonna_org, *filtri):
    q = db.session.query(colonna_org, func.count()).filter(*filtri).group_by(colonna_org)
    return dict(_tutte(q).all())


def numeri():
    """Tutti i numeri della console in un colpo: {org_id: {...}}."""
    oggi = adesso()
    d30, d60, d90 = oggi - timedelta(days=30), oggi - timedelta(days=60), oggi - timedelta(days=90)
    attivi = (Utente.attivo.is_(True), Utente.supporto.isnot(True), Utente.eliminato.isnot(True))
    dati = {
        "utenti": _per_org(Utente.org_id, *attivi),
        "utenti_30": _per_org(Utente.org_id, *attivi, Utente.ultimo_accesso_at >= d30),
        "partner": _per_org(Utente.org_id, *attivi, Utente.ruolo == "fornitore"),
        "auto": _per_org(Veicolo.org_id, Veicolo.stato != "consegnato"),
        "auto_30": _per_org(Veicolo.org_id, Veicolo.creato_at >= d30),
        "ddt": _per_org(Ddt.org_id),
        "ddt_30": _per_org(Ddt.org_id, Ddt.emesso_at >= d30),
        "ddt_prec": _per_org(Ddt.org_id, Ddt.emesso_at >= d60, Ddt.emesso_at < d30),
        "tocchi_30": _per_org(Evento.org_id, Evento.at >= d30),
        "prep_30": _per_org(Preparazione.org_id, Preparazione.creata_at >= d30),
        "danni_30": _per_org(Danno.org_id, Danno.segnalato_at >= d30),
        "km_30": dict(_tutte(db.session.query(Movimento.org_id, func.coalesce(func.sum(Movimento.stima_viaggio_km), 0))
                             .filter(Movimento.partenza_at >= d30).group_by(Movimento.org_id)).all()),
        "ultimo": dict(_tutte(db.session.query(Utente.org_id, func.max(Utente.ultimo_accesso_at))
                              .filter(Utente.supporto.isnot(True)).group_by(Utente.org_id)).all()),
    }
    out = defaultdict(dict)
    for chiave, valori in dati.items():
        for org_id, n in valori.items():
            out[org_id][chiave] = n
    return out


def pagamenti_aperti():
    """{org_id: (n scaduti, importo scaduto in centesimi)}."""
    oggi = adesso().date()
    out = defaultdict(lambda: [0, 0])
    for p in Pagamento.query.filter(Pagamento.pagato_il.is_(None), Pagamento.scadenza < oggi):
        out[p.cliente_id][0] += 1
        out[p.cliente_id][1] += p.importo_cent
    return out


# ---------------------------------------------------------------- avvio del nuovo cliente

PASSI_AVVIO = [
    ("azienda", "Dati aziendali completi", "P. IVA e indirizzo della sede legale"),
    ("sedi", "Sedi e piazzali", "Almeno un piazzale oltre alla sede legale"),
    ("utenti", "Persone invitate", "Almeno un altro account oltre all'amministratore"),
    ("vettore", "Vettore pronto", "Timbro e sigla del vettore della concessionaria"),
    ("adesivi", "Adesivi NFC", "Almeno un adesivo registrato"),
    ("auto", "Prima auto in stock", "Un'auto abbinata al suo adesivo"),
    ("ddt", "Primo DDT", "Il primo spostamento con documento"),
    ("arrivo", "Primo arrivo chiuso", "Un DDT arrivato a destinazione e firmato"),
]


def avvio(org_ids=None):
    """{org_id: {passo: fatto}} per tutti i clienti (poche query raggruppate)."""
    az = {a.org_id: a for a in _tutte(Azienda.query)}
    sedi = _per_org(Sede.org_id, Sede.tipo == "propria", Sede.sede_legale.isnot(True))
    utenti = _per_org(Utente.org_id, Utente.supporto.isnot(True), Utente.eliminato.isnot(True))
    vettori = _per_org(Vettore.org_id, Vettore.proprio.is_(True), Vettore.firma.isnot(None))
    tag = _per_org(Tag.org_id)
    auto = _per_org(Veicolo.org_id)
    ddt = _per_org(Ddt.org_id)
    arrivi = _per_org(Movimento.org_id, Movimento.arrivo_at.isnot(None), Movimento.ddt_id.isnot(None))
    out = {}
    for o in clienti():
        if org_ids and o.id not in org_ids:
            continue
        a = az.get(o.id)
        out[o.id] = {
            "azienda": bool(a and a.piva and a.indirizzo),
            "sedi": sedi.get(o.id, 0) > 0, "utenti": utenti.get(o.id, 0) > 1, "vettore": vettori.get(o.id, 0) > 0,
            "adesivi": tag.get(o.id, 0) > 0, "auto": auto.get(o.id, 0) > 0, "ddt": ddt.get(o.id, 0) > 0,
            "arrivo": arrivi.get(o.id, 0) > 0,
        }
    return out


def percento_avvio(passi):
    return round(100 * sum(passi.values()) / len(PASSI_AVVIO)) if passi else 0


# ---------------------------------------------------------------- salute del cliente

def salute(org, n, passi, insoluti):
    """(punteggio 0–100, etichetta, classe, motivi) — si accende quando un cliente smette di usare il portale."""
    punti, motivi = 100, []
    oggi = adesso()
    ultimo = n.get("ultimo")
    eta = (oggi.date() - (org.creata_at.date() if org.creata_at else oggi.date())).days
    if not org.attiva:
        return 0, "Sospesa", "grigio", ["Accesso sospeso"]
    if ultimo is None:
        punti -= 40
        motivi.append("Nessuno è mai entrato")
    else:
        giorni = (oggi - ultimo).days
        if giorni > 14:
            punti -= 40
            motivi.append(f"Nessun accesso da {giorni} giorni")
        elif giorni > 7:
            punti -= 20
            motivi.append(f"Ultimo accesso {giorni} giorni fa")
    ddt30, prec = n.get("ddt_30", 0), n.get("ddt_prec", 0)
    if eta > 30 and ddt30 == 0:
        punti -= 25
        motivi.append("Nessun DDT negli ultimi 30 giorni")
    elif prec >= 5 and ddt30 < prec * .5:
        punti -= 20
        motivi.append(f"DDT in calo: {ddt30} contro {prec} del mese prima")
    if insoluti and insoluti[0]:
        punti -= 25
        motivi.append(f"{insoluti[0]} pagament{'o' if insoluti[0] == 1 else 'i'} scadut{'o' if insoluti[0] == 1 else 'i'}")
    if eta > 14 and percento_avvio(passi) < 100:
        punti -= 10
        motivi.append(f"Avvio al {percento_avvio(passi)}%")
    if org.prova_fino and 0 <= (org.prova_fino - oggi.date()).days <= 7:
        motivi.append(f"Prova in scadenza il {org.prova_fino:%d/%m}")
    if org.limite_auto and n.get("auto", 0) > org.limite_auto:
        motivi.append(f"Oltre il limite: {n.get('auto', 0)} auto su {org.limite_auto}")
    if org.limite_utenti and n.get("utenti", 0) > org.limite_utenti:
        motivi.append(f"Oltre il limite: {n.get('utenti', 0)} account su {org.limite_utenti}")
    punti = max(0, punti)
    if punti >= 75:
        return punti, "Buona", "verde", motivi
    if punti >= 50:
        return punti, "Da seguire", "arancio", motivi
    return punti, "A rischio", "rosso", motivi


def stato_cliente(org):
    oggi = adesso().date()
    if not org.attiva:
        return "sospesa", "Sospesa"
    if org.prova_fino and org.prova_fino >= oggi:
        return "prova", "In prova"
    return "attiva", "Attiva"


# ---------------------------------------------------------------- risparmio stimato

def risparmio(ddt, tocchi, ip=None):
    """Ore e euro risparmiati (stima, con le ipotesi modificabili della console)."""
    ip = ip or ipotesi()
    minuti = ddt * ip["minuti_ddt"] + tocchi * ip["minuti_ricerca"]
    ore = minuti / 60
    return {"ore": round(ore, 1), "euro": round(ore * ip["costo_ora"])}


# ---------------------------------------------------------------- serie mensili

def ultimi_mesi(n=12):
    oggi = adesso().date().replace(day=1)
    mesi = []
    for i in range(n - 1, -1, -1):
        a, m = oggi.year, oggi.month - i
        while m <= 0:
            m += 12
            a -= 1
        mesi.append((a, m))
    return mesi


def _serie(colonna_data, colonna_org=None, org_id=None, *filtri):
    mesi = ultimi_mesi()
    inizio = date(*mesi[0], 1)
    q = db.session.query(extract("year", colonna_data), extract("month", colonna_data), func.count()) \
        .filter(colonna_data >= inizio, *filtri)
    if org_id is not None:
        q = q.filter(colonna_org == org_id)
    q = q.group_by(extract("year", colonna_data), extract("month", colonna_data))
    conta = {(int(a), int(m)): c for a, m, c in _tutte(q).all()}
    return [conta.get(k, 0) for k in mesi]


NOMI_MESI = ["gen", "feb", "mar", "apr", "mag", "giu", "lug", "ago", "set", "ott", "nov", "dic"]


def etichette_mesi():
    return [f"{NOMI_MESI[m - 1]} {str(a)[2:]}" for a, m in ultimi_mesi()]


def serie_cliente(org_id):
    return {"DDT emessi": _serie(Ddt.emesso_at, Ddt.org_id, org_id),
            "Auto entrate": _serie(Veicolo.creato_at, Veicolo.org_id, org_id),
            "Tocchi NFC": _serie(Evento.at, Evento.org_id, org_id)}


def serie_totali():
    piatt = [o.id for o in _tutte(Organizzazione.query.filter_by(piattaforma=True))]
    escl = (Ddt.org_id.notin_(piatt),) if piatt else ()
    return {"DDT emessi": _serie(Ddt.emesso_at, None, None, *escl),
            "Auto entrate": _serie(Veicolo.creato_at),
            "Nuovi clienti": _serie(Organizzazione.creata_at, None, None, Organizzazione.piattaforma.isnot(True))}


def incassi_mensili():
    mesi = ultimi_mesi()
    out = {k: 0 for k in mesi}
    for p in Pagamento.query.filter(Pagamento.pagato_il.isnot(None), Pagamento.pagato_il >= date(*mesi[0], 1)):
        k = (p.pagato_il.year, p.pagato_il.month)
        if k in out:
            out[k] += p.importo_cent
    return [out[k] for k in mesi]


# ---------------------------------------------------------------- incassi e rate

def crea_rate(anno, mese):
    """Una rata del canone per ogni cliente attivo con un canone, se non c'è già. Ritorna quante create."""
    periodo = f"{anno}-{mese:02d}"
    gia = {p.cliente_id for p in Pagamento.query.filter_by(periodo=periodo)}
    oggi = adesso().date()
    n = 0
    for o in clienti(tutti=False):
        if o.id in gia or not o.canone_netto_cent:
            continue
        if o.prova_fino and o.prova_fino >= date(anno, mese, 1):
            continue  # ancora in prova quel mese
        scad = date(anno, mese, 1) + timedelta(days=29)
        db.session.add(Pagamento(cliente_id=o.id, periodo=periodo, descrizione=f"Canone {NOMI_MESI[mese - 1]} {anno}",
                                 importo_cent=o.canone_netto_cent, scadenza=max(scad, oggi) if scad < oggi else scad))
        n += 1
    return n


# ---------------------------------------------------------------- previsioni

def previsioni(mesi=12):
    """Canone mensile atteso nei prossimi mesi: clienti di oggi + nuovi clienti pesati per la fase della trattativa.
    È una stima: ogni trattativa entra dal mese del "prossimo passo" (o dal prossimo) col suo canone × probabilità."""
    base = sum(o.canone_netto_cent for o in clienti(tutti=False))
    oggi = adesso().date().replace(day=1)
    righe = []
    aperti = Prospect.query.filter(Prospect.fase.notin_(("vinta", "persa"))).all()
    for i in range(1, mesi + 1):
        a, m = oggi.year + (oggi.month - 1 + i) // 12, (oggi.month - 1 + i) % 12 + 1
        primo = date(a, m, 1)
        pesato = sum((p.valore_cent or 0) * Prospect.PROBABILITA.get(p.fase, 0) / 100 for p in aperti
                     if (p.prossimo_il or oggi) < primo)
        righe.append({"mese": f"{NOMI_MESI[m - 1]} {str(a)[2:]}", "base": base, "nuovi": round(pesato),
                      "totale": round(base + pesato)})
    return righe


# ---------------------------------------------------------------- stato del sistema

class _Errori(logging.Handler):
    """Ultimi 50 errori del portale in memoria (si azzerano al riavvio)."""
    def __init__(self):
        super().__init__(level=logging.ERROR)
        self.righe = deque(maxlen=50)

    def emit(self, record):
        try:
            self.righe.append((adesso(), record.getMessage()[:400]))
        except Exception:  # noqa: BLE001 — il registro degli errori non deve mai rompere il portale
            pass


ERRORI = _Errori()
AVVIO = adesso()


def init_app(app):
    app.logger.addHandler(ERRORI)
    logging.getLogger("werkzeug").addHandler(ERRORI)


def stato_sistema():
    from . import posta
    cfg = current_app.config
    oggi = adesso()
    ddt_senza = _tutte(db.session.query(func.count(Ddt.id)).outerjoin(DdtArchivio, DdtArchivio.ddt_id == Ddt.id)
                       .filter(DdtArchivio.id.is_(None), Ddt.emesso_at < oggi - timedelta(hours=2))).scalar()
    backup_dir = os.path.join(current_app.instance_path, "backup")
    ultimo_backup = None
    if os.path.isdir(backup_dir):
        zips = sorted(f for f in os.listdir(backup_dir) if f.endswith(".zip"))
        if zips:
            ultimo_backup = zips[-1]
    controlli = [
        ("Database", True, cfg.get("SQLALCHEMY_DATABASE_URI", "").split(":")[0].replace("+psycopg", "")),
        ("Archivio PDF dei DDT", ddt_senza == 0,
         "S3/R2" if cfg.get("ARCHIVIO_S3_BUCKET") else "cartella locale",
         f"{ddt_senza} DDT senza copia in archivio (recupero orario con flask archivia-ddt)" if ddt_senza else ""),
        ("Email (server di posta)", posta.configurata(), "attiva" if posta.configurata() else "non configurata",
         "" if posta.configurata() else "inviti e password si mandano col link da copiare"),
        ("Assistente IA", bool(os.environ.get("ANTHROPIC_API_KEY")), "chiave presente" if os.environ.get("ANTHROPIC_API_KEY") else "manca ANTHROPIC_API_KEY"),
        ("Mappe Google", bool(cfg.get("GOOGLE_MAPS_KEY")), "chiave presente" if cfg.get("GOOGLE_MAPS_KEY") else "mappe Esri gratuite"),
        ("Backup giornaliero", ultimo_backup is not None, ultimo_backup or "nessun backup in questa cartella",
         "" if ultimo_backup else "su Render il database Postgres ha i suoi backup"),
    ]
    return {"controlli": controlli, "errori": list(reversed(ERRORI.righe)), "avvio": AVVIO,
            "versione": (os.environ.get("RENDER_GIT_COMMIT") or "")[:7] or "locale",
            "richieste_attesa": RichiestaAccesso.query.filter_by(stato="attesa").count()}

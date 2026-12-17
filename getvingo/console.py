"""Console Getvingo (02/12/2026): i conti del gestore della piattaforma.

Solo numeri per concessionaria (scelta dell'utente: niente dettaglio per persona). Ogni lettura dei dati dei
clienti passa da `_tutte`, che toglie il filtro automatico per organizzazione: si usa SOLO qui e nelle pagine
della console, mai per mostrare dati di un cliente a un altro.
"""
import json
import logging
import os
from collections import defaultdict, deque
from datetime import date, datetime, timedelta

from flask import current_app, g
from sqlalchemy import extract, func, true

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


# ---------------------------------------------------------------- team Getvingo (03/12/2026 sera)
# Richiesta dell'utente: utenze secondarie per i collaboratori, che entrano nella console e fanno il lavoro loro.
# Ogni mansione apre alcune aree; il titolare (le email di GETVINGO_GESTORI e gli account senza mansione creati
# prima) vede tutto ed è l'unico che gestisce il team.
MANSIONI_CONSOLE = {
    "titolare": ("Titolare", "Tutto, compreso il team Getvingo",
                 ("dealer", "incassi", "analisi", "acquisizione", "pacchetti", "demo", "comunicazioni", "impostazioni", "team")),
    "commerciale": ("Commerciale", "Trattative, proposte, demo per i clienti e pacchetti; vede i dealer e le analisi",
                    ("dealer", "analisi", "acquisizione", "pacchetti", "demo")),
    "assistenza": ("Assistenza", "Dealer e loro account, assistenza a distanza, comunicazioni, demo",
                   ("dealer", "comunicazioni", "demo")),
    "amministrazione": ("Amministrazione", "Incassi, rate, fatture e prezzi; vede dealer e analisi",
                        ("dealer", "incassi", "analisi", "pacchetti")),
    "lettura": ("Sola lettura", "Vede tutto tranne il team, senza modificare nulla",
                ("dealer", "incassi", "analisi", "acquisizione", "pacchetti", "demo", "comunicazioni", "impostazioni")),
}

# pagina della console → area (le altre, come Panoramica, Profilo e Sicurezza, sono di tutti)
AREE_PAGINE = {
    "dealer": ("clienti", "cliente", "cliente_dati", "nuova", "cambia_stato", "rimanda_invito", "utente_attivo",
               "funzioni_pagina", "funzioni_salva", "mansioni_salva", "richiesta_accesso", "richiesta_annulla", "nota",
               "entra", "mappa", "segna_prova", "tipologie", "tipologia_globale", "cliente_formazione", "utente_voce"),
    "incassi": ("incassi", "incassi_csv", "stock_fee_csv", "pagamento_nuovo", "pagamento_aggiorna", "prezzo_salva", "fattura_carica",
                "fattura_scarica", "fattura_elimina", "cliente_fatturazione", "cliente_attiva"),
    "analisi": ("analisi",),
    "acquisizione": ("prospect", "vendita", "vendita_stato", "vendita_elimina", "vendita_cliente", "analisi_proposta", "report_dealer",
                     "demo_clienti", "proroga_demo"),
    "pacchetti": ("piani", "piano", "piano_nuovo"),
    "demo": ("prova_demo", "prova_ripristina", "prova_nuova", "demo_aspetto", "prova_dealer_nuova", "prova_dealer_pacchetto", "prova_idea"),
    "comunicazioni": ("comunicazioni",),
    "impostazioni": ("glossario", "sistema", "sistema_archivia_ddt", "registro"),
    "team": ("team", "team_nuovo", "team_modifica", "team_invito"),
}
PAGINA_AREA = {pagina: area for area, pagine in AREE_PAGINE.items() for pagina in pagine}
# anche chi ha la sola lettura usa queste (riguardano solo il proprio account o il ritorno alla console)
SEMPRE_SCRIVIBILI = ("profilo", "sicurezza", "torna", "vista_esci")


def mansione(utente):
    """Chiave della mansione nella console: titolare per i gestori storici (GETVINGO_GESTORI) e per gli account
    della console senza mansione; altrimenti quella scelta nel team."""
    from .auth import gestore
    if utente is None or not gestore(utente):
        return None
    m = utente.mansione_console
    if m in MANSIONI_CONSOLE and m != "titolare":
        elenco = current_app.config.get("GESTORI")
        if elenco is None:
            elenco = os.environ.get("GETVINGO_GESTORI", "")
        if utente.email.lower() not in {e.strip().lower() for e in elenco.split(",") if e.strip()}:
            return m
    return "titolare"


def puo(utente, area):
    m = mansione(utente)
    return bool(m and (area is None or area in MANSIONI_CONSOLE[m][2]))


def puo_pagina(utente, endpoint, metodo="GET"):
    """(permesso, area) per una pagina della console."""
    pagina = (endpoint or "").split(".")[-1]
    area = PAGINA_AREA.get(pagina)
    if not puo(utente, area):
        return False, area
    if mansione(utente) == "lettura" and metodo == "POST" and pagina not in SEMPRE_SCRIVIBILI:
        return False, area
    return True, area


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
    return {k: salvate.get(k, v) for k, v in IPOTESI_BASE.items() if not isinstance(salvate.get(k, v), dict)}


def impostazioni():
    org = piattaforma_org()
    try:
        return org, json.loads(org.impostazioni or "{}")
    except ValueError:
        return org, {}


def salva_ipotesi(valori):
    org, dati = impostazioni()
    dati.update({k: max(0, float(valori.get(k, v))) for k, v in IPOTESI_BASE.items()})
    org.impostazioni = json.dumps(dati, ensure_ascii=False)


def clienti(tutti=True, prova=False):
    """Le concessionarie clienti. Di base senza quelle di prova (non falsano incassi e analisi).
    03/12/2026: con i filtri delle statistiche attivi (g.filtro_dealer) solo i dealer che li rispettano."""
    q = Organizzazione.query.filter(Organizzazione.piattaforma.isnot(True))
    if not prova:
        q = q.filter(Organizzazione.prova.isnot(True))
        if g.get("filtro_dealer") is not None:
            q = q.filter(Organizzazione.id.in_(g.filtro_dealer or [0]))
    if not tutti:
        q = q.filter(Organizzazione.attiva.is_(True))
    return _tutte(q.order_by(Organizzazione.nome)).all()


# ---------------------------------------------------------------- filtri delle statistiche (03/12/2026)
# Richiesta dell'utente: tutte le statistiche filtrabili per dimensione del dealer, zona geografica, numero di
# piazzali ecc. Valgono per Panoramica, Analisi e previsioni, Incassi (parametri nell'indirizzo).

AREE = {
    "Nord-Ovest": "AO AL AT BI CN NO TO VB VC GE IM SP SV BG BS CO CR LC LO MN MI MB PV SO VA",
    "Nord-Est": "BZ TN BL PD RO TV VE VR VI GO PN TS UD BO FE FC MO PR PC RA RE RN",
    "Centro": "AR FI GR LI LU MS PI PT PO SI PG TR AN AP FM MC PU FR LT RI RM VT",
    "Sud": "AQ CH PE TE CB IS AV BN CE NA SA BA BT BR FG LE TA MT PZ CS CZ KR RC VV",
    "Isole": "AG CL CT EN ME PA RG SR TP CA NU OR SS SU",
}
AREA_DI = {sigla: area for area, elenco in AREE.items() for sigla in elenco.split()}
DIMENSIONI = [("piccolo", "Piccolo · fino a 60 veicoli", 0, 60), ("medio", "Medio · 61–250 veicoli", 61, 250),
              ("grande", "Grande · oltre 250 veicoli", 251, 10 ** 9)]
LUOGHI = [("1", "1 sede o piazzale", 1, 1), ("2-3", "2–3 tra sedi e piazzali", 2, 3), ("4+", "4 o più", 4, 10 ** 9)]
CHIAVI_FILTRI = ("dim", "zona", "luoghi", "tipo", "pacchetto")


def area(provincia):
    return AREA_DI.get((provincia or "").strip().upper(), "Non indicata")


def profili_dealer():
    """{org_id: {"auto", "luoghi", "provincia", "area", "dim", "fascia_luoghi", "tipo", "pacchetto"}} dei clienti."""
    auto = _per_org(Veicolo.org_id, Veicolo.stato != "consegnato")
    luoghi = _per_org(Sede.org_id, Sede.tipo == "propria", Sede.attiva.is_(True))
    province = {a.org_id: (a.provincia or "").upper() for a in _tutte(Azienda.query)}
    out = {}
    for o in _tutte(Organizzazione.query.filter(Organizzazione.piattaforma.isnot(True),
                                                Organizzazione.prova.isnot(True))).all():
        n, l = auto.get(o.id, 0), max(1, luoghi.get(o.id, 0))
        out[o.id] = {"auto": n, "luoghi": l, "provincia": province.get(o.id, ""), "area": area(province.get(o.id)),
                     "dim": next(k for k, _, a, b in DIMENSIONI if a <= n <= b),
                     "fascia_luoghi": next(k for k, _, a, b in LUOGHI if a <= l <= b),
                     "tipo": o.tipo_cliente or "concessionaria",
                     "pacchetto": (o.piano or "Nessun pacchetto").replace(" (su misura)", "")}
    return out


def applica_filtri(args):
    """Legge i filtri dall'indirizzo e li attiva per questa richiesta. Ritorna (filtri, profili, totale dei clienti)."""
    f = {k: (args.get(k) or "").strip() for k in CHIAVI_FILTRI}
    profili = profili_dealer()
    if any(f.values()):
        campo = {"dim": "dim", "zona": "area", "luoghi": "fascia_luoghi", "tipo": "tipo", "pacchetto": "pacchetto"}
        g.filtro_dealer = {i for i, p in profili.items() if all(not f[k] or p[campo[k]] == f[k] for k in CHIAVI_FILTRI)}
    else:
        g.filtro_dealer = None
    return f, profili, len(profili)


def opzioni_filtri(profili):
    return {"dim": [(k, n) for k, n, _, _ in DIMENSIONI],
            "zona": [(a, a) for a in list(AREE) + ["Non indicata"] if any(p["area"] == a for p in profili.values())] or
                    [(a, a) for a in AREE],
            "luoghi": [(k, n) for k, n, _, _ in LUOGHI],
            "tipo": list(Organizzazione.TIPI_CLIENTE.items()),
            "pacchetto": [(x, x) for x in sorted({p["pacchetto"] for p in profili.values()})]}


NOME_DEMO = "Concessionaria Demo GETVINGO"
GIORNI_DEMO_TEMPORANEA = 7


NOME_DEMO_DEALER = "Concessionaria Demo · come i dealer"


def id_demo_dealer():
    """15/12/2026, richiesta dell'utente: la seconda demo, "come i dealer" (stato attuale del portale come lo vede un
    dealer col suo pacchetto), si riconosce dal numero salvato nelle impostazioni della console. È anche lei
    `demo_getvingo` (fuori da ogni statistica, si apre senza consenso)."""
    return impostazioni()[1].get("demo_dealer_id")


def demo_dealer():
    i = id_demo_dealer()
    if not i:
        return None
    org = _tutte(Organizzazione.query.filter(Organizzazione.id == i, Organizzazione.demo_getvingo.is_(True))).first()
    if org is not None:
        org.prova = True
    return org


def segna_demo_dealer(org):
    p, dati = impostazioni()
    dati["demo_dealer_id"] = org.id
    p.impostazioni = json.dumps(dati, ensure_ascii=False)


# 15/12/2026 sera, richiesta dell'utente ("nella dashboard voglio i pulsanti per accendere e spegnere ogni singola
# attività"): le idee della demo nuove idee, ognuna con il suo interruttore (console → Demo → Nuove idee).
# (chiave, nome, icona, a cosa serve, endpoint del blueprint idee che le appartengono)
IDEE = [
    ("home_tel", "Home del telefono nuova", "home",
     "Dal telefono: carta della giornata, azioni rapide, Da fare per te con l'orario e il pulsante + (Registra) per le note a voce.",
     ()),
    ("riepilogo", "Riepilogo di giornata", "matita",
     "A fine giornata il resoconto si scrive da solo coi numeri di oggi; si corregge, si aggiungono note e si invia o condivide.",
     ("riepilogo", "riepilogo_nota")),
    ("comando", "Centro di comando", "pin",
     "Da computer: cosa ha bisogno di te adesso, con un pulsante per carta, e la mappa dei viaggi e dei partner.",
     ("comando",)),
    ("flusso", "Flusso dei veicoli", "freccia",
     "Bacheca a colonne: dai partner, da ritirare, in viaggio, in preparazione, pronte. I problemi in rosso in cima.",
     ("flusso",)),
    ("numeri", "Numeri", "barre",
     "I numeri del dealer in una pagina: stock, DDT, lavorazioni nei tempi, entrate e consegne, partner puntuali.",
     ("numeri",)),
    ("stock_fermo", "Stock che invecchia", "cronometro",
     "Da quanti giorni i veicoli sono in stock, per fasce e per marca: quali spingere prima.",
     ("stock_fermo",)),
    ("veicolo", "Veicolo", "auto",
     "La scheda del veicolo in grande: sagoma col colore, numeri, preparazione, mappa e storia, con la ricerca.",
     ("veicolo",)),
    ("inventario", "Conta lo stock", "nfc",
     "Inventario a tocchi: si tocca ogni adesivo del piazzale e Getvingo dice quali veicoli mancano.",
     ("inventario", "inventario_avvia", "inventario_chiudi", "inventario_esito", "inventario_tocco")),
    ("consegne", "Giro delle consegne", "chiave",
     "Le consegne di oggi in ordine di orario, ognuna con il verbale firmato dal cliente sul telefono e il PDF.",
     ("consegne", "consegna", "verbale_pdf")),
    ("partner", "Pagella dei partner", "gestione",
     "Ogni partner con il voto da A a D: nei tempi, giorni medi, danni al rientro, solleciti, ritardi di adesso.",
     ("partner", "partner_scheda")),
    # 17/12/2026, proposta grafica "Nuova proposta qr code" v2: accanto all'NFC
    ("cornice", "Cornice VIN", "auto",
     "Adesivo sul parabrezza attorno alla targhetta: primo abbinamento certificato con una foto, poi lettura veloce dal QR. Vale come un tocco.",
     ("cornici", "cornici_crea", "cornice_annulla", "leggi", "leggi_invia", "cornice_link", "lettura",
      "lettura_continua", "lettura_foto")),
    ("ingresso_ddt", "Scansiona il DDT d'ingresso", "doc",
     "Foto o PDF del DDT della bisarca: l'assistente legge i telai, si controllano, i veicoli entrano in stock e si stampano le etichette.",
     ("ingresso", "ingresso_leggi", "ingresso_a_mano", "ingresso_esempio", "ingresso_scheda", "ingresso_conferma")),
    ("bindella", "Etichetta per le chiavi", "chiave",
     "Bindella 60×30 con il QR: apre la scheda corta del veicolo con dov'è nel piazzale e Trova l'auto (solo con l'accesso).",
     ("bindella",)),
]
IDEA_DI = {f"idee.{e}": k for k, _, _, _, eps in IDEE for e in eps}


def idee_spente():
    return set(impostazioni()[1].get("idee_spente", []))


def imposta_idea(chiave, accesa):
    if chiave not in {k for k, *_ in IDEE}:
        return False
    org, dati = impostazioni()
    spente = set(dati.get("idee_spente", []))
    (spente.discard if accesa else spente.add)(chiave)
    dati["idee_spente"] = sorted(spente)
    org.impostazioni = json.dumps(dati, ensure_ascii=False)
    return True


def idea(chiave):
    """Accesa e nella demo nuove idee (globale Jinja `idea`). Una volta per richiesta."""
    if not nuove_idee():
        return False
    if "idee_spente" not in g:
        g.idee_spente = idee_spente()
    return chiave not in g.idee_spente


def nuove_idee():
    """15/12/2026, richiesta dell'utente (tre demo: versione attuale, nuove idee, onboarding dei clienti): le idee
    nuove (Centro di comando, Numeri, Veicolo, Riepilogo di giornata, Home del telefono nuova) girano solo nella
    Demo Getvingo. I dealer, la demo "come i dealer" e le demo per i clienti restano sulla versione attuale."""
    if "nuove_idee" in g:
        return g.nuove_idee
    from .models import org_attiva
    org = db.session.get(Organizzazione, org_attiva()) if org_attiva() else None
    g.nuove_idee = bool(org is not None and org.demo_getvingo and not org.demo_scade and org.id != id_demo_dealer())
    return g.nuove_idee


def demo_getvingo():
    """La demo di Getvingo per provare nuove funzioni (03/12/2026, richiesta dell'utente): non entra in nessuna
    statistica. Se non è segnata, adotta quella di prova che si chiama come la demo. Dal 15/12/2026 c'è anche la
    demo "come i dealer" (`demo_dealer`), esclusa qui."""
    q = Organizzazione.query.filter(Organizzazione.demo_getvingo.is_(True))
    if id_demo_dealer():
        q = q.filter(Organizzazione.id != id_demo_dealer())
    org = _tutte(q).first()
    if org is None:
        org = _tutte(Organizzazione.query.filter(Organizzazione.prova.is_(True),
                                                 func.lower(Organizzazione.nome).like("%demo getvingo%"))).first()
        if org is not None:
            org.demo_getvingo = True
    if org is not None:
        org.prova = True  # fuori da incassi, canoni e analisi
    return org


def sposta_dealer_getvingo():
    """03/12/2026, richiesta dell'utente: il dealer Getvingo (la concessionaria con Getvingo nel nome) non è un cliente: va in Prova e demo come concessionaria di test, fuori da clienti,
    incassi e analisi. Una volta sola per concessionaria: se poi la si riporta tra i clienti, resta lì."""
    org_p, dati = impostazioni()
    gia = set(dati.get("test_spostate", []))
    candidati = _tutte(Organizzazione.query.filter(Organizzazione.piattaforma.isnot(True),
                                                   Organizzazione.prova.isnot(True))).all()
    spostate = []
    for o in candidati:
        if o.id in gia:
            continue
        if "getvingo" in (o.nome or "").lower():
            o.prova = True
            spostate.append(o)
    if spostate:
        dati["test_spostate"] = sorted(gia | {o.id for o in spostate})
        org_p.impostazioni = json.dumps(dati, ensure_ascii=False)
        for o in spostate:
            registra(f"{o.nome}: spostata in Prova e demo come concessionaria di test", o.id)
    return spostate


def concessionarie_test():
    """Concessionarie di test (es. il dealer Getvingo): di prova, ma né la Demo GETVINGO né una demo temporanea."""
    return _tutte(Organizzazione.query.filter(Organizzazione.prova.is_(True), Organizzazione.demo_getvingo.isnot(True),
                                              Organizzazione.demo_scade.is_(None), Organizzazione.piattaforma.isnot(True))
                  .order_by(Organizzazione.nome)).all()


def demo_temporanee():
    """Demo con i dati di un cliente (Vendite → Demo con i suoi dati): valgono pochi giorni. (attive, scadute)"""
    oggi = adesso().date()
    elenco = _tutte(Organizzazione.query.filter(Organizzazione.prova.is_(True), Organizzazione.demo_getvingo.isnot(True),
                                                Organizzazione.demo_scade.isnot(None)).order_by(Organizzazione.demo_scade.desc())).all()
    return [o for o in elenco if o.demo_scade >= oggi], [o for o in elenco if o.demo_scade < oggi]


def registra(cosa, cliente_id=None):
    """Registro delle azioni del gestore (chi, quando, su chi, cosa)."""
    utente = g.get("utente")
    db.session.add(AzioneGestore(gestore=(utente.email if utente else ""), cliente_id=cliente_id, cosa=cosa[:300]))


# ---------------------------------------------------------------- conteggi per organizzazione (una query ciascuno)

def _per_org(colonna_org, *filtri):
    q = db.session.query(colonna_org, func.count()).filter(*filtri).group_by(colonna_org)
    return dict(_tutte(q).all())


def numeri(dal=None, al=None):
    """Tutti i numeri della console in un colpo: {org_id: {...}}. Le chiavi "_30" valgono per il periodo scelto
    (di base gli ultimi 30 giorni); "_prec" per il periodo uguale subito prima."""
    oggi = adesso()
    al = al or oggi + timedelta(seconds=1)
    d30 = dal or al - timedelta(days=30)
    d60 = d30 - (al - d30)
    attivi = (Utente.attivo.is_(True), Utente.supporto.isnot(True), Utente.eliminato.isnot(True))
    dati = {
        "utenti": _per_org(Utente.org_id, *attivi),
        "utenti_30": _per_org(Utente.org_id, *attivi, Utente.ultimo_accesso_at >= d30, Utente.ultimo_accesso_at < al),
        "partner": _per_org(Utente.org_id, *attivi, Utente.ruolo == "fornitore"),
        "auto": _per_org(Veicolo.org_id, Veicolo.stato != "consegnato"),
        "auto_30": _per_org(Veicolo.org_id, Veicolo.creato_at >= d30, Veicolo.creato_at < al),
        "ddt": _per_org(Ddt.org_id),
        "ddt_30": _per_org(Ddt.org_id, Ddt.emesso_at >= d30, Ddt.emesso_at < al),
        "ddt_prec": _per_org(Ddt.org_id, Ddt.emesso_at >= d60, Ddt.emesso_at < d30),
        "tocchi_30": _per_org(Evento.org_id, Evento.at >= d30, Evento.at < al),
        "prep_30": _per_org(Preparazione.org_id, Preparazione.creata_at >= d30, Preparazione.creata_at < al),
        "danni_30": _per_org(Danno.org_id, Danno.segnalato_at >= d30, Danno.segnalato_at < al),
        "km_30": dict(_tutte(db.session.query(Movimento.org_id, func.coalesce(func.sum(Movimento.stima_viaggio_km), 0))
                             .filter(Movimento.partenza_at >= d30, Movimento.partenza_at < al).group_by(Movimento.org_id)).all()),
        "ultimo": dict(_tutte(db.session.query(Utente.org_id, func.max(Utente.ultimo_accesso_at))
                              .filter(Utente.supporto.isnot(True)).group_by(Utente.org_id)).all()),
    }
    out = defaultdict(dict)
    for chiave, valori in dati.items():
        for org_id, n in valori.items():
            out[org_id][chiave] = n
    # 06/12/2026: veicoli in stock con l'adesivo ed errori del portale (segnali della salute)
    for org_id, (_, con_tag) in adesivi_in_stock().items():
        out[org_id]["auto_tag"] = con_tag
    for org_id, k in errori_per_dealer().items():
        out[org_id]["errori"] = k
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

# 15/12/2026, richiesta dell'utente ("proposta, onboarding e attivazione non lineari"): UNA sola lista d'avvio (prima
# c'erano anche le 8 spunte a mano della trattativa). Si spunta da sola dai dati, tranne la formazione. "chi" = chi
# deve farlo: il dealer, Getvingo o insieme.
PASSI_AVVIO = [
    ("accesso", "L'amministratore è entrato", "Ha scelto la password dall'invito"),
    ("azienda", "Dati aziendali completi", "P. IVA e indirizzo della sede legale"),
    ("sedi", "Sedi e piazzali", "Almeno un piazzale oltre alla sede legale"),
    ("utenti", "Persone invitate", "Almeno un altro account oltre all'amministratore"),
    ("vettore", "Vettore pronto", "Il vettore della concessionaria con la P. IVA (dai Dati aziendali)"),
    ("adesivi", "Adesivi NFC", "Il kit consegnato e almeno un adesivo registrato"),
    ("formazione", "Formazione fatta", "30 minuti in piazzale: tocco, DDT, arrivo, preparazione"),
    ("auto", "Prima auto in stock", "Un'auto abbinata al suo adesivo"),
    ("ddt", "Primo DDT", "Il primo spostamento con documento"),
    ("arrivo", "Primo arrivo chiuso", "Un DDT arrivato a destinazione e firmato"),
]
CHI_AVVIO = {"accesso": "Dealer", "azienda": "Dealer", "sedi": "Dealer", "utenti": "Dealer", "vettore": "Dealer",
             "adesivi": "Getvingo", "formazione": "Getvingo", "auto": "Insieme", "ddt": "Insieme", "arrivo": "Dealer"}
# Il percorso intero, uguale nella trattativa e nella scheda del dealer
PERCORSO = [("conosci", "Conosci"), ("mostra", "Mostra"), ("proponi", "Proponi"), ("firma", "Firma"),
            ("avvio", "Avvio"), ("prova", "Prova"), ("attivo", "Attivo")]


def dati_dealer(org):
    try:
        return json.loads(org.impostazioni or "{}")
    except ValueError:
        return {}


def segna_formazione(org, fatta):
    dati = dati_dealer(org)
    if fatta:
        dati["formazione_il"] = adesso().strftime("%d/%m/%Y")
    else:
        dati.pop("formazione_il", None)
    org.impostazioni = json.dumps(dati, ensure_ascii=False)


def avvio(org_ids=None):
    """{org_id: {passo: fatto}} per tutti i clienti (poche query raggruppate)."""
    az = {a.org_id: a for a in _tutte(Azienda.query)}
    sedi = _per_org(Sede.org_id, Sede.tipo == "propria", Sede.sede_legale.isnot(True))
    utenti = _per_org(Utente.org_id, Utente.supporto.isnot(True), Utente.eliminato.isnot(True))
    vettori = _per_org(Vettore.org_id, Vettore.proprio.is_(True), Vettore.piva.isnot(None), Vettore.piva != "")
    tag = _per_org(Tag.org_id)
    auto = _per_org(Veicolo.org_id)
    ddt = _per_org(Ddt.org_id)
    arrivi = _per_org(Movimento.org_id, Movimento.arrivo_at.isnot(None), Movimento.ddt_id.isnot(None))
    entrati = _per_org(Utente.org_id, Utente.ruolo == "admin", Utente.supporto.isnot(True), Utente.eliminato.isnot(True),
                       Utente.invito_in_attesa.isnot(True))
    out = {}
    for o in clienti(prova=True):
        if org_ids and o.id not in org_ids:
            continue
        a = az.get(o.id)
        out[o.id] = {
            "azienda": bool(a and a.piva and a.indirizzo),
            "sedi": sedi.get(o.id, 0) > 0, "utenti": utenti.get(o.id, 0) > 1, "vettore": vettori.get(o.id, 0) > 0,
            "adesivi": tag.get(o.id, 0) > 0, "auto": auto.get(o.id, 0) > 0, "ddt": ddt.get(o.id, 0) > 0,
            "arrivo": arrivi.get(o.id, 0) > 0,
            "accesso": entrati.get(o.id, 0) > 0 or ddt.get(o.id, 0) > 0,
            "formazione": bool(dati_dealer(o).get("formazione_il")),
        }
    return out


def percento_avvio(passi):
    return round(100 * sum(passi.values()) / len(PASSI_AVVIO)) if passi else 0


# ---------------------------------------------------------------- salute del cliente

def controlli_salute(org, n, passi, insoluti):
    """16/12/2026, richiesta dell'utente ("spiega maggiormente la salute del cliente"): tutti i controlli della salute,
    passati o no, con quanti punti tolgono e la regola. Ogni voce: nome, ok, punti (tolti), testo, regola.
    Le voci con punti None sono segnali senza punteggio."""
    oggi = adesso()
    ultimo = n.get("ultimo")
    eta = (oggi.date() - (org.creata_at.date() if org.creata_at else oggi.date())).days
    out = []

    def voce(nome, ok, punti, testo, regola):
        out.append(dict(nome=nome, ok=ok, punti=0 if ok else punti, testo=testo, regola=regola))
    if ultimo is None:
        voce("Accessi", False, 40, "Nessuno è mai entrato", "−40 se nessuno entra da oltre 14 giorni, −20 da oltre 7")
    else:
        giorni = (oggi - ultimo).days
        voce("Accessi", giorni <= 7, 40 if giorni > 14 else 20,
             "Ultimo accesso oggi" if giorni == 0 else f"Ultimo accesso {giorni} giorn{'o' if giorni == 1 else 'i'} fa"
             if giorni <= 7 else (f"Nessun accesso da {giorni} giorni" if giorni > 14 else f"Ultimo accesso {giorni} giorni fa"),
             "−40 se nessuno entra da oltre 14 giorni, −20 da oltre 7")
    ddt30, prec = n.get("ddt_30", 0), n.get("ddt_prec", 0)
    if eta > 30 and ddt30 == 0:
        voce("DDT", False, 25, "Nessun DDT negli ultimi 30 giorni", "−25 senza DDT in 30 giorni, −20 se calano di oltre metà")
    elif prec >= 5 and ddt30 < prec * .5:
        voce("DDT", False, 20, f"DDT in calo: {ddt30} contro {prec} del mese prima", "−25 senza DDT in 30 giorni, −20 se calano di oltre metà")
    else:
        voce("DDT", True, 0, f"{ddt30} DDT in 30 giorni ({prec} nei 30 prima)" if eta > 30 or ddt30 else "Dealer nuovo: si controlla dopo 30 giorni",
             "−25 senza DDT in 30 giorni, −20 se calano di oltre metà")
    scaduti = insoluti[0] if insoluti else 0
    voce("Pagamenti", not scaduti, 25,
         f"{scaduti} pagament{'o' if scaduti == 1 else 'i'} scadut{'o' if scaduti == 1 else 'i'} ({(insoluti[1] / 100):.2f} €)".replace(".", ",")
         if scaduti else "Nessun pagamento scaduto", "−25 con almeno un pagamento scaduto")
    pct = percento_avvio(passi)
    voce("Avvio", not (eta > 14 and pct < 100), 10, f"Avvio al {pct}%" + ("" if eta > 14 or pct == 100 else " (si controlla dopo 14 giorni)"),
         "−10 se dopo 14 giorni l'avvio non è finito")
    auto, con_tag = n.get("auto", 0), n.get("auto_tag", 0)
    adesivo_ok = not (eta > 30 and auto >= 5 and 100 * con_tag < ADESIVO_MINIMO_PCT * auto)
    voce("Adesivi", adesivo_ok, 10, (f"{round(100 * con_tag / auto)}% dei veicoli in stock con l'adesivo" if adesivo_ok else
                                     f"Solo {round(100 * con_tag / auto)}% dei veicoli con l'adesivo") if auto else "Nessun veicolo in stock",
         f"−10 se meno del {ADESIVO_MINIMO_PCT}% dei veicoli ha l'adesivo (dealer da oltre 30 giorni, almeno 5 veicoli)")
    volte = rende(n, canone_mese(org)) if eta > 30 else None
    voce("Ritorno", volte is None or volte >= RENDE_MINIMO, 10,
         f"Risparmia {str(volte).replace('.', ',')} volte il canone" if volte is not None else
         ("Senza canone non si calcola" if not canone_mese(org) else "Dealer nuovo: si controlla dopo 30 giorni"),
         f"−10 se il tempo risparmiato vale meno di {RENDE_MINIMO} volte il canone")
    if not org.attiva:
        voce("Accesso", False, 100, "Accesso sospeso", "Un dealer sospeso è a 0")
    # segnali senza punti
    if n.get("errori"):
        out.append(dict(nome="Errori", ok=False, punti=None, testo=f"{n['errori']} errori del portale dall'ultimo riavvio",
                        regola="Non toglie punti: dice se il problema è di Getvingo"))
    if org.prova_fino and 0 <= (org.prova_fino - oggi.date()).days <= 7:
        out.append(dict(nome="Prova", ok=False, punti=None, testo=f"Prova in scadenza il {org.prova_fino:%d/%m}", regola="Non toglie punti"))
    if org.limite_auto and n.get("auto", 0) > org.limite_auto:
        out.append(dict(nome="Limiti", ok=False, punti=None, testo=f"Oltre il limite: {n.get('auto', 0)} auto su {org.limite_auto}", regola="Non toglie punti: occasione per il pacchetto superiore"))
    if org.limite_utenti and n.get("utenti", 0) > org.limite_utenti:
        out.append(dict(nome="Limiti", ok=False, punti=None, testo=f"Oltre il limite: {n.get('utenti', 0)} account su {org.limite_utenti}", regola="Non toglie punti: occasione per il pacchetto superiore"))
    return out


SOGLIE_SALUTE = ((75, "Buona", "verde"), (50, "Da seguire", "arancio"), (0, "A rischio", "rosso"))


def salute(org, n, passi, insoluti):
    """(punteggio 0–100, etichetta, classe, motivi) — si accende quando un cliente smette di usare il portale."""
    if not org.attiva:
        return 0, "Sospesa", "grigio", ["Accesso sospeso"]
    controlli = controlli_salute(org, n, passi, insoluti)
    punti = max(0, 100 - sum(c["punti"] or 0 for c in controlli))
    motivi = [c["testo"] for c in controlli if not c["ok"]]
    for soglia, nome, classe in SOGLIE_SALUTE:
        if punti >= soglia:
            return punti, nome, classe, motivi


# ---------------------------------------------------------------- ciclo del dealer (08/12/2026)
# Richiesta dell'utente: console divisa per fase (proposte, onboarding, in prova, attivi e a rischio, sospesi).
# Scelta dell'utente: chi non ha finito gli 8 passi dell'avvio è in Onboarding anche se è in prova; In prova = avvio
# finito e prova non scaduta. "A rischio" = attivi con salute sotto 50 (stanno dentro Attivi e a rischio).

FASI_DEALER = [("onboarding", "Onboarding"), ("prova", "In prova"), ("attivi", "Attivi e a rischio"),
               ("sospesi", "Sospesi")]
NOMI_FASE = dict(FASI_DEALER)


def fase_dealer(org, avvio_pct, oggi=None):
    """15/12/2026: attivo solo dopo "Attiva il dealer" (attivato_at); prima onboarding finché l'avvio non è finito,
    poi in prova (anche a prova finita: resta lì, "da attivare", finché non lo si attiva)."""
    oggi = oggi or adesso().date()
    if not org.attiva:
        return "sospesi"
    if org.attivato_at:
        return "attivi"
    if avvio_pct < 100:
        return "onboarding"
    return "prova"


def avvia_prova(org, avvio_pct):
    """A avvio finito parte da sola la prova coi giorni decisi alla firma. Ritorna True se l'ha fatta partire."""
    if avvio_pct >= 100 and not org.attivato_at and not org.prova_fino and org.prova_giorni:
        org.prova_fino = adesso().date() + timedelta(days=org.prova_giorni)
        registra(f"Avvio finito: prova di {org.prova_giorni} giorni fino al {org.prova_fino:%d/%m/%Y}", org.id)
        return True
    return False


def da_attivare(org, oggi=None):
    """In prova con la prova finita (o senza prova): manca solo "Attiva il dealer"."""
    oggi = oggi or adesso().date()
    return not org.attivato_at and (not org.prova_fino or org.prova_fino < oggi)


def percorso(p=None, org=None, avvio_pct=None):
    """I 7 passi Conosci → Attivo con lo stato di ognuno (fatto · adesso · dopo), per la barra del percorso.
    p = trattativa (Prospect), org = dealer creato (se c'è)."""
    from flask import url_for
    oggi = adesso().date()
    fatti = {
        "conosci": bool(p is None or p.auto_stimate or p.sedi_nomi or p.fase not in ("da_contattare",)),
        "mostra": bool(p is None or p.demo_id or org is not None or p.fase in ("demo", "offerta", "vinta")),
        "proponi": bool(p is None or p.piano_id or org is not None),
        "firma": org is not None,
        "avvio": org is not None and (avvio_pct or 0) >= 100,
        "prova": org is not None and (bool(org.attivato_at) or ((avvio_pct or 0) >= 100 and da_attivare(org, oggi))),
        "attivo": org is not None and bool(org.attivato_at),
    }
    url = {}
    if p is not None:
        url.update(conosci=url_for("piattaforma.vendita", pid=p.id, fase="qualifica"),
                   mostra=url_for("piattaforma.vendita", pid=p.id, fase="demo"),
                   proponi=url_for("piattaforma.vendita", pid=p.id, fase="proposta"),
                   firma=url_for("piattaforma.vendita", pid=p.id, fase="firma"))
    if org is not None:
        for k in ("avvio", "prova", "attivo"):
            url[k] = url_for("piattaforma.cliente", org_id=org.id) + "#percorso"
    out, adesso_k = [], None
    for k, nome in PERCORSO:
        stato = "fatto" if fatti[k] else ("adesso" if adesso_k is None else "dopo")
        if stato == "adesso":
            adesso_k = k
        nota = ""
        if k == "prova" and org is not None and org.prova_fino and not org.attivato_at:
            nota = ("fino al " if org.prova_fino >= oggi else "finita il ") + org.prova_fino.strftime("%d/%m")
        elif k == "prova" and org is not None and org.prova_giorni and not org.prova_fino:
            nota = f"{org.prova_giorni} giorni"
        elif k == "attivo" and org is not None and org.attivato_at:
            nota = org.attivato_at.strftime("%d/%m/%Y")
        elif k == "avvio" and org is not None and not fatti[k]:
            nota = f"{avvio_pct or 0}%"
        out.append({"k": k, "nome": nome, "stato": stato, "url": url.get(k), "nota": nota})
    return out


def righe_dealer():
    """Tutti i dealer clienti con numeri, salute, avvio e fase. Una volta per richiesta (barra laterale, elenco,
    scheda): i filtri delle statistiche non valgono qui."""
    if "righe_dealer" in g:
        return g.righe_dealer
    filtro, g.filtro_dealer = g.get("filtro_dealer"), None
    try:
        elenco = clienti()
    finally:
        g.filtro_dealer = filtro
    n, passi, insoluti = numeri(), avvio({o.id for o in elenco}), pagamenti_aperti()
    oggi = adesso().date()
    righe = []
    for o in elenco:
        p = passi.get(o.id, {})
        pct = percento_avvio(p)
        if avvia_prova(o, pct):
            db.session.commit()
        s = salute(o, n.get(o.id, {}), p, insoluti.get(o.id))
        righe.append({"o": o, "n": n.get(o.id, {}), "passi": p, "avvio": pct, "salute": s,
                      "stato": stato_cliente(o), "insoluti": insoluti.get(o.id),
                      "fase": fase_dealer(o, pct, oggi), "rischio": o.attiva and s[0] < 50})
    g.righe_dealer = righe
    return righe


def conta_fasi():
    """{fase: n} + "rischio" (attivi a rischio) + "proposte" (trattative aperte) + "da_creare" (vinte senza dealer)."""
    if "conta_fasi" in g:
        return g.conta_fasi
    from .models import Prospect
    conta = {k: 0 for k, _ in FASI_DEALER}
    conta["rischio"] = 0
    for r in righe_dealer():
        conta[r["fase"]] += 1
        conta["rischio"] += 1 if r["fase"] == "attivi" and r["rischio"] else 0
    trattative = Prospect.query.all()
    conta["proposte"] = sum(1 for p in trattative if p.fase not in ("vinta", "persa"))
    conta["da_creare"] = sum(1 for p in trattative if p.fase == "vinta" and not p.cliente_id)
    conta["onboarding"] += conta["da_creare"]
    g.conta_fasi = conta
    return conta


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


def _secchi(dal, al):
    """Intervalli dei grafici: per giorno fino a 62 giorni, altrimenti per mese."""
    if (al - dal).days <= 62:
        out, d = [], dal.replace(hour=0, minute=0, second=0, microsecond=0)
        while d < al:
            out.append((d, d + timedelta(days=1), f"{d.day}/{d.month}"))
            d += timedelta(days=1)
        return out
    out, d = [], dal.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    while d < al:
        fine = datetime(d.year + (d.month == 12), d.month % 12 + 1, 1)
        out.append((max(d, dal), fine, f"{NOMI_MESI[d.month - 1]} {str(d.year)[2:]}"))
        d = fine
    return out


def serie_periodo(colonna, dal, al, *filtri):
    """Conteggi per intervallo (giorno o mese) nel periodo: (valori, etichette)."""
    secchi = _secchi(dal, al)
    righe = _tutte(db.session.query(colonna).filter(colonna >= dal, colonna < al, *filtri)).all()
    valori = [0] * len(secchi)
    for (t,) in righe:
        for i, (a, b, _) in enumerate(secchi):
            if a <= t < b:
                valori[i] += 1
                break
    return valori, [e for _, _, e in secchi]


def serie_cliente_periodo(org_id, dal, al):
    out = {}
    for nome, col, fil in (("DDT emessi", Ddt.emesso_at, Ddt.org_id == org_id), ("Auto entrate", Veicolo.creato_at, Veicolo.org_id == org_id),
                           ("Tocchi NFC", Evento.at, Evento.org_id == org_id)):
        out[nome], etichette = serie_periodo(col, dal, al, fil)
    return out, etichette


def serie_totali_periodo(dal, al):
    escl = [o.id for o in _tutte(Organizzazione.query.filter((Organizzazione.piattaforma.is_(True)) | (Organizzazione.prova.is_(True))))]
    solo = g.get("filtro_dealer")  # 03/12/2026: con i filtri attivi, solo i dealer scelti
    out = {}
    for nome, col, colorg in (("DDT emessi", Ddt.emesso_at, Ddt.org_id), ("Auto entrate", Veicolo.creato_at, Veicolo.org_id)):
        fil = colorg.in_(solo or [0]) if solo is not None else (colorg.notin_(escl) if escl else true())
        out[nome], etichette = serie_periodo(col, dal, al, fil)
    out["Nuovi dealer"], _ = serie_periodo(Organizzazione.creata_at, dal, al, Organizzazione.piattaforma.isnot(True),
                                           Organizzazione.prova.isnot(True),
                                           Organizzazione.id.in_(solo or [0]) if solo is not None else true())
    secchi = _secchi(dal, al)
    incassi = [0] * len(secchi)
    for pg in Pagamento.query.filter(Pagamento.pagato_il.isnot(None), Pagamento.pagato_il >= dal.date(), Pagamento.pagato_il < al.date() + timedelta(days=1)):
        if solo is not None and pg.cliente_id not in solo:
            continue
        t = datetime.combine(pg.pagato_il, datetime.min.time())
        for i, (a, b, _) in enumerate(secchi):
            if a <= t < b:
                incassi[i] += round(pg.importo_cent / 100)
                break
    out["Incassato (€)"] = incassi
    return out, etichette


def serie_cliente(org_id):
    return {"DDT emessi": _serie(Ddt.emesso_at, Ddt.org_id, org_id),
            "Auto entrate": _serie(Veicolo.creato_at, Veicolo.org_id, org_id),
            "Tocchi NFC": _serie(Evento.at, Evento.org_id, org_id)}


def serie_totali():
    # 03/12/2026: la Demo GETVINGO e le demo temporanee (di prova) non fanno statistica
    fuori = [o.id for o in _tutte(Organizzazione.query.filter((Organizzazione.piattaforma.is_(True)) | (Organizzazione.prova.is_(True))))]
    escl_d = (Ddt.org_id.notin_(fuori),) if fuori else ()
    escl_v = (Veicolo.org_id.notin_(fuori),) if fuori else ()
    return {"DDT emessi": _serie(Ddt.emesso_at, None, None, *escl_d),
            "Auto entrate": _serie(Veicolo.creato_at, None, None, *escl_v),
            "Nuovi clienti": _serie(Organizzazione.creata_at, None, None, Organizzazione.piattaforma.isnot(True),
                                    Organizzazione.prova.isnot(True))}


def incassi_mensili():
    mesi = ultimi_mesi()
    out = {k: 0 for k in mesi}
    for p in Pagamento.query.filter(Pagamento.pagato_il.isnot(None), Pagamento.pagato_il >= date(*mesi[0], 1)):
        k = (p.pagato_il.year, p.pagato_il.month)
        if k in out:
            out[k] += p.importo_cent
    return [out[k] for k in mesi]


# ---------------------------------------------------------------- incassi e rate

def stock_medio(dal, al, org_ids=None):
    """{org_id: veicoli in stock in media al giorno nel periodo} (03/12/2026, scelta dell'utente): ogni veicolo conta
    dal suo ingresso in stock (creato_at) finché non è segnato consegnato (consegnato_at), per il tempo che c'è stato.
    Un'auto presente per tutto il mese vale 1, una arrivata a metà mese 0,5. Arrotondato al decimo."""
    durata = (al - dal).total_seconds()
    if durata <= 0:
        return {}
    q = db.session.query(Veicolo.org_id, Veicolo.creato_at, Veicolo.consegnato_at, Veicolo.stato) \
        .filter(Veicolo.creato_at < al, (Veicolo.consegnato_at.is_(None)) | (Veicolo.consegnato_at > dal))
    if org_ids:
        q = q.filter(Veicolo.org_id.in_(list(org_ids)))
    somma = defaultdict(float)
    for org_id, entrata, uscita, stato in _tutte(q).all():
        if uscita is None and stato == "consegnato":
            continue  # consegnata senza data (dati vecchi): fuori dallo stock
        inizio = max(entrata or dal, dal)
        fine = min(uscita or al, al)
        if fine > inizio:
            somma[org_id] += (fine - inizio).total_seconds()
    return {i: round(v / durata, 1) for i, v in somma.items()}


def stock_oggi():
    """{org_id: veicoli in stock adesso}."""
    return dict(_tutte(db.session.query(Veicolo.org_id, func.count(Veicolo.id))
                       .filter(Veicolo.stato != "consegnato").group_by(Veicolo.org_id)).all())


def ingressi_periodo(dal, al, org_ids=None):
    """{org_id: veicoli entrati in stock nel periodo} (08/12/2026): nuove, usate acquistate, permute, arrivate da un
    altro dealer. Ogni ingresso è un adesivo da mettere: la base del fisso mensile."""
    q = db.session.query(Veicolo.org_id, func.count(Veicolo.id)).filter(Veicolo.creato_at >= dal, Veicolo.creato_at < al)
    if org_ids:
        q = q.filter(Veicolo.org_id.in_(list(org_ids)))
    return dict(_tutte(q.group_by(Veicolo.org_id)).all())


def uso_periodo(dal, al, org_ids=None):
    """{org_id: (veicoli in stock in media, veicoli entrati in stock)} nel periodo: la base del prezzo."""
    auto = stock_medio(dal, al, org_ids)
    ingressi = ingressi_periodo(dal, al, org_ids)
    ids = org_ids or set(auto) | set(ingressi)
    return {i: (auto.get(i, 0), ingressi.get(i, 0)) for i in ids}


def ingressi_suggeriti(elenco, oggi=None):
    """{org_id: ingressi al mese da comprendere nel fisso}: la media dei 3 mesi interi prima di questo (arrotondata
    per eccesso), dei soli mesi in cui il dealer c'era già; None se non ha ancora un mese intero."""
    oggi = oggi or adesso()
    fine = inizio_mese(oggi)
    mesi = []
    for _ in range(3):
        inizio = mese_prima(fine)
        mesi.append((inizio, fine))
        fine = inizio
    ids = {o.id for o in elenco}
    conti = [ingressi_periodo(a, b, ids) for a, b in mesi]
    out = {}
    for o in elenco:
        nato = o.creata_at or oggi
        validi = [c.get(o.id, 0) for (a, b), c in zip(mesi, conti) if nato <= a]
        out[o.id] = -(-sum(validi) // len(validi)) if validi else None
    return out


def auto_fatturate(org, auto_n):
    """Veicoli in stock da fatturare: la media del periodo, almeno il minimo del contratto."""
    return max(auto_n or 0, org.auto_minime or 0)


def ingressi_oltre(org, ingressi_n):
    return max(0, (ingressi_n or 0) - (org.ingressi_compresi or 0))


def costo(org, auto_n, ingressi_n):
    """Importo in centesimi (08/12/2026, scelta dell'utente): fisso facoltativo + FISSO DEGLI INGRESSI (ingressi al
    mese compresi × prezzo per ingresso) + veicoli in stock (almeno il minimo) × prezzo per veicolo + ingressi oltre i
    compresi × prezzo per ingresso (solo in più: se ne entrano meno il fisso resta). Lo sconto vale su tutto."""
    prezzo = org.per_nfc_cent or 0
    variabile = auto_fatturate(org, auto_n) * (org.per_auto_cent or 0) \
        + ((org.ingressi_compresi or 0) + ingressi_oltre(org, ingressi_n)) * prezzo
    if org.sconto_pct:
        variabile = variabile * (100 - org.sconto_pct) / 100
    return org.canone_netto_cent + round(variabile)


def fisso_mese(org):
    """Fisso mensile in centesimi, con lo sconto: fisso facoltativo + ingressi compresi × prezzo per ingresso."""
    f = (org.ingressi_compresi or 0) * (org.per_nfc_cent or 0)
    if org.sconto_pct:
        f = f * (100 - org.sconto_pct) / 100
    return org.canone_netto_cent + round(f)


def mese_corrente(org):
    """Il mese in corso finora: (veicoli in stock in media, veicoli entrati, importo stimato)."""
    oggi = adesso()
    dal = oggi.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    a, n = uso_periodo(dal, oggi + timedelta(seconds=1), {org.id}).get(org.id, (0, 0))
    return a, n, costo(org, a, n)


def canone_mese(org):
    """Canone del mese stimato con lo stock di adesso e gli ingressi degli ultimi 30 giorni (in centesimi).
    Calcolato una volta per richiesta per tutti i dealer insieme (due query)."""
    cache = g.get("_canoni_mese")
    if cache is None:
        stock = dict(_tutte(db.session.query(Veicolo.org_id, func.count(Veicolo.id))
                            .filter(Veicolo.stato != "consegnato").group_by(Veicolo.org_id)).all())
        oggi = adesso()
        nfc = ingressi_periodo(oggi - timedelta(days=30), oggi + timedelta(seconds=1))
        cache = {"stock": stock, "nfc": nfc, "org": {}}
        g._canoni_mese = cache
    if org.id not in cache["org"]:
        cache["org"][org.id] = costo(org, cache["stock"].get(org.id, 0), cache["nfc"].get(org.id, 0)) \
            if (org.canone_cent or org.per_auto_cent or org.per_nfc_cent) else 0
    return cache["org"][org.id]


def _numero(x):
    return f"{x:g}".replace(".", ",")


def crea_rate(anno, mese):
    """Una rata per ogni cliente attivo con un prezzo, a mese finito: fisso degli ingressi compresi + veicoli in stock
    in media nel mese (almeno il minimo) + ingressi oltre i compresi. Non crea doppioni né rate per i mesi di prova.
    Ritorna quante create."""
    periodo = f"{anno}-{mese:02d}"
    gia = {p.cliente_id for p in Pagamento.query.filter_by(periodo=periodo)}
    oggi = adesso().date()
    inizio = datetime(anno, mese, 1)
    fine = datetime(anno + (mese == 12), mese % 12 + 1, 1)
    uso = uso_periodo(inizio, fine)
    n = 0
    for o in clienti(tutti=False):
        if o.id in gia or not (o.canone_cent or o.per_auto_cent or o.per_nfc_cent):
            continue
        if o.prova_fino and o.prova_fino >= date(anno, mese, 1):
            continue  # ancora in prova quel mese
        if not o.attivato_at or o.attivato_at >= fine:
            continue  # 15/12/2026: si fattura dal mese in cui il dealer è stato attivato
        a, k = uso.get(o.id, (0, 0))
        importo = costo(o, a, k)
        if not importo:
            continue
        fatt = auto_fatturate(o, a)
        auto_txt = f"{_numero(a)} veicoli in stock in media" + (f" (minimo {o.auto_minime})" if fatt > a else "")
        if o.ingressi_compresi:
            ingr_txt = f"{o.ingressi_compresi} ingressi compresi nel fisso, entrati {k}"
            oltre = ingressi_oltre(o, k)
            ingr_txt += f" ({oltre} in più)" if oltre else ""
        else:
            ingr_txt = f"{k} ingressi in stock"
        scad = fine.date() + timedelta(days=o.fatt_giorni or 30)
        db.session.add(Pagamento(cliente_id=o.id, periodo=periodo, importo_cent=importo, scadenza=max(scad, oggi),
                                 descrizione=f"{NOMI_MESI[mese - 1]} {anno}: {auto_txt} · {ingr_txt}"[:200]))
        n += 1
    return n


# ---------------------------------------------------------------- previsioni

def previsioni(mesi=12):
    """Canone mensile atteso nei prossimi mesi: clienti di oggi + nuovi clienti pesati per la fase della trattativa.
    È una stima: ogni trattativa entra dal mese del "prossimo passo" (o dal prossimo) col suo canone × probabilità."""
    base = sum(o.canone_mese_cent for o in clienti(tutti=False))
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
        self.dealer = deque(maxlen=500)   # (quando, dealer) per contare i problemi tecnici di ogni dealer

    def emit(self, record):
        try:
            self.righe.append((adesso(), record.getMessage()[:400]))
            from flask import has_request_context
            if has_request_context():
                self.dealer.append((adesso(), g.get("org_id")))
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
         f"{ddt_senza} DDT senza copia in archivio: premi Archivia ora" if ddt_senza else ""),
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


# ---------------------------------------------------------------- rete: dealer + sedi + partner (02/12/2026)

def _chiave_partner(s):
    """Stessa azienda in più concessionarie: si riconosce dalla P. IVA, se manca da nome e comune."""
    piva = "".join(ch for ch in (s.piva or "") if ch.isalnum()).upper()
    return "piva:" + piva if piva else "nome:" + " ".join((s.nome or "").lower().split()) + "|" + (s.comune or "").lower()


def con_org(org_id, funzione, *a, **k):
    """Esegue un calcolo come se si fosse dentro la concessionaria (filtro dei dati sulla sua organizzazione)."""
    mia = g.get("org_id")
    g.org_id = org_id
    try:
        return funzione(*a, **k)
    finally:
        g.org_id = mia


def _norm(t):
    return " ".join((t or "").lower().replace(",", " ").split())


def stesso_posto(a, b):
    """Due luoghi allo stesso indirizzo: stessa via e comune, oppure a meno di 60 m l'uno dall'altro."""
    if None not in (a.lat, a.lon, b.lat, b.lon):
        from .servizi import distanza_m
        if distanza_m(a.lat, a.lon, b.lat, b.lon) <= 60:
            return True
    return bool(a.indirizzo) and _norm(a.indirizzo) == _norm(b.indirizzo) and _norm(a.comune) == _norm(b.comune)


def sedi_della_rete(proprie, auto):
    """03/12/2026, richiesta dell'utente: nella mappa della rete solo la sede legale e le sedi secondarie.
    Ogni piazzale confluisce nella sua sede (quella indicata, oppure quella allo stesso indirizzo): i suoi veicoli si
    sommano lì e, se è allo stesso indirizzo, prende il nome della sede. Ritorna [(sede, [piazzali], veicoli)]."""
    sedi = [s for s in proprie if not s.e_piazzale]
    sedi.sort(key=lambda s: (not s.sede_legale, s.nome))
    gruppi = {s.id: [s, [], auto.get(s.id, 0)] for s in sedi}
    legale = next((s for s in sedi if s.sede_legale), sedi[0] if sedi else None)
    for p in proprie:
        if not p.e_piazzale:
            continue
        casa = next((s for s in sedi if stesso_posto(p, s)), None)
        if casa is None:
            casa = gruppi.get(p.sede_rif_id, [legale])[0] if (p.sede_rif_id in gruppi or legale) else None
        if casa is None:
            continue
        gruppi[casa.id][1].append(p)
        gruppi[casa.id][2] += auto.get(p.id, 0)
    return [tuple(gruppi[s.id]) for s in sedi]


def rete(org):
    """Sedi (con i loro piazzali) e veicoli, partner con i loro numeri (ultimi 30 giorni) e chi lavora anche per altri dealer."""
    from . import dashboard

    def calcola():
        sedi = Sede.query.filter(Sede.attiva.is_(True), Sede.eliminata.isnot(True)).all()
        auto = dict(db.session.query(Veicolo.sede_id, func.count()).filter(Veicolo.stato != "consegnato")
                    .group_by(Veicolo.sede_id).all())
        account = dict(db.session.query(Utente.sede_id, func.count()).filter(Utente.ruolo == "fornitore", Utente.attivo.is_(True),
                                                                            Utente.eliminato.isnot(True)).group_by(Utente.sede_id).all())
        numeri = {r["nome"]: r for r in dashboard.fornitori_30()}
        return sedi, auto, account, numeri
    sedi, auto, account, numeri = con_org(org.id, calcola)
    # in quante altre concessionarie lavora ogni partner (stessa P. IVA)
    altri = defaultdict(set)
    for s in _tutte(Sede.query.filter(Sede.tipo.in_(Sede.FORNITORI), Sede.eliminata.isnot(True))):
        altri[_chiave_partner(s)].add(s.org_id)
    nomi_org = {o.id: o.nome for o in _tutte(Organizzazione.query)}
    partner, altri_luoghi = [], []
    for s in sedi:
        riga = {"s": s, "auto": auto.get(s.id, 0), "account": account.get(s.id, 0)}
        if s.tipo == "propria":
            continue
        if s.tipo in Sede.FORNITORI:
            riga["n"] = numeri.get(s.nome, {})
            riga["altri"] = sorted(nomi_org.get(i, "") for i in altri[_chiave_partner(s)] if i != org.id)
            partner.append(riga)
        else:
            altri_luoghi.append(riga)
    partner.sort(key=lambda r: (-r["auto"], -(r["n"].get("finiti") or 0), r["s"].nome))
    proprie = [{"s": s, "piazzali": pz, "auto": n, "auto_sede": auto.get(s.id, 0),
                "auto_piazzali": {p.id: auto.get(p.id, 0) for p in pz}}
               for s, pz, n in sedi_della_rete([s for s in sedi if s.tipo == "propria"], auto)]
    punti = [{"lat": r["s"].lat, "lon": r["s"].lon, "nome": r["s"].nome, "dove": r["s"].dove or "",
              "tipo": "sede", "auto": r["auto"], "legale": bool(r["s"].sede_legale),
              "piazzali": len(r["piazzali"])}
             for r in proprie if r["s"].lat is not None and r["s"].lon is not None]
    # 12/12/2026, richiesta dell'utente: anche i partner lavorazioni sulla mappa del dealer, con un altro colore
    punti += [{"lat": r["s"].lat, "lon": r["s"].lon, "nome": r["s"].nome, "dove": r["s"].dove or "",
               "tipo": "partner", "auto": r["auto"], "condiviso": bool(r["altri"])}
              for r in partner if r["s"].lat is not None and r["s"].lon is not None]
    return {"sedi": proprie, "partner": partner, "altri": altri_luoghi, "punti": punti}


def mappa_generale(con_prova=False):
    """Mappa della rete (03/12/2026, richiesta dell'utente): solo la sede legale e le sedi secondarie di ogni dealer,
    con i veicoli dei loro piazzali. I partner restano nell'elenco sotto (condivisi da più dealer evidenziati)."""
    clienti_ok = {o.id: o for o in clienti(prova=con_prova)}
    sedi = _tutte(Sede.query.filter(Sede.attiva.is_(True), Sede.eliminata.isnot(True))).all()
    auto = dict(_tutte(db.session.query(Veicolo.sede_id, func.count()).filter(Veicolo.stato != "consegnato")
                       .group_by(Veicolo.sede_id)).all())
    gruppi = defaultdict(list)
    proprie = defaultdict(list)
    for s in sedi:
        if s.org_id not in clienti_ok:
            continue
        if s.tipo in Sede.FORNITORI and s.lat is not None:
            gruppi[_chiave_partner(s)].append(s)
        elif s.tipo == "propria":
            proprie[s.org_id].append(s)
    punti, partner = [], []
    colori = {}
    tavolozza = ["#007A4E", "#0A6CDF", "#7C3AED", "#DB2777", "#CA8A04", "#0D9488", "#E8830C", "#475569"]
    for i, oid in enumerate(sorted(clienti_ok)):
        colori[oid] = tavolozza[i % len(tavolozza)]
    for oid, elenco in proprie.items():
        for s, pz, n in sedi_della_rete(elenco, auto):
            if s.lat is None or s.lon is None:
                continue
            punti.append({"lat": s.lat, "lon": s.lon, "nome": s.nome, "dove": s.dove or "", "tipo": "sede",
                          "legale": bool(s.sede_legale), "piazzali": len(pz),
                          "dealer": clienti_ok[oid].nome, "colore": colori[oid], "auto": n,
                          "url": f"/piattaforma/cliente/{oid}?scheda=account#rete"})
    for chiave, lista in gruppi.items():
        s = lista[0]
        dealer = sorted({clienti_ok[x.org_id].nome for x in lista})
        partner.append({"nome": s.nome, "dove": s.dove or "", "tipo": Sede.TIPI.get(s.tipo, s.tipo), "dealer": dealer,
                        "auto": sum(auto.get(x.id, 0) for x in lista), "condiviso": len(dealer) > 1})
    partner.sort(key=lambda p: (not p["condiviso"], -len(p["dealer"]), -p["auto"], p["nome"]))
    legenda = [(clienti_ok[oid].nome, colori[oid]) for oid in sorted(clienti_ok, key=lambda x: clienti_ok[x].nome)]
    return {"punti": punti, "partner": partner, "legenda": legenda}


# ---------------------------------------------------------------- glossario dei termini (02/12/2026, proposta)

NOMI_PROPOSTI = {"admin": "Amministratore", "backoffice": "Ufficio logistica", "venditore": "Venditore",
                 "consegne": "Consegnatore", "preparatore": "Preparatore", "resp_commerciale": "Responsabile vendite",
                 "fornitore": "Partner lavorazioni"}

GLOSSARIO = [
    ("Chi usa Getvingo", [
        ("Dealer", "Il cliente di Getvingo: un'azienda che vende auto. È una concessionaria o un rivenditore."),
        ("Concessionaria", "Dealer con il mandato di uno o più marchi: vende auto nuove di quei marchi e usate."),
        ("Rivenditore", "Dealer senza mandato: vende soprattutto usato, spesso di più marchi."),
        ("Rete del dealer", "Il dealer con tutte le sue sedi, i piazzali e i partner con cui lavora."),
        ("Sede", "Un luogo del dealer con persone e auto (salone, officina). La sede legale è quella dei documenti."),
        ("Piazzale", "Area del dealer dove stanno le auto in attesa. Per Getvingo è una sede senza salone."),
        ("Partner lavorazioni", "Azienda esterna che lavora sulle auto: carrozzeria, officina, allestitore, detailing. "
                                "Può lavorare per più dealer: per ognuno ha un accesso suo."),
    ]),
    ("Persone del dealer (mansioni)", [
        ("Amministratore", "Gestisce il portale del dealer: persone, sedi, partner, dati aziendali."),
        ("Ufficio logistica", "Oggi \"Backoffice\": organizza spostamenti, DDT da ritirare, rientri dai partner e solleciti."),
        ("Consegnatore", "Oggi \"Consegne\": sposta le auto tra sedi e partner e le consegna al cliente."),
        ("Preparatore", "Prepara l'auto alla consegna: controllo, preparazione, lavaggio."),
        ("Venditore", "Vende le auto: vede i suoi veicoli e quelli liberi, fissa le consegne dei suoi clienti."),
        ("Responsabile vendite", "Oggi \"Responsabile commerciale\": segue i venditori, le consegne e le statistiche."),
    ]),
    ("Persone di Getvingo", [
        ("Gestore Getvingo", "Governa la piattaforma dalla console: dealer, pacchetti, prezzi, incassi, analisi."),
        ("Consulente Getvingo", "Il venditore del servizio Getvingo (non va confuso con il Venditore del dealer): "
                                "qualifica il dealer, prepara la demo, mostra il valore, segue l'onboarding."),
        ("Supporto Getvingo", "L'accesso del Gestore dentro un dealer per assistenza, solo col suo consenso."),
    ]),
    ("Parole del lavoro", [
        ("Tocco", "Avvicinare il telefono all'adesivo NFC dell'auto: aggiorna la posizione e apre quello che c'è da fare."),
        ("Movimentazione", "Uno spostamento di un'auto da un luogo all'altro, sempre con il suo DDT."),
        ("DDT da ritirare", "DDT preparato prima, che una persona incaricata prende in carico sul posto."),
        ("Lavorazione", "Il lavoro di un partner su un'auto, con la fine prevista."),
        ("Pacchetto", "Insieme di funzioni, mansioni, limiti e prezzo che il dealer acquista."),
    ]),
]


def salva_nomi_ruoli(nomi):
    org, dati = impostazioni()
    dati["nomi_ruoli"] = {k: (v or "").strip()[:40] for k, v in nomi.items() if (v or "").strip()}
    org.impostazioni = json.dumps(dati, ensure_ascii=False)


# ---------------------------------------------------------------- controllo dei dealer (06/12/2026)
# Richiesta dell'utente: per ogni dealer quanti veicoli ha in stock oggi e quanti in media nel mese (la base della fee),
# quanti hanno l'adesivo, quali funzioni del pacchetto usa davvero, quanto rende rispetto a quanto paga; poi le
# occasioni di vendita (vicini ai limiti del pacchetto), le scadenze e i dealer nuovi. Solo numeri per dealer.

FUNZIONI_USO = (   # (chiave della funzione o None = sempre compresa, nome)
    (None, "DDT"),
    ("lavorazioni", "Lavorazioni"),
    ("preparazione", "Preparazioni"),
    ("danni", "Danni"),
    ("consegne", "Consegne"),
)
ADESIVO_MINIMO_PCT = 50     # sotto questa quota di veicoli con l'adesivo il dealer usa metà prodotto
RENDE_MINIMO = 2            # risparmio stimato sotto 2 volte il canone = rischio di disdetta
VICINO_AL_LIMITE = .8       # dall'80% di un limite del pacchetto si propone quello superiore


def inizio_mese(giorno):
    return datetime(giorno.year, giorno.month, 1)


def mese_prima(inizio):
    return datetime(inizio.year - 1, 12, 1) if inizio.month == 1 else datetime(inizio.year, inizio.month - 1, 1)


def stock_per_fee(elenco, oggi=None):
    """{org_id: {...}} per calcolare la fee: veicoli in stock adesso, media del mese in corso finora, media del mese
    scorso intero, veicoli da fatturare (almeno il minimo) e importo del mese scorso con il prezzo del dealer."""
    oggi = oggi or adesso()
    ids = {o.id for o in elenco}
    dal = inizio_mese(oggi)
    prima = mese_prima(dal)
    adesso_n = dict(_tutte(db.session.query(Veicolo.org_id, func.count(Veicolo.id))
                           .filter(Veicolo.stato != "consegnato").group_by(Veicolo.org_id)).all())
    corso = uso_periodo(dal, oggi + timedelta(seconds=1), ids)
    scorso = uso_periodo(prima, dal, ids)
    suggeriti = ingressi_suggeriti(elenco, oggi)
    out = {}
    for o in elenco:
        a_c, nfc_c = corso.get(o.id, (0, 0))
        a_s, nfc_s = scorso.get(o.id, (0, 0))
        con_prezzo = bool(o.canone_cent or o.per_auto_cent or o.per_nfc_cent)
        out[o.id] = {
            "oggi": adesso_n.get(o.id, 0), "media": a_c, "ingressi": nfc_c, "compresi": o.ingressi_compresi or 0,
            "oltre": ingressi_oltre(o, nfc_c), "oltre_scorso": ingressi_oltre(o, nfc_s),
            "suggeriti": suggeriti.get(o.id), "fisso": fisso_mese(o),
            "media_scorso": a_s, "ingressi_scorso": nfc_s, "minimo": o.auto_minime or 0,
            "fatturati": auto_fatturate(o, a_c), "fatturati_scorso": auto_fatturate(o, a_s),
            "importo": costo(o, a_c, nfc_c) if con_prezzo else None,
            "importo_scorso": costo(o, a_s, nfc_s) if con_prezzo else None,
        }
    return out, dal, prima


def adesivi_in_stock():
    """{org_id: (veicoli in stock, di cui con l'adesivo)}."""
    q = db.session.query(Veicolo.org_id, func.count(Veicolo.id), func.count(Tag.id)) \
        .outerjoin(Tag, Tag.veicolo_id == Veicolo.id).filter(Veicolo.stato != "consegnato").group_by(Veicolo.org_id)
    return {org_id: (n, t) for org_id, n, t in _tutte(q).all()}


def funzioni_usate(elenco, dal):
    """{org_id: (usate, comprese, non usate)}: le funzioni del pacchetto usate almeno una volta dal giorno dato."""
    from . import funzioni as funzioni_mod
    uso = {
        None: _per_org(Ddt.org_id, Ddt.emesso_at >= dal),
        "lavorazioni": _per_org(Movimento.org_id, Movimento.partenza_at >= dal, Movimento.lavorazione != "",
                                Movimento.lavorazione != Movimento.NESSUNA),
        "preparazione": _per_org(Preparazione.org_id, Preparazione.creata_at >= dal),
        "danni": _per_org(Danno.org_id, Danno.segnalato_at >= dal),
        "consegne": _per_org(Veicolo.org_id, Veicolo.consegnato_at >= dal),
    }
    out = {}
    for o in elenco:
        accese = funzioni_mod.stato(o)
        comprese = [(k, nome) for k, nome in FUNZIONI_USO if k is None or accese.get(k, True)]
        usate = [nome for k, nome in comprese if uso[k].get(o.id, 0)]
        out[o.id] = (len(usate), len(comprese), [nome for _, nome in comprese if nome not in usate])
    return out


def rende(n, canone_cent, ip=None):
    """Quante volte il risparmio stimato degli ultimi 30 giorni copre il canone del mese (None senza canone)."""
    if not canone_cent:
        return None
    r = risparmio(n.get("ddt_30", 0), n.get("tocchi_30", 0), ip)
    return round(r["euro"] * 100 / canone_cent, 1)


def errori_per_dealer():
    """{org_id: errori del portale da quando è acceso} (in memoria: si azzerano a ogni riavvio)."""
    out = defaultdict(int)
    for _, org_id in ERRORI.dealer:
        if org_id:
            out[org_id] += 1
    return out


def occasioni(elenco, n, fee):
    """Dealer vicini a un limite del pacchetto (dall'80%), con il pacchetto superiore e quanto costerebbe in più."""
    from .models import Piano
    from . import vendite
    piani = Piano.query.order_by(Piano.ordine, Piano.id).all()
    nomi = [p.nome for p in piani]
    sedi = _per_org(Sede.org_id, Sede.tipo == "propria")
    tag = _per_org(Tag.org_id, ~Tag.codice.like("%-P%"))
    out = []
    for o in elenco:
        if not o.attiva:
            continue
        base = (o.piano or "").replace(" (su misura)", "")
        piano = piani[nomi.index(base)] if base in nomi else None
        limiti = [("veicoli in stock", n.get(o.id, {}).get("auto", 0), o.limite_auto),
                  ("account", n.get(o.id, {}).get("utenti", 0), o.limite_utenti),
                  ("adesivi", tag.get(o.id, 0), o.limite_adesivi),
                  ("sedi e piazzali", sedi.get(o.id, 0), piano.sedi_incluse if piano else None)]
        vicini = [(nome, usati, lim) for nome, usati, lim in limiti if lim and usati >= lim * VICINO_AL_LIMITE]
        if not vicini:
            continue
        dopo = None
        if piano and piano in piani and piani.index(piano) + 1 < len(piani):
            dopo = piani[piani.index(piano) + 1]
        piu = None
        if dopo:
            f = fee.get(o.id, {})
            piu = dopo.prezzo_per(f.get("oggi", 0), f.get("ingressi_scorso", 0)) - canone_mese(o)
        out.append({"o": o, "vicini": vicini, "dopo": dopo, "piu": piu})
    return out


def scadenze(elenco, giorni=30, oggi=None):
    """Fine della prova e rinnovo annuale del contratto (anniversario di contratto_dal) nei prossimi giorni."""
    oggi = oggi or adesso().date()
    fino = oggi + timedelta(days=giorni)
    out = []
    for o in elenco:
        if not o.attiva:
            continue
        if o.prova_fino and oggi <= o.prova_fino <= fino:
            out.append({"o": o, "quando": o.prova_fino, "cosa": "Fine della prova"})
        if o.contratto_dal:
            try:
                rinnovo = o.contratto_dal.replace(year=oggi.year)
            except ValueError:   # 29 febbraio
                rinnovo = o.contratto_dal.replace(year=oggi.year, day=28)
            if rinnovo < oggi:
                try:
                    rinnovo = rinnovo.replace(year=oggi.year + 1)
                except ValueError:
                    rinnovo = rinnovo.replace(year=oggi.year + 1, day=28)
            if rinnovo <= fino and rinnovo > o.contratto_dal:
                out.append({"o": o, "quando": rinnovo, "cosa": "Rinnovo del contratto"})
    return sorted(out, key=lambda x: x["quando"])


def dealer_nuovi(elenco, passi, giorni=60, oggi=None):
    """Dealer entrati negli ultimi giorni, con i passi dell'avvio: è il momento in cui se ne perdono di più."""
    oggi = oggi or adesso()
    out = []
    for o in elenco:
        if o.creata_at and o.creata_at >= oggi - timedelta(days=giorni):
            p = passi.get(o.id, {})
            mancano = [nome for k, nome, _ in PASSI_AVVIO if not p.get(k)]
            out.append({"o": o, "giorni": (oggi.date() - o.creata_at.date()).days, "avvio": percento_avvio(p),
                        "mancano": mancano})
    return sorted(out, key=lambda x: x["avvio"])


def migra_percorso():
    """15/12/2026, una volta sola: i dealer che col vecchio avvio erano già "Attivi" restano attivi (attivato_at) e
    chi aveva finito il vecchio avvio ha la formazione segnata come fatta (passo nuovo)."""
    from .models import Prospect
    org_g, dati = impostazioni()
    if dati.get("percorso_v1"):
        return 0
    vecchi_passi = ("azienda", "sedi", "utenti", "vettore", "adesivi", "auto", "ddt", "arrivo")
    oggi, n = adesso().date(), 0
    passi = avvio()
    for o in clienti(prova=True):
        p = passi.get(o.id, {})
        finito = bool(p) and all(p.get(k) for k in vecchi_passi)
        if finito and not p.get("formazione"):
            segna_formazione(o, True)
        if finito and not o.attivato_at and not (o.prova_fino and o.prova_fino >= oggi):
            o.attivato_at = adesso()
            n += 1
    # le trattative con le spunte a mano: niente da spostare (la lista unica si calcola dai dati)
    del Prospect
    dati["percorso_v1"] = True
    org_g.impostazioni = json.dumps(dati, ensure_ascii=False)
    return n

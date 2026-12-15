"""Vendite e onboarding (02/12/2026, richiesta dell'utente): pacchetti proposti con i prezzi, pacchetto consigliato,
calcolo del valore per il cliente (tempo e soldi risparmiati) e demo creata in tempo reale con i dati dell'azienda.

Prezzi: PROPOSTA da validare (ricerca di mercato in GETVINGO/knowledge/ricerca-mercato-console-v1.txt): canone
mensile per sede, prima sede compresa, con una fascia di veicoli e adesivi compresi; attivazione una tantum con il kit
di adesivi; con il pagamento annuale due mesi gratis. Tutto modificabile in console → Piani.
"""
import json
import secrets
from datetime import timedelta

from flask import g

from . import accessi, console, funzioni, servizi
from .models import Azienda, Organizzazione, Piano, Sede, Utente, Veicolo, adesso, db

TUTTE = [c[0] for c in funzioni.CATALOGO]

# 03/12/2026, scelta dell'utente (sostituisce fisso + auto movimentate): niente fisso mensile; attivazione una tantum
# + una quota al mese per ogni veicolo in stock (media giornaliera, con un minimo di veicoli fatturati) + 0,50 € per
# ogni adesivo NFC attivato.
# 03/12/2026, richiesta dell'utente: pacchetti a scalini.
#  - Piazzale (base): DDT, auto in stock dal telefono, danni, Trova l'auto, 10 account per le lavorazioni esterne;
#    niente preparazioni né calendari.
#  - Dealer: + preparazioni, DDT multiplo, calendari, trasferimento ad altro dealer, account backoffice e venditore.
#  - Gruppo (il più completo): + responsabile commerciale con statistiche e generazione file.
#  - Assistente IA tolto da tutti, per il momento.
# chiave, nome, a chi, descrizione, fisso €/mese, € per veicolo in stock al mese, € per NFC attivato, veicoli minimi
# fatturati, account, adesivi compresi (tetto di sicurezza), attivazione €, sedi comprese, mansioni comprese
# (None = tutte), account massimi per mansione, funzioni accese
BASE = ["lavorazioni", "danni", "trova_auto", "adesivi_telefono"]
SECONDO = BASE + ["preparazione", "consegne", "calendario", "ddt_multiplo", "trasferimento", "catalogo"]
COMPLETO = SECONDO + ["statistiche", "file", "import_gestionale"]
# 08/12/2026, scelta dell'utente: nomi generici Start · Pro · Max (prima Piazzale · Dealer · Gruppo: un dealer grande
# può prendere anche solo lo Start). € per NFC = PREZZO PER INGRESSO in stock: il fisso mensile = ingressi compresi ×
# prezzo, gli ingressi oltre i compresi si pagano allo stesso prezzo.
PACCHETTI = [
    ("start", "Start", "tutti",
     "Le basi: DDT con un tocco, auto in stock dal telefono, danni, Trova l'auto e 10 account per le lavorazioni esterne.",
     0, 1.80, 0.50, 40, 15, 300, 499, 1, ["consegne", "fornitore"], {"fornitore": 10}, BASE),
    ("pro", "Pro", "tutti",
     "Aggiunge preparazioni, calendari, DDT multiplo, trasferimento ad altro dealer e gli account backoffice e venditore.",
     0, 1.50, 0.50, 100, 40, 1000, 999, 3, ["consegne", "fornitore", "preparatore", "backoffice", "venditore"], {}, SECONDO),
    ("max", "Max", "tutti",
     "Il più completo: aggiunge il responsabile commerciale con statistiche e generazione dei file (Excel).",
     0, 1.00, 0.50, 500, None, None, 1999, 10, None, {}, COMPLETO),
]
VERSIONE_PACCHETTI = 4  # i pacchetti proposti già creati si aggiornano una volta (3: prezzo per stock; 4: Start/Pro/Max)
NOMI_VECCHI = {"Piazzale": "Start", "Dealer": "Pro", "Gruppo": "Max"}
# Sempre comprese, in ogni pacchetto: non sono funzioni da accendere o spegnere
SEMPRE = ["Tocca l'adesivo NFC", "DDT automatico con le firme", "Auto in stock dal telefono", "Mappa dei veicoli"]
TIPO_PREZZO = ("Attivazione una tantum (avvio e formazione) + un fisso mensile = ingressi in stock compresi al mese "
               "(stimati su nuove, usate acquistate e permute) × prezzo per ingresso + una quota al mese per ogni "
               "veicolo in stock (media giornaliera del mese, con un minimo di veicoli fatturati). Se in un mese entrano "
               "più veicoli di quelli compresi, quelli in più si pagano allo stesso prezzo; se ne entrano meno il fisso "
               "resta. Il pacchetto fissa i prezzi di base; ogni dealer può avere i suoi.")
AUTO_PER_SEDE = 100  # stima: veicoli in stock per sede (per la stima del costo mensile del pacchetto)


def crea_pacchetti(sovrascrivi=False):
    """Crea (o riporta ai valori proposti) i pacchetti prestabiliti. Ritorna quanti ne ha toccati."""
    n = 0
    for i, (chiave, nome, destinato, descr, fisso, per_auto, per_nfc, minime, account, adesivi, attiv, sedi, ruoli,
            massimi, accese) in enumerate(PACCHETTI):
        p = Piano.query.filter_by(nome=nome).first()
        if p is not None and not sovrascrivi:
            continue
        if p is None:
            p = Piano(nome=nome)
            db.session.add(p)
        p.descrizione, p.destinato, p.ordine = descr, destinato, i
        p.canone_cent, p.per_auto_cent, p.per_nfc_cent = fisso * 100, round(per_auto * 100), round(per_nfc * 100)
        p.auto_minime = minime
        p.per_sede_cent, p.sedi_incluse = None, sedi
        p.limite_auto, p.limite_utenti, p.adesivi_inclusi, p.attivazione_cent = None, account, adesivi, attiv * 100
        p.ruoli = salva_ruoli(ruoli, massimi)
        p.funzioni = json.dumps({k: k in accese for k in TUTTE})
        n += 1
    return n


def aggiorna_pacchetti():
    """Una volta sola per versione: i pacchetti proposti già creati prendono i contenuti nuovi (03/12/2026)."""
    org, dati = console.impostazioni()
    if dati.get("versione_pacchetti", 1) >= VERSIONE_PACCHETTI:
        return 0
    prima = dati.get("versione_pacchetti", 1)
    if prima < 4:
        rinomina_pacchetti()  # 08/12/2026: solo i nomi, i prezzi ritoccati in Pacchetti e prezzi restano
    n = crea_pacchetti(sovrascrivi=True) if prima < 3 and Piano.query.first() else 0
    if dati.get("versione_pacchetti", 1) < 3:
        listino_ai_clienti()
    if dati.get("versione_pacchetti", 1) < 4:
        assegna_ingressi_compresi()
    dati["versione_pacchetti"] = VERSIONE_PACCHETTI
    org.impostazioni = json.dumps(dati, ensure_ascii=False)
    return n


def rinomina_pacchetti():
    """08/12/2026: Piazzale → Start, Dealer → Pro, Gruppo → Max, anche sui dealer ("Dealer (su misura)" → "Pro (su misura)")."""
    for vecchio, nuovo in NOMI_VECCHI.items():
        p = Piano.query.filter_by(nome=vecchio).first()
        if p is not None and Piano.query.filter_by(nome=nuovo).first() is None:
            p.nome = nuovo
    for o in Organizzazione.query.execution_options(tutte_le_organizzazioni=True).filter(Organizzazione.piano != ""):
        for vecchio, nuovo in NOMI_VECCHI.items():
            if o.piano == vecchio or (o.piano or "").startswith(vecchio + " "):
                o.piano = nuovo + o.piano[len(vecchio):]
                break


def nome_vecchio(nome):
    """Il nome vecchio (Piazzale, Dealer, Gruppo) se `nome` è uno di loro scritto in qualsiasi modo, altrimenti None."""
    pulito = " ".join((nome or "").split()).lower()
    return next((v for v in NOMI_VECCHI if v.lower() == pulito), None)


def pulisci_nomi_vecchi():
    """12/12/2026, richiesta dell'utente ("non devo vedere Piazzale, Dealer, Gruppo"): a ogni avvio, non una volta sola.
    Un pacchetto col nome vecchio diventa quello nuovo; se il nuovo c'è già, i dealer e le trattative passano al nuovo
    e il vecchio si toglie. Anche i nomi scritti sui dealer ("Dealer (su misura)" → "Pro (su misura)"). Ritorna quanti."""
    from .models import Prospect
    n = 0
    for vecchio, nuovo in NOMI_VECCHI.items():
        # 15/12/2026: anche scritto con maiuscole o spazi diversi ("piazzale ", "DEALER")
        p = next((x for x in Piano.query.all() if nome_vecchio(x.nome) == vecchio), None)
        if p is None:
            continue
        q = Piano.query.filter_by(nome=nuovo).first()
        if q is None:
            p.nome = nuovo
        else:
            for t in Prospect.query.filter_by(piano_id=p.id):
                t.piano_id = q.id
            db.session.delete(p)
        n += 1
    for o in Organizzazione.query.execution_options(tutte_le_organizzazioni=True).filter(Organizzazione.piano != ""):
        for vecchio, nuovo in NOMI_VECCHI.items():
            if o.piano == vecchio or (o.piano or "").startswith(vecchio + " "):
                o.piano = nuovo + o.piano[len(vecchio):]
                n += 1
                break
    for p in Piano.query:
        for vecchio, nuovo in NOMI_VECCHI.items():
            for campo in ("descrizione", "destinato"):
                v = getattr(p, campo) or ""
                if f"pacchetto {vecchio}" in v or f"del {vecchio}" in v:
                    setattr(p, campo, v.replace(f"pacchetto {vecchio}", f"pacchetto {nuovo}").replace(f"del {vecchio}", f"del {nuovo}"))
                    n += 1
    return n


def assegna_ingressi_compresi():
    """08/12/2026: ai dealer con un prezzo e senza ingressi compresi si dà la stima (media degli ultimi mesi o, se non
    c'è, lo stock di oggi diviso 2,5: lo stock si rinnova in circa due mesi e mezzo). Ritorna quanti."""
    elenco = [o for o in Organizzazione.query.execution_options(tutte_le_organizzazioni=True)
              if not o.piattaforma and o.per_nfc_cent and o.ingressi_compresi is None]
    if not elenco:
        return 0
    suggeriti = console.ingressi_suggeriti(elenco)
    stock = console.stock_oggi()
    for o in elenco:
        o.ingressi_compresi = suggeriti.get(o.id) or ingressi_da_stock(max(stock.get(o.id, 0), o.auto_minime or 0))
    return len(elenco)


def ingressi_da_stock(stock):
    """Ingressi al mese stimati dallo stock quando non c'è altro: lo stock si rinnova in circa due mesi e mezzo."""
    return max(1, round((stock or 0) / 2.5))


def listino_ai_clienti():
    """03/12/2026, cambio del tipo di prezzo: i dealer con un pacchetto applicato così com'è (non "su misura") prendono
    il prezzo nuovo del pacchetto; quelli su misura restano come sono. Ritorna quanti."""
    piani = {p.nome: p for p in Piano.query}
    n = 0
    for o in Organizzazione.query.execution_options(tutte_le_organizzazioni=True).filter(Organizzazione.piano.in_(list(piani))):
        p = piani[o.piano]
        o.canone_cent, o.per_auto_cent, o.per_nfc_cent = p.canone_cent, p.per_auto_cent, p.per_nfc_cent
        o.auto_minime, o.attivazione_cent = p.auto_minime, p.attivazione_cent
        n += 1
    return n


def salva_ruoli(ruoli, massimi=None):
    """Mansioni comprese (None = tutte) e account massimi per mansione, in Piano.ruoli."""
    massimi = {k: int(v) for k, v in (massimi or {}).items() if v}
    if not massimi:
        return json.dumps(ruoli) if ruoli is not None else None
    return json.dumps({"ruoli": ruoli, "max": massimi})


def _leggi_ruoli(p):
    try:
        dati = json.loads(p.ruoli) if p.ruoli else None
    except ValueError:
        return None
    return dati if isinstance(dati, dict) else {"ruoli": dati, "max": {}}


def ruoli_piano(p):
    dati = _leggi_ruoli(p)
    return dati.get("ruoli") if dati else None


def massimi_piano(p):
    """{mansione: account massimi} del pacchetto (es. 10 Partner lavorazioni nel Piazzale)."""
    dati = _leggi_ruoli(p)
    return {k: v for k, v in (dati.get("max") or {}).items() if v} if dati else {}


def stima_mensile(p):
    """Stima del costo al mese con tutte le sedi comprese in uso: 100 veicoli in stock per sede, ingressi al mese
    = stock / 2,5 (lo stock si rinnova in circa due mesi e mezzo)."""
    sedi = p.sedi_incluse or 1
    auto = max(sedi * AUTO_PER_SEDE, p.auto_minime or 0)
    ingressi = ingressi_da_stock(auto)
    cent = p.prezzo_per(auto, ingressi)
    return {"sedi": sedi, "auto": auto, "ingressi": ingressi, "cent": cent}


def funzioni_ordinate(piani, stati):
    """Righe dell'elenco dei pacchetti: prima le funzioni comprese in tutti, poi le altre dal pacchetto più piccolo;
    fuori quelle spente in tutti (es. Assistente IA, strumenti per i test). [(voce del catalogo, in tutti?)]"""
    righe = []
    for c in funzioni.CATALOGO:
        dentro = [stati[p.id].get(c[0], True) for p in piani]
        if not any(dentro):
            continue
        primo = next(i for i, x in enumerate(dentro) if x)
        righe.append((0 if all(dentro) else 1, primo, c, all(dentro)))
    righe.sort(key=lambda r: (r[0], r[1]))
    return [(r[2], r[3]) for r in righe]


def consiglia(tipo, sedi, veicoli):
    """Pacchetto consigliato: piccolo o solo piazzale → Start; più sedi di quelle del Pro → Max; il resto → Pro.
    È solo un consiglio: un dealer grande può prendere anche lo Start."""
    piani = {p.nome: p for p in Piano.query.all()}
    if (sedi or 1) > 3 or (veicoli or 0) > 250:
        nome = "Max"
    elif tipo == "rivenditore" and (veicoli or 0) <= 60 and (sedi or 1) <= 1:
        nome = "Start"
    else:
        nome = "Pro"
    return piani.get(nome) or next(iter(sorted(piani.values(), key=lambda p: p.ordine or 0)), None)


def ingressi_stimati(p):
    """Ingressi in stock al mese di una trattativa (08/12/2026, richiesta dell'utente): nuove + usate acquistate +
    permute dalle consegne, con i dati del dealer o quelli proposti."""
    d, _ = dati_analisi(p)
    return round(d["nuove_mese"] + d["usate_acquistate"] + d["vendute_mese"] * d["permute_pct"] / 100)


def valore(movimentazioni_mese, ricerche_giorno, ipotesi=None, canone_cent=0):
    """Tempo e soldi risparmiati al mese (stima): DDT compilati a mano + auto cercate in piazzale."""
    ip = ipotesi or console.ipotesi()
    minuti = (movimentazioni_mese or 0) * ip["minuti_ddt"] + (ricerche_giorno or 0) * 21 * ip["minuti_ricerca"]
    ore = minuti / 60
    euro = ore * ip["costo_ora"]
    canone = (canone_cent or 0) / 100
    return {"ore": round(ore, 1), "euro": round(euro), "anno": round(euro * 12), "canone": round(canone),
            "netto": round(euro - canone), "volte": round(euro / canone, 1) if canone else None,
            "giorni": round(ore / 8, 1)}


# ---------------------------------------------------------------- statistiche della proposta (03/12/2026)

# 03/12/2026, richiesta dell'utente: report per ogni dealer da acquisire con il risparmio di TEMPO (si trovano prima
# le vetture, si telefona meno, i DDT si fanno da soli…) e quindi di DENARO. Attività per attività: quante volte al
# mese, minuti oggi, minuti con Getvingo. Dati chiesti al dealer (vuoti = valore proposto).
# chiave, etichetta, unità, valore proposto (funzione del prospect)
DATI_ANALISI = [
    ("telefonate_interne", "Telefonate o messaggi tra colleghi per sapere dov'è un veicolo o se è pronto",
     "in un giorno, tutto il dealer", lambda p: max(2, (p.persone_n or 3) * 2)),
    ("lavori_partner", "Veicoli mandati ai partner (carrozzeria, officina, lavaggio…)", "in un mese",
     lambda p: max(1, round((p.movimentazioni_mese or 30) / 3))),
    ("telefonate_lavoro", "Telefonate al partner per sapere a che punto è un lavoro", "per ogni veicolo", lambda p: 2),
    ("vendute_mese", "Veicoli consegnati ai clienti", "in un mese", lambda p: max(1, round((p.auto_stimate or 40) / 2.5))),
    # 08/12/2026, richiesta dell'utente: gli ingressi in stock al mese fanno il fisso mensile (nuove + usate acquistate
    # + permute dalle consegne). Vuoti = proposti in dati_analisi dalle consegne al mese (stock stabile)
    ("nuove_mese", "Veicoli nuovi che entrano in stock (dalla casa o da altri dealer)", "in un mese", lambda p: None),
    ("usate_acquistate", "Usati acquistati (da privati, aste, altri commercianti)", "in un mese", lambda p: None),
    ("permute_pct", "Consegne con un usato preso in permuta", "% delle consegne", lambda p: 30),
    # 05/12/2026: i minuti di oggi del dealer (prima valevano per tutti le ipotesi della console)
    ("minuti_ddt", "Minuti per compilare a mano un DDT, oggi", "minuti per DDT", lambda p: None),
    ("minuti_ricerca", "Minuti per trovare un veicolo in piazzale, oggi", "minuti per ricerca", lambda p: None),
    ("costo_ora", "Costo aziendale di un'ora di lavoro di un addetto", "€ l'ora", lambda p: None),
    ("margine_auto", "Margine lordo medio su un veicolo venduto", "€ per veicolo", lambda p: 900),
]

# 04/12/2026, richiesta dell'utente ("rendi tutte le richieste più precise": una trattativa aveva 250 ricerche al giorno,
# cioè 5.250 al mese): ogni domanda al dealer con il periodo e chi conta, un esempio, cosa non contare, il valore
# massimo credibile e, per i numeri al giorno, quante volte fanno in un mese. Usato dai moduli (macro `domanda`) e dai
# controlli (`dati_fuori_scala`).
DOMANDE = {
    "sedi": {"etichetta": "Sedi e piazzali dove tiene i veicoli", "unita": "luoghi",
             "aiuto": "Ogni indirizzo diverso: sede, piazzali, magazzini. Es. una sede e due piazzali = 3.", "max": 30},
    "auto_stimate": {"etichetta": "Veicoli in stock oggi, in tutte le sedi", "unita": "veicoli",
                     "aiuto": "Nuovi, usati e commerciali presenti adesso, anche quelli dai partner. Non le auto vendute in un anno.",
                     "max": 5000},
    "movimentazioni_mese": {"etichetta": "Spostamenti con DDT in un mese", "unita": "DDT al mese",
                            "aiuto": "Ogni veicolo che esce con un documento: verso un'altra sede, un partner o un cliente. Andata e ritorno = 2.",
                            "max": 3000},
    "ricerche_giorno": {"etichetta": "Volte in un giorno che qualcuno va a cercare un veicolo in piazzale",
                        "unita": "al giorno, tutto il dealer", "giorno": True, "max": 80,
                        "aiuto": "Quante volte, in una giornata normale, una persona deve andare a cercare un'auto di cui non sa il posto. Non è il numero di auto in piazzale né un numero al mese. Es. 10–20 per un piazzale da 150 veicoli."},
    "persone_n": {"etichetta": "Persone che spostano, preparano o consegnano i veicoli", "unita": "persone",
                  "aiuto": "Addetti al piazzale, preparatori, autisti, consegnatori. Non contare venditori e amministrazione.",
                  "max": 200},
    "partner_n": {"etichetta": "Partner a cui manda i veicoli di solito", "unita": "partner",
                  "aiuto": "Carrozzerie, officine, allestitori, lavaggi con cui lavora almeno una volta al mese.", "max": 100},
    "telefonate_interne": {"giorno": True, "max": 100,
                           "aiuto": "Somma di tutti i colleghi in una giornata: \"dov'è la Golf?\", \"la 2008 è pronta?\". Es. 3 persone × 4 = 12."},
    "lavori_partner": {"max": 1000, "aiuto": "Ogni veicolo che va da un partner per un lavoro, contato una volta (non andata e ritorno)."},
    "telefonate_lavoro": {"max": 10, "aiuto": "In media, per un veicolo dal partner. Es. 2: una a metà lavoro, una per sapere se è pronto."},
    "vendute_mese": {"max": 1000, "aiuto": "Consegne al cliente finale in un mese normale, nuovo e usato."},
    "nuove_mese": {"max": 1000, "aiuto": "Auto e commerciali nuovi che arrivano in un mese normale: dalla casa madre, dall'importatore o da un altro dealer. Un rivenditore di solito 0."},
    "usate_acquistate": {"max": 1000, "aiuto": "Usati comprati in un mese normale, senza contare le permute: da privati, aste, noleggiatori, altri commercianti."},
    "permute_pct": {"max": 100, "aiuto": "Su 10 consegne, quante lasciano un usato in permuta. Es. 3 su 10 = 30%."},
    "minuti_ddt": {"min": 1, "max": 30, "aiuto": "Dal foglio vuoto al DDT firmato: dati del veicolo, tratta, vettore, firme. Di solito 8–15 minuti."},
    "minuti_ricerca": {"min": 1, "max": 30, "aiuto": "Da quando si parte a cercarlo a quando lo si trova, in media. Di solito 5–10 minuti."},
    "costo_ora": {"min": 10, "max": 80, "aiuto": "Stipendio lordo più contributi, diviso le ore lavorate. Di solito tra 22 e 35 €."},
    "margine_auto": {"max": 20000, "aiuto": "Quanto resta in media al dealer su un veicolo venduto, prima delle spese fisse."},
}
for _k, _et, _un, _ in DATI_ANALISI:
    DOMANDE[_k].setdefault("etichetta", _et)
    DOMANDE[_k].setdefault("unita", _un)


def dati_fuori_scala(p, d=None):
    """Avvisi sui numeri poco credibili (probabile errore di periodo o di cosa si conta). Non blocca nulla."""
    stock = p.auto_stimate or 0
    avvisi = []
    for k in ("sedi", "auto_stimate", "movimentazioni_mese", "ricerche_giorno", "persone_n", "partner_n"):
        v = getattr(p, k) or 0
        if v > DOMANDE[k]["max"]:
            avvisi.append(f"{DOMANDE[k]['etichetta']}: {_f(v)} è oltre il massimo credibile ({_f(DOMANDE[k]['max'])})")
    ric = p.ricerche_giorno or 0
    if ric and stock and ric > max(30, stock / 3):
        avvisi.append(f"{_f(ric)} ricerche al giorno su {_f(stock)} veicoli in stock (= {_f(ric * 21)} al mese): "
                      "è il numero di un solo giorno per tutto il dealer, non le auto in piazzale o un numero al mese?")
    if p.movimentazioni_mese and stock and p.movimentazioni_mese > stock * 3:
        avvisi.append(f"{_f(p.movimentazioni_mese)} DDT al mese su {_f(stock)} veicoli: più di 3 spostamenti per veicolo ogni mese")
    if d:
        for k, *_ in DATI_ANALISI:
            q = DOMANDE[k]
            if d[k] > q["max"] or d[k] < q.get("min", 0):
                avvisi.append(f"{q['etichetta']}: {_f(d[k], 1 if d[k] % 1 else 0)} {q['unita']} è fuori scala")
        if p.persone_n and d["telefonate_interne"] > p.persone_n * 15:
            avvisi.append(f"{_f(d['telefonate_interne'])} telefonate tra colleghi al giorno per {p.persone_n} persone: "
                          "più di 15 a testa")
        if p.movimentazioni_mese and d["lavori_partner"] > p.movimentazioni_mese:
            avvisi.append("Più veicoli mandati ai partner che spostamenti con DDT al mese: ogni invio al partner è un DDT")
        if stock and d["vendute_mese"] > stock * 1.5:
            avvisi.append(f"{_f(d['vendute_mese'])} consegne al mese con {_f(stock)} veicoli in stock")
    return avvisi

# chiave, attività, icona, minuti oggi, minuti con Getvingo, frase per il dealer
ATTIVITA = [
    ("ricerca", "Trovare le vetture in piazzale", "pin", None, 1,
     "Ogni auto è sulla mappa con la sua posizione e il telefono porta fino a lei: niente più giri del piazzale."),
    ("interne", "Telefonate tra colleghi (dov'è, è pronta?)", "chat", 3, 0.5,
     "Dove si trova un'auto, chi l'ha spostata e a che punto è lo vedono tutti in Getvingo, senza chiedere."),
    ("ddt", "Compilare i DDT", "doc", None, 1,
     "Il DDT si fa con un tocco sull'adesivo: dati dell'auto, tratta e vettore già compilati, firme col dito."),
    ("archivio", "Archiviare e ritrovare i documenti", "archivio", 3, 0.3,
     "I DDT firmati restano archiviati in Getvingo e si ritrovano in un attimo per telaio, targa o numero."),
    ("partner", "Telefonate ai partner per lo stato dei lavori", "chiave", 5, 1,
     "L'avanzamento di carrozzerie e officine si vede in Getvingo e i ritardi si sollecitano da lì."),
    ("consegne", "Coordinare preparazione e consegna", "bandiera", 8, 2,
     "Preparazioni e consegne sono a calendario: chi prepara sa cosa fare e il venditore sa quando l'auto è pronta."),
]


def ricerche_giorno(p):
    """Volte al giorno che si cerca un'auto in piazzale: quelle date dal dealer o, se mancano, una proposta prudente
    (una ricerca al giorno ogni 10 veicoli in stock, da 5 a 30). 04/12/2026, richiesta dell'utente: senza il dato la
    stima del valore delle ore perse a cercare le auto spariva dal report e dalle statistiche."""
    if p.ricerche_giorno:
        return p.ricerche_giorno
    return min(30, max(5, round((p.auto_stimate or 0) / 10)))


def dati_analisi(p, ip=None):
    """{chiave: valore} dei dati della trattativa per il report, con i valori proposti dove mancano, e l'elenco delle
    chiavi proposte (non date dal dealer)."""
    ip = ip or console.ipotesi()
    try:
        salvati = json.loads(p.analisi or "{}")
    except ValueError:
        salvati = {}
    out, proposti = {}, []
    for k, _, _, base in DATI_ANALISI:
        v = salvati.get(k)
        if v in (None, ""):
            v = base(p)
            if v is None and k in ("costo_ora", "minuti_ddt", "minuti_ricerca"):
                v = ip[k]
            proposti.append(k)
        if v is None:
            continue
        out[k] = float(v)
    # 08/12/2026: nuove e usate acquistate proposte dalle consegne al mese (stock stabile: entra quanto esce)
    vend, perm = out["vendute_mese"], out["permute_pct"]
    if "nuove_mese" not in out:
        out["nuove_mese"] = 0.0 if p.tipo_cliente == "rivenditore" else float(round(vend * 0.5))
    if "usate_acquistate" not in out:
        out["usate_acquistate"] = float(max(0, round(vend - out["nuove_mese"] - vend * perm / 100)))
    if not p.ricerche_giorno:
        proposti.append("ricerche_giorno")
    return out, proposti


def _f(n, dec=0):
    """Numero all'italiana: 1.234 o 1.234,5."""
    return f"{n:,.{dec}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def argomenti_trattativa(p, ip, d, proposti=()):
    """Il tempo risparmiato attività per attività e quanto vale: volte al mese, minuti oggi e con Getvingo, ore e euro."""
    volte = {"ricerca": ricerche_giorno(p) * 21, "interne": d["telefonate_interne"] * 21,
             "ddt": p.movimentazioni_mese or 0, "archivio": p.movimentazioni_mese or 0,
             "partner": d["lavori_partner"] * d["telefonate_lavoro"], "consegne": d["vendute_mese"]}
    minuti_oggi = {"ricerca": d["minuti_ricerca"], "ddt": d["minuti_ddt"]}
    # da quali dati viene ogni riga: se uno è proposto (non detto dal dealer) la riga lo segnala
    fonti = {"ricerca": ("ricerche_giorno", "minuti_ricerca"), "interne": ("telefonate_interne",),
             "ddt": ("minuti_ddt",), "archivio": (), "partner": ("lavori_partner", "telefonate_lavoro"),
             "consegne": ("vendute_mese",)}
    out = []
    for k, titolo, icona, oggi, con, frase in ATTIVITA:
        oggi = minuti_oggi.get(k, oggi)
        n = volte[k]
        if not n:
            continue
        ore_oggi = n * oggi / 60
        ore_con = n * con / 60
        ore = ore_oggi - ore_con
        out.append({"chiave": k, "titolo": titolo, "icona": icona, "volte": round(n), "min_oggi": oggi, "min_con": con,
                    "ore_oggi": round(ore_oggi, 1), "ore_con": round(ore_con, 1), "ore": round(ore, 1),
                    "euro": round(ore * d["costo_ora"]), "anno": round(ore * d["costo_ora"]) * 12,
                    "come": f"{_f(n)} volte al mese × {_f(oggi, 1 if oggi % 1 else 0)} min oggi → "
                            f"{_f(con, 1 if con % 1 else 0)} min con Getvingo",
                    "frase": frase, "proposto": any(f in proposti for f in fonti[k])})
    return out


# 05/12/2026, analisi per proposta più precisa: i primi mesi il dealer impara ad usare Getvingo e mette gli adesivi,
# quindi risparmia meno (50% il primo mese, 80% il secondo, poi tutto); il primo mese paga anche gli adesivi per tutto
# lo stock che ha. Così "Il primo anno" e "In pari dal mese" sono prudenti e uguali in tabella, grafico e report.
RAMPA = [0.5, 0.8] + [1.0] * 10
# i dati della trattativa che contano per l'affidabilità (detti dal dealer o proposti)
CHIAVI_DOMANDE = ["ricerche_giorno"] + [k for k, *_ in DATI_ANALISI]


def primo_anno(piano, stock, nfc_mese, euro_mese):
    """Mese per mese, cumulati: costo (attivazione + canone; il primo mese entra in Getvingo tutto lo stock, quindi la
    rata di quel mese ha anche lo stock iniziale come ingressi oltre i compresi) e risparmio (con la RAMPA di avvio)."""
    attiv = (piano.attivazione_cent or 0) / 100
    costo, rispar, out = attiv, 0, []
    for m, quota in enumerate(RAMPA, start=1):
        costo += piano.prezzo_per(stock, nfc_mese) / 100
        if m == 1:
            costo += stock * (piano.per_nfc_cent or 0) / 100
        rispar += euro_mese * quota
        out.append({"mese": m, "costo": round(costo), "risparmio": round(rispar), "netto": round(rispar - costo)})
    return out


def statistiche_proposta(p, piani, ip=None):
    """Statistiche dettagliate con i dati che il dealer dà nella proposta commerciale (qualifica): lavoro di oggi,
    tempo e soldi che risparmia, ogni pacchetto a confronto (costo, sedi, account, rientro), confronto con i dealer
    clienti della stessa dimensione e proiezione a 12 mesi. Tutte stime, con le ipotesi della console."""
    ip = ip or console.ipotesi()
    stock = p.auto_stimate or 0
    sedi = p.sedi or 1
    mov = p.movimentazioni_mese or 0
    ric_g = ricerche_giorno(p)
    persone = p.persone_n or 0
    partner = p.partner_n or 0
    ric_m = ric_g * 21
    d, proposti = dati_analisi(p, ip)
    # 08/12/2026: ingressi in stock al mese = nuove + usate acquistate + permute dalle consegne (il fisso mensile);
    # il primo mese entra tutto lo stock che c'è: gli ingressi oltre i compresi si pagano il mese dopo
    nfc = round(d["nuove_mese"] + d["usate_acquistate"] + d["vendute_mese"] * d["permute_pct"] / 100)
    ore_ddt = mov * d["minuti_ddt"] / 60
    ore_ric = ric_m * d["minuti_ricerca"] / 60
    argomenti = argomenti_trattativa(p, ip, d, proposti)
    ore = sum(a["ore"] for a in argomenti)
    euro = sum(a["euro"] for a in argomenti)  # 03/12/2026: il tempo risparmiato attività per attività, in euro
    lavoro = {"stock": stock, "sedi": sedi, "mov": mov, "ric_m": ric_m, "nfc": nfc, "persone": persone,
              "partner": partner, "kit": stock,
              "mov_per_auto": round(mov / stock, 2) if stock else None,
              "stock_per_sede": round(stock / sedi) if sedi else stock}
    tempo = {"ore_ddt": round(ore_ddt, 1), "ore_ric": round(ore_ric, 1), "ore": round(ore, 1),
             "giorni": round(ore / 8, 1), "ore_anno": round(ore * 12), "giorni_anno": round(ore * 12 / 8),
             "per_persona": round(ore / persone, 1) if persone else None,
             "quota_ddt": round(100 * ore_ddt / ore) if ore else 0}
    soldi = {"mese": round(euro), "anno": round(euro * 12),
             "per_auto": round(euro / stock, 2) if stock else None}
    confronto = []
    for x in piani:
        mese = x.prezzo_per(stock, nfc) / 100
        attiv = (x.attivazione_cent or 0) / 100
        netto_mese = euro - mese
        anno1 = primo_anno(x, stock, nfc, euro)
        ruoli = ruoli_piano(x)
        massimi = massimi_piano(x)
        avvisi = []
        if x.sedi_incluse and sedi > x.sedi_incluse:
            avvisi.append(f"ha {sedi} sedi, il pacchetto ne comprende {x.sedi_incluse}")
        if massimi.get("fornitore") and partner > massimi["fornitore"]:
            avvisi.append(f"lavora con {partner} partner, il pacchetto ha {massimi['fornitore']} account partner")
        if x.limite_utenti and persone + partner + 1 > x.limite_utenti:
            avvisi.append(f"servono circa {persone + partner + 1} account, il pacchetto ne ha {x.limite_utenti}")
        if x.adesivi_inclusi and stock > x.adesivi_inclusi:
            avvisi.append(f"stock di {stock} veicoli, adesivi compresi {x.adesivi_inclusi}")
        confronto.append({
            "piano": x, "mese": round(mese), "anno": round(mese * 12), "attivazione": round(attiv),
            "netto_mese": round(netto_mese), "netto_anno": anno1[-1]["netto"], "adesivi_iniziali": round(stock * (x.per_nfc_cent or 0) / 100),
            "primo_mese": anno1[0]["costo"], "volte": round(euro / mese, 1) if mese else None,
            "pareggio": next((r["mese"] for r in anno1 if r["netto"] >= 0), None),
            "rientro_giorni": round(attiv / (netto_mese / 30)) if netto_mese > 0 and attiv else (0 if not attiv else None),
            "per_auto": round(mese / stock, 2) if stock else None,
            "mansioni": "tutte" if ruoli is None else None, "avvisi": avvisi})
    # dealer clienti della stessa dimensione (ultimi 30 giorni): quanti DDT per veicolo fanno davvero
    profili = console.profili_dealer()
    dim = next(k for k, _, a, b in console.DIMENSIONI if a <= stock <= b)
    simili = [i for i, pr in profili.items() if pr["dim"] == dim]
    n = console.numeri()
    auto_s = sum(n.get(i, {}).get("auto", 0) for i in simili)
    ddt_s = sum(n.get(i, {}).get("ddt_30", 0) for i in simili)
    tocchi_s = sum(n.get(i, {}).get("tocchi_30", 0) for i in simili)
    simili_d = {"dim": dict((k, nome) for k, nome, _, _ in console.DIMENSIONI)[dim], "n": len(simili),
                "ddt_per_auto": round(ddt_s / auto_s, 2) if auto_s else None,
                "ddt_medi": round(ddt_s / len(simili)) if simili else None,
                "tocchi_medi": round(tocchi_s / len(simili)) if simili else None,
                "stock_medio": round(auto_s / len(simili)) if simili else None}
    # proiezione a 12 mesi con il pacchetto scelto (o consigliato): risparmio cumulato e costo cumulato
    scelto = (next((x for x in piani if x.id == p.piano_id), None) if p.piano_id else None) or \
        consiglia(p.tipo_cliente, p.sedi, p.auto_stimate)
    proiezione = primo_anno(scelto, stock, nfc, euro) if scelto else []
    pareggio = next((r["mese"] for r in proiezione if r["netto"] >= 0), None)
    # leve per la trattativa con il pacchetto scelto o consigliato
    leve = {}
    if scelto:
        costo_m = scelto.prezzo_per(stock, nfc) / 100
        attiv = (scelto.attivazione_cent or 0) / 100
        netto_m = euro - costo_m
        netto_anno = proiezione[-1]["netto"]
        leve = {"costo_mese": round(costo_m), "rende": round(euro / costo_m, 1) if costo_m else None,
                "netto_mese": round(netto_m), "netto_anno": round(netto_anno),
                "attesa": round(netto_m) if netto_m > 0 else 0,
                "auto_equivalenti": round(netto_anno / d["margine_auto"], 1) if d["margine_auto"] and netto_anno > 0 else None,
                "per_venduta": round(costo_m / d["vendute_mese"], 2) if d["vendute_mese"] else None,
                "giornate": round(ore * 12 / 8), "persona_mesi": round(ore * 12 / (8 * 21), 1),
                "rientro_giorni": round(attiv / (netto_m / 30)) if netto_m > 0 and attiv else (0 if netto_m > 0 else None),
                "pareggio": pareggio, "adesivi_iniziali": round(stock * (scelto.per_nfc_cent or 0) / 100),
                "piano": scelto.nome}
    dal_dealer = [k for k in CHIAVI_DOMANDE if k not in proposti]
    return {"argomenti": argomenti, "dati": d, "proposti": proposti, "dal_dealer": len(dal_dealer),
            "domande_n": len(CHIAVI_DOMANDE), "rampa": RAMPA[:2], "leve": leve, "fuori_scala": dati_fuori_scala(p, d),
            "euro_anno": round(euro * 12), "ore_anno": round(ore * 12),
            "dati_def": DATI_ANALISI, "ore_mese": round(ore, 1), "euro_mese": round(euro),
            "ore_oggi": round(sum(a["ore_oggi"] for a in argomenti), 1), "lavoro": lavoro, "tempo": tempo, "soldi": soldi, "confronto": confronto, "simili": simili_d,
            "scelto": scelto, "proiezione": proiezione, "pareggio": pareggio, "ip": ip,
            "manca": [nome for campo, nome in (("auto_stimate", "veicoli in stock"), ("movimentazioni_mese", "spostamenti al mese"),
                                               ("ricerche_giorno", "auto cercate al giorno"), ("persone_n", "persone"),
                                               ("partner_n", "partner")) if not getattr(p, campo)]}


# ---------------------------------------------------------------- demo con i dati dell'azienda

MODELLI = {
    "volkswagen": [("Golf", "1.5 eTSI Life"), ("T-Roc", "1.0 TSI Style"), ("Polo", "1.0 TSI"), ("Tiguan", "2.0 TDI Elegance")],
    "audi": [("A3 Sportback", "35 TFSI"), ("Q3", "35 TDI S line"), ("A4 Avant", "40 TDI")],
    "fiat": [("Panda", "1.0 Hybrid"), ("500", "1.0 Hybrid Dolcevita"), ("Tipo", "1.6 Multijet")],
    "ford": [("Puma", "1.0 EcoBoost ST-Line"), ("Kuga", "2.5 PHEV"), ("Transit Custom", "2.0 EcoBlue")],
    "toyota": [("Yaris Cross", "1.5 Hybrid"), ("C-HR", "1.8 Hybrid"), ("Corolla", "1.8 Hybrid")],
    "renault": [("Clio", "TCe 90"), ("Captur", "E-Tech"), ("Austral", "E-Tech Techno")],
    "peugeot": [("208", "PureTech 100"), ("2008", "Allure"), ("3008", "Hybrid 136")],
    "bmw": [("X1", "sDrive18d"), ("Serie 1", "118i"), ("Serie 3", "320d Touring")],
    "mercedes-benz": [("Classe A", "180 d"), ("GLA", "200 d"), ("Classe C", "220 d SW")],
    "kia": [("Sportage", "1.6 T-GDi HEV"), ("Picanto", "1.0 GPL"), ("Niro", "HEV")],
    "hyundai": [("Tucson", "1.6 HEV"), ("i20", "1.0 T-GDi"), ("Kona", "Hybrid")],
    "opel": [("Corsa", "1.2 GS"), ("Astra", "Sports Tourer"), ("Mokka", "1.2 Turbo")],
    "skoda": [("Octavia", "2.0 TDI Wagon"), ("Fabia", "1.0 TSI"), ("Kodiaq", "2.0 TDI")],
    "seat": [("Ibiza", "1.0 TSI FR"), ("Arona", "1.0 TSI")],
    "cupra": [("Formentor", "1.5 TSI"), ("Born", "e-Boost")],
    "dacia": [("Sandero", "Stepway"), ("Duster", "Journey")],
    "jeep": [("Renegade", "4xe"), ("Compass", "1.5 e-Hybrid")],
    "citroën": [("C3", "Shine"), ("C5 Aircross", "Hybrid")],
    "mg": [("ZS", "Hybrid+"), ("MG4", "Electric")],
    "nissan": [("Qashqai", "e-Power"), ("Juke", "N-Connecta")],
    "volvo": [("XC40", "Recharge"), ("XC60", "B4 Plus")],
    "lancia": [("Ypsilon", "LX")],
}


def _marchi(testo):
    lista = [m.strip() for m in (testo or "").replace(";", ",").replace("/", ",").split(",") if m.strip()]
    return lista


def crea_demo(prospect, chi):
    """Concessionaria di prova con il nome, i marchi, le sedi e il tipo (concessionaria/rivenditore) del futuro cliente,
    piena di veicoli in ogni stato: da mostrare subito. Ritorna (org, numero di veicoli)."""
    from . import prova
    mia = g.get("org_id")
    nome = f"{prospect.nome} · demo"
    org = servizi.crea_organizzazione(nome, f"admin-{secrets.token_hex(4)}@{prova.DOMINIO}", accessi.password_provvisoria(),
                                      admin_nome="Amministratore (demo)")
    org.prova, org.firme_facoltative, org.tipo_cliente = True, True, prospect.tipo_cliente or "concessionaria"
    # 03/12/2026: demo temporanea, da mostrare in tempo reale al cliente; poi non si apre più (si può prorogare)
    org.demo_scade = adesso().date() + timedelta(days=console.GIORNI_DEMO_TEMPORANEA)
    org.marchi_mandato = prospect.marchi if org.tipo_cliente == "concessionaria" else ""
    az = Azienda.query.first()
    az.comune, az.provincia = prospect.comune or "", (prospect.provincia or "").upper()
    # sedi e piazzali con i loro nomi, vicini tra loro (posizioni di esempio: si correggono dopo l'onboarding)
    base_lat, base_lon = 45.6672, 12.2431
    nomi = [r.strip() for r in (prospect.sedi_nomi or "").splitlines() if r.strip()] or [f"Sede {prospect.comune or 'principale'}"]
    for i, n in enumerate(nomi[:6]):
        db.session.add(Sede(nome=n, tipo="propria", comune=prospect.comune or "", provincia=(prospect.provincia or "").upper(),
                            lat=base_lat + 0.012 * i, lon=base_lon + 0.018 * i))
    db.session.commit()
    org_id = org.id
    n = 0
    try:
        admin = Utente.query.filter_by(ruolo="admin").first()
        n = prova.carica(admin)
        # i veicoli prendono i marchi del cliente; per un rivenditore quasi tutti usati
        marchi = _marchi(prospect.marchi) or ["Volkswagen", "Fiat", "Toyota", "Peugeot"]
        rivenditore = org.tipo_cliente == "rivenditore"
        for k, v in enumerate(Veicolo.query.order_by(Veicolo.id)):
            marca = marchi[k % len(marchi)]
            elenco = MODELLI.get(marca.lower()) or [(v.modello, v.versione)]
            v.marca = marca
            v.modello, v.versione = elenco[(k // len(marchi)) % len(elenco)]
            if rivenditore and k % 5:
                v.condizione, v.km = "usato", 18_000 + 9_500 * (k % 11)
        db.session.commit()
    except Exception:  # noqa: BLE001 — la demo resta, anche senza veicoli
        db.session.rollback()
        n = 0
    org = db.session.get(Organizzazione, org_id)
    g.org_id = mia
    prospect.demo_id = org.id
    console.registra(f"Demo creata per {prospect.nome}: {org.nome}" + (f" con {n} veicoli" if n else ""), org.id)
    return org, n


PASSI_ONBOARDING = [
    ("contratto", "Contratto firmato", "Pacchetto e prezzo accettati"),
    ("dati", "Dati aziendali", "Ragione sociale, P. IVA, sede legale (servono come mittente del DDT)"),
    ("sedi", "Sedi e piazzali", "Con la posizione sulla mappa"),
    ("partner", "Partner e vettori", "Carrozzerie, officine, detailing; vettore con timbro e sigla"),
    ("persone", "Persone invitate", "Un account per mansione, invito via email o WhatsApp"),
    ("adesivi", "Adesivi consegnati", "Kit NFC scritto e attaccato alle prime auto"),
    ("formazione", "Formazione fatta", "30 minuti in piazzale: tocco, DDT, arrivo, preparazione"),
    ("primo_ddt", "Primo DDT reale", "Il primo spostamento vero chiuso con le firme"),
]

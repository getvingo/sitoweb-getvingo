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

# 02/12/2026 notte, scelta dell'utente: fisso mensile + variabile per auto movimentata + per adesivo NFC attivato.
# 03/12/2026, richiesta dell'utente: pacchetti a scalini.
#  - Piazzale (base): DDT, auto in stock dal telefono, danni, Trova l'auto, 10 account per le lavorazioni esterne;
#    niente preparazioni né calendari.
#  - Dealer: + preparazioni, DDT multiplo, calendari, trasferimento ad altro dealer, account backoffice e venditore.
#  - Gruppo (il più completo): + responsabile commerciale con statistiche e generazione file.
#  - Assistente IA tolto da tutti, per il momento.
# chiave, nome, a chi, descrizione, fisso €/mese, € per auto movimentata, € per NFC attivato, account, adesivi compresi
# (tetto di sicurezza), attivazione €, sedi comprese, mansioni comprese (None = tutte), account massimi per mansione,
# funzioni accese
BASE = ["lavorazioni", "danni", "trova_auto", "adesivi_telefono"]
SECONDO = BASE + ["preparazione", "consegne", "calendario", "ddt_multiplo", "trasferimento", "catalogo"]
COMPLETO = SECONDO + ["statistiche", "file", "import_gestionale"]
PACCHETTI = [
    ("piazzale", "Piazzale", "tutti",
     "Il base: DDT con un tocco, auto in stock dal telefono, danni, Trova l'auto e 10 account per le lavorazioni esterne.",
     99, 1.50, 2.00, 15, 300, 290, 1, ["consegne", "fornitore"], {"fornitore": 10}, BASE),
    ("dealer", "Dealer", "tutti",
     "Aggiunge preparazioni, calendari, DDT multiplo, trasferimento ad altro dealer e gli account backoffice e venditore.",
     199, 1.20, 1.50, 40, 1000, 490, 3, ["consegne", "fornitore", "preparatore", "backoffice", "venditore"], {}, SECONDO),
    ("gruppo", "Gruppo", "concessionaria",
     "Il più completo: aggiunge il responsabile commerciale con statistiche e generazione dei file (Excel).",
     399, 0.90, 1.00, None, None, 890, 10, None, {}, COMPLETO),
]
VERSIONE_PACCHETTI = 2  # 03/12/2026: i pacchetti proposti già creati si aggiornano una volta a questa versione
# Sempre comprese, in ogni pacchetto: non sono funzioni da accendere o spegnere
SEMPRE = ["Tocca l'adesivo NFC", "DDT automatico con le firme", "Auto in stock dal telefono", "Mappa dei veicoli"]
TIPO_PREZZO = ("Fisso mensile + una quota per ogni auto movimentata nel mese (auto diverse con almeno un DDT) + una quota "
               "per ogni adesivo NFC attivato (primo abbinamento a un'auto); attivazione una tantum con il kit di adesivi "
               "e la formazione. Il pacchetto fissa i prezzi di base; ogni dealer può avere i suoi.")
AUTO_PER_SEDE = 50  # stima: auto movimentate al mese per sede (per la stima del costo mensile del pacchetto)


def crea_pacchetti(sovrascrivi=False):
    """Crea (o riporta ai valori proposti) i pacchetti prestabiliti. Ritorna quanti ne ha toccati."""
    n = 0
    for i, (chiave, nome, destinato, descr, fisso, per_auto, per_nfc, account, adesivi, attiv, sedi, ruoli, massimi,
            accese) in enumerate(PACCHETTI):
        p = Piano.query.filter_by(nome=nome).first()
        if p is not None and not sovrascrivi:
            continue
        if p is None:
            p = Piano(nome=nome)
            db.session.add(p)
        p.descrizione, p.destinato, p.ordine = descr, destinato, i
        p.canone_cent, p.per_auto_cent, p.per_nfc_cent = fisso * 100, round(per_auto * 100), round(per_nfc * 100)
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
    n = crea_pacchetti(sovrascrivi=True) if Piano.query.first() else 0
    dati["versione_pacchetti"] = VERSIONE_PACCHETTI
    org.impostazioni = json.dumps(dati, ensure_ascii=False)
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
    """Stima del costo al mese con tutte le sedi comprese in uso: 50 auto movimentate per sede, adesivi attivati
    per metà delle auto (lo stock si rinnova in circa due mesi)."""
    sedi = p.sedi_incluse or 1
    auto = sedi * AUTO_PER_SEDE
    nfc = nfc_mese_stimati(auto)
    cent = (p.canone_cent or 0) + auto * (p.per_auto_cent or 0) + nfc * (p.per_nfc_cent or 0)
    return {"sedi": sedi, "auto": auto, "nfc": nfc, "cent": cent}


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
    """Pacchetto consigliato: piccolo o solo piazzale → Piazzale; più sedi di quelle del Dealer → Gruppo; il resto → Dealer."""
    piani = {p.nome: p for p in Piano.query.all()}
    if (sedi or 1) > 3 or (veicoli or 0) > 250:
        nome = "Gruppo"
    elif tipo == "rivenditore" and (veicoli or 0) <= 60 and (sedi or 1) <= 1:
        nome = "Piazzale"
    else:
        nome = "Dealer"
    return piani.get(nome) or next(iter(sorted(piani.values(), key=lambda p: p.canone_cent or 0)), None)


def nfc_mese_stimati(auto_stimate):
    """Adesivi attivati al mese, stima: lo stock si rinnova in circa due mesi."""
    return round((auto_stimate or 0) / 2)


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

# 03/12/2026, richiesta dell'utente: argomenti che danno forza nella trattativa, tempo e quindi denaro risparmiato
# "e altri dati". Dati chiesti al dealer (con un valore proposto se non li dà) ed effetti stimati di Getvingo.
# chiave, etichetta, unità, valore proposto (funzione del prospect)
DATI_ANALISI = [
    ("vendute_mese", "Auto vendute al mese", "auto", lambda p: max(1, round((p.auto_stimate or 40) / 2.5))),
    ("valore_auto", "Valore medio di un'auto in stock", "€", lambda p: 22000),
    ("margine_auto", "Margine medio su un'auto venduta", "€", lambda p: 900),
    ("giorni_consegna", "Giorni oggi dalla vendita alla consegna", "giorni", lambda p: 10),
    ("tasso_stock", "Costo del finanziamento dello stock", "% all'anno", lambda p: 6),
    ("lavori_partner", "Auto mandate ai partner al mese", "auto", lambda p: max(1, round((p.movimentazioni_mese or 30) / 3))),
    ("telefonate_lavoro", "Telefonate per sapere a che punto è un lavoro", "telefonate", lambda p: 2),
    ("danni_mese", "Danni scoperti senza sapere chi o quando, al mese", "danni", lambda p: max(1, round((p.movimentazioni_mese or 30) / 30))),
    ("costo_danno", "Costo medio di un danno", "€", lambda p: 350),
]
EFFETTI = {"giorni_in_meno": 2,        # giorni in meno dalla vendita alla consegna (fasi visibili, preparazioni, solleciti)
           "danni_attribuiti": 0.6,    # danni con un responsabile grazie a foto, firme e ora di ogni passaggio
           "telefonate_evitate": 0.8,  # telefonate ai partner evitate (avanzamento e solleciti dentro Getvingo)
           "minuti_telefonata": 5}


def dati_analisi(p):
    """{chiave: valore} dei dati della trattativa per gli argomenti, con i valori proposti dove mancano, e
    l'elenco delle chiavi proposte (non date dal dealer)."""
    try:
        salvati = json.loads(p.analisi or "{}")
    except ValueError:
        salvati = {}
    out, proposti = {}, []
    for k, _, _, base in DATI_ANALISI:
        v = salvati.get(k)
        if v in (None, ""):
            v = base(p)
            proposti.append(k)
        out[k] = float(v)
    return out, proposti


def _f(n, dec=0):
    """Numero all'italiana: 1.234 o 1.234,5."""
    testo = f"{n:,.{dec}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return testo


def argomenti_trattativa(p, ip, d):
    """Gli argomenti per la trattativa, ognuno con ore e euro al mese, il numero da mostrare, come è calcolato e
    la frase da dire al dealer."""
    mov = p.movimentazioni_mese or 0
    ric_m = (p.ricerche_giorno or 0) * 21
    ora = ip["costo_ora"]
    arg = []
    h = mov * ip["minuti_ddt"] / 60
    arg.append({"chiave": "ddt", "icona": "doc", "titolo": "Basta DDT scritti a mano", "ore": h, "euro": h * ora,
                "come": f"{mov} DDT al mese × {ip['minuti_ddt']:.0f} minuti",
                "frase": f"Ogni mese i suoi ragazzi passano {_f(h, 1)} ore a scrivere {mov} DDT. Con Getvingo il DDT si fa con "
                         "un tocco sull'adesivo e si firma col dito, senza errori né fogli persi."})
    h = ric_m * ip["minuti_ricerca"] / 60
    arg.append({"chiave": "ricerca", "icona": "pin", "titolo": "Le auto si trovano subito", "ore": h, "euro": h * ora,
                "come": f"{p.ricerche_giorno or 0} ricerche al giorno × 21 giorni × {ip['minuti_ricerca']:.0f} minuti",
                "frase": f"Cercare le auto in piazzale gli costa {_f(h, 1)} ore al mese. Con Getvingo ogni auto è sulla mappa "
                         "e il telefono porta fino a lei."})
    h = d["lavori_partner"] * d["telefonate_lavoro"] * EFFETTI["minuti_telefonata"] * EFFETTI["telefonate_evitate"] / 60
    arg.append({"chiave": "partner", "icona": "chiave", "titolo": "Sa sempre a che punto sono i partner", "ore": h, "euro": h * ora,
                "come": f"{_f(d['lavori_partner'])} auto ai partner × {_f(d['telefonate_lavoro'])} telefonate × "
                        f"{EFFETTI['minuti_telefonata']} minuti, {round(EFFETTI['telefonate_evitate'] * 100)}% evitate",
                "frase": "Niente più telefonate alla carrozzeria per sapere se l'auto è pronta: l'avanzamento lo vede in "
                         "Getvingo e i ritardi si sollecitano da lì."})
    euro = d["danni_mese"] * d["costo_danno"] * EFFETTI["danni_attribuiti"]
    arg.append({"chiave": "danni", "icona": "attenzione", "titolo": "Ogni danno ha un responsabile", "ore": 0, "euro": euro,
                "come": f"{_f(d['danni_mese'])} {'danno' if round(d['danni_mese']) == 1 else 'danni'} al mese × {_f(d['costo_danno'])} €, "
                        f"{round(EFFETTI['danni_attribuiti'] * 100)}% addebitati a chi li ha fatti",
                "frase": (f"Oggi {_f(d['danni_mese'])} " + ("danno al mese resta" if round(d["danni_mese"]) == 1 else "danni al mese restano")
                          + " a suo carico perché non sa chi li ha fatti. Con le foto e le firme a ogni passaggio sa chi "
                            "aveva l'auto e quando.")})
    giorni = min(EFFETTI["giorni_in_meno"], d["giorni_consegna"] * 0.3)
    euro = d["vendute_mese"] * giorni * d["valore_auto"] * d["tasso_stock"] / 100 / 365
    arg.append({"chiave": "stock", "icona": "orologio", "titolo": "Consegne più veloci, stock che costa meno", "ore": 0, "euro": euro,
                "come": f"{_f(d['vendute_mese'])} auto vendute × {_f(giorni, 1)} giorni in meno × {_f(d['valore_auto'])} € "
                        f"al {_f(d['tasso_stock'], 1)}% all'anno",
                "frase": f"Con preparazioni e partner sotto controllo ogni auto venduta arriva al cliente circa {_f(giorni, 1)} "
                         "giorni prima: lo stock costa meno e il cliente è più contento."})
    for a in arg:
        a["ore"], a["euro"] = round(a["ore"], 1), round(a["euro"])
        a["anno"] = a["euro"] * 12
    return [a for a in arg if a["euro"] > 0]


def statistiche_proposta(p, piani, ip=None):
    """Statistiche dettagliate con i dati che il dealer dà nella proposta commerciale (qualifica): lavoro di oggi,
    tempo e soldi che risparmia, ogni pacchetto a confronto (costo, sedi, account, rientro), confronto con i dealer
    clienti della stessa dimensione e proiezione a 12 mesi. Tutte stime, con le ipotesi della console."""
    ip = ip or console.ipotesi()
    stock = p.auto_stimate or 0
    sedi = p.sedi or 1
    mov = p.movimentazioni_mese or 0
    ric_g = p.ricerche_giorno or 0
    persone = p.persone_n or 0
    partner = p.partner_n or 0
    ric_m = ric_g * 21
    nfc = nfc_mese_stimati(stock)
    ore_ddt = mov * ip["minuti_ddt"] / 60
    ore_ric = ric_m * ip["minuti_ricerca"] / 60
    d, proposti = dati_analisi(p)
    argomenti = argomenti_trattativa(p, ip, d)
    ore = sum(a["ore"] for a in argomenti)
    euro = sum(a["euro"] for a in argomenti)  # 03/12/2026: tempo, danni e stock, non solo il tempo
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
        mese = x.prezzo_per(mov, nfc) / 100
        attiv = (x.attivazione_cent or 0) / 100
        netto_mese = euro - mese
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
            "netto_mese": round(netto_mese), "netto_anno": round(netto_mese * 12 - attiv),
            "volte": round(euro / mese, 1) if mese else None,
            "rientro_giorni": round(attiv / (netto_mese / 30)) if netto_mese > 0 and attiv else (0 if not attiv else None),
            "per_auto": round(mese / mov, 2) if mov else None,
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
    proiezione = []
    if scelto:
        mese_c = scelto.prezzo_per(mov, nfc) / 100
        costo, rispar = (scelto.attivazione_cent or 0) / 100, 0
        for m in range(1, 13):
            costo += mese_c
            rispar += euro
            proiezione.append({"mese": m, "costo": round(costo), "risparmio": round(rispar), "netto": round(rispar - costo)})
    pareggio = next((r["mese"] for r in proiezione if r["netto"] >= 0), None)
    # leve per la trattativa con il pacchetto scelto o consigliato
    leve = {}
    if scelto:
        costo_m = scelto.prezzo_per(mov, nfc) / 100
        attiv = (scelto.attivazione_cent or 0) / 100
        netto_m = euro - costo_m
        netto_anno = netto_m * 12 - attiv
        leve = {"costo_mese": round(costo_m), "rende": round(euro / costo_m, 1) if costo_m else None,
                "netto_mese": round(netto_m), "netto_anno": round(netto_anno),
                "attesa": round(netto_m) if netto_m > 0 else 0,
                "auto_equivalenti": round(netto_anno / d["margine_auto"], 1) if d["margine_auto"] and netto_anno > 0 else None,
                "per_venduta": round(costo_m / d["vendute_mese"], 2) if d["vendute_mese"] else None,
                "giornate": round(ore * 12 / 8), "persona_mesi": round(ore * 12 / (8 * 21), 1),
                "rientro_giorni": round(attiv / (netto_m / 30)) if netto_m > 0 and attiv else (0 if netto_m > 0 else None),
                "piano": scelto.nome}
    return {"argomenti": argomenti, "dati": d, "proposti": proposti, "leve": leve,
            "euro_anno": round(euro * 12), "ore_anno": round(ore * 12),
            "dati_def": DATI_ANALISI, "effetti": EFFETTI, "lavoro": lavoro, "tempo": tempo, "soldi": soldi, "confronto": confronto, "simili": simili_d,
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

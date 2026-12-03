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
# chiave, nome, a chi, descrizione, fisso €/mese, € per auto movimentata, € per NFC attivato, account, adesivi compresi
# (tetto di sicurezza), attivazione €, mansioni comprese (None = tutte), funzioni accese
PACCHETTI = [
    ("piazzale", "Piazzale", "tutti",
     "Per chi vuole sapere sempre dov'è ogni auto e spostarla con il DDT automatico: consegnatori, preparatori e partner.",
     99, 1.50, 2.00, 10, 300, 290, ["consegne", "preparatore", "fornitore"],
     ["lavorazioni", "preparazione", "danni", "trova_auto", "calendario", "adesivi_telefono"]),
    ("dealer", "Dealer", "concessionaria",
     "Per la concessionaria o il rivenditore organizzato: tutte le mansioni, consegne, statistiche, DDT multiplo e import dal gestionale.",
     199, 1.20, 1.50, 30, 1000, 490, None,
     [k for k in TUTTE if k not in ("assistente_ia", "strumenti_test")]),
    ("gruppo", "Gruppo", "concessionaria",
     "Per i gruppi con più sedi e mandati: tutto compreso, trasferimenti tra dealer e assistente IA.",
     399, 0.90, 1.00, None, None, 890, None,
     [k for k in TUTTE if k != "strumenti_test"]),
]
TIPO_PREZZO = ("Fisso mensile + una quota per ogni auto movimentata nel mese (auto diverse con almeno un DDT) + una quota "
               "per ogni adesivo NFC attivato (primo abbinamento a un'auto); attivazione una tantum con il kit di adesivi "
               "e la formazione. Il pacchetto fissa i prezzi di base; ogni dealer può avere i suoi.")


def crea_pacchetti(sovrascrivi=False):
    """Crea (o riporta ai valori proposti) i pacchetti prestabiliti. Ritorna quanti ne ha toccati."""
    n = 0
    for i, (chiave, nome, destinato, descr, fisso, per_auto, per_nfc, account, adesivi, attiv, ruoli, accese) in enumerate(PACCHETTI):
        p = Piano.query.filter_by(nome=nome).first()
        if p is not None and not sovrascrivi:
            continue
        if p is None:
            p = Piano(nome=nome)
            db.session.add(p)
        p.descrizione, p.destinato, p.ordine = descr, destinato, i
        p.canone_cent, p.per_auto_cent, p.per_nfc_cent = fisso * 100, round(per_auto * 100), round(per_nfc * 100)
        p.per_sede_cent, p.sedi_incluse = None, None
        p.limite_auto, p.limite_utenti, p.adesivi_inclusi, p.attivazione_cent = None, account, adesivi, attiv * 100
        p.ruoli = json.dumps(ruoli) if ruoli is not None else None
        p.funzioni = json.dumps({k: k in accese for k in TUTTE})
        n += 1
    return n


def ruoli_piano(p):
    try:
        return json.loads(p.ruoli) if p.ruoli else None
    except ValueError:
        return None


def consiglia(tipo, sedi, veicoli):
    """Pacchetto consigliato: piccolo o solo piazzale → Piazzale; più sedi/mandati → Gruppo; il resto → Dealer."""
    piani = {p.nome: p for p in Piano.query.all()}
    if (sedi or 1) >= 4 or (veicoli or 0) > 250:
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

"""Logica dei movimenti e dei DDT, condivisa tra scheda veicolo, pagina DDT e fornitori."""
from collections import Counter
import re
import base64
import binascii
import math
from datetime import date, datetime, time, timedelta
from itertools import groupby

from sqlalchemy import func, or_

from flask import g

from .models import (Azienda, Azione, Danno, DannoFoto, Ddt, DdtRevisione, Evento, GiornoChiuso, Movimento, Organizzazione, TrasferimentoDealer,
                     Preparazione, PreparazioneFase, Sede, Sollecito, Tag, Utente, Veicolo, Vettore, adesso, db)

PREFISSO_FIRMA = "data:image/png;base64,"


class Vietato(Exception):
    """Azione non consentita a questo utente o in questo stato."""


def crea_organizzazione(nome, admin_email, admin_password, admin_nome="Amministratore"):
    """Nuovo cliente del portale: organizzazione, dati azienda (mittente dei DDT) e primo admin.
    Lascia attiva la nuova organizzazione, così ciò che si crea dopo le appartiene."""
    nome, admin_email = (nome or "").strip(), (admin_email or "").strip().lower()
    if not nome or not admin_email or len(admin_password or "") < 8:
        raise Vietato("Servono ragione sociale, email e una password di almeno 8 caratteri.")
    if Utente.query.filter_by(email=admin_email).execution_options(tutte_le_organizzazioni=True).first():
        raise Vietato("Email già registrata.")
    org = Organizzazione(nome=nome, sigla=genera_sigla(nome))
    db.session.add(org)
    db.session.flush()
    g.org_id = org.id
    db.session.add(Azienda(ragione_sociale=nome))
    db.session.add(Vettore(nome=nome, proprio=True))  # il vettore della concessionaria, già pronto
    admin = Utente(nome=admin_nome, email=admin_email, ruolo="admin")
    admin.imposta_password(admin_password)
    db.session.add(admin)
    db.session.commit()
    return org


def firma_valida(dato):
    """Accetta solo PNG in data URL, max ~500 KB (firma timbrata). Restituisce la firma o None."""
    if not dato or not dato.startswith(PREFISSO_FIRMA) or len(dato) > 700_000:  # anche con il timbro
        return None
    try:
        grezzo = base64.b64decode(dato[len(PREFISSO_FIRMA):], validate=True)
    except (binascii.Error, ValueError):
        return None
    return dato if grezzo.startswith(b"\x89PNG") else None


def timbro_valido(dato):
    """Timbro della società caricato come immagine (PNG o JPEG in data URL, ridotto dal telefono): o None."""
    for prefisso, firma in (("data:image/png;base64,", b"\x89PNG"), ("data:image/jpeg;base64,", b"\xff\xd8")):
        if dato and dato.startswith(prefisso) and len(dato) <= 700_000:
            try:
                grezzo = base64.b64decode(dato[len(prefisso):], validate=True)
            except (binascii.Error, ValueError):
                return None
            return dato if grezzo.startswith(firma) else None
    return None


# ---- firme del DDT (22/11/2026, richiesta dell'utente): tre firmatari, mittente · conducente · destinatario.
# Mittente automatica (firma timbrata dell'azienda o del fornitore da cui parte l'auto). Conducente: col dito,
# sempre dal vivo, alla partenza o alla presa in carico, sopra il timbro della sua società. Destinatario: col
# dito alla conferma di arrivo, sopra il timbro di chi riceve. Vettore: timbro e sigla del legale
# rappresentante caricati prima, copiati in automatico nel riquadro Vettore; senza, il DDT non parte.
SERVE_FIRMA_CONDUCENTE = "Serve la firma del conducente: firma col dito per partire."
SERVE_FIRMA_DESTINATARIO = "Serve la firma del destinatario: firma col dito per chiudere il DDT."


class scrittore_csv:
    """csv.writer con il punto e virgola che non fa partire formule in Excel: un testo che comincia con = + - @ (es. il
    nome di un cliente scritto da altri) prende davanti un apostrofo e resta testo. I numeri restano numeri."""
    def __init__(self, dove):
        import csv
        self._w = csv.writer(dove, delimiter=";")

    @staticmethod
    def _cella(x):
        if isinstance(x, str) and x[:1] in ("=", "+", "-", "@", "\t", "\r") and not re.fullmatch(r"[+-]?[\d.,]+", x):
            return "'" + x
        return x

    def writerow(self, riga):
        self._w.writerow([self._cella(x) for x in riga])

    def writerows(self, righe):
        for riga in righe:
            self.writerow(riga)


def strumenti_di_prova(org=None):
    """Firme facoltative, veicoli di prova e Svuota: solo nelle demo e nei dealer di test. In un dealer vero
    cancellerebbero DDT emessi o toglierebbero le firme (regole intoccabili 2 e 3)."""
    from flask import current_app
    org = org or (db.session.get(Organizzazione, g.org_id) if g.get("org_id") else None)
    return bool(current_app.config["DEMO"] or (org and (org.prova or org.demo_getvingo or org.demo_scade)))


def firme_facoltative():
    """True se la concessionaria ha acceso "Firme facoltative per i test" (Gestione): si parte e si chiude anche
    senza firma col dito e senza timbro e sigla del vettore."""
    org = db.session.get(Organizzazione, g.org_id) if g.get("org_id") else None
    return bool(org and org.firme_facoltative and strumenti_di_prova(org))


def firma_vettore(vt):
    """Timbro e sigla del legale rappresentante del vettore: quelli della sua scheda; il vettore della
    concessionaria usa la firma timbrata dei Dati aziendali, quello di un fornitore la firma del fornitore."""
    if vt is None:
        return None
    if vt.firma:
        return vt.firma
    if vt.proprio:
        a = Azienda.query.first()
        return a.firma if a else None
    if vt.sede_id:
        sede = db.session.get(Sede, vt.sede_id)
        return sede.firma if sede else None
    return None


def timbro_di(utente):
    """Timbro della società di chi firma come conducente: il fornitore per i suoi utenti, sennò la concessionaria.
    23/11/2026: non più sotto la firma del conducente, che firma su spazio bianco (il timbro sta nel mittente)."""
    if utente is not None and utente.sede_id:
        return utente.sede.timbro if utente.sede else None
    a = Azienda.query.first()
    return a.timbro if a else None


def timbro_destinatario(sede):
    """Timbro della società che riceve: la concessionaria nelle sue sedi, altrimenti quello del luogo."""
    if sede is None:
        return None
    if sede.tipo == "propria":
        a = Azienda.query.first()
        return a.timbro if a else None
    return sede.timbro


def registra_azione(tipo, utente, veicolo, ddt=None, **dati):
    db.session.add(Azione(tipo=tipo, utente_id=utente.id, veicolo=veicolo, ddt=ddt, dati=dati))


def registra_evento(veicolo, tipo, utente, lat, lon, ddt=None, precisione=None):
    db.session.add(Evento(veicolo=veicolo, tipo=tipo, utente_id=utente.id, lat=lat, lon=lon, ddt=ddt,
                          precisione=round(precisione) if precisione is not None else None))
    if lat is not None:
        veicolo.lat, veicolo.lon, veicolo.posizione_at = lat, lon, adesso()
        veicolo.posizione_da_aggiornare = False
        if veicolo.attesa:
            localizza(veicolo, utente)


def localizza(veicolo, utente=None):
    """23/12/2026, richiesta dell'utente: un veicolo caricato dal file del gestionale entra davvero in stock alla prima
    posizione rilevata (tocco, foto del telaio, QR). Da lì conta per la fee: l'ingresso in stock è adesso.
    Quello in arrivo dal costruttore prende la sede più vicina entro il raggio d'arrivo; lontano da ogni sede resta
    in arrivo (per esempio letto sulla bisarca)."""
    from . import in_arrivo
    lista_arrivi = in_arrivo.atteso(veicolo)
    if lista_arrivi and utente is not None and utente.venditore:
        return False  # 27/12/2026: l'arrivo lo confermano tutte le mansioni tranne il Venditore
    if veicolo.attesa == "arrivo" or veicolo.sede_id is None:
        vicine = [x for d, x in luoghi_vicini(veicolo) if x.tipo == "propria"]
        prevista = veicolo.sede  # la sede prevista non è tra i "luoghi vicini", che escludono quella già scritta
        if (prevista is not None and prevista.lat is not None and veicolo.lat is not None
                and distanza_m(veicolo.lat, veicolo.lon, prevista.lat, prevista.lon) <= RAGGIO_ARRIVO_M):
            vicine = [prevista]
        if not vicine:
            return False
        veicolo.sede, veicolo.sede_id = vicine[0], vicine[0].id
    veicolo.attesa = ""
    veicolo.creato_at = adesso()
    if lista_arrivi:
        in_arrivo.arrivato(veicolo)
    return True


def account_del_luogo(sede, utente):
    """True se l'utente "appartiene" a quel luogo: le sedi proprie sono della
    concessionaria (personale interno), quelle esterne del loro fornitore.
    23/11/2026: il venditore non sposta auto (niente DDT, arrivi, ritiri)."""
    if utente.ruolo == "venditore":
        return False
    if sede is None or not sede.esterna:
        return utente.interno
    return sede.id in utente.sedi_ids  # 13/12/2026: anche le sedi secondarie del partner


def mittente(mov):
    """(ragione sociale, indirizzo, piva, firma) di chi emette il DDT: la concessionaria
    se l'auto parte da una sede propria, altrimenti il fornitore da cui parte."""
    sede = mov.da_sede
    # 23/11/2026, richiesta dell'utente: timbro e firma vanno nel riquadro del mittente (firma timbrata; se manca,
    # almeno il timbro). Nei trasferimenti interni il mittente resta la concessionaria.
    if sede is not None and sede.esterna:
        # 13/12/2026: la sede secondaria di un partner prende P. IVA e firma dalla principale se non ha le sue
        p = sede.principale
        return (sede.nome, sede.indirizzo_completo, sede.piva or p.piva,
                sede.firma or sede.timbro or p.firma or p.timbro)
    a = Azienda.query.first()
    return (a.ragione_sociale, a.indirizzo_completo, a.piva, a.firma or a.timbro) if a else ("", "", "", None)


def rientro_sul_posto(veicolo, utente):
    """Auto da un fornitore esterno: il DDT di rientro lo crea anche il personale della concessionaria,
    ma solo dal posto (entro RAGGIO_ARRIVO_M dal fornitore, vedi controlla_sul_posto). Il mittente sul
    documento resta il fornitore, luogo da cui l'auto parte."""
    return utente.interno and veicolo.sede is not None and veicolo.sede.esterna


def controlla_sul_posto(sede, lat, lon):
    """Il personale della concessionaria crea il rientro solo entro RAGGIO_ARRIVO_M dal fornitore."""
    if sede.lat is None or sede.lon is None:
        raise Vietato(f"{sede.nome} non ha la posizione sulla mappa: il DDT di rientro lo crea {sede.nome} "
                      "con il suo account, oppure un amministratore completa la posizione in Gestione.")
    if lat is None or lon is None:
        raise Vietato(f"Inquadra l'adesivo dell'auto da {sede.nome}: il DDT di rientro si crea "
                      f"solo entro {RAGGIO_ARRIVO_M} m dal partner.")
    metri = distanza_m(lat, lon, sede.lat, sede.lon)
    if metri > RAGGIO_ARRIVO_M:
        raise Vietato(f"Sei a {_distanza_leggibile(metri)} da {sede.nome}: il DDT di rientro si crea solo "
                      f"entro {RAGGIO_ARRIVO_M} m, oppure lo crea {sede.nome} con il suo account.")


def puo_emettere_dal_luogo(veicolo, utente):
    if not utente.interno and not utente.puo("emettere_ddt"):  # 16/12/2026: autorizzazione del partner
        return False
    return account_del_luogo(veicolo.sede, utente) or rientro_sul_posto(veicolo, utente)


# 17/12/2026, richiesta dell'utente: un partner lavorazioni manda i veicoli solo nella rete del dealer. Sempre
# alle sedi del dealer e tra le sue sedi; a un altro partner (carrozzeria, officina, allestitore, altro) solo con
# l'autorizzazione "ddt_verso_partner", spenta di base. Mai a clienti, esposizioni, concessionari o luoghi nuovi.
def verso_altro_partner(utente):
    return not utente.interno and utente.puo("ddt_verso_partner")


def meta_permessa(utente, a_sede):
    if utente.interno or a_sede is None:
        return True
    if a_sede.tipo == "propria" or a_sede.id in utente.sedi_ids:
        return True
    return a_sede.esterna and verso_altro_partner(utente)


def controlla_meta(utente, a_sede_id):
    a_sede = db.session.get(Sede, a_sede_id or 0)
    if a_sede is not None and not meta_permessa(utente, a_sede):
        if a_sede.esterna:
            raise Vietato(f"Non puoi mandare veicoli a {a_sede.nome}: verso un altro partner del dealer serve "
                          "l'autorizzazione del dealer. Riporta il veicolo a una sua sede.")
        raise Vietato(f"Da partner i veicoli vanno solo alle sedi del dealer o agli altri suoi partner, "
                      f"non a {a_sede.nome}.")


# 13/12/2026, richiesta dell'utente: un'auto spostata senza DDT non riparte finché lo spostamento non è regolarizzato
FUORI_POSTO_BLOCCA = ("{auto} risulta spostata senza DDT: l'ultima posizione rilevata è a {dist} da {luogo}. Prima "
                      "regolarizza lo spostamento (DDT a posteriori) o inquadra l'adesivo dove si trova davvero.")


def controlla_non_fuori_posto(veicolo):
    d = veicolo.fuori_posto
    if d:
        raise Vietato(FUORI_POSTO_BLOCCA.format(auto=f"{veicolo.descrizione} ({veicolo.vin[-8:]})",
                                                dist=_distanza_leggibile(d), luogo=veicolo.sede.nome))


def puo_emettere(veicolo, utente):
    """La bolla di partenza la emette un account del luogo da cui l'auto parte; dal fornitore anche il
    personale della concessionaria, ma solo sul posto (rientro_sul_posto, controllato all'emissione). Un'auto in preparazione non si sposta; una
    pronta si sposta solo con l'ultimo DDT verso la sede di consegna (vedi puo_emettere_ultimo_ddt)."""
    from . import in_arrivo
    return (veicolo.stato == "in_sede" and veicolo.movimento_predisposto is None and not in_arrivo.atteso(veicolo)
            and veicolo.fase not in ("preparazione", "pronta")
            and puo_emettere_dal_luogo(veicolo, utente) and not veicolo.fuori_posto)


def puo_emettere_ultimo_ddt(veicolo, utente):
    """Auto pronta con la sede di consegna indicata ma che si trova altrove: serve l'ultimo DDT."""
    return (veicolo.stato == "in_sede" and veicolo.fase == "pronta" and veicolo.movimento_predisposto is None
            and veicolo.consegna_sede_id is not None and veicolo.sede_id != veicolo.consegna_sede_id
            and account_del_luogo(veicolo.sede, utente) and not veicolo.fuori_posto)


def lavorazione_in_corso(veicolo):
    """L'auto è da un fornitore per una lavorazione non ancora conclusa dal fornitore."""
    m = veicolo.arrivo_qui if veicolo.sede is not None and veicolo.sede.esterna else None
    return m is not None and m.con_lavorazione and not m.lavorazione_completata_at


def puo_predisporre(veicolo, utente):
    """Il DDT da ritirare si predispone da ovunque; dal fornitore solo dopo che ha concluso i lavori."""
    return (puo_emettere(veicolo, utente) and (utente.puo("predisporre") or not utente.interno)
            and not lavorazione_in_corso(veicolo))


def _emetti_ddt(movimento, utente):
    """Assegna il prossimo numero progressivo dell'anno e crea il DDT,
    con la firma predefinita del mittente apposta in automatico."""
    emesso = movimento.partenza_at or adesso()
    ultimo = db.session.query(func.max(Ddt.numero)).filter_by(anno=emesso.year).scalar() or 0
    ddt = Ddt(anno=emesso.year, numero=ultimo + 1, movimento=movimento, creato_da_id=utente.id,
              revisione=0, emesso_at=emesso, firma_mittente=mittente(movimento)[3])
    movimento.ddt = ddt
    ddt.dati_fissi = {"mittente": list(mittente(movimento)[:3])}
    _fissa_controparti(ddt)
    db.session.add(ddt)
    return ddt


def _fissa_controparti(ddt):
    """Copia sul DDT i dati attuali di destinatario e vettore (all'emissione o dopo una modifica)."""
    m = ddt.movimento
    dest = m.a_sede or db.session.get(Sede, m.a_sede_id)
    vt = m.vettore or db.session.get(Vettore, m.vettore_id)
    fissi = dict(ddt.dati_fissi or {})
    fissi["destinatario"] = [dest.nome, dest.indirizzo_completo or "", dest.piva or dest.principale.piva or ""]
    fissi["vettore"] = [vt.nome, vt.indirizzo_completo or "", vt.piva or ""]
    ddt.dati_fissi = fissi


def dati_ddt(ddt):
    """(mittente, destinatario, vettore) come [nome, indirizzo, piva], fissati all'emissione."""
    fissi = ddt.dati_fissi or {}
    m = ddt.movimento
    return (fissi.get("mittente") or list(mittente(m)[:3]),
            fissi.get("destinatario") or [m.a_sede.nome, m.a_sede.indirizzo_completo, m.a_sede.piva],
            fissi.get("vettore") or [m.vettore.nome, m.vettore.indirizzo_completo, m.vettore.piva])


def crea_movimento(veicolo, dati, utente, firma_conducente=None, lat=None, lon=None,
                   predisponi_ore=None, partenza_at=None, posizione=None, assegnato=None):
    """Parte subito (serve la firma del conducente) oppure, se predisponi_ore,
    crea un DDT da ritirare entro quel numero di ore."""
    if veicolo.stato != "in_sede":
        raise Vietato("Il veicolo non risulta in sede: impossibile avviare un movimento.")
    if veicolo.movimento_predisposto:
        raise Vietato("Per questo veicolo c'è già un DDT da ritirare.")
    controlla_non_fuori_posto(veicolo)
    if veicolo.fase == "preparazione":
        raise Vietato("L'auto è in preparazione per la consegna: non si sposta, non serve un DDT.")
    if veicolo.fase == "pronta" and dati["a_sede_id"] != veicolo.consegna_sede_id:
        raise Vietato("Un'auto pronta si sposta solo con l'ultimo DDT, verso la sede di consegna indicata.")
    if not puo_emettere_dal_luogo(veicolo, utente):
        raise Vietato(f"La bolla la emette {veicolo.sede.nome} con il suo account.")
    if (not predisponi_ore and veicolo.sede is not None and veicolo.sede.esterna
            and not account_del_luogo(veicolo.sede, utente)):
        # partenza subito dal fornitore: solo sul posto. Il DDT da ritirare invece si predispone anche
        # dall'ufficio: sul posto ci va chi lo prende in carico toccando l'adesivo.
        # posizione = quella vera del telefono (lat/lon possono essere quelle note dell'auto)
        controlla_sul_posto(veicolo.sede, *(posizione if posizione is not None else (lat, lon)))
    # si confrontano gli oggetti, non gli id: l'id si aggiorna solo al salvataggio
    if veicolo.sede is not None and dati["a_sede_id"] == veicolo.sede.id:
        raise Vietato("La destinazione è il luogo in cui l'auto si trova già.")
    controlla_meta(utente, dati["a_sede_id"])
    dati = _rendi_interno(dati, veicolo.sede)
    if verso_il_cliente(dati["a_sede_id"], dati.get("causale")):
        controlla_targa_consegna(veicolo)
    if predisponi_ore and lavorazione_in_corso(veicolo):
        raise Vietato(f"Il DDT da ritirare si predispone quando {veicolo.sede.nome} conferma la fine dei lavori.")
    if predisponi_ore and not puo_predisporre(veicolo, utente):
        raise Vietato("Solo l'ufficio può predisporre un DDT.")
    if predisponi_ore:
        # assegnato a una persona: solo lei lo prenderà in carico; conducente e vettore seguono lei
        if assegnato is None or assegnato.id not in {u.id for u in assegnabili(veicolo, dati.get("a_sede_id"))}:
            raise Vietato("Scegli a chi assegnare il ritiro: solo quella persona potrà prenderlo in carico.")
        dati = dict(dati, conducente=assegnato.nome)
        if not assegnato.interno:
            dati["vettore_id"] = vettore_predefinito(assegnato).id
            dati["mezzo"] = dati.get("mezzo") or assegnato.mezzo or ""
    mov = Movimento(veicolo=veicolo, da_sede=veicolo.sede, **dati)
    if predisponi_ore:
        mov.assegnato_a = assegnato
    if predisponi_ore:
        mov.stato = "predisposto"
        mov.ritiro_entro_at = scadenza_ritiro(adesso(), predisponi_ore)
        db.session.add(mov)
        db.session.flush()
        ddt = _emetti_ddt(mov, utente)
        registra_azione("predisposizione", utente, veicolo, ddt)
        return ddt

    if not firma_conducente and not firme_facoltative():
        raise Vietato("Serve la firma di chi sposta il mezzo.")
    _in_partenza(mov, utente, firma_conducente, lat, lon, partenza_at)
    # Il DDT nasce PRIMA della partenza (obbligo DPR 472/1996)
    ddt = _emetti_ddt(mov, utente)
    _parti(mov, utente, lat, lon)
    return ddt


GUIDATA = "Su strada (guidata)"


def controlla_un_viaggio_alla_volta(utente, mezzo, ddt_id=None):
    """Chi guida un'auto non può guidarne un'altra nello stesso momento (22/11/2026, richiesta dell'utente:
    "non è possibile avere più cose da fare nello stesso orario"). Vale solo per i viaggi su strada guidati:
    bisarca, carro attrezzi e furgone portano più auto insieme."""
    if mezzo != GUIDATA or utente is None:
        return
    with db.session.no_autoflush:
        q = Movimento.query.filter(Movimento.valido(), Movimento.stato == "aperto", Movimento.partenza_utente_id == utente.id,
                                   Movimento.mezzo == GUIDATA)
        if ddt_id:
            q = q.filter(Movimento.ddt_id != ddt_id)
        in_corso = q.first()
    if in_corso is not None:
        verso = in_corso.a_sede.nome if in_corso.a_sede else "destinazione"
        raise Vietato(f"Stai già guidando {in_corso.veicolo.descrizione} verso {verso} (DDT "
                      f"{in_corso.ddt.sigla if in_corso.ddt else '—'}): conferma l'arrivo prima di partire con un'altra auto.")


def _in_partenza(mov, utente, firma_conducente, lat, lon, partenza_at=None, un_viaggio=True):
    if un_viaggio:
        controlla_un_viaggio_alla_volta(utente, mov.mezzo, mov.ddt_id)
    if not firma_conducente and not firme_facoltative():
        raise Vietato(SERVE_FIRMA_CONDUCENTE)
    # 12/12/2026, richiesta dell'utente: timbro e sigla del vettore non vanno più sul DDT né servono per partire
    mov.stato = "aperto"
    mov.partenza_at = partenza_at or adesso()
    mov.partenza_utente_id = utente.id
    mov.partenza_lat, mov.partenza_lon = lat, lon
    mov.firma_conducente = firma_conducente
    fissa_stima_viaggio(mov)
    db.session.add(mov)
    db.session.flush()


def _parti(mov, utente, lat, lon):
    veicolo = mov.veicolo
    veicolo.stato, veicolo.sede = "in_viaggio", None
    registra_evento(veicolo, "partenza", utente, lat, lon, mov.ddt)
    registra_azione("partenza", utente, veicolo, mov.ddt)


MIN_MULTIPLO = 2


def crea_ddt_multiplo(veicoli, dati, utente, firma_conducente=None, lat=None, lon=None):
    """Un solo DDT per più auto che partono insieme dallo stesso luogo verso la stessa
    destinazione (es. bisarca). Ogni auto ha il suo movimento; il numero DDT è uno."""
    veicoli = list(dict.fromkeys(veicoli))
    if len(veicoli) < MIN_MULTIPLO:
        raise Vietato(f"Un DDT multiplo serve per almeno {MIN_MULTIPLO} auto.")
    origine = veicoli[0].sede
    if any(v.sede is not origine for v in veicoli):
        raise Vietato("Le auto di un DDT multiplo devono partire tutte dallo stesso luogo.")
    for v in veicoli:
        controlla_non_fuori_posto(v)
        if not puo_emettere(v, utente):
            raise Vietato(f"{v.descrizione} ({v.vin[-8:]}) non può partire: non è in sede, ha già un DDT "
                          "da ritirare oppure la bolla la emette un altro account.")
    if origine is not None and dati["a_sede_id"] == origine.id:
        raise Vietato("La destinazione è il luogo in cui le auto si trovano già.")
    controlla_meta(utente, dati["a_sede_id"])
    dati = _rendi_interno(dati, origine)
    if verso_il_cliente(dati["a_sede_id"], dati.get("causale")):
        for v in veicoli:
            controlla_targa_consegna(v)
    if not firma_conducente and not firme_facoltative():
        raise Vietato("Serve la firma di chi sposta i mezzi.")
    controlla_un_viaggio_alla_volta(utente, dati.get("mezzo"))
    ora = adesso()
    movimenti = [Movimento(veicolo=v, da_sede=origine, **dati) for v in veicoli]
    db.session.add_all(movimenti)
    for m in movimenti:
        _in_partenza(m, utente, firma_conducente, lat, lon, ora, un_viaggio=False)
    ddt = _emetti_ddt(movimenti[0], utente)
    for m in movimenti[1:]:
        m.ddt = ddt
    for m in movimenti:
        _parti(m, utente, lat, lon)
    return ddt


# ---------------------------------------------------------------- partenza col tocco NFC

# ---------------------------------------------------------------- vettori e adesivi della concessionaria

def vettore_proprio():
    """Il vettore della concessionaria attiva (mezzi propri), creato se manca; segue i dati aziendali."""
    v = Vettore.query.filter_by(proprio=True).first()
    if v is None:
        azienda = Azienda.query.first()
        org = db.session.get(Organizzazione, g.org_id) if g.get("org_id") else None
        nome = (azienda.ragione_sociale if azienda and azienda.ragione_sociale else (org.nome if org else "Concessionaria"))
        v = Vettore(nome=nome, proprio=True, piva=azienda.piva if azienda else "",
                    indirizzo=azienda.indirizzo if azienda else "")
        db.session.add(v)
        db.session.flush()
    return v


def allinea_vettore_proprio(azienda):
    """Dopo aver cambiato i dati aziendali, il vettore della concessionaria li riprende."""
    v = vettore_proprio()
    v.nome, v.attivo = azienda.ragione_sociale, True
    for campo in ("piva", "codice_fiscale", "indirizzo", "cap", "comune", "provincia", "stato", "lat", "lon"):
        setattr(v, campo, getattr(azienda, campo))


def allinea_sede_legale(azienda):
    """La sede legale della concessionaria è anche una destinazione (sede propria), creata e aggiornata
    dai Dati aziendali: stesso indirizzo e stessa posizione sulla mappa."""
    if not azienda.comune:
        return None
    s = Sede.query.filter_by(sede_legale=True).first()
    if s is None:
        s = Sede(tipo="propria", sede_legale=True, nome="Sede legale")
        db.session.add(s)
    for campo in ("indirizzo", "cap", "comune", "provincia", "stato", "lat", "lon"):
        setattr(s, campo, getattr(azienda, campo))
    s.attiva = True
    return s


def vettore_predefinito(utente):
    """Il vettore di chi guida, dall'azienda per cui lavora: per la concessionaria il suo vettore,
    per un fornitore un vettore con i dati della sua azienda (creato al primo uso)."""
    if utente.ruolo == "fornitore" and utente.sede is not None:
        v = Vettore.query.filter_by(sede_id=utente.sede_id).first()
        if v is None:
            s = utente.sede
            v = Vettore(nome=s.nome, piva=s.piva or "", codice_fiscale=s.codice_fiscale or "", indirizzo=s.indirizzo,
                        cap=s.cap, comune=s.comune, provincia=s.provincia, stato=s.stato, lat=s.lat, lon=s.lon,
                        sede_id=s.id)
            db.session.add(v)
            db.session.flush()
        return v
    return vettore_proprio()


def completa_vettore(utente):
    """Se chi guida non ha ancora un vettore, prende quello della sua azienda."""
    if utente.vettore is None or not utente.vettore.attivo:
        utente.vettore = vettore_predefinito(utente)
    return utente.vettore


LEGALI = {"SRL", "SPA", "SNC", "SAS", "SRLS", "SS", "SAPA", "SCARL", "COOP", "DI", "DEI", "DELLA", "DEL", "E", "&"}


def genera_sigla(nome):
    """Sigla dei codici degli adesivi dal nome (es. "Concessionaria Demo S.r.l." → CDEMO): iniziali delle
    parole significative, completata con l'ultima parola fino a 5 lettere; unica su tutto il portale."""
    import re
    import unicodedata
    testo = unicodedata.normalize("NFKD", nome or "").encode("ascii", "ignore").decode().upper()
    parole = [p for p in re.split(r"[^A-Z]+", testo.replace(".", "")) if p and p not in LEGALI] or ["GV"]
    base = "".join(p[0] for p in parole)[:5]
    if len(base) < 5:
        base = (base[:-1] + parole[-1])[:5] if len(parole) > 1 else parole[0][:5]
    base = base if len(base) >= 2 else (base + "GV")[:2]
    tutte = {o.sigla for o in Organizzazione.query.all() if o.sigla}
    sigla, n = base, 1
    while sigla in tutte:
        n += 1
        sigla = base[:5 - len(str(n))] + str(n)
    return sigla


def sigla_valida(sigla, org_id):
    """La sigla scelta in Dati aziendali: 2-5 lettere, non usata da un'altra concessionaria."""
    import re
    sigla = (sigla or "").strip().upper()
    if not re.fullmatch(r"[A-Z]{2,5}", sigla):
        raise Vietato("La sigla degli adesivi deve avere da 2 a 5 lettere (senza numeri né spazi).")
    altra = Organizzazione.query.filter(Organizzazione.sigla == sigla, Organizzazione.id != org_id).first()
    if altra:
        raise Vietato("Questa sigla è già usata da un'altra concessionaria: scegline un'altra.")
    return sigla


def adesivi_usati(org):
    """Adesivi della concessionaria che contano per il limite del contratto (quelli di prova "-P" no)."""
    # 21/12/2026: i codici digitali (senza adesivo fisico) non contano
    return Tag.query.filter(Tag.org_id == org.id, ~Tag.codice.like("%-P%"),
                            or_(Tag.origine.is_(None), Tag.origine != "digitale")).execution_options(
        tutte_le_organizzazioni=True).count()


def nuovi_codici_adesivi(quanti, org_id=None, controlla_limite=True):
    """Codici progressivi della concessionaria (quella attiva o org_id): SIGLA-0001, SIGLA-0002… (si riparte dal più alto).
    02/12/2026: rispetta il limite di adesivi del contratto (Organizzazione.limite_adesivi, vuoto = senza limite)."""
    org = db.session.get(Organizzazione, org_id or g.org_id)
    if controlla_limite and org.limite_adesivi:
        usati = adesivi_usati(org)
        if usati + quanti > org.limite_adesivi:
            raise Vietato(f"Avete già {usati} adesivi NFC su {org.limite_adesivi} previsti dal vostro piano Getvingo: "
                          "per aggiungerne altri chiedete a Getvingo di aumentare il limite.")
    if not org.sigla:
        org.sigla = genera_sigla(org.nome)
    prefisso = org.sigla + "-"
    numeri = [int(t.codice[len(prefisso):]) for t in Tag.query.filter(Tag.codice.like(prefisso + "%"))
              .execution_options(tutte_le_organizzazioni=True) if t.codice[len(prefisso):].isdigit()]
    primo = max(numeri, default=0) + 1
    codici = [f"{prefisso}{n:04d}" for n in range(primo, primo + quanti)]
    for c in codici:
        db.session.add(Tag(codice=c, org_id=org.id))
    return codici


def primo_adesivo_libero(uid, origine, utente=None):
    """Adesivo per un numero di serie nuovo: sempre un codice nuovo dopo il più alto (09/12/2026).
    Un codice già creato non si riusa mai: il suo link può essere scritto su un altro adesivo."""
    # 09/12/2026, codifica definitiva (scelta dell'utente): ogni adesivo nuovo prende un codice nuovo dopo il più alto.
    # Un codice già creato senza numero di serie può avere il suo link /t/<codice> scritto su un altro adesivo
    # (iPhone, "crea a mano"): riusarlo darebbe lo stesso codice a due adesivi diversi.
    t = Tag.query.filter_by(codice=nuovi_codici_adesivi(1)[0]).first()
    t.uid, t.origine, t.preparato_at = uid, origine, adesso()
    t.preparato_da = utente
    return t


def blocco_telaio(tag, vin):
    """09/12/2026, scelta dell'utente: l'abbinamento è definitivo. Un adesivo già abbinato a un telaio non si
    abbina mai a un altro (nemmeno dopo consegna o eliminazione dell'auto): solo di nuovo a quello stesso telaio.
    Ritorna il messaggio d'errore, o None se si può abbinare."""
    if tag is not None and tag.primo_vin and vin and tag.primo_vin != vin:
        return (f"L'adesivo {tag.codice} è già stato abbinato al telaio {tag.primo_vin}: l'abbinamento è definitivo, "
                "non si può usare per un altro telaio. Usa un adesivo nuovo.")
    return None


def abbina_tag(tag, v, utente):
    """Adesivo sull'auto; il primo abbinamento resta nel registro degli adesivi (chi, quando, telaio).
    Un adesivo resta legato per sempre al suo primo telaio (vedi blocco_telaio)."""
    errore = blocco_telaio(tag, v.vin)
    if errore:
        raise Vietato(errore)
    tag.veicolo, tag.abbinato_at = v, adesso()
    tag.ultimo_veicolo_id = v.id
    if tag.impronta is not None:  # 24/12/2026 sera: etichetta stampata prima, l'impronta è già sull'etichetta
        v.impronta = tag.impronta
    if tag.primo_abbinamento_at is None:
        tag.primo_abbinamento_at, tag.primo_abbinamento_da, tag.primo_vin = adesso(), utente, v.vin


def tag_dell_auto(v):
    """L'adesivo dell'auto: quello abbinato o, dopo la consegna, quello rimasto fisicamente sopra."""
    if v.tag is not None:
        return v.tag
    return Tag.query.filter(Tag.ultimo_veicolo_id == v.id, Tag.veicolo_id.is_(None),
                            Tag.trasferito_at.is_(None), Tag.sostituito_da.is_(None)).first()


CAMPI_TRASFERIMENTO = ("vin", "marca", "modello", "versione", "alimentazione", "anno", "colore", "targa",
                       "tipologia", "condizione", "km")


def _piva_pulita(piva):
    piva = "".join(c for c in (piva or "").upper() if c.isalnum())
    return piva[2:] if piva.startswith("IT") and len(piva) == 13 else piva


def dealer_della_sede(sede):
    """Il dealer Getvingo dietro una destinazione esterna di tipo concessionario o rivenditore: solo con la stessa
    P. IVA dei suoi Dati aziendali. Il nome non basta: basterebbe inventare un luogo per scoprire chi usa Getvingo."""
    if sede is None or sede.tipo not in Sede.COMMERCIO:
        return None
    piva = _piva_pulita(sede.piva)
    if len(piva) < 8 or not piva.strip("0"):
        return None
    trovati = {a.org_id for a in Azienda.query.filter(Azienda.org_id != g.org_id)
               .execution_options(tutte_le_organizzazioni=True) if _piva_pulita(a.piva) == piva}
    dealer = [o for o in (db.session.get(Organizzazione, x) for x in trovati) if o and o.attiva and not o.piattaforma]
    return dealer[0] if len(dealer) == 1 else None


def ddt_uscita_dealer(v):
    """(movimento, dealer) se l'ultimo DDT dell'auto, in viaggio o arrivato, va verso un dealer Getvingo;
    altrimenti (None, None). È il DDT in uscita che sblocca "Proponi il trasferimento"."""
    m = v.movimento_aperto or v.ultimo_arrivo
    if m is None or m.ddt is None:
        return None, None
    dealer = dealer_della_sede(m.a_sede)
    return (m, dealer) if dealer else (None, None)


def _controlla_trasferibile(v):
    """Il dealer che riceve, se il veicolo si può trasferire adesso; altrimenti Vietato."""
    if v.trasferita_a:
        raise Vietato(f"Il veicolo è già stato trasferito a {v.trasferita_a}.")
    m, dealer = ddt_uscita_dealer(v)
    if dealer is None:
        raise Vietato("Prima serve il DDT in uscita verso l'altro dealer, con la sua P. IVA tra le Destinazioni esterne.")
    if v.movimento_predisposto:
        raise Vietato("Il veicolo ha un DDT da ritirare: prima va preso in carico o annullato.")
    if v.preparazione_attiva:
        raise Vietato("Il veicolo è in preparazione: prima va finita o eliminata.")
    return dealer


def proposta_aperta(v):
    """La proposta di trasferimento in attesa per questo veicolo (del proprio dealer), o None."""
    return TrasferimentoDealer.query.filter_by(da_org_id=v.org_id, veicolo_id=v.id, stato="attesa").first()


def proponi_trasferimento(v, utente):
    """Veicolo venduto a un altro dealer Getvingo, dopo il DDT in uscita verso di lui: gli si propone di prenderlo.
    Chi propone non viene a sapere niente dello stock dell'altro."""
    if utente.ruolo != "admin":
        raise Vietato("Solo un amministratore può trasferire un veicolo a un altro dealer.")
    dealer = _controlla_trasferibile(v)
    if proposta_aperta(v):
        raise Vietato("La proposta è già stata inviata: aspetta la risposta o ritirala.")
    p = TrasferimentoDealer(da_org_id=v.org_id, a_org_id=dealer.id, da_nome=organizzazione_attiva().nome,
                            a_nome=dealer.nome, veicolo_id=v.id, veicolo=v.descrizione[:300], marca=v.marca or "",
                            vin=v.vin, creato_da_id=utente.id)
    db.session.add(p)
    return p


def ritira_trasferimento(v, utente):
    if utente.ruolo != "admin":
        raise Vietato("Solo un amministratore può ritirare la proposta.")
    p = proposta_aperta(v)
    if p is None:
        raise Vietato("Non c'è una proposta in attesa per questo veicolo.")
    p.stato, p.deciso_at, p.deciso_da = "ritirato", adesso(), utente.nome


def trasferimenti_in_arrivo():
    """Proposte in attesa di risposta per il proprio dealer (solo per l'amministratore)."""
    if g.get("utente") is None or g.utente.ruolo != "admin" or not g.get("org_id"):
        return []
    return (TrasferimentoDealer.query.filter_by(a_org_id=g.org_id, stato="attesa")
            .order_by(TrasferimentoDealer.creato_at).all())


def trasferimento_in_arrivo(proposta_id):
    return next((p for p in trasferimenti_in_arrivo() if p.id == proposta_id), None)


def rifiuta_trasferimento(p, utente):
    p.stato, p.deciso_at, p.deciso_da = "rifiutato", adesso(), utente.nome


def accetta_trasferimento(p, utente):
    """L'amministratore di chi riceve accetta: il veicolo passa nel suo stock e va in archivio dall'altra parte."""
    if utente.ruolo != "admin" or p.a_org_id != g.org_id or p.stato != "attesa":
        raise Vietato("Questa proposta non è più in attesa.")
    if Veicolo.query.filter_by(vin=p.vin).first():
        raise Vietato("Avete già un veicolo con questo telaio: controllatelo prima di accettare.")
    tutte = {"tutte_le_organizzazioni": True}
    mia, non_pronto = g.org_id, f"Il veicolo non è più pronto per il trasferimento: sentite {p.da_nome}."
    v = Veicolo.query.filter_by(id=p.veicolo_id, org_id=p.da_org_id).execution_options(**tutte).first()
    chi = Utente.query.filter_by(id=p.creato_da_id, org_id=p.da_org_id).execution_options(**tutte).first()
    if v is None or chi is None or v.vin != p.vin:
        raise Vietato(non_pronto)
    org = db.session.get(Organizzazione, mia)
    # il resto riguarda il veicolo di chi lo manda: si lavora per un momento dalla sua parte
    g.org_id = p.da_org_id
    try:
        try:
            dealer = _controlla_trasferibile(v)
        except Vietato:
            raise Vietato(non_pronto)
        if dealer.id != mia:
            raise Vietato(non_pronto)
        nuovo = _trasferisci(v, org, chi)
        p.stato, p.deciso_at, p.deciso_da = "accettato", adesso(), utente.nome
        db.session.flush()
    finally:
        g.org_id = mia
    return nuovo


def _trasferisci(v, org, utente):
    """Il dealer riceve i dati del veicolo (non DDT né storico, che restano qui) in stock nella sua sede legale;
    l'adesivo resta lo stesso ma prende un codice con la sua sigla (il link vecchio continua a portare lì). Qui il
    veicolo va in archivio come consegnato."""
    tutte = {"tutte_le_organizzazioni": True}
    sede = (Sede.query.filter_by(org_id=org.id, tipo="propria", attiva=True).execution_options(**tutte)
            .order_by(Sede.sede_legale.desc(), Sede.id).first())
    nuova = Veicolo(org_id=org.id, sede=sede, stato="in_sede", note_interne=f"Arrivata da {organizzazione_attiva().nome}.",
                    **{k: getattr(v, k) for k in CAMPI_TRASFERIMENTO})
    db.session.add(nuova)
    db.session.flush()
    vecchio = tag_dell_auto(v)
    if vecchio is not None:
        codice = nuovi_codici_adesivi(1, org_id=org.id, controlla_limite=False)[0]
        db.session.flush()
        t = Tag.query.filter_by(codice=codice).execution_options(**tutte).first()
        uid, vecchio.uid = vecchio.uid, None
        db.session.flush()  # il numero di serie è unico sul portale: prima si toglie dall'adesivo vecchio
        t.uid, t.origine, t.preparato_at, t.codice_precedente = uid, "trasferito", adesso(), vecchio.codice
        abbina_tag(t, nuova, None)
        vecchio.veicolo, vecchio.abbinato_at = None, None
        vecchio.trasferito_at, vecchio.trasferito_a = adesso(), org.nome
    v.stato, v.consegnato_at, v.trasferita_a = "consegnato", adesso(), org.nome
    registra_evento(v, "trasferimento", utente, None, None)
    return nuova


def organizzazione_attiva():
    return db.session.get(Organizzazione, g.org_id)


def profilo_guida_mancante(utente):
    """Cosa manca al profilo di guida per partire col solo tocco (vuoto = pronto).
    Il vettore non manca mai: si prende quello dell'azienda per cui si lavora."""
    completa_vettore(utente)
    mancano = []
    if utente.vettore is None or not utente.vettore.attivo:
        mancano.append("vettore")
    if utente.mezzo not in Movimento.MEZZI:
        mancano.append("modalità di trasporto")
    return mancano  # 22/11/2026: la firma non si salva più, si fa col dito a ogni partenza


def causale_per(da_sede, a_sede):
    """La causale si ricava dal tipo di destinazione (e di partenza, per i rientri)."""
    if stesso_partner(da_sede, a_sede):
        return TRASFERIMENTO_INTERNO
    if a_sede.tipo == "cliente":
        return "Consegna a cliente"
    if a_sede.esterna:
        return "Invio lavorazione"
    if a_sede.tipo == "esposizione":
        return "Conto esposizione"
    if a_sede.tipo in Sede.COMMERCIO:
        return "Conto visione"
    if da_sede is not None and da_sede.esterna:
        return "Reso lavorazione"
    if da_sede is not None and da_sede.tipo == "esposizione":
        return "Reso esposizione"
    if da_sede is not None and da_sede.tipo in Sede.COMMERCIO:
        return "Reso"
    return TRASFERIMENTO_INTERNO


TRASFERIMENTO_INTERNO = "Trasferimento interno"


def e_trasferimento_interno(da_sede, a_sede):
    """Tra sedi e piazzali della stessa concessionaria (23/11/2026, richiesta dell'utente)."""
    return da_sede is not None and a_sede is not None and da_sede.tipo == "propria" and a_sede.tipo == "propria"


def stesso_partner(da_sede, a_sede):
    """13/12/2026: tra la sede principale e una secondaria dello stesso partner lavorazioni."""
    return (da_sede is not None and a_sede is not None and da_sede.esterna and a_sede.esterna
            and da_sede.principale.id == a_sede.principale.id)


def _rendi_interno(dati, da_sede):
    """Movimento tra sedi o piazzali della concessionaria: causale "Trasferimento interno" e nessuna lavorazione
    da descrivere (23/11/2026). Il mittente resta la concessionaria (vedi mittente)."""
    a_sede = db.session.get(Sede, dati.get("a_sede_id") or 0)
    if e_trasferimento_interno(da_sede, a_sede):
        dati["causale"], dati["lavorazione"], dati["lavorazione_note"] = TRASFERIMENTO_INTERNO, Movimento.NESSUNA, ""
    return dati


def destinazioni_rapide(veicolo, utente):
    """Destinazioni proponibili con un tocco: (più usate da questo utente, gruppi per tipo).
    Un'auto pronta va solo nella sede di consegna."""
    sedi = Sede.query.filter(Sede.attiva.is_(True), Sede.id != (veicolo.sede_id or 0))
    if veicolo.fase == "pronta":
        sedi = sedi.filter(Sede.id == veicolo.consegna_sede_id)
    sedi = [s for s in sedi.order_by(Sede.tipo != "propria", Sede.tipo, Sede.nome).all() if meta_permessa(utente, s)]
    uso = dict(db.session.query(Movimento.a_sede_id, func.count())
               .filter(Movimento.partenza_utente_id == utente.id).group_by(Movimento.a_sede_id).all())
    preferite = sorted((s for s in sedi if uso.get(s.id)), key=lambda s: -uso[s.id])[:4]
    altre = [s for s in sedi if s not in preferite]
    return preferite, [(Sede.TIPI[t], list(gr)) for t, gr in groupby(altre, key=lambda s: s.tipo)]


def destinazioni_ordinate(veicolo, utente):
    """Tutte le destinazioni per "Dove la porti?", dalla più probabile (13/11/2026 notte): [(luogo, motivo)].

    1. se l'auto è da un fornitore, il luogo da cui è arrivata (il rientro); poi le altre sedi della concessionaria
    2. i fornitori e gli altri luoghi già usati per auto simili (stessa marca e modello pesa di più, poi lo
       stesso tipo: vetture con vetture, commerciali con commerciali) e da chi guarda
    3. gli altri luoghi
    4. in fondo i meno affini: luoghi usati quasi solo per l'altro tipo di veicolo (es. un allestitore per una vettura)
    Un'auto pronta va solo nella sede di consegna."""
    sedi = Sede.query.filter(Sede.attiva.is_(True), Sede.id != (veicolo.sede_id or 0))
    if veicolo.fase == "pronta":
        sedi = sedi.filter(Sede.id == veicolo.consegna_sede_id)
    sedi = [s for s in sedi.all() if meta_permessa(utente, s)]
    storia = (db.session.query(Movimento.a_sede_id, Veicolo.marca, Veicolo.modello, Veicolo.tipologia,
                               Movimento.partenza_utente_id)
              .join(Veicolo, Movimento.veicolo_id == Veicolo.id)
              .filter(Movimento.valido(), Movimento.veicolo_id != veicolo.id).all())
    def k(t):
        return (t or "").strip().lower()
    simili, stesso_tipo, altro_tipo, mie = Counter(), Counter(), Counter(), Counter()
    for sede_id, marca, modello, tipologia, chi in storia:
        if k(marca) == k(veicolo.marca) and k(modello) == k(veicolo.modello):
            simili[sede_id] += 1
        if (tipologia or "vettura") == (veicolo.tipologia or "vettura"):
            stesso_tipo[sede_id] += 1
        else:
            altro_tipo[sede_id] += 1
        if chi == utente.id:
            mie[sede_id] += 1
    arrivo = veicolo.arrivo_qui if veicolo.sede is not None and veicolo.sede.esterna else None
    da_dove = arrivo.da_sede_id if arrivo else None
    commerciale = veicolo.tipologia == "commerciale"
    ordine_tipi = ("propria", "carrozzeria", "officina", "allestitore", "altro", "esposizione", "concessionario",
                   "rivenditore", "cliente")

    def posto(s):
        punteggio = simili[s.id] * 5 + stesso_tipo[s.id] + mie[s.id] * 2
        # meno affine: usato sempre e solo per l'altro tipo di veicolo (almeno 3 volte), o un allestitore per una vettura
        poco_affine = (stesso_tipo[s.id] == 0 and altro_tipo[s.id] >= 3) or (s.tipo == "allestitore" and not commerciale)
        if s.id == da_dove:
            livello, motivo = 0, "da qui è arrivata"
        elif s.tipo == "propria":
            livello, motivo = 1, "sede"
        elif poco_affine:
            livello, motivo = 4, "di solito per commerciali" if not commerciale else "di solito per vetture"
        elif punteggio:
            livello = 2
            motivo = (f"usata per {simili[s.id]} {'auto simile' if simili[s.id] == 1 else 'auto simili'}" if simili[s.id]
                      else "la usi spesso" if mie[s.id] else "già usata")
        else:
            livello, motivo = 3, "partner" if s.esterna and s.tipo in Sede.FORNITORI else ""
        return (livello, -punteggio, ordine_tipi.index(s.tipo) if s.tipo in ordine_tipi else 99, s.nome.lower()), motivo

    valutate = [(posto(s), s) for s in sedi]
    valutate.sort(key=lambda x: x[0][0])
    return [(s, motivo) for (_, motivo), s in valutate]


TIPI_DESTINAZIONE_NUOVA = ("altro", "cliente", "carrozzeria", "officina", "allestitore", "esposizione", "concessionario",
                           "rivenditore")


def destinazione_scritta(nome, tipo="altro"):
    """Destinazione non in elenco, scritta da chi parte: se esiste già con quel nome si usa quella,
    altrimenti nasce un nuovo luogo. La sua posizione si fissa al primo arrivo (vedi _per_conto)."""
    from . import anagrafica
    nome = " ".join((nome or "").split())[:200]
    if len(nome) < 3:
        raise Vietato("Scrivi il nome della destinazione.")
    esistente = Sede.query.filter(func.lower(Sede.nome) == nome.lower()).first()
    if esistente is not None:
        if not esistente.attiva:
            raise Vietato(f"{esistente.nome} è disattivata in Gestione.")
        return esistente
    sede = Sede(nome=nome, tipo=tipo if tipo in TIPI_DESTINAZIONE_NUOVA else "altro")
    # come in Gestione: indirizzo trovato sulla mappa e dati fiscali (per un cliente basta il codice fiscale)
    anagrafica.leggi_indirizzo(sede)
    anagrafica.leggi_fiscali(sede, obbligatori=True, solo_cf=sede.tipo == "cliente")
    db.session.add(sede)
    db.session.flush()
    return sede


def parti_col_tocco(veicolo, a_sede, utente, lat=None, lon=None, causale=None, posizione=None,
                    lavorazione="", lavorazione_note="", firma=None):
    """"Inizia spostamento": si sceglie solo la destinazione, il resto viene dal profilo di guida.
    La lavorazione, se la destinazione è esterna, si può scegliere già qui (schermata del tocco, 12/11/2026)
    oppure dopo (entro la chiusura del DDT)."""
    mancano = profilo_guida_mancante(utente)
    if mancano:
        raise Vietato("Completa il tuo profilo di guida: manca " + ", ".join(mancano) + ".")
    if a_sede is None or not a_sede.attiva:
        raise Vietato("Scegli la destinazione.")
    # verso un concessionario/rivenditore si sceglie: conto visione (può tornare) o vendita
    if a_sede.tipo not in Sede.COMMERCIO or causale not in Movimento.CAUSALI_RIVENDITORE:
        causale = causale_per(veicolo.sede, a_sede)
    dati = {"a_sede_id": a_sede.id, "causale": causale,
            "vettore_id": utente.vettore_id, "conducente": utente.nome,
            "lavorazione": "" if a_sede.esterna else Movimento.NESSUNA, "lavorazione_note": "",
            "mezzo": utente.mezzo}
    if a_sede.esterna and lavorazione:
        note = " ".join((lavorazione_note or "").split())[:300]
        if lavorazione not in Movimento.LAVORAZIONI or lavorazione == Movimento.NESSUNA:
            raise Vietato("Scegli la lavorazione da fare.")
        if not note:
            raise Vietato("Scrivi (o detta) i dettagli della lavorazione da fare.")
        dati.update(lavorazione=lavorazione, lavorazione_note=note)
    if not firma and not firme_facoltative():
        raise Vietato(SERVE_FIRMA_CONDUCENTE)
    return crea_movimento(veicolo, dati, utente, firma_conducente=firma, lat=lat, lon=lon, posizione=posizione)


def assegnabili(veicolo, a_sede_id=None, tutti=False):
    """Chi può essere incaricato di ritirare un DDT predisposto: i dipendenti della concessionaria, le persone
    del fornitore da cui parte l'auto e (11/12/2026, richiesta dell'utente: i fornitori vengono a prendersi
    i mezzi) quelle del fornitore di destinazione. tutti=True: le persone di ogni luogo esterno attivo, per il
    modulo (la destinazione non è ancora scelta: la pagina mostra solo quelle di partenza e destinazione)."""
    persone = [u for u in Utente.query.filter_by(attivo=True, supporto=False) if u.interno and not u.eliminato]
    sedi = set()
    if veicolo.sede is not None and veicolo.sede.esterna:
        sedi.add(veicolo.sede_id)
    if a_sede_id:
        sedi.add(a_sede_id)
    esterni = [u for u in Utente.query.filter(Utente.attivo.is_(True), Utente.sede_id.isnot(None))
               if not u.eliminato and u.sede is not None and u.sede.esterna and u.sede.attiva
               and (tutti or u.sedi_ids & sedi) and u.puo("prendere_in_carico")]  # 15/12/2026: anche le sedi secondarie del partner
    return sorted(persone, key=lambda u: u.nome) + sorted(esterni, key=lambda u: (u.sede.nome, u.nome))


def puo_prendere_in_carico(mov, utente):
    """Il DDT predisposto lo prende in carico solo la persona a cui è assegnato (sul posto, vedi
    prendi_in_carico). Per i DDT predisposti prima dell'assegnazione: personale interno o il fornitore
    di partenza o di arrivo."""
    if mov.stato != "predisposto":
        return False
    if not utente.interno and not utente.puo("prendere_in_carico"):  # 16/12/2026: autorizzazione del partner
        return False
    if mov.assegnato_a_id is not None:
        return utente.id == mov.assegnato_a_id
    if utente.interno:
        return True
    return bool(utente.sedi_ids & {mov.da_sede_id, mov.a_sede_id})


def prendi_in_carico(mov, utente, conducente, firma_conducente, lat=None, lon=None, mezzo=""):
    """Chi ritira l'auto conferma il DDT già creato dall'ufficio, firma e parte."""
    if not utente.interno and not utente.puo("prendere_in_carico"):
        raise Vietato("Il dealer non ti ha dato l'autorizzazione a prendere in carico i DDT.")
    if not puo_prendere_in_carico(mov, utente):
        raise Vietato("Non puoi prendere in carico questo DDT.")
    if lat is None or lon is None:
        raise Vietato(SERVE_POSIZIONE)
    da = mov.da_sede
    if da is not None and da.lat is not None:
        metri = distanza_m(lat, lon, da.lat, da.lon)
        if metri > RAGGIO_ARRIVO_M:
            raise Vietato(f"Sei a {_distanza_leggibile(metri)} da {da.nome}: il DDT si prende in carico solo "
                          f"entro {RAGGIO_ARRIVO_M} m dal punto di partenza, vicino all'auto.")
    if mov.assegnato_a is not None:
        conducente = mov.assegnato_a.nome
    if mov.scaduto:
        raise Vietato("Il tempo per il ritiro è scaduto: chiedi all'ufficio di rinnovarlo.")
    if not conducente:
        raise Vietato("Indica chi sposta il mezzo.")
    if not firma_conducente and not firme_facoltative():
        raise Vietato(SERVE_FIRMA_CONDUCENTE)
    if not mov.mezzo:
        if mezzo not in Movimento.MEZZI:
            raise Vietato("Indica come viaggia l'auto (su strada, bisarca, carro attrezzi…).")
        mov.mezzo = mezzo
    controlla_un_viaggio_alla_volta(utente, mov.mezzo, mov.ddt_id)
    mov.stato = "aperto"
    mov.conducente = conducente
    mov.partenza_at = adesso()
    mov.partenza_utente_id = utente.id
    mov.partenza_lat, mov.partenza_lon = lat, lon
    mov.firma_conducente = firma_conducente
    fissa_stima_viaggio(mov)
    mov.veicolo.stato, mov.veicolo.sede = "in_viaggio", None
    registra_evento(mov.veicolo, "partenza", utente, lat, lon, mov.ddt)
    registra_azione("presa_in_carico", utente, mov.veicolo, mov.ddt)


def rinnova_ritiro(mov, ore=24):
    mov.ritiro_entro_at = scadenza_ritiro(adesso(), ore)


RAGGIO_ARRIVO_M = 200
# 13/12/2026, richiesta dell'utente: si prosegue solo con la posizione esatta. Il telefono dichiara il raggio
# d'errore (coords.accuracy): oltre questi metri è la posizione approssimativa (rete, "Posizione esatta" spenta)
# e non vale. Stesso numero di GETVINGO_PRECISIONE_MAX in app.js.
PRECISIONE_MAX_M = 20


def posizione_esatta(precisione):
    return precisione is not None and 0 <= precisione <= PRECISIONE_MAX_M
# ogni passo confermato (presa in carico, arrivo, fine lavori, consegna) registra la posizione del telefono
SERVE_POSIZIONE = ("Serve la posizione del telefono: consenti l'accesso alla posizione e riprova. "
                   "Ogni passo si conferma con la posizione.")

NOMI_TOCCO = {"partenza": "Partenza", "tocco": "Tocco dell'adesivo", "arrivo": "Arrivo"}


def tocchi_viaggio(mov):
    """Ogni tocco registrato sull'auto durante il viaggio, con orario e minuti trascorsi:
    [{"nome", "at", "utente", "dal_precedente", "dalla_partenza"}] (timedelta)."""
    if mov.partenza_at is None:
        return []
    fine = mov.arrivo_at or adesso()
    eventi = (Evento.query.filter(Evento.veicolo_id == mov.veicolo_id, Evento.at >= mov.partenza_at,
                                  Evento.at <= fine, Evento.tipo.in_(list(NOMI_TOCCO)))
              .order_by(Evento.at, Evento.id).all())
    righe, prima = [], mov.partenza_at
    for e in eventi:
        righe.append({"nome": NOMI_TOCCO[e.tipo], "at": e.at, "utente": e.utente,
                      "dal_precedente": e.at - prima, "dalla_partenza": e.at - mov.partenza_at})
        prima = e.at
    return righe


def distanza_m(lat1, lon1, lat2, lon2):
    """Distanza in metri tra due punti (formula dell'emisenoverso)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6_371_000 * math.asin(math.sqrt(a))


def _distanza_leggibile(metri):
    return f"{metri:.0f} m" if metri < 1000 else f"{metri / 1000:.1f} km".replace(".", ",")


def puo_confermare_arrivo(mov, utente):
    """Chiude il DDT chi si trova entro RAGGIO_ARRIVO_M dalla destinazione (la posizione la controlla
    registra_arrivo); il fornitore destinatario anche da lontano. In una sede o piazzale della
    concessionaria la ricezione la conferma solo il suo personale (anche se l'auto la porta il fornitore)."""
    if mov.stato != "aperto":
        return False
    if not utente.interno and not utente.puo("ricevere"):  # 16/12/2026: autorizzazione del partner
        return False
    return utente.interno or mov.a_sede is None or mov.a_sede.tipo != "propria"


# viaggio senza stima possibile (manca la posizione della partenza o della destinazione, es. un fornitore
# scritto a mano): si considera arrivato in ritardo dopo questo tempo dalla partenza
MINUTI_VIAGGIO_SENZA_STIMA = 120


def arrivo_atteso(mov):
    """(quando doveva arrivare, True se stimato dalle posizioni / False se tempo di riferimento)."""
    if mov.stima_viaggio_min:
        return mov.partenza_at + timedelta(minutes=mov.stima_viaggio_min), True
    stima = stima_viaggio(mov)
    if stima is not None:
        return stima["arrivo"], True
    return mov.partenza_at + timedelta(minutes=MINUTI_VIAGGIO_SENZA_STIMA), False


def viaggio_in_ritardo(mov):
    """Minuti oltre l'arrivo atteso (in tutte e due le direzioni, verso il fornitore e dal fornitore),
    o None se il DDT non è in viaggio."""
    if mov.stato != "aperto" or mov.partenza_at is None:
        return None
    atteso, _ = arrivo_atteso(mov)
    return max(0, int((adesso() - atteso).total_seconds() // 60))


def destinatario_conferma_ovunque(mov, utente):
    """L'account del fornitore destinatario conferma la ricezione anche senza essere nel raggio."""
    return utente.ruolo == "fornitore" and mov.a_sede_id in utente.sedi_ids


def _per_conto(mov, utente, lat, lon):
    """False se il telefono è nell'area della destinazione (o chi conferma è il fornitore destinatario).
    Per tutti gli altri, amministratore compreso, fuori dall'area l'arrivo non si può confermare."""
    dest = mov.a_sede
    if destinatario_conferma_ovunque(mov, utente):
        return False
    if lat is not None and dest.lat is not None:
        metri = distanza_m(lat, lon, dest.lat, dest.lon)
        if metri <= RAGGIO_ARRIVO_M:
            return False
        motivo = (f"Sei a {_distanza_leggibile(metri)} da {dest.nome}: il DDT si chiude solo entro "
                  f"{RAGGIO_ARRIVO_M} m dalla destinazione.")
    elif dest.lat is None and lat is not None:
        # destinazione nuova (scritta a mano o senza mappa): il primo arrivo ne fissa il punto
        dest.lat, dest.lon = lat, lon
        return False
    else:
        motivo = "Serve la posizione del telefono per confermare l'arrivo: attiva la localizzazione e riprova."
    raise Vietato(motivo)


def indica_lavorazione(ddt, utente, lavorazione, note):
    """Lavorazione aggiunta durante il viaggio (revisione tracciata del DDT): la indica solo
    la concessionaria, mai il fornitore che riceve l'auto."""
    if not utente.interno:
        raise Vietato("La lavorazione la indica la concessionaria.")
    note = (note or "").strip()[:300]
    if lavorazione not in Movimento.LAVORAZIONI:
        raise Vietato("Scegli la lavorazione da fare.")
    if lavorazione != Movimento.NESSUNA and not note:
        raise Vietato("Scrivi i dettagli della lavorazione da fare.")
    nuovi = {campo: getattr(ddt.movimento, campo) for campo in CAMPI_MODIFICABILI}
    nuovi.update(lavorazione=lavorazione, lavorazione_note=note)
    return modifica_ddt(ddt, nuovi, utente)


def puo_modificare(ddt, utente):
    """Lo modifica chi l'ha emesso (account del mittente). Dopo l'arrivo solo ufficio e admin
    della concessionaria, e solo sui DDT emessi dalla concessionaria."""
    if ddt.annullato_at:
        return False
    m = ddt.movimento
    if not account_del_luogo(m.da_sede, utente) and ddt.creato_da_id != utente.id:
        return False
    # 22/11/2026: prima dell'arrivo chi l'ha emesso (o una mansione d'ufficio); dopo solo le mansioni d'ufficio
    if utente.interno and ddt.creato_da_id != utente.id and not utente.puo("modificare_ddt"):
        return False
    return m.stato != "chiuso" or utente.gestione


def puo_vedere_veicolo(veicolo, utente):
    if utente.interno:
        return utente.vede_auto(veicolo)  # il venditore: solo le sue e quelle libere
    if utente.sede_id is None:
        return False
    if veicolo.sede is not None and veicolo.sede.id in utente.sedi_ids and veicolo.stato == "in_sede":
        return True
    return any(m.ddt and not m.ddt.annullato_at and puo_vedere(m.ddt, utente) and m.stato != "chiuso" for m in veicolo.movimenti)


def puo_vedere(ddt, utente):
    if utente.ruolo == "venditore":
        # 23/11/2026 sera, richiesta dell'utente: solo i DDT delle sue auto vendute o delle movimentazioni fatte da lui
        return any(x.veicolo is not None and x.veicolo.venditore_id == utente.id
                   or utente.id in (x.partenza_utente_id, x.assegnato_a_id, x.arrivo_utente_id)
                   for x in (ddt.movimenti or [ddt.movimento])) or ddt.creato_da_id == utente.id
    if utente.interno:
        return True
    m = ddt.movimento
    return bool(utente.sedi_ids & {m.da_sede_id, m.a_sede_id, m.arrivo_sede_id})


# campo del movimento -> (etichetta, come mostrarne il valore)
CAMPI_MODIFICABILI = {
    "a_sede_id": ("Destinazione", lambda v: db.session.get(Sede, v).nome if v else "—"),
    "causale": ("Causale", str),
    "vettore_id": ("Vettore", lambda v: db.session.get(Vettore, v).nome if v else "—"),
    "conducente": ("Conducente", lambda v: v or "—"),
    "lavorazione": ("Lavorazione", str),
    "lavorazione_note": ("Note lavorazione", lambda v: v or "—"),
    "mezzo": ("Modalità di trasporto", lambda v: v or "—"),
}


def modifica_ddt(ddt, nuovi, utente, assegnato=None):
    """Applica le modifiche e salva una revisione con i soli campi cambiati.
    Restituisce la revisione, o None se non è cambiato nulla.
    11/12/2026: in un DDT da ritirare si cambia anche a chi è assegnato il ritiro (assegnato = Utente;
    anche una persona del fornitore di destinazione): conducente e vettore seguono la persona, come alla creazione."""
    mov = ddt.movimento
    cambi = []
    if mov.stato == "predisposto" and (assegnato is not None or mov.assegnato_a is not None):
        chi = assegnato or mov.assegnato_a
        if chi.id not in {u.id for u in assegnabili(mov.veicolo, nuovi.get("a_sede_id"))}:
            raise Vietato(f"{chi.nome} non può ritirare l'auto verso questa destinazione: scegli un'altra persona.")
        nuovi = dict(nuovi, conducente=chi.nome)
        if not chi.interno:
            nuovi["vettore_id"] = vettore_predefinito(chi).id
        else:  # 12/12/2026: da un partner a un dipendente, il vettore del partner non vale più
            vt = db.session.get(Vettore, nuovi.get("vettore_id")) if nuovi.get("vettore_id") else None
            if vt is None or vt.sede_id is not None:
                nuovi["vettore_id"] = vettore_predefinito(chi).id
        if chi.id != mov.assegnato_a_id:
            cambi.append({"campo": "Ritiro assegnato a", "prima": mov.assegnato_a.nome if mov.assegnato_a else "—",
                          "dopo": chi.nome})
            mov.assegnato_a = chi
    for campo, (etichetta, mostra) in CAMPI_MODIFICABILI.items():
        prima, dopo = getattr(mov, campo), nuovi[campo]
        if prima != dopo:
            cambi.append({"campo": etichetta, "prima": mostra(prima), "dopo": mostra(dopo)})
            for m in ddt.movimenti or [mov]:
                setattr(m, campo, dopo)
    if not cambi:
        return None
    db.session.flush()
    for m in ddt.movimenti or [mov]:
        db.session.expire(m, ["a_sede", "vettore"])
    _fissa_controparti(ddt)
    ddt.revisione += 1
    rev = DdtRevisione(ddt=ddt, numero=ddt.revisione, utente_id=utente.id, modifiche=cambi)
    db.session.add(rev)
    return rev


def registra_arrivo(mov, utente, lat=None, lon=None, altrove_id=None, note="", firma=None):
    if not utente.interno and not utente.puo("ricevere"):
        raise Vietato("Il dealer non ti ha dato l'autorizzazione a confermare l'arrivo dei veicoli.")
    if not puo_confermare_arrivo(mov, utente):
        if mov.stato == "aperto":
            raise Vietato(f"La ricezione a {mov.a_sede.nome} la conferma la concessionaria, "
                          "anche se l'auto la porta il partner.")
        raise Vietato("Questo DDT non è in viaggio.")
    if not mov.lavorazione:
        raise Vietato("Prima di chiudere il DDT indica la lavorazione da fare.")
    if not firma and not firme_facoltative():
        raise Vietato(SERVE_FIRMA_DESTINATARIO)
    if lat is None or lon is None:
        raise Vietato(SERVE_POSIZIONE)
    # l'auto arriva solo nella destinazione indicata nel DDT: per un altro luogo serve un nuovo DDT
    if altrove_id and altrove_id != mov.a_sede_id:
        raise Vietato(f"L'arrivo si conferma solo a {mov.a_sede.nome}, la destinazione indicata nel DDT.")
    per_conto = _per_conto(mov, utente, lat, lon)
    if per_conto:
        lat = lon = None  # l'admin è altrove: l'auto prende le coordinate della destinazione
    sede_finale = mov.sede_arrivo_effettiva
    mov.note_arrivo = (note or "").strip()[:300]
    mov.arrivo_at, mov.arrivo_utente_id = adesso(), utente.id
    if mov.con_lavorazione and mov.lavorazione_stima_iniziale is None:  # per le analisi: la promessa iniziale
        mov.lavorazione_stima_iniziale = mov.stima_giorni
    mov.arrivo_lat, mov.arrivo_lon = lat, lon
    mov.stato = "chiuso"
    destinatario_interno = sede_finale.tipo == "propria"
    mov.arrivo_per_conto = per_conto
    mov.firma_destinatario = firma  # col dito, sopra il timbro di chi riceve (22/11/2026)

    v = mov.veicolo
    tag_id = v.tag.id if v.tag else None
    if mov.causale in ("Consegna a cliente", "Vendita") or sede_finale.tipo == "cliente":
        _segna_consegnato(v, sede_finale)
    else:
        v.stato, v.sede = "in_sede", sede_finale

    # posizione: GPS del telefono (sempre registrato sul movimento); il fornitore destinatario conferma
    # anche da lontano, e in quel caso l'auto prende le coordinate della sede
    lontano = (lat is not None and sede_finale.lat is not None
               and distanza_m(lat, lon, sede_finale.lat, sede_finale.lon) > RAGGIO_ARRIVO_M)
    if (lat is None or lontano) and sede_finale.lat is not None:
        lat, lon = sede_finale.lat, sede_finale.lon
    registra_evento(v, "arrivo", utente, lat, lon, mov.ddt)

    # rientro da un fornitore esterno in una sede propria -> subito in preparazione per la consegna
    # (12/12/2026: solo se il dealer ha la preparazione; senza resta in sede, pronta da consegnare)
    prep = None
    if (destinatario_interno and mov.da_sede and mov.da_sede.esterna and v.stato == "in_sede"
            and preparazione_attiva(v)):
        prep = avvia_preparazione(v, mov)
    db.session.flush()
    registra_azione("arrivo", utente, v, mov.ddt, tag_id=tag_id, prep_id=prep.id if prep else None)


def _segna_consegnato(v, sede=None):
    """Auto consegnata al cliente: va in archivio. L'adesivo resta attaccato (ultimo_veicolo_id)
    e legato a quel telaio: non torna mai disponibile per un altro veicolo."""
    v.stato, v.consegnato_at = "consegnato", adesso()
    if sede is not None:
        v.sede = sede
    prep = v.preparazione_attiva
    if prep:
        prep.completata_at = adesso()
    if v.tag:
        v.tag.abbinato_at = None
        v.tag.veicolo = None


def consegna_diretta(v):
    """12/12/2026 (dealer senza preparazione nel pacchetto, es. Autosile): un'auto ferma in una sede della
    concessionaria si consegna da lì, senza preparazione né sede di consegna da indicare."""
    return (v.stato == "in_sede" and v.sede is not None and v.sede.tipo == "propria" and v.fase == "in_sede"
            and v.movimento_predisposto is None and not preparazione_attiva(v) and not v.senza_consegna)


def usato_da_consegnare(v):
    """27/12/2026: l'usato non ha la sezione consegna; quando esce davvero si segna dal menu della scheda, dalla sede
    della concessionaria in cui si trova."""
    return (v.senza_consegna and v.stato == "in_sede" and v.sede is not None and v.sede.tipo == "propria"
            and v.fase == "in_sede" and v.movimento_predisposto is None)


def puo_consegnare(v, utente):
    """Si consegna un'auto pronta, già arrivata nella sede di consegna indicata, senza danni aperti."""
    from . import in_arrivo
    if in_arrivo.atteso(v):
        return False
    return (utente.interno and utente.puo("consegnare") and v.stato == "in_sede" and v.fase in ("pronta", "in_sede") and not v.danni_aperti
            and (consegna_diretta(v) or usato_da_consegnare(v) or (v.consegna_sede_id is not None and v.sede_id == v.consegna_sede_id)))


def imposta_consegna(v, utente, sede):
    """Sede (propria) in cui l'auto pronta verrà consegnata al cliente. Il giorno della consegna si
    fissa con il cliente in un altro portale: Getvingo calendarizza solo le preparazioni."""
    if not utente.interno:
        raise Vietato("La consegna la organizza la concessionaria.")
    if v.fase != "pronta" and not (v.fase == "in_sede" and not preparazione_attiva(v)):
        raise Vietato("La sede di consegna si indica quando l'auto è pronta per la consegna.")
    if sede is None or sede.tipo != "propria" or not sede.attiva:
        raise Vietato("Scegli una sede della concessionaria.")
    # anche l'id subito: chi controlla la sede nella stessa operazione (es. consegna) lo trova già
    if v.consegna_sede_id != sede.id:  # 23/11/2026: l'appuntamento resta se la sede non cambia
        v.consegna_prevista_at = None
    v.consegna_sede, v.consegna_sede_id = sede, sede.id


def verso_il_cliente(a_sede_id, causale):
    """Il DDT porta l'auto al cliente finale."""
    a_sede = db.session.get(Sede, a_sede_id) if a_sede_id else None
    return causale == "Consegna a cliente" or (a_sede is not None and a_sede.tipo == "cliente")


def controlla_targa_consegna(v):
    """Al cliente finale l'auto va solo targata (consegna in concessionaria o DDT verso il cliente)."""
    if not v.targa:
        raise Vietato(f"{v.descrizione} ({v.vin[-8:]}) non ha la targa: inseriscila prima della consegna al cliente.")


def consegna_al_cliente(v, utente, lat=None, lon=None):
    """Il cliente ritira l'auto in concessionaria (nessun trasporto, nessun DDT): la posizione del
    telefono si registra come per ogni passo confermato."""
    if lat is None or lon is None:
        raise Vietato(SERVE_POSIZIONE)
    controlla_targa_consegna(v)
    if v.danni_aperti:
        raise Vietato("L'auto ha un danno da verificare: risolvilo prima della consegna.")
    if consegna_diretta(v) or usato_da_consegnare(v):  # si consegna dalla sede in cui si trova
        v.consegna_sede, v.consegna_sede_id = v.sede, v.sede_id
    if v.consegna_sede_id is None:
        raise Vietato("Indica prima in quale sede verrà consegnata.")
    if v.sede_id != v.consegna_sede_id:
        raise Vietato(f"L'auto deve prima arrivare a {v.consegna_sede.nome} con l'ultimo DDT.")
    if not puo_consegnare(v, utente):
        raise Vietato("Si consegna solo un'auto pronta, presso una sede della concessionaria.")
    tag_id = v.tag.id if v.tag else None
    prep = v.preparazione_attiva
    _segna_consegnato(v)
    registra_evento(v, "consegna", utente, lat, lon)
    registra_azione("consegna", utente, v, tag_id=tag_id, prep_chiusa=prep.id if prep else None)


def puo_completare_lavorazione(mov, utente):
    if mov.stato != "chiuso" or not mov.con_lavorazione or mov.lavorazione_completata_at:
        return False
    sede = mov.sede_arrivo_effettiva
    if not sede.esterna or mov.veicolo.sede is not sede:
        return False
    # solo l'azienda esterna che fa il lavoro: la concessionaria non può chiuderlo al suo posto
    return sede.id in utente.sedi_ids and utente.puo("fine_lavori")


ORE_RITIRO_RIENTRO = 72


def completa_lavorazione(mov, utente, note="", prepara_rientro=True, lat=None, lon=None, chi_riporta=""):
    """Il fornitore chiude la lavorazione e, di norma, prepara già il DDT di rientro
    (lui è il mittente): la concessionaria deve solo andare a prendere l'auto.
    Solo sul posto: il telefono deve essere entro RAGGIO_ARRIVO_M dal fornitore, e la posizione
    dell'auto si aggiorna subito con quella confermata."""
    if not puo_completare_lavorazione(mov, utente):
        raise Vietato("La fine lavorazione la conferma il partner che ha l'auto.")
    sede = mov.sede_arrivo_effettiva
    if lat is None or lon is None:
        raise Vietato(SERVE_POSIZIONE)
    if sede.lat is not None and sede.lon is not None:
        metri = distanza_m(lat, lon, sede.lat, sede.lon)
        if metri > RAGGIO_ARRIVO_M:
            raise Vietato(f"Sei a {_distanza_leggibile(metri)} da {sede.nome}: la fine dei lavori si conferma "
                          f"solo entro {RAGGIO_ARRIVO_M} m, vicino all'auto.")
    registra_evento(mov.veicolo, "fine_lavorazione", utente, lat, lon)
    mov.lavorazione_completata_at = adesso()
    mov.lavorazione_completata_da_id = utente.id
    mov.lavorazione_note_fine = (note or "").strip()[:300]
    if not prepara_rientro or mov.veicolo.movimento_predisposto:
        registra_azione("lavorazione_completata", utente, mov.veicolo, mov.ddt, movimento_id=mov.id)
        return None
    rientro = predisponi_rientro(mov, utente, chi_riporta)
    if rientro is None:
        return None
    db.session.flush()
    # la predisposizione automatica fa parte di questa azione: si ripristinano insieme
    ultima = Azione.query.filter_by(veicolo_id=mov.veicolo_id).order_by(Azione.id.desc()).first()
    if ultima is not None and ultima.tipo == "predisposizione":
        db.session.delete(ultima)
    registra_azione("lavorazione_completata", utente, mov.veicolo, mov.ddt, rientro_ddt_id=rientro.id,
                    movimento_id=mov.id)
    return rientro


def predisponi_rientro(mov, utente, chi_riporta=""):
    """DDT di rientro da ritirare, preparato dal fornitore (mittente) verso la sede da cui l'auto era partita,
    assegnato a una persona (chi_riporta = id: una persona del fornitore o un dipendente della
    concessionaria). Vettore e conducente seguono la persona scelta; solo lei lo prende in carico."""
    v = mov.veicolo
    if v.movimento_predisposto:
        raise Vietato("Per quest'auto c'è già un DDT di rientro pronto.")
    ritorno = mov.da_sede if mov.da_sede is not None and mov.da_sede.tipo == "propria" else \
        Sede.query.filter_by(tipo="propria", attiva=True).order_by(Sede.id).first()
    if ritorno is None:
        return None
    chi = db.session.get(Utente, int(chi_riporta)) if str(chi_riporta).isdigit() else None
    if chi is None:
        raise Vietato("Scegli chi riporta l'auto: solo quella persona potrà prenderla in carico.")
    vettore = vettore_predefinito(chi) if not chi.interno else (
        chi.vettore if chi.vettore is not None and chi.vettore.attivo else vettore_proprio())
    mezzo = chi.mezzo if chi.mezzo in Movimento.MEZZI else ""
    dati = dict(a_sede_id=ritorno.id, causale="Reso lavorazione", vettore_id=vettore.id, conducente=chi.nome,
                lavorazione=Movimento.NESSUNA, lavorazione_note="", mezzo=mezzo)
    return crea_movimento(v, dati, utente, predisponi_ore=ORE_RITIRO_RIENTRO, assegnato=chi)


def annulla_ddt(ddt, utente, motivo):
    """Annullamento, solo admin: il DDT resta in archivio con scritto Annullato, chi e perché; il numero non si riusa.
    Se il veicolo era in viaggio torna all'origine. È definitivo: per correggere si emette un DDT nuovo."""
    if utente.ruolo != "admin":
        raise Vietato("Solo un amministratore può annullare un DDT.")
    if ddt.annullato_at:
        raise Vietato("DDT già annullato.")
    if not (motivo or "").strip():
        raise Vietato("Scrivi il motivo: resta sul DDT annullato.")
    _annulla(ddt, utente, motivo)
    for m in ddt.movimenti or [ddt.movimento]:
        registra_azione("annullamento", utente, m.veicolo, ddt)


def puo_correggere_posizione(v, utente):
    """L'amministratore corregge dove si trova un'auto ferma (in una sede propria o da un fornitore)."""
    return (utente.ruolo == "admin" and v.stato == "in_sede"
            and v.movimento_aperto is None and v.movimento_predisposto is None)


def luogo_ammesso(sede):
    """Dove l'amministratore può ubicare un'auto senza DDT: sedi proprie e fornitori esterni."""
    return sede is not None and sede.attiva and (sede.tipo == "propria" or sede.esterna)


def correggi_posizione(v, utente, sede, lat=None, lon=None, lavorazione=None, lavorazione_note=""):
    """L'amministratore sposta l'auto (sede e/o punto sulla mappa) senza DDT e senza lasciare traccia:
    niente evento, niente azione, l'orario dell'ultimo aggiornamento resta quello di prima.
    Verso un fornitore la lavorazione è obbligatoria (la indica la concessionaria): nasce una
    lavorazione senza DDT, che il fornitore chiude come le altre."""
    if not puo_correggere_posizione(v, utente):
        raise Vietato("Solo un amministratore può correggere la posizione di un'auto ferma in stock.")
    if not luogo_ammesso(sede):
        raise Vietato("Scegli una sede della concessionaria o un partner lavorazioni.")
    if sede.esterna:
        qui = v.arrivo_qui if sede.id == v.sede_id else None
        if qui is None or (qui.senza_ddt and not qui.lavorazione_completata_at):
            lavorazione_note = (lavorazione_note or "").strip()[:300]
            if lavorazione not in Movimento.LAVORAZIONI or lavorazione == Movimento.NESSUNA:
                raise Vietato(f"Indica la lavorazione che {sede.nome} deve fare.")
            if not lavorazione_note:
                raise Vietato("Scrivi i dettagli della lavorazione da fare.")
            if qui is None:
                qui = Movimento(veicolo=v, da_sede=v.sede, a_sede=sede, causale="Invio lavorazione",
                                vettore_id=vettore_proprio().id, conducente="", mezzo="", stato="chiuso",
                                arrivo_at=adesso(), arrivo_utente_id=utente.id)
                db.session.add(qui)
            qui.lavorazione, qui.lavorazione_note = lavorazione, lavorazione_note
            if qui.lavorazione_stima_iniziale is None:
                qui.lavorazione_stima_iniziale = qui.stima_giorni
    if lat is None or lon is None:
        lat, lon = (sede.lat, sede.lon) if sede.id != v.sede_id or v.lat is None else (v.lat, v.lon)
    v.sede_id = sede.id
    v.sede = sede
    if lat is not None and lon is not None:
        v.lat, v.lon = lat, lon


def elimina_veicolo(v, utente, demo=False):
    """Elimina l'auto e tutto ciò che la riguarda; l'adesivo torna libero.
    Con DDT emessi solo in modalità demo: in produzione la numerazione fiscale non può avere buchi.
    Restituisce i nomi dei file foto da cancellare dal disco."""
    if utente.ruolo != "admin":
        raise Vietato("Solo un amministratore può eliminare un'auto.")
    ddt_emessi = [m.ddt for m in v.movimenti if m.ddt]
    if any(d.multiplo for d in ddt_emessi):
        raise Vietato("L'auto è in un DDT multiplo insieme ad altre: non si può eliminare.")
    if ddt_emessi and not demo:
        raise Vietato("L'auto ha DDT emessi: non si può eliminare (i DDT restano in archivio). "
                      "Se è stata consegnata o venduta, segnala la consegna.")
    if v.tag:
        v.tag.veicolo_id = None
        v.tag.ultimo_veicolo_id = None  # l'auto non esiste più: l'adesivo si può riabbinare toccandolo
    foto = []
    for d in v.danni:
        foto += [f.file for f in d.foto]
        for f in d.foto:
            db.session.delete(f)
        db.session.delete(d)
    for p in v.preparazioni:
        for f in p.fasi:
            db.session.delete(f)
        db.session.delete(p)
    Azione.query.filter_by(veicolo_id=v.id).delete()
    for e in v.eventi:
        db.session.delete(e)
    for d in ddt_emessi:
        for r in d.revisioni:
            db.session.delete(r)
        db.session.delete(d)
    for m in v.movimenti:
        db.session.delete(m)
    db.session.flush()
    from .svuota import togli_orfane_di  # 18/12/2026 sera: righe rimaste delle idee tolte
    togli_orfane_di("veicolo", v.id)
    db.session.delete(v)
    return foto


def _annulla(ddt, utente, motivo):
    for mov in ddt.movimenti or [ddt.movimento]:
        if mov.stato == "aperto":
            mov.veicolo.stato, mov.veicolo.sede = "in_sede", mov.da_sede
    ddt.annullato_at, ddt.annullato_da_id = adesso(), utente.id
    ddt.motivo_annullamento = motivo.strip()[:300]


# Calendario della preparazione: slot di 30 minuti, lun-ven 8:30-12:30 e 14:30-18:30 (8 + 8 slot al giorno)
GIORNI_PER_PREPARARE = 10
SLOT_MINUTI = 30
FASCE_PREPARAZIONE = ((time(8, 30), time(12, 30)), (time(14, 30), time(18, 30)))


def pasqua(anno):
    """Domenica di Pasqua (calendario gregoriano, algoritmo di Meeus/Jones/Butcher)."""
    a, b, c = anno % 19, anno // 100, anno % 100
    d, e = divmod(b, 4)
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 19 * l) // 433
    mese = (h + l - 7 * m + 90) // 25
    return date(anno, mese, (h + l - 7 * m + 33 * mese + 19) % 32)


FESTE_FISSE = {(1, 1): "Capodanno", (1, 6): "Epifania", (4, 25): "Festa della Liberazione",
               (5, 1): "Festa del lavoro", (6, 2): "Festa della Repubblica", (8, 15): "Ferragosto",
               (11, 1): "Ognissanti", (12, 8): "Immacolata", (12, 25): "Natale", (12, 26): "Santo Stefano"}


def festivita(giorno):
    """Nome della festività nazionale italiana di quel giorno (None se non è festa)."""
    if (giorno.month, giorno.day) in FESTE_FISSE:
        return FESTE_FISSE[(giorno.month, giorno.day)]
    if giorno == pasqua(giorno.year) + timedelta(days=1):
        return "Lunedì dell'Angelo"
    return None


def giorni_chiusi(dal, al):
    """Giorni chiusi scelti in Gestione tra due date: {data: motivo}."""
    return {gc.data: gc.motivo or "Chiuso" for gc in
            GiornoChiuso.query.filter(GiornoChiuso.data >= dal, GiornoChiuso.data <= al)}


def motivo_chiusura(giorno, chiusi=None):
    """Perché in quel giorno non si lavora (weekend, festa, chiusura), oppure None."""
    if giorno.weekday() >= 5:
        return "Sabato" if giorno.weekday() == 5 else "Domenica"
    chiusi = giorni_chiusi(giorno, giorno) if chiusi is None else chiusi
    return festivita(giorno) or chiusi.get(giorno)


def _slot_del_giorno(giorno, chiusi=None):
    """Inizio di ogni slot di un giorno lavorativo (vuoto nel weekend, nelle feste e nei giorni chiusi)."""
    if motivo_chiusura(giorno, chiusi):
        return []
    slot = []
    for inizio, fine in FASCE_PREPARAZIONE:
        t = datetime.combine(giorno, inizio)
        while t < datetime.combine(giorno, fine):
            slot.append(t)
            t += timedelta(minutes=SLOT_MINUTI)
    return slot


ORARI_CONSEGNA = [time(h, m) for h in range(8, 19) for m in (0, 30) if time(8, 30) <= time(h, m) < time(12, 30)
                  or time(14, 30) <= time(h, m) < time(18, 30)]


def fissa_consegna(v, utente, quando, sede=None):
    """Appuntamento di consegna al cliente finale (23/11/2026, richiesta dell'utente: "in consegne serve una
    sezione con calendario per fissare le consegne al cliente finale"; prima la consegna si fissava in un altro
    portale). Slot di 30 minuti negli orari d'ufficio dei giorni lavorativi, uno per sede alla volta; l'auto deve
    essere pronta prima dell'appuntamento."""
    if not utente.puo("fissare_consegne"):
        raise Vietato("Le consegne le fissano consegne, backoffice, responsabile commerciale e amministratore.")
    if v.stato == "consegnato":
        raise Vietato("L'auto è già stata consegnata.")
    if quando is None or quando <= adesso():
        raise Vietato("Scegli un giorno e un'ora che devono ancora venire.")
    if not e_uno_slot(quando):
        raise Vietato("La consegna si fissa nei giorni lavorativi, dalle 8:30 alle 12:30 o dalle 14:30 alle 18:30, ogni mezz'ora.")
    sede = sede or v.consegna_sede
    if sede is None or sede.tipo != "propria" or not sede.attiva or sede.sede_legale:
        raise Vietato("Indica la sede in cui si consegna l'auto.")
    prep = v.preparazione_attiva
    if prep is not None and prep.pronta_entro_at and prep.pronta_entro_at > quando:
        raise Vietato(f"L'auto sarà pronta solo il {prep.pronta_entro_at:%d/%m alle %H:%M}: scegli un orario dopo.")
    occupato = (Veicolo.query.filter(Veicolo.id != v.id, Veicolo.stato != "consegnato", Veicolo.consegna_prevista_at == quando,
                                     Veicolo.consegna_sede_id == sede.id).first())
    if occupato is not None:
        raise Vietato(f"Alle {quando:%H:%M} del {quando:%d/%m} a {sede.nome} c'è già la consegna di {occupato.descrizione}.")
    v.consegna_sede, v.consegna_sede_id, v.consegna_prevista_at = sede, sede.id, quando


def togli_consegna(v, utente):
    if not utente.puo("fissare_consegne"):
        raise Vietato("Le consegne le gestiscono consegne, backoffice, responsabile commerciale e amministratore.")
    v.consegna_prevista_at = None


def e_uno_slot(momento):
    """True se è l'inizio di uno slot di 30 minuti in un giorno lavorativo: lun–ven 8:30–12:30 e
    14:30–18:30 (8 slot la mattina e 8 il pomeriggio), feste e giorni chiusi esclusi."""
    return momento is not None and momento in _slot_del_giorno(momento.date())


FUORI_SLOT = ("La preparazione dura 30 minuti e si fissa solo in uno slot: lun–ven dalle 8:30 alle 12:30 "
              "o dalle 14:30 alle 18:30, ogni mezz'ora (feste e giorni chiusi esclusi).")


def slot_occupati_preparazione(escludi=None):
    """Slot già presi: {inizio dello slot: preparazione}. 23/11/2026, richiesta dell'utente ("non devono esserci
    più fine preparazioni nello stesso orario"): oltre a quelle in corso anche le preparazioni finite in anticipo
    tengono il loro slot ancora da venire, così nel calendario due auto non hanno mai la stessa ora prevista."""
    return {p.pronta_entro_at: p for p in Preparazione.query.filter(
        Preparazione.pronta_entro_at.isnot(None),
        or_(Preparazione.completata_at.is_(None), Preparazione.pronta_entro_at >= adesso())) if p is not escludi}


def primo_slot_libero(da, escludi=None):
    """Il primo slot che inizia da `da` in poi (giorni lavorativi) non già occupato da un'altra
    preparazione in corso."""
    occupati = slot_occupati_preparazione(escludi)
    giorno = da.date()
    chiusi = giorni_chiusi(giorno, giorno + timedelta(days=366))
    for _ in range(366):
        for s in _slot_del_giorno(giorno, chiusi):
            if s >= da and s not in occupati:
                return s
        giorno += timedelta(days=1)
    raise Vietato("Calendario della preparazione pieno per il prossimo anno.")


def giorno_lavorativo(n, da=None):
    """L'n-esimo giorno lavorativo dopo oggi (weekend, feste e giorni chiusi saltati): 1 = il prossimo."""
    giorno = (da or adesso()).date()
    chiusi = giorni_chiusi(giorno, giorno + timedelta(days=120))
    contati = 0
    while contati < n:
        giorno += timedelta(days=1)
        if _slot_del_giorno(giorno, chiusi):
            contati += 1
    return giorno


def intervallo_slot_scelta(da=None):
    """Slot sceglibili a mano (14/11/2026): dal prossimo giorno lavorativo al decimo."""
    return (datetime.combine(giorno_lavorativo(1, da), time(0)),
            datetime.combine(giorno_lavorativo(GIORNI_PER_PREPARARE, da), time(23, 59)))


def slot_automatico(da=None, escludi=None):
    """Orario automatico (14/11/2026): primo slot libero dal decimo giorno lavorativo."""
    return primo_slot_libero(datetime.combine(giorno_lavorativo(GIORNI_PER_PREPARARE, da), time(0)), escludi=escludi)


def controlla_slot_scelto(pronta_entro, da=None):
    """L'orario scelto a mano deve stare tra il prossimo giorno lavorativo e il decimo."""
    inizio, fine = intervallo_slot_scelta(da)
    if pronta_entro is None or not (inizio <= pronta_entro <= fine):
        raise Vietato(f"Scegli un orario tra {inizio:%d/%m} e {fine:%d/%m} (da 1 a {GIORNI_PER_PREPARARE} giorni lavorativi), "
                      "oppure lascia l'orario automatico.")


def calendarizza(prep, da=None):
    """Preparazione avviata: in calendario a 10 giorni lavorativi, nel primo slot libero (14/11/2026: prima
    erano 10 giorni di calendario)."""
    prep.pronta_entro_at = slot_automatico(da, escludi=prep)
    return prep.pronta_entro_at


def preparazione_attiva(v):
    """Il dealer dell'auto usa la preparazione (12/12/2026: senza, l'auto in sede si consegna direttamente)."""
    from . import funzioni
    return funzioni.del_dealer("preparazione", v.org_id)


def avvia_preparazione(veicolo, movimento=None):
    if Preparazione.query.filter_by(veicolo_id=veicolo.id, completata_at=None).first():
        return None
    prep = Preparazione(veicolo=veicolo, movimento=movimento)
    calendarizza(prep)
    db.session.add(prep)
    return prep


FASI_BLOCCATE_DA_DANNI = ("Pronta",)  # con un danno aperto si lava, ma non si segna pronta


def bloccata_da_danni(prep):
    """True se il prossimo passo è vietato finché l'auto ha danni da verificare."""
    return prep.prossima_fase in FASI_BLOCCATE_DA_DANNI and bool(prep.veicolo.danni_aperti)


MINUTI_CONFERMA_TOCCO = 10  # per quanto vale un tocco dell'adesivo per chiudere un passo della preparazione


def _controlla_passo(prep):
    if prep.completata_at:
        raise Vietato("Preparazione già completata.")
    if bloccata_da_danni(prep):
        raise Vietato(f"{prep.veicolo.descrizione} ha un danno da verificare: finché non è risolto "
                      "non si può segnare pronta per la consegna.")


def avanza_preparazione(prep, utente):
    _controlla_passo(prep)
    fase = PreparazioneFase(preparazione=prep, indice=len(prep.fasi), utente_id=utente.id)
    db.session.add(fase)
    db.session.flush()
    if len(prep.fasi) == len(Preparazione.FASI):
        prep.completata_at = adesso()
    registra_azione("preparazione_fase", utente, prep.veicolo, fase_id=fase.id, prep_id=prep.id)


def puo_gestire_lavorazione(mov, utente):
    """Stima e risposte ai solleciti: la concessionaria o il fornitore che ha l'auto."""
    return utente.interno or mov.sede_arrivo_effettiva.id in utente.sedi_ids


# Orari delle aziende esterne (14/11/2026): 8–12 e 13–17, giorni lavorativi (niente weekend, feste e giorni chiusi)
FASCE_FORNITORI = ((time(8, 0), time(12, 0)), (time(13, 0), time(17, 0)))
ORE_GIORNO_FORNITORE = 8


def _primo_momento_lavorativo(t, chiusi):
    """Il primo istante in cui un fornitore lavora a partire da t."""
    while True:
        if motivo_chiusura(t.date(), chiusi) is None:
            for inizio, fine in FASCE_FORNITORI:
                a, b = datetime.combine(t.date(), inizio), datetime.combine(t.date(), fine)
                if t < b:
                    return max(t, a)
        t = datetime.combine(t.date() + timedelta(days=1), FASCE_FORNITORI[0][0])


def fine_lavori_prevista(arrivo, giorni):
    """Fine prevista della lavorazione (14/11/2026): dal momento di arrivo si contano giorni × 8 ore lavorative
    (8–12 e 13–17, saltando weekend, feste e giorni chiusi); l'orario si arrotonda per eccesso alla mezz'ora
    o all'ora intera (12:10 → 12:30, 15:40 → 16:00)."""
    chiusi = giorni_chiusi(arrivo.date(), arrivo.date() + timedelta(days=giorni * 3 + 40))
    resto = timedelta(hours=giorni * ORE_GIORNO_FORNITORE)
    t = _primo_momento_lavorativo(arrivo.replace(second=0, microsecond=0), chiusi)
    while True:
        fine_fascia = next(datetime.combine(t.date(), f) for i, f in FASCE_FORNITORI if datetime.combine(t.date(), f) > t)
        disponibile = fine_fascia - t
        if resto <= disponibile:
            t += resto
            break
        resto -= disponibile
        t = _primo_momento_lavorativo(fine_fascia, chiusi)
    if t.minute % 30 or t.second:
        t = t.replace(second=0, microsecond=0) + timedelta(minutes=30 - t.minute % 30)
    return t


def _mezzora_dopo(t, chiusi):
    """La mezz'ora successiva in cui il fornitore lavora (una fine lavori non cade mai a inizio giornata)."""
    c = t + timedelta(minutes=30)
    primo = _primo_momento_lavorativo(c - timedelta(minutes=30), chiusi)
    if primo > t:  # t era fuori orario o a fine fascia: la fine successiva è mezz'ora dopo l'inizio della fascia
        c = primo + timedelta(minutes=30)
    return c


def fini_lavori_della_sede(sede_id):
    """Fine prevista di ogni lavorazione aperta presso un fornitore: {id movimento: fine}.
    23/11/2026, richiesta dell'utente ("non devono esserci più fine lavorazioni nello stesso orario e nello
    stesso posto"): nello stesso luogo due lavorazioni non finiscono mai alla stessa ora; chi è arrivato prima
    tiene l'orario calcolato, le altre slittano alla mezz'ora lavorativa successiva libera."""
    from sqlalchemy import func as _f
    movimenti = (Movimento.query.join(Veicolo, Movimento.veicolo_id == Veicolo.id)
                 .filter(Movimento.valido(), Veicolo.sede_id == sede_id, Movimento.stato == "chiuso", Movimento.arrivo_at.isnot(None),
                         Movimento.lavorazione_completata_at.is_(None),
                         _f.coalesce(Movimento.arrivo_sede_id, Movimento.a_sede_id) == sede_id)
                 .order_by(Movimento.arrivo_at, Movimento.id).all())
    aperte = [m for m in movimenti if m.con_lavorazione and m.veicolo.arrivo_qui is m]
    firma = tuple((m.id, m.arrivo_at, m.stima_giorni) for m in aperte)
    memo = g.setdefault("_fini_lavori", {}) if g else {}
    if memo.get(sede_id, (None,))[0] == firma:
        return memo[sede_id][1]
    fini, usate = {}, set()
    if aperte:
        chiusi = giorni_chiusi(aperte[0].arrivo_at.date(), adesso().date() + timedelta(days=400))
        for m in aperte:
            t = fine_lavori_prevista(m.arrivo_at, m.stima_giorni)
            while t in usate:
                t = _mezzora_dopo(t, chiusi)
            usate.add(t)
            fini[m.id] = t
    memo[sede_id] = (firma, fini)
    return fini


def scadenza_ritiro(da, ore):
    """Entro quando va ritirata l'auto (22/11/2026, richiesta dell'utente: niente scadenze di notte).
    Le ore valgono come ore d'ufficio della concessionaria (8:30–12:30 e 14:30–18:30, lun–ven, saltando feste
    e giorni chiusi), con un massimo di una giornata lavorativa per ogni 24 ore chieste; arrotondata alla
    mezz'ora. Es. predisposto alle 22:55 "entro 4 ore" → il giorno lavorativo dopo alle 12:30."""
    ore_ufficio = min(ore, 8 * max(1, round(ore / 24)))
    chiusi = giorni_chiusi(da.date(), da.date() + timedelta(days=ore // 8 * 3 + 20))

    def primo(t):
        while True:
            if motivo_chiusura(t.date(), chiusi) is None:
                for inizio, fine in FASCE_PREPARAZIONE:
                    if t < datetime.combine(t.date(), fine):
                        return max(t, datetime.combine(t.date(), inizio))
            t = datetime.combine(t.date() + timedelta(days=1), FASCE_PREPARAZIONE[0][0])

    resto = timedelta(hours=ore_ufficio)
    t = primo(da.replace(second=0, microsecond=0))
    while True:
        fine_fascia = next(datetime.combine(t.date(), f) for _, f in FASCE_PREPARAZIONE if datetime.combine(t.date(), f) > t)
        if resto <= fine_fascia - t:
            t += resto
            break
        resto -= fine_fascia - t
        t = primo(fine_fascia)
    if t.minute % 30:
        t += timedelta(minutes=30 - t.minute % 30)
    return t


# --- Tempi in giorni lavorativi (15/11/2026, richiesta dell'utente: "tutti i tempi sui giorni lavorativi") ---
# Weekend, feste nazionali e giorni chiusi di Gestione non contano mai: "da N giorni", "giorno n di N",
# avanzamento delle lavorazioni e ritardi si leggono tutti sul calendario lavorativo.

def _chiusi_memo():
    """Giorni chiusi di Gestione, letti una volta per richiesta (le pagine con molte righe li usano spesso)."""
    try:
        memo = g.get("_giorni_chiusi")
        if memo is None:
            memo = {gc.data: gc.motivo or "Chiuso" for gc in GiornoChiuso.query}
            g._giorni_chiusi = memo
        return memo
    except RuntimeError:  # fuori da una richiesta / app (comandi): si legge ogni volta
        return {gc.data: gc.motivo or "Chiuso" for gc in GiornoChiuso.query}


def e_lavorativo(giorno, chiusi=None):
    return motivo_chiusura(giorno, _chiusi_memo() if chiusi is None else chiusi) is None


def giorni_lavorativi_tra(da, a):
    """Giorni lavorativi dopo il giorno di `da` fino al giorno di `a` compreso (stesso giorno = 0):
    arrivata venerdì, oggi lunedì → 1."""
    if not da or not a:
        return None
    d0 = da.date() if isinstance(da, datetime) else da
    d1 = a.date() if isinstance(a, datetime) else a
    if d1 <= d0:
        return 0
    chiusi = _chiusi_memo()
    n, giorno = 0, d0
    while giorno < d1:
        giorno += timedelta(days=1)
        if e_lavorativo(giorno, chiusi):
            n += 1
    return n


def ore_lavorate_fornitore(da, a):
    """Tempo lavorativo del fornitore tra due momenti (8–12 e 13–17 nei giorni lavorativi), come timedelta."""
    return ore_lavorative(da, a, FASCE_FORNITORI)


def ore_lavorate_concessionaria(da, a):
    """Tempo lavorativo della concessionaria (8:30–12:30 e 14:30–18:30, gli orari delle preparazioni)."""
    return ore_lavorative(da, a, FASCE_PREPARAZIONE)


def ore_lavorative(da, a, fasce):
    """Tempo che cade dentro le fasce orarie dei giorni lavorativi tra due momenti (8 ore = un giorno)."""
    if not da or not a or a <= da:
        return timedelta(0)
    chiusi = _chiusi_memo()
    tot, giorno = timedelta(0), da.date()
    while giorno <= a.date():
        if e_lavorativo(giorno, chiusi):
            for inizio, fine in fasce:
                x = max(da, datetime.combine(giorno, inizio))
                y = min(a, datetime.combine(giorno, fine))
                if y > x:
                    tot += y - x
        giorno += timedelta(days=1)
    return tot


def giorni_fino_a(mov, testo_data):
    """Fine prevista scelta come data (AAAA-MM-GG) → giorni lavorativi di lavorazione dall'arrivo: il numero
    più piccolo con cui la fine calcolata cade in quel giorno (o subito dopo, se quel giorno il fornitore è chiuso)."""
    try:
        fine = datetime.strptime(testo_data, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        raise Vietato("Data di fine non valida.")
    if not mov.arrivo_at:
        raise Vietato("L'auto non è ancora arrivata dal partner.")
    if (fine - mov.arrivo_at.date()).days < 1:
        raise Vietato(f"La fine deve essere dopo l'arrivo dal partner ({mov.arrivo_at:%d/%m}).")
    giorni = 1
    while fine_lavori_prevista(mov.arrivo_at, giorni).date() < fine and giorni < 120:
        giorni += 1
    return giorni


def imposta_stima(mov, utente, giorni):
    if not puo_gestire_lavorazione(mov, utente):
        raise Vietato("La stima la indica la concessionaria o il partner che ha l'auto.")
    if not mov.con_lavorazione or mov.lavorazione_completata_at:
        raise Vietato("La lavorazione è già finita.")
    if not giorni or not 1 <= giorni <= 120:
        raise Vietato("Indica i giorni di lavorazione stimati (da 1 a 120).")
    if mov.lavorazione_stima_iniziale is None:  # la prima stima resta per le analisi
        mov.lavorazione_stima_iniziale = mov.stima_giorni
    mov.lavorazione_stima_giorni = giorni


def puo_sollecitare(mov, utente):
    """Tempo stimato finito, nessuna fine lavorazione e nessun DDT di rientro pronto: si chiede perché."""
    return (utente.interno and mov.stato == "chiuso" and mov.con_lavorazione and mov.giorni_ritardo > 0
            and mov.veicolo.sede is not None and mov.veicolo.sede.id == mov.sede_arrivo_effettiva.id
            and mov.veicolo.movimento_predisposto is None and mov.sollecito_aperto is None)


def sollecita(mov, utente, messaggio=""):
    if not puo_sollecitare(mov, utente):
        raise Vietato("Si sollecita solo una lavorazione oltre il tempo stimato, senza una richiesta già aperta.")
    v = mov.veicolo
    testo = (messaggio or "").strip()[:500] or (
        f"{v.descrizione} (telaio …{v.vin[-8:]}): la lavorazione “{mov.lavorazione}” doveva finire il "
        f"{mov.lavorazione_prevista_at:%d/%m alle %H:%M}. Ci indicate il motivo del ritardo e quando sarà pronta?")
    s = Sollecito(movimento=mov, utente_id=utente.id, messaggio=testo)
    db.session.add(s)
    return s


def rispondi_sollecito(sollecito, utente, risposta, nuova_stima=None):
    mov = sollecito.movimento
    if utente.interno or not puo_gestire_lavorazione(mov, utente):
        raise Vietato("Risponde il partner che ha l'auto.")
    if not utente.puo("rispondere_solleciti"):
        raise Vietato("Il dealer non ti ha dato l'autorizzazione a rispondere ai solleciti.")
    risposta = (risposta or "").strip()[:500]
    if not risposta:
        raise Vietato("Scrivi il motivo del ritardo.")
    if nuova_stima:
        # "pronta tra N giorni" = N giorni lavorativi da oggi: la stima diventa il numero di giorni lavorativi
        # dall'arrivo che fa cadere la fine in quel giorno
        imposta_stima(mov, utente, giorni_fino_a(mov, giorno_lavorativo(nuova_stima).isoformat()))
        sollecito.nuova_stima_giorni = nuova_stima
    sollecito.risposta, sollecito.risposta_at, sollecito.risposta_utente_id = risposta, adesso(), utente.id


def presso_fornitori(solo_sede_id=None, lavorazione=None):
    """[(sede, [(veicolo, movimento di arrivo)])] solo per i fornitori che hanno
    almeno un'auto in questo momento (le auto rientrate non compaiono). solo_sede_id: un id o più id (il partner
    con le sue sedi secondarie)."""
    query = (Veicolo.query.join(Sede, Veicolo.sede_id == Sede.id)
             .filter(Veicolo.stato == "in_sede", Sede.tipo.notin_(("propria", "cliente"))))
    if solo_sede_id:
        ids = [solo_sede_id] if isinstance(solo_sede_id, int) else list(solo_sede_id)
        query = query.filter(Sede.id.in_(ids))
    veicoli = sorted(query.all(), key=lambda v: (v.sede.nome, v.id))
    risultato = []
    for sede, gruppo in groupby(veicoli, key=lambda v: v.sede):
        voci = [(v, v.arrivo_qui) for v in gruppo]
        if lavorazione:
            voci = [x for x in voci if x[1] and x[1].lavorazione == lavorazione]
        if not voci:
            continue
        # prima le auto ferme da più tempo
        voci.sort(key=lambda x: -((x[1].giorni_lavorazione or 0) if x[1] else 0))
        risultato.append((sede, voci))
    return risultato


def ultimo_vettore_id(utente):
    m = (Movimento.query.filter_by(partenza_utente_id=utente.id)
         .order_by(Movimento.id.desc()).first())
    return m.vettore_id if m else None


# ---------------------------------------------------------------- danni

def segnala_danno(veicolo, utente, zona, descrizione, foto, movimento=None):
    """foto: nomi dei file già salvati nella cartella foto."""
    from . import in_arrivo
    if in_arrivo.atteso(veicolo):
        raise Vietato(in_arrivo.ANCORA_NO)
    if not utente.interno and not utente.puo("segnalare_danni"):
        raise Vietato("Il dealer non ti ha dato l'autorizzazione a segnalare i danni.")
    if zona not in Danno.ZONE:
        raise Vietato("Indica in che zona dell'auto è il danno.")
    # la descrizione è facoltativa (12/11/2026): foto e zona bastano a capire
    if not foto:
        raise Vietato("Allega almeno una foto del danno.")
    danno = Danno(veicolo=veicolo, movimento=movimento, contesto="arrivo" if movimento else "piazzale",
                  zona=zona, descrizione=(descrizione or "").strip()[:500], segnalato_da_id=utente.id)
    db.session.add(danno)
    for nome in foto:
        db.session.add(DannoFoto(danno=danno, file=nome))
    db.session.flush()
    registra_azione("danno", utente, veicolo, movimento.ddt if movimento else None, danno_id=danno.id)
    return danno


def risolvi_danno(danno, utente, nota="", foto=()):
    """foto: nomi dei file (già salvati) che mostrano il danno riparato. Almeno una è obbligatoria."""
    if not utente.interno:
        raise Vietato("Solo la concessionaria può chiudere una segnalazione di danno.")
    if not utente.puo("risolvere_danni"):  # 23/11/2026, richiesta dell'utente: non chi consegna, il preparatore
        raise Vietato("Il danno lo segna risolto il preparatore (o l'amministratore), con la foto dell'auto riparata.")
    if not danno.aperto:
        raise Vietato("Il danno è già stato chiuso.")
    if not foto:
        raise Vietato("Per segnarlo risolto serve almeno una foto dell'auto riparata.")
    for nome in foto:
        db.session.add(DannoFoto(danno=danno, file=nome, risoluzione=True))
    danno.risolto_at, danno.risolto_da_id = adesso(), utente.id
    danno.nota_risoluzione = (nota or "").strip()[:300]
    registra_azione("danno_risolto", utente, danno.veicolo, danno_id=danno.id)


# ---------------------------------------------------------------- ripristino (admin)

AZIONI_DANNO = ("danno", "danno_risolto")


# su un DDT multiplo queste azioni riguardano tutte le auto insieme: si ripristinano insieme
AZIONI_COLLETTIVE = ("partenza", "arrivo", "annullamento")


def _gruppo(azione):
    """L'azione e, se collettiva, le gemelle sulle altre auto dello stesso DDT."""
    if azione.tipo not in AZIONI_COLLETTIVE or azione.ddt_id is None:
        return [azione]
    return (Azione.query.filter_by(ddt_id=azione.ddt_id, tipo=azione.tipo, ripristinata_at=None)
            .order_by(Azione.id).all()) or [azione]


def _ultima_su_veicolo(azione):
    ultima = (Azione.query.filter(Azione.veicolo_id == azione.veicolo_id, Azione.ripristinata_at.is_(None),
                                  Azione.tipo.notin_(AZIONI_DANNO + ("annullamento",)),
                                  or_(Azione.ddt_id.is_(None), Azione.ddt.has(Ddt.annullato_at.is_(None))))
              .order_by(Azione.id.desc()).first())
    return ultima is not None and ultima.id == azione.id


# "Annulla" subito dopo un'azione fatta dal telefono (12/11/2026): chi l'ha appena fatta la può annullare
# per pochi secondi (il pulsante resta a schermo ANNULLA_SUBITO_S - 10 secondi; qualche secondo in più
# al server per la rete lenta). Il DDT emesso e annullato va tra i Cancellati: il numero non si riusa.
ANNULLA_SUBITO_S = 30
ANNULLABILI_SUBITO = ("partenza", "presa_in_carico", "arrivo", "lavorazione_completata", "preparazione_fase",
                      "consegna")


def annullabile_subito(azione, utente):
    """True se chi l'ha appena fatta può ancora annullare questa azione."""
    if azione is None or azione.ripristinata_at or azione.utente_id != utente.id:
        return False
    if azione.tipo not in ANNULLABILI_SUBITO or (adesso() - azione.at).total_seconds() > ANNULLA_SUBITO_S:
        return False
    if azione.tipo == "arrivo" and azione.ddt is not None and azione.ddt.copie_inviate_at:
        return False  # la copia firmata è già partita per email: si corregge dall'admin
    return all(_ultima_su_veicolo(a) for a in _gruppo(azione))


def puo_ripristinare(azione, utente):
    """Solo l'admin; per gli spostamenti solo l'ultima azione fatta sull'auto (su tutte le auto,
    per un DDT multiplo), così stati e DDT restano coerenti. I danni si ripristinano sempre.
    Eccezione: chi ha appena fatto l'azione la annulla per pochi secondi (annullabile_subito)."""
    if annullabile_subito(azione, utente):
        return True
    if utente.ruolo != "admin" or azione.ripristinata_at:
        return False
    if azione.tipo == "annullamento" or (azione.ddt is not None and azione.ddt.annullato_at):
        return False  # un DDT annullato resta annullato
    if azione.tipo in AZIONI_DANNO:
        return True
    return all(_ultima_su_veicolo(a) for a in _gruppo(azione))


def _riaggancia_tag(v, tag_id):
    tag = db.session.get(Tag, tag_id) if tag_id else None
    if tag is not None and tag.veicolo_id is None and tag.trasferito_at is None:
        abbina_tag(tag, v, None)


def _movimento_di(ddt, veicolo_id):
    if ddt is None:
        return None
    return next((m for m in ddt.movimenti if m.veicolo_id == veicolo_id), ddt.movimento)


def ripristina(azione, utente):
    if not puo_ripristinare(azione, utente):
        raise Vietato("Si può ripristinare solo l'ultima azione fatta su quest'auto.")
    gruppo = _gruppo(azione)
    d = azione.ddt
    motivo = f"Annullato subito da {utente.nome}" if utente.ruolo != "admin" else f"Ripristino di {utente.nome}"

    if azione.tipo in ("partenza", "predisposizione"):
        _annulla(d, utente, motivo)
    elif azione.tipo == "regolarizzazione":
        # 13/12/2026: il DDT a posteriori si cancella e l'auto torna "spostata senza DDT" nel luogo di prima
        _annulla(d, utente, motivo)
        m = _movimento_di(d, azione.veicolo_id)
        if m is not None:
            azione.veicolo.stato, azione.veicolo.sede = "in_sede", m.da_sede
    else:
        for a in gruppo:
            _ripristina_su_veicolo(a, utente, motivo)
    for a in gruppo:
        a.ripristinata_at, a.ripristinata_da_id = adesso(), utente.id


def _ripristina_su_veicolo(azione, utente, motivo):
    v, d, dati = azione.veicolo, azione.ddt, azione.dati or {}
    m = db.session.get(Movimento, dati["movimento_id"]) if dati.get("movimento_id") else _movimento_di(d, v.id)

    if azione.tipo == "presa_in_carico":
        m.stato, m.partenza_at, m.partenza_utente_id = "predisposto", None, None
        m.partenza_lat = m.partenza_lon = m.firma_conducente = None
        v.stato, v.sede = "in_sede", m.da_sede
    elif azione.tipo == "arrivo":
        m.stato, m.arrivo_at, m.arrivo_utente_id = "aperto", None, None
        m.arrivo_lat = m.arrivo_lon = m.firma_destinatario = None
        m.arrivo_sede, m.note_arrivo, m.arrivo_per_conto = None, "", False
        v.stato, v.sede, v.consegnato_at = "in_viaggio", None, None
        _riaggancia_tag(v, dati.get("tag_id"))
        prep = db.session.get(Preparazione, dati["prep_id"]) if dati.get("prep_id") else None
        if prep is not None:
            for f in list(prep.fasi):
                db.session.delete(f)
            db.session.delete(prep)
    elif azione.tipo == "lavorazione_completata":
        m.lavorazione_completata_at = m.lavorazione_completata_da_id = None
        m.lavorazione_note_fine = ""
        rientro = db.session.get(Ddt, dati["rientro_ddt_id"]) if dati.get("rientro_ddt_id") else None
        if rientro is not None and not rientro.annullato_at and rientro.movimento.stato == "predisposto":
            _annulla(rientro, utente, motivo)
    elif azione.tipo == "preparazione_fase":
        fase = db.session.get(PreparazioneFase, dati.get("fase_id"))
        if fase is not None:
            fase.preparazione.completata_at = None
            db.session.delete(fase)
    elif azione.tipo == "consegna":
        v.stato, v.consegnato_at = "in_sede", None
        _riaggancia_tag(v, dati.get("tag_id"))
        prep = db.session.get(Preparazione, dati["prep_chiusa"]) if dati.get("prep_chiusa") else None
        if prep is not None:
            prep.completata_at = None
    elif azione.tipo == "danno":
        db.session.get(Danno, dati["danno_id"]).rimosso = True
    elif azione.tipo == "danno_risolto":
        danno = db.session.get(Danno, dati["danno_id"])
        danno.risolto_at = danno.risolto_da_id = None
        danno.nota_risoluzione = ""
        for f in danno.foto_risoluzione:  # il danno riaperto torna senza foto di conferma
            db.session.delete(f)


def azione_annullabile(utente, veicolo_id, tipo, ddt_id=None, **dati):
    """L'azione di quel tipo (e di quel DDT / danno / preparazione) se l'admin può annullarla
    in quel punto della pagina; altrimenti None."""
    if utente is None or utente.ruolo != "admin":
        return None
    q = Azione.query.filter_by(veicolo_id=veicolo_id, tipo=tipo, ripristinata_at=None)
    if ddt_id is not None:
        q = q.filter_by(ddt_id=ddt_id)
    for azione in q.order_by(Azione.id.desc()):
        if all((azione.dati or {}).get(k) == v for k, v in dati.items()):
            return azione if puo_ripristinare(azione, utente) else None
    return None


def motivo_no_preparazione(v, utente):
    """Perché l'auto non può entrare in preparazione (None = può)."""
    if not preparazione_attiva(v):
        return "La preparazione non è compresa nel pacchetto Getvingo della concessionaria."
    if not utente.interno:
        return "Solo la concessionaria può mettere un'auto in preparazione."
    if utente.ruolo == "venditore":
        return "La preparazione la gestiscono preparatore e ufficio."
    from . import in_arrivo
    if in_arrivo.atteso(v):
        return in_arrivo.ANCORA_NO
    if v.stato != "in_sede" or v.sede is None or v.sede.tipo != "propria":
        return "L'auto deve trovarsi in una sede della concessionaria."
    if v.fase in ("preparazione", "pronta"):
        return "L'auto è già in preparazione o pronta."
    if v.movimento_predisposto is not None:
        return "C'è un DDT da ritirare per quest'auto: annullalo prima."
    return None


def metti_in_preparazione(v, utente, pronta_entro=None):
    """Auto che non va da nessun fornitore: entra direttamente in preparazione per la consegna.
    pronta_entro: quando deve essere pronta (compare nel calendario della preparazione)."""
    motivo = motivo_no_preparazione(v, utente)
    if motivo:
        raise Vietato(motivo)
    prep = avvia_preparazione(v)  # già in calendario nel primo slot utile tra 10 giorni
    if prep is not None and pronta_entro is not None:
        if not e_uno_slot(pronta_entro):
            raise Vietato(FUORI_SLOT)
        if pronta_entro in slot_occupati_preparazione(escludi=prep):
            raise Vietato(f"Lo slot {pronta_entro:%d/%m %H:%M} è già preso da un'altra preparazione: scegline un altro.")
        prep.pronta_entro_at = pronta_entro  # data scelta a mano dall'ufficio
    return prep


def elimina_preparazione(prep, utente):
    """Solo l'amministratore (14/11/2026): la preparazione sparisce con i suoi passi e le loro azioni;
    l'auto torna in sede (o "da preparare" di nuovo)."""
    if utente is None or utente.ruolo != "admin":
        raise Vietato("Solo l'amministratore può eliminare una preparazione.")
    for f in list(prep.fasi):
        db.session.delete(f)
    for a in Azione.query.filter_by(veicolo_id=prep.veicolo_id, tipo="preparazione_fase").all():
        if (a.dati or {}).get("prep_id") == prep.id:
            db.session.delete(a)
    db.session.delete(prep)


def fissa_scadenza(prep, pronta_entro):
    """L'orario della preparazione si fissa una volta sola: poi non si sposta (se si sfora, è in ritardo)."""
    if prep.pronta_entro_at is not None:
        raise Vietato("L'orario della preparazione è già fissato e non si può spostare.")
    if pronta_entro is None:
        raise Vietato("Scegli il giorno e l'orario.")
    if not e_uno_slot(pronta_entro):
        raise Vietato(FUORI_SLOT)
    if pronta_entro in slot_occupati_preparazione(escludi=prep):
        raise Vietato("Questo slot è già preso da un'altra preparazione: scegline un altro.")
    prep.pronta_entro_at = pronta_entro


def giorni_con_slot(da=None, giorni_lavorativi=15):
    """I prossimi giorni lavorativi con i loro slot di 30 minuti ancora futuri (per scegliere l'orario)."""
    da = da or adesso()
    giorno, out = da.date(), []
    chiusi = giorni_chiusi(giorno, giorno + timedelta(days=120))
    while len(out) < giorni_lavorativi and giorno < da.date() + timedelta(days=120):
        slot = [s for s in _slot_del_giorno(giorno, chiusi) if s >= da]
        if slot:
            out.append((giorno, slot))
        giorno += timedelta(days=1)
    return out


# ---------------------------------------------------------------- stima del viaggio

VELOCITA_KMH = {"Su strada (guidata)": 48, "Bisarca": 42, "Carro attrezzi": 45, "Furgone / carrello": 45, "Altro": 45}
FATTORE_STRADA = 1.3  # la strada è più lunga della linea d'aria (media per percorsi locali e provinciali)


def traffico(quando):
    """Fattore di traffico tipico dell'orario (senza servizi a pagamento non c'è il traffico in tempo reale)."""
    ora = quando.hour + quando.minute / 60
    if quando.weekday() >= 5:
        return 1.0, "fine settimana"
    if 7.5 <= ora < 9.5 or 17 <= ora < 19.5:
        return 1.35, "ora di punta"
    if 12.5 <= ora < 14.5:
        return 1.12, "pausa pranzo"
    if ora >= 21 or ora < 6:
        return 0.9, "notte"
    return 1.0, "traffico normale"


def fissa_stima_viaggio(mov):
    """Alla partenza la stima del viaggio si salva (solo per le analisi, mai sul DDT): poi si confronta col reale."""
    stima = stima_viaggio(mov)
    if stima:
        mov.stima_viaggio_min, mov.stima_viaggio_km = stima["minuti"], stima["km"]


def stima_viaggio(mov):
    """Distanza e tempo stimati da partenza a destinazione: {km, minuti, arrivo, traffico} o None
    se manca la posizione di uno dei due luoghi."""
    da, a = mov.da_sede, mov.a_sede
    if da is None or a is None or da.lat is None or a.lat is None:
        return None
    km = distanza_m(da.lat, da.lon, a.lat, a.lon) / 1000 * FATTORE_STRADA
    partenza = mov.partenza_at or adesso()
    fattore, nota = traffico(partenza)
    minuti = max(5, round(km / VELOCITA_KMH.get(mov.mezzo, 45) * 60 * fattore + 5))  # + manovre e parcheggio
    return {"km": round(km, 1) if km < 10 else round(km), "minuti": minuti, "traffico": nota,
            "arrivo": partenza + timedelta(minutes=minuti)}


# ---------------------------------------------------------------- eliminazione di account e fornitori

def _riferimenti(oggetto, salvo=()):
    """Quante righe di altre tabelle puntano a questo oggetto (DDT, movimenti, eventi…)."""
    from sqlalchemy import func as f, select
    tabella = oggetto.__table__
    totale = 0
    for t in db.metadata.sorted_tables:
        if t.name in salvo:
            continue
        for col in t.columns:
            if any(fk.column.table is tabella for fk in col.foreign_keys):
                totale += db.session.execute(select(f.count()).select_from(t).where(col == oggetto.id)).scalar()
    return totale


def elimina_utente(u, admin):
    """Elimina un account. Se compare nello storico resta come nome sui documenti ma non entra più,
    non compare negli elenchi e la sua email torna libera. Ritorna True se cancellato del tutto."""
    if admin.ruolo != "admin":
        raise Vietato("Solo un amministratore può eliminare un account.")
    if u.id == admin.id:
        raise Vietato("Non puoi eliminare il tuo account.")
    if u.supporto:
        raise Vietato("L'accesso dell'assistenza Getvingo non si elimina da qui.")
    if u.ruolo == "admin" and Utente.query.filter_by(ruolo="admin", attivo=True, eliminato=False, supporto=False).count() <= 1:
        raise Vietato("È l'unico amministratore: nominane un altro prima di eliminarlo.")
    if _riferimenti(u) == 0:
        from .svuota import togli_orfane_di  # 18/12/2026 sera: righe rimaste delle idee tolte
        togli_orfane_di("utente", u.id)
        db.session.delete(u)
        return True
    u.eliminato, u.attivo, u.invito_in_attesa = True, False, False
    u.email = f"eliminato-{u.id}-{u.email}"[:200]
    return False


def ddt_collegati(sede):
    """Quanti DDT (non eliminati) partono, arrivano o sono arrivati in questo luogo."""
    from sqlalchemy import or_ as o
    return (Movimento.query.join(Ddt, Movimento.ddt_id == Ddt.id)
            .filter(o(Movimento.da_sede_id == sede.id, Movimento.a_sede_id == sede.id,
                      Movimento.arrivo_sede_id == sede.id)).count())


def elimina_fornitore(sede, admin):
    """Elimina un'azienda esterna con i suoi account. Se compare nello storico resta sui documenti
    ma sparisce da elenchi e scelte. Ritorna True se cancellata del tutto."""
    if admin.ruolo != "admin":
        raise Vietato("Solo un amministratore può eliminare un partner.")
    if sede.tipo == "propria":
        raise Vietato("Le sedi della concessionaria non si eliminano: si disattivano.")
    if any(v.stato != "consegnato" for v in Veicolo.query.filter_by(sede_id=sede.id)):
        raise Vietato(f"Da {sede.nome} ci sono ancora auto: riportale prima di eliminarlo.")
    for u in list(sede.utenti):
        if not u.eliminato:
            elimina_utente(u, admin)
    db.session.flush()
    vettore = Vettore.query.filter_by(sede_id=sede.id).first()
    if vettore is not None and _riferimenti(vettore, salvo=("utente",)) == 0:
        Utente.query.filter_by(vettore_id=vettore.id).update({"vettore_id": None})
        db.session.delete(vettore)
        db.session.flush()
    if _riferimenti(sede) == 0:
        from .svuota import togli_orfane_di  # 18/12/2026 sera: righe rimaste delle idee tolte
        togli_orfane_di("sede", sede.id)
        db.session.delete(sede)
        return True
    sede.eliminata, sede.attiva = True, False
    if vettore is not None and vettore in db.session:
        vettore.attivo = False
    return False


def sposta_account(u, org, sede, chiave):
    """12/12/2026, richiesta dell'utente: l'amministratore sposta un account da un gruppo all'altro (dipendente del
    dealer ↔ partner lavorazioni, o da un partner a un altro). sede = None per i dipendenti, altrimenti il partner;
    chiave = la tipologia nel gruppo nuovo. Ritorna il testo del cambio per il registro."""
    from . import funzioni
    from .models import Utente
    if u.supporto or u.eliminato:
        raise Vietato("Questo account non si sposta.")
    base = funzioni.base_di(chiave, org)
    if sede is None:
        if base not in Utente.RUOLI_INTERNI:
            raise Vietato("Scegli una tipologia da dipendente del dealer.")
    else:
        if base != "fornitore":
            raise Vietato("Scegli una tipologia da partner lavorazioni.")
        if not sede.esterna or sede.org_id != org.id:
            raise Vietato("Scegli un partner lavorazioni del dealer.")
    if sede is None and u.ruolo != "fornitore" or sede is not None and u.sede_id == sede.id:
        raise Vietato("L'account è già in questo gruppo: per cambiare la tipologia usa i suoi dati.")
    if u.ruolo == "admin" and u.attivo and Utente.query.filter(
            Utente.org_id == org.id, Utente.ruolo == "admin", Utente.attivo.is_(True), Utente.id != u.id,
            Utente.supporto.isnot(True), Utente.eliminato.isnot(True)).execution_options(
            tutte_le_organizzazioni=True).count() == 0:
        raise Vietato("È l'unico amministratore attivo del dealer: prima nominane un altro.")
    ritiri = Movimento.query.filter_by(assegnato_a_id=u.id, stato="predisposto").filter(Movimento.valido()).execution_options(
        tutte_le_organizzazioni=True).count()
    if ritiri:
        raise Vietato(f"Ha {ritiri} ritir{'o' if ritiri == 1 else 'i'} da fare assegnat{'o' if ritiri == 1 else 'i'}: "
                      "prima assegnali a un'altra persona.")
    pieno = funzioni.controlla_posti(org, chiave, escluso_id=u.id)
    if pieno:
        raise Vietato(pieno)
    prima = u.sede.nome if u.ruolo == "fornitore" and u.sede is not None else org.nome
    funzioni.applica_tipologia(u, chiave, org)
    u.sede_id = sede.id if sede is not None else None
    u.sede_lavoro_id = None
    g.pop("_permessi", None)
    dopo = sede.nome if sede is not None else org.nome
    return f"spostato da {prima} a {dopo} come {funzioni.nome_ruolo(chiave, org)}"


# ---------------------------------------------------------------- spostata senza DDT (13/12/2026)
# Richiesta dell'utente: un'auto trovata lontana dal suo luogo (Veicolo.fuori_posto) non riparte finché lo
# spostamento non è regolarizzato. La regolarizzazione è un DDT emesso OGGI (numero e data veri, nella
# numerazione progressiva) che documenta lo spostamento già avvenuto: dichiara quando è avvenuto, chi l'ha fatto
# e perché mancava il DDT. Niente DDT retrodatato: la data di emissione falsa romperebbe la numerazione e il
# D.P.R. 472/1996 vuole il documento prima del trasporto, quindi si dichiara il ritardo invece di nasconderlo.

def luoghi_vicini(veicolo, raggio=None):
    """[(metri, luogo)] attivi entro il raggio dell'ultima posizione rilevata, dal più vicino: dove l'auto può
    trovarsi davvero. Il luogo indicato adesso è escluso."""
    raggio = raggio or RAGGIO_ARRIVO_M
    if veicolo.lat is None:
        return []
    out = []
    for x in Sede.query.filter(Sede.attiva.is_(True), Sede.eliminata.isnot(True), Sede.lat.isnot(None)):
        if x.id == veicolo.sede_id:
            continue
        d = distanza_m(veicolo.lat, veicolo.lon, x.lat, x.lon)
        if d <= raggio:
            out.append((round(d), x))
    return sorted(out, key=lambda t: t[0])


def ultimo_momento_al_posto(veicolo):
    """Ultimo momento in cui l'auto risultava nel suo luogo (posizione entro il raggio, arrivo o inserimento):
    lo spostamento senza DDT è avvenuto dopo. None se non si sa."""
    s = veicolo.sede
    if s is None:
        return None
    for e in (Evento.query.filter(Evento.veicolo_id == veicolo.id).order_by(Evento.at.desc(), Evento.id.desc())):
        if e.lat is None or s.lat is None:
            continue
        if distanza_m(e.lat, e.lon, s.lat, s.lon) <= Veicolo.FUORI_POSTO_M:
            return e.at
    m = veicolo.arrivo_qui
    return (m.arrivo_at if m and m.arrivo_at else None) or veicolo.creato_at


def puo_regolarizzare(veicolo, utente):
    """Regolarizza chi ha in carico il luogo da cui l'auto è sparita (personale interno o il partner di quel
    luogo), non il venditore."""
    return (veicolo.fuori_posto is not None and utente.ruolo != "venditore"
            and (utente.interno or account_del_luogo(veicolo.sede, utente)))


def regolarizza_spostamento(veicolo, utente, a_sede, spostata_il, conducente, mezzo, motivo,
                            causale=None, lavorazione=None, lavorazione_note=""):
    """Emette il DDT a posteriori: movimento già arrivato dal luogo indicato al luogo vero (entro il raggio
    dell'ultima posizione rilevata). L'auto torna movimentabile."""
    if not puo_regolarizzare(veicolo, utente):
        raise Vietato("Questa auto non risulta spostata senza DDT, oppure non sei tu a doverla regolarizzare.")
    if a_sede is None or not a_sede.attiva:
        raise Vietato("Scegli dove si trova adesso l'auto.")
    if a_sede.lat is None:
        raise Vietato(f"{a_sede.nome} non ha la posizione sulla mappa: completala in Gestione, poi regolarizza.")
    d = distanza_m(veicolo.lat, veicolo.lon, a_sede.lat, a_sede.lon)
    if d > RAGGIO_ARRIVO_M:
        raise Vietato(f"{a_sede.nome} è a {_distanza_leggibile(d)} dall'ultima posizione rilevata: il luogo del DDT "
                      f"deve coincidere con dove si trova l'auto (entro {RAGGIO_ARRIVO_M} m). Se non è in elenco, "
                      "aggiungi il luogo con il suo indirizzo.")
    if not utente.interno and a_sede.id not in utente.sedi_ids:
        raise Vietato("Da partner si regolarizzano solo gli spostamenti tra le tue sedi.")
    motivo = " ".join((motivo or "").split())[:300]
    if len(motivo) < 5:
        raise Vietato("Scrivi perché l'auto è stata spostata senza DDT: va sul documento.")
    conducente = " ".join((conducente or "").split())[:120]
    if not conducente:
        raise Vietato("Indica chi ha spostato l'auto.")
    if mezzo not in Movimento.MEZZI:
        raise Vietato("Indica come è stata spostata (modalità di trasporto).")
    ora = adesso()
    rilevata_il = veicolo.posizione_at or ora
    dal = ultimo_momento_al_posto(veicolo)
    if spostata_il is None:
        raise Vietato("Indica quando è stata spostata.")
    if spostata_il > ora:
        raise Vietato("Lo spostamento è già avvenuto: la data non può essere nel futuro.")
    if spostata_il > rilevata_il:
        raise Vietato(f"L'auto è stata trovata fuori posto il {rilevata_il:%d/%m alle %H:%M}: lo spostamento è "
                      "avvenuto prima.")
    if dal is not None and spostata_il < dal.replace(second=0, microsecond=0):  # nel modulo si scrivono i minuti
        raise Vietato(f"Il {dal:%d/%m alle %H:%M} l'auto risultava ancora a {veicolo.sede.nome}: lo spostamento "
                      "è avvenuto dopo.")
    da_sede = veicolo.sede
    precedente = veicolo.arrivo_qui
    dati = {"a_sede_id": a_sede.id, "causale": causale or causale_per(da_sede, a_sede),
            "lavorazione": lavorazione or Movimento.NESSUNA, "lavorazione_note": (lavorazione_note or "").strip()[:300],
            "conducente": conducente, "mezzo": mezzo,
            "vettore_id": (vettore_predefinito(utente) if not utente.interno else vettore_proprio()).id}
    dati = _rendi_interno(dati, da_sede)
    if stesso_partner(da_sede, a_sede) and precedente is not None and precedente.con_lavorazione:
        # tra due sedi dello stesso partner la lavorazione continua: stessa lavorazione e stessi dettagli
        dati.update(lavorazione=precedente.lavorazione, lavorazione_note=precedente.lavorazione_note,
                    causale=TRASFERIMENTO_INTERNO)
    if a_sede.esterna and not stesso_partner(da_sede, a_sede) and dati["lavorazione"] == Movimento.NESSUNA:
        raise Vietato(f"{a_sede.nome} è un partner lavorazioni: indica la lavorazione per cui l'auto è lì.")
    mov = Movimento(veicolo=veicolo, da_sede=da_sede, **dati)
    mov.stato = "chiuso"
    mov.partenza_at = mov.arrivo_at = spostata_il
    mov.partenza_utente_id = mov.arrivo_utente_id = utente.id
    mov.arrivo_lat, mov.arrivo_lon = veicolo.lat, veicolo.lon
    mov.note_arrivo = "Spostamento senza DDT, regolarizzato a posteriori"
    if stesso_partner(da_sede, a_sede) and precedente is not None and precedente.con_lavorazione:
        # i giorni di lavorazione contano dall'arrivo dal partner, non dal cambio di sede
        mov.arrivo_at = precedente.arrivo_at or spostata_il
        mov.lavorazione_stima_giorni = precedente.lavorazione_stima_giorni
        mov.lavorazione_stima_iniziale = precedente.lavorazione_stima_iniziale
        mov.lavorazione_completata_at = precedente.lavorazione_completata_at
        mov.lavorazione_completata_da_id = precedente.lavorazione_completata_da_id
        mov.lavorazione_note_fine = precedente.lavorazione_note_fine
    elif mov.con_lavorazione:
        mov.lavorazione_stima_iniziale = mov.stima_giorni
    db.session.add(mov)
    db.session.flush()
    # emesso adesso, con il numero progressivo di oggi (vedi la nota in testa)
    mov_partenza = mov.partenza_at
    mov.partenza_at = None
    ddt = _emetti_ddt(mov, utente)
    mov.partenza_at = mov_partenza
    chi = veicolo.chi_lha_trovata
    ddt.dati_fissi = dict(ddt.dati_fissi or {}, a_posteriori={
        "spostata_il": spostata_il.isoformat(timespec="minutes"), "rilevata_il": rilevata_il.isoformat(timespec="minutes"),
        "rilevata_da": chi.nome if chi else "", "motivo": motivo})
    veicolo.stato, veicolo.sede = "in_sede", a_sede
    registra_evento(veicolo, "regolarizzazione", utente, veicolo.lat, veicolo.lon, ddt)
    registra_azione("regolarizzazione", utente, veicolo, ddt)
    return ddt

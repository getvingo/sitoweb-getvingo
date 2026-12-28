from zoneinfo import ZoneInfo
from datetime import datetime, timedelta

from flask import g, has_app_context
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import and_, event, func, or_
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Session, declared_attr, with_loader_criteria
from werkzeug.security import check_password_hash, generate_password_hash

db = SQLAlchemy()


ROMA = ZoneInfo("Europe/Rome")


def adesso():
    """Ora italiana (fuso di Roma, con l'ora legale), qualunque sia il fuso del server: su Render è UTC."""
    return datetime.now(ROMA).replace(microsecond=0, tzinfo=None)


# ---------------------------------------------------------------- più clienti sullo stesso portale

class Organizzazione(db.Model):
    """Cliente di Getvingo (una concessionaria con i suoi fornitori): ogni dato appartiene
    a una sola organizzazione e nessuno vede quelli delle altre."""
    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(200), nullable=False)
    attiva = db.Column(db.Boolean, default=True)
    creata_at = db.Column(db.DateTime, default=adesso)
    # il cliente consente al gestore Getvingo di entrare per assistenza (lo decide il suo admin in Gestione)
    assistenza_consentita = db.Column(db.Boolean, default=False)
    assistenza_cambiata_at = db.Column(db.DateTime)
    # sigla dei codici degli adesivi NFC (es. CDEMO → CDEMO-0001): unica su tutto il portale
    sigla = db.Column(db.String(5), unique=True)
    # 22/11/2026: per i test (Gestione) le firme col dito e timbro e sigla del vettore non sono obbligatorie
    firme_facoltative = db.Column(db.Boolean, default=False)
    # 02/12/2026: funzioni accese/spente dal Pannello Getvingo (JSON, vedi funzioni.py; vuoto = tutte accese)
    funzioni = db.Column(db.Text)
    # 02/12/2026, console Getvingo: l'organizzazione interna di Getvingo (account della console, mai un cliente)
    piattaforma = db.Column(db.Boolean, default=False)
    # concessionaria di prova / demo di Getvingo: il gestore ci entra senza consenso, fuori da incassi e analisi
    prova = db.Column(db.Boolean, default=False)
    # 02/12/2026: che tipo di cliente è. Concessionaria = mandato di uno o più marchi (nuovo e usato);
    # rivenditore = usato, spesso multimarca, senza mandato
    tipo_cliente = db.Column(db.String(20), default="concessionaria")
    marchi_mandato = db.Column(db.String(300), default="")   # "Volkswagen, Audi" (solo concessionarie)
    limite_adesivi = db.Column(db.Integer)                    # adesivi NFC compresi nel contratto (vuoto = senza limite)
    TIPI_CLIENTE = {"concessionaria": "Concessionaria", "rivenditore": "Rivenditore"}
    # 02/12/2026 notte: la Demo Getvingo (una sola, per le presentazioni) e le demo temporanee con i dati di un cliente
    demo_getvingo = db.Column(db.Boolean, default=False)
    demo_scade = db.Column(db.Date)
    # prezzo (03/12/2026, scelta dell'utente): attivazione una tantum + per auto in stock (media giornaliera del mese,
    # con un minimo di auto fatturate) + per ogni adesivo NFC attivato; il fisso mensile (canone_cent) resta facoltativo
    per_auto_cent = db.Column(db.Integer)
    # 08/12/2026, scelta dell'utente: per_nfc_cent è il PREZZO PER INGRESSO in stock (0,50 €). Il fisso mensile =
    # ingressi_compresi × prezzo; gli ingressi del mese oltre i compresi si pagano a parte, allo stesso prezzo
    per_nfc_cent = db.Column(db.Integer)
    ingressi_compresi = db.Column(db.Integer)    # ingressi in stock al mese compresi nel fisso (stima del dealer)
    auto_minime = db.Column(db.Integer)          # auto in stock fatturate almeno (vuoto = nessun minimo)
    # 27/12/2026, scelta di Enrico: fee mensile fissa a fasce di stock (vedi prezzi.py). Se ci sono, quota per veicolo e
    # ingressi non contano; vuote = il prezzo di prima, che resta ai dealer che lo avevano
    fasce = db.Column(db.Text)
    # dati per la fatturazione e i pagamenti (li tiene Getvingo; quelli fiscali stanno nei Dati aziendali del dealer)
    fatt_sdi = db.Column(db.String(7), default="")          # codice destinatario della fattura elettronica
    fatt_pec = db.Column(db.String(200), default="")
    fatt_email = db.Column(db.String(200), default="")      # email dell'amministrazione
    fatt_referente = db.Column(db.String(120), default="")
    fatt_telefono = db.Column(db.String(40), default="")
    fatt_iban = db.Column(db.String(34), default="")        # per l'addebito SEPA
    fatt_intestatario = db.Column(db.String(200), default="")
    fatt_metodo = db.Column(db.String(20), default="")
    fatt_giorni = db.Column(db.Integer)                     # giorni per pagare dalla fattura
    fatt_note = db.Column(db.Text, default="")
    # contratto e prezzo personalizzato (in centesimi); piano = nome del piano applicato (Piano.nome) o "Su misura"
    piano = db.Column(db.String(60), default="")
    canone_cent = db.Column(db.Integer)          # canone mensile di listino per questo cliente
    sconto_pct = db.Column(db.Integer)           # sconto in % sul canone
    attivazione_cent = db.Column(db.Integer)     # costo di attivazione una tantum
    prezzo_note = db.Column(db.Text)
    contratto_dal = db.Column(db.Date)
    prova_fino = db.Column(db.Date)              # in prova fino a (compreso)
    # 15/12/2026, percorso del dealer: giorni di prova decisi alla firma (la prova parte da sola a avvio finito) e
    # momento dell'attivazione (da lì si fattura)
    prova_giorni = db.Column(db.Integer)
    attivato_at = db.Column(db.DateTime)
    limite_auto = db.Column(db.Integer)          # auto in stock comprese nel piano (avviso oltre)
    limite_utenti = db.Column(db.Integer)        # account comprese nel piano (avviso oltre)
    stripe_cliente = db.Column(db.String(80))    # predisposto per l'incasso automatico (Stripe)
    impostazioni = db.Column(db.Text)            # JSON: ipotesi delle analisi (solo sull'organizzazione Getvingo)
    # 13/12/2026, richiesta dell'utente: numero del dealer progressivo (1, 2, 3…) solo tra i dealer veri: niente buchi
    # per la console Getvingo, le demo e i dealer di test (prima si mostrava l'id). Dato una volta e mai riusato.
    numero = db.Column(db.Integer)

    @property
    def numerabile(self):
        return not (self.piattaforma or self.prova or self.demo_getvingo or self.demo_scade)

    @property
    def di_test(self):
        """03/12/2026: concessionaria di test (es. il dealer Getvingo): di prova, senza essere una demo."""
        return bool(self.prova and not self.demo_getvingo and self.demo_scade is None and not self.piattaforma)

    @property
    def demo_valida(self):
        """03/12/2026: si usa come demo solo la Demo GETVINGO o una demo temporanea con i dati di un cliente non scaduta."""
        if self.demo_getvingo:
            return True
        return bool(self.prova and self.demo_scade and self.demo_scade >= adesso().date())

    @property
    def canone_mese_cent(self):
        """03/12/2026: quanto paga al mese oggi, stimato (fisso + veicoli in stock ora, almeno il minimo, + adesivi
        attivati negli ultimi 30 giorni). Senza fisso è il numero giusto per canoni, totali e previsioni."""
        from . import console
        return console.canone_mese(self)

    @property
    def fasce_prezzo(self):
        from . import prezzi
        return prezzi.leggi(self.fasce)

    @property
    def ha_prezzo(self):
        return bool(self.canone_cent or self.per_auto_cent or self.per_nfc_cent or self.fasce)

    @property
    def canone_netto_cent(self):
        if not self.canone_cent:
            return 0
        return round(self.canone_cent * (100 - (self.sconto_pct or 0)) / 100)


def org_attiva():
    """Organizzazione di chi sta usando il portale (impostata al caricamento dell'utente)."""
    return g.get("org_id") if has_app_context() else None


class PerOrganizzazione:
    """Dato che appartiene a un'organizzazione: alla creazione prende quella attiva."""
    @declared_attr
    def org_id(cls):
        return db.Column(db.Integer, db.ForeignKey("organizzazione.id"), nullable=False, index=True,
                         default=org_attiva)


@event.listens_for(Session, "do_orm_execute")
def _solo_la_propria_organizzazione(stato):
    """Filtro unico e automatico: ogni lettura vede solo i dati dell'organizzazione attiva.
    Senza organizzazione attiva (login, comandi da terminale) non filtra."""
    org = org_attiva()
    if org is None or not stato.is_select or stato.is_column_load \
            or stato.execution_options.get("tutte_le_organizzazioni"):
        return
    stato.statement = stato.statement.options(with_loader_criteria(
        PerOrganizzazione, lambda cls: cls.org_id == org, include_aliases=True))


class AccessoSupporto(PerOrganizzazione, db.Model):
    """Registro degli ingressi del gestore Getvingo nella concessionaria (visibile al cliente)."""
    id = db.Column(db.Integer, primary_key=True)
    at = db.Column(db.DateTime, nullable=False, default=adesso)
    gestore = db.Column(db.String(200), nullable=False)  # email del gestore che è entrato


class ConIndirizzo:
    """Indirizzo completo come sui DDT: "Via Roma 12, 31050 Ponzano Veneto (TV), Italia".
    Per i dati inseriti prima della scomposizione (solo "indirizzo"), si mostra quello che c'è."""

    @property
    def dove(self):
        """Comune con provincia, es. "Villorba (TV)"."""
        comune = (getattr(self, "comune", "") or "").strip()
        prov = (getattr(self, "provincia", "") or "").strip()
        return f"{comune} ({prov})" if comune and prov else comune

    @property
    def indirizzo_completo(self):
        via = (self.indirizzo or "").strip()
        if not getattr(self, "comune", None):
            return via
        luogo = " ".join(x for x in ((getattr(self, "cap", "") or "").strip(), self.dove) if x)
        stato = (getattr(self, "stato", "") or "").strip()
        return ", ".join(x for x in (via, luogo, stato) if x)


class Azienda(PerOrganizzazione, ConIndirizzo, db.Model):
    """Dati del mittente stampati sul DDT (una sola riga)."""
    id = db.Column(db.Integer, primary_key=True)
    ragione_sociale = db.Column(db.String(200), nullable=False)
    # dove arriva in automatico la copia del DDT firmato quando la concessionaria è mittente o destinataria
    email_ddt = db.Column(db.String(200), default="")
    # interruttore: la copia del DDT firmato parte per email solo se spuntato (spento finché l'email non è pronta)
    invia_copie_ddt = db.Column(db.Boolean, default=False)
    indirizzo = db.Column(db.String(300), default="")  # sede legale: via e civico
    piva = db.Column(db.String(30), default="")
    codice_fiscale = db.Column(db.String(16), default="")
    cap = db.Column(db.String(10), default="")
    comune = db.Column(db.String(120), default="")
    provincia = db.Column(db.String(4), default="")
    stato = db.Column(db.String(60), default="Italia")
    lat = db.Column(db.Float)
    lon = db.Column(db.Float)
    # Firma predefinita del mittente (PNG in data URL), apposta in automatico sui DDT; è anche timbro e sigla
    # del legale rappresentante per il vettore della concessionaria (22/11/2026)
    firma = db.Column(db.Text)
    # 22/11/2026: timbro della società da solo, sotto le firme col dito di chi conduce o riceve per la concessionaria
    timbro = db.Column(db.Text)


class Utente(PerOrganizzazione, db.Model):
    # Mansioni della concessionaria (10/11/2026): per ora tutte vedono e fanno tutto; l'amministratore
    # in più ha Gestione e le correzioni. "resp_commerciale" corto: la colonna è di 20 caratteri.
    RUOLI = {"backoffice": "Backoffice", "venditore": "Venditore", "consegne": "Consegne", "preparatore": "Preparatore",
             "resp_commerciale": "Responsabile commerciale", "admin": "Amministratore", "fornitore": "Partner lavorazioni"}
    RUOLI_INTERNI = ("backoffice", "venditore", "consegne", "preparatore", "resp_commerciale", "admin")
    # ruoli di prima del 10/11/2026, convertiti all'avvio (migrazioni.aggiorna_ruoli)
    RUOLI_VECCHI = {"ufficio": "backoffice", "autista": "consegne"}

    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(200), unique=True, nullable=False)
    password_hash = db.Column(db.String(300), nullable=False)
    ruolo = db.Column(db.String(20), nullable=False, default="backoffice")
    # Solo per i fornitori: la sede (carrozzeria, officina…) per cui operano
    sede_id = db.Column(db.Integer, db.ForeignKey("sede.id"))
    attivo = db.Column(db.Boolean, default=True)
    # Profilo di guida: compila da solo il DDT quando si parte col tocco NFC ("Inizia spostamento")
    vettore_id = db.Column(db.Integer, db.ForeignKey("vettore.id"))
    mezzo = db.Column(db.String(40), default="")  # modalità di trasporto abituale (Movimento.MEZZI)
    firma = db.Column(db.Text)  # firma personale salvata, apposta come firma del conducente
    # accessi: invito mandato ma password non ancora scelta; ultimo ingresso nel portale
    invito_in_attesa = db.Column(db.Boolean, default=False)
    ultimo_accesso_at = db.Column(db.DateTime)
    # "Supporto Getvingo": utente con cui il gestore della piattaforma entra in questa concessionaria
    # (dal Pannello Getvingo). Non entra mai con una password.
    supporto = db.Column(db.Boolean, default=False)
    # 02/12/2026: verifica in due passaggi (codice a 6 cifre da un'app di autenticazione), per ora nella console
    totp_segreto = db.Column(db.String(64))
    totp_attivo = db.Column(db.Boolean, default=False)
    # 03/12/2026 sera, richiesta dell'utente: collaboratori di Getvingo con accesso alla console per il loro lavoro
    # (console.MANSIONI_CONSOLE). Solo per gli account dell'organizzazione interna di Getvingo.
    mansione_console = db.Column(db.String(20))
    # 12/12/2026: telefono dell'account (dalla dashboard amministratore), per contattarlo e mandargli il link
    telefono = db.Column(db.String(30), default="")
    # 12/12/2026 notte, richieste dell'utente: tipologia in più del dealer (funzioni.extra, "t1"…; vuota = quella di
    # Getvingo in "ruolo"), mansione scritta a parole (es. "Addetto al lavaggio") e sede dove lavora di solito
    tipologia = db.Column(db.String(20), default="")
    qualifica = db.Column(db.String(80), default="")
    # 12/12/2026, richiesta dell'utente: nome e cognome divisi. `nome` resta il nome intero (lo usano tutte le pagine);
    # `cognome` = la sua parte finale. Per gli account di prima si divide da solo (migrazioni.dividi_cognomi).
    cognome = db.Column(db.String(80), default="")
    sede_lavoro_id = db.Column(db.Integer)
    # eliminato dall'admin ma presente nello storico (DDT, movimenti): non entra e non compare negli elenchi
    eliminato = db.Column(db.Boolean, default=False)

    sede = db.relationship("Sede", backref="utenti")
    vettore = db.relationship("Vettore")
    organizzazione = db.relationship("Organizzazione")

    @property
    def sedi_ids(self):
        """13/12/2026, richiesta dell'utente: i luoghi del partner lavorazioni, cioè la sua sede e le sue sedi
        secondarie (Sede.sede_rif). Vuoto per il personale della concessionaria."""
        if self.sede_id is None:
            return frozenset()
        cache = getattr(self, "_sedi_ids", None)
        if cache is None:
            altre = [x.id for x in Sede.query.filter(Sede.sede_rif_id == self.sede_id, Sede.tipo != "propria")]
            cache = self._sedi_ids = frozenset([self.sede_id, *altre])
        return cache

    @property
    def interno(self):
        return self.ruolo in self.RUOLI_INTERNI

    @property
    def nome_proprio(self):
        """Il nome senza il cognome (per i moduli con Nome e Cognome divisi)."""
        n, c = (self.nome or "").strip(), (self.cognome or "").strip()
        if c and n.endswith(c) and len(n) > len(c):
            return n[: -len(c)].strip()
        return n if c else (n.split(" ", 1)[0] if " " in n else n)

    @property
    def cognome_vero(self):
        n, c = (self.nome or "").strip(), (self.cognome or "").strip()
        if c and n.endswith(c):
            return c
        return n.split(" ", 1)[1].strip() if " " in n else ""

    def imposta_nome(self, nome, cognome=None):
        """Salva nome e cognome dai moduli. Senza cognome (modulo vecchio con un campo solo) si divide da solo."""
        nome = " ".join((nome or "").split())
        if cognome is None:
            self.nome = nome[:120]
            self.cognome = nome.split(" ", 1)[1][:80] if " " in nome else ""
            return
        cognome = " ".join((cognome or "").split())
        self.nome = " ".join(x for x in (nome, cognome) if x)[:120]
        self.cognome = cognome[:80]

    @property
    def tipo(self):
        """La tipologia dell'account per il suo dealer: quella in più se c'è, altrimenti il ruolo di Getvingo."""
        from .funzioni import chiave_di
        return chiave_di(self)

    @property
    def sede_lavoro(self):
        return db.session.get(Sede, self.sede_lavoro_id) if self.sede_lavoro_id else None

    # Cosa può MODIFICARE ogni mansione (22/11/2026 notte, richiesta dell'utente dopo l'analisi
    # knowledge/analisi-utenze-v1.txt). Tutte le mansioni VEDONO tutte le auto, i DDT e i danni; tutte toccano
    # l'adesivo, caricano un'auto nuova, spostano un'auto col DDT, prendono in carico i ritiri assegnati a loro,
    # confermano gli arrivi, mettono in preparazione e segnalano danni. Le altre modifiche sono per mansione;
    # l'amministratore (e il Supporto Getvingo) può tutto.
    PERMESSI = {
        "predisporre": ("backoffice", "consegne", "resp_commerciale"),      # DDT da ritirare, assegnati a una persona
        "ddt_multiplo": ("backoffice", "consegne", "resp_commerciale"),
        "modificare_ddt": ("backoffice", "resp_commerciale"),               # DDT di altri o dopo l'arrivo
        "modificare_auto": ("backoffice", "resp_commerciale"),              # Modifica dati (anagrafica)
        "note_interne": ("backoffice", "venditore", "resp_commerciale"),    # cliente, venditore, venduta il
        "fornitori": ("backoffice", "resp_commerciale"),                    # solleciti, fine prevista
        "orario_preparazione": ("backoffice", "preparatore", "resp_commerciale"),
        "consegnare": ("backoffice", "consegne", "resp_commerciale"),  # sede, targa, consegna (23/11: non il venditore)
        "statistiche": ("resp_commerciale",),                               # senza la sezione Persone
        "risolvere_danni": ("preparatore",),                                # 23/11/2026: chi ripara verifica il danno
        "fissare_consegne": ("consegne", "backoffice", "resp_commerciale"),  # 23/11/2026: calendario delle consegne
    }

    def puo(self, azione):
        # 12/12/2026: di base PERMESSI; il gestore può cambiarli dealer per dealer (funzioni.AUTORIZZAZIONI)
        from .funzioni import puo
        return puo(self, azione)

    @property
    def venditore(self):
        """23/11/2026, richiesta dell'utente: il venditore vede solo le sue vetture e quelle libere da vendere,
        niente movimentazioni né gestione dello stock (DDT, lavorazioni, preparazioni, piazzali)."""
        return self.ruolo == "venditore"

    def vede_auto(self, v):
        # 29/11/2026, richiesta dell'utente: tutti gli account della concessionaria vedono i veicoli in stock e la
        # loro posizione; il venditore modifica solo le sue e prende solo quelle libere (controlli nelle route)
        return True

    @property
    def gestione(self):
        # 22/11/2026: modifiche "da ufficio" (DDT dopo l'arrivo) solo per le mansioni che ne hanno il permesso
        return self.puo("modificare_ddt")

    def imposta_password(self, password):
        # pbkdf2: lo scrypt di default non c'è nel Python di sistema macOS (LibreSSL)
        self.password_hash = generate_password_hash(password, method="pbkdf2:sha256")

    def verifica_password(self, password):
        return check_password_hash(self.password_hash, password)


class Sede(PerOrganizzazione, ConIndirizzo, db.Model):
    """Qualsiasi luogo di partenza/arrivo: sedi proprie, carrozzerie, officine, clienti."""
    TIPI = {
        "propria": "Sede o piazzale della concessionaria",
        "carrozzeria": "Carrozzeria",
        "officina": "Officina",
        "allestitore": "Allestitore (veicoli commerciali)",
        "esposizione": "Esposizione (fiera, showroom esterno)",
        "concessionario": "Concessionario",
        "rivenditore": "Rivenditore",
        "cliente": "Cliente",
        "altro": "Altro partner",
    }
    FORNITORI = ("carrozzeria", "officina", "allestitore", "altro")  # luoghi dove le auto vanno in lavorazione
    COMMERCIO = ("concessionario", "rivenditore")  # altri concessionari e rivenditori: conto visione o vendita

    id = db.Column(db.Integer, primary_key=True)
    # dove arriva in automatico la copia del DDT firmato (fornitori, clienti, concessionari…)
    email_ddt = db.Column(db.String(200), default="")
    nome = db.Column(db.String(200), nullable=False)
    indirizzo = db.Column(db.String(300), default="")
    comune = db.Column(db.String(120), default="")  # es. "Villorba": con la provincia dice dove si trova
    cap = db.Column(db.String(10), default="")
    provincia = db.Column(db.String(4), default="")
    stato = db.Column(db.String(60), default="Italia")
    piva = db.Column(db.String(30), default="")
    codice_fiscale = db.Column(db.String(16), default="")
    # la sede legale della concessionaria, creata e aggiornata dai Dati aziendali
    sede_legale = db.Column(db.Boolean, default=False)
    # fornitore eliminato dall'admin ma presente nello storico: nascosto da elenchi e scelte
    eliminata = db.Column(db.Boolean, default=False)
    # 02/12/2026 notte: per le sedi della concessionaria, sede secondaria o piazzale (e di quale sede è il piazzale)
    luogo = db.Column(db.String(12))
    sede_rif_id = db.Column(db.Integer, db.ForeignKey("sede.id"))
    sede_rif = db.relationship("Sede", remote_side="Sede.id", foreign_keys=[sede_rif_id])

    @property
    def e_piazzale(self):
        """Piazzale (non una sede): scelto nel modulo; per i luoghi di prima lo dice il nome."""
        if self.sede_legale or self.tipo != "propria":
            return False
        if self.luogo:
            return self.luogo == "piazzale"
        return (self.nome or "").strip().lower().startswith("piazzale")
    tipo = db.Column(db.String(20), nullable=False, default="propria")
    attiva = db.Column(db.Boolean, default=True)
    # Coordinate usate per aggiornare la posizione dell'auto all'arrivo
    lat = db.Column(db.Float)
    lon = db.Column(db.Float)
    # Firma timbrata della società del luogo (mittente quando l'auto parte da lì; vettore del fornitore)
    firma = db.Column(db.Text)
    # 22/11/2026: timbro della società da solo, sotto le firme col dito (conducente del fornitore, destinatario)
    timbro = db.Column(db.Text)
    # 22/11/2026: posti auto del piazzale (Home: "N vetture su N posti"); le zone verranno dopo
    posti = db.Column(db.Integer)

    @property
    def esterna(self):
        """Fornitore esterno: le auto ci vanno in lavorazione e poi tornano."""
        return self.tipo in self.FORNITORI

    @property
    def principale(self):
        """13/12/2026: per la sede secondaria di un partner lavorazioni la sua sede principale, altrimenti sé stessa."""
        if self.tipo != "propria" and self.sede_rif is not None:
            return self.sede_rif
        return self

    @property
    def e_secondaria_partner(self):
        return self.tipo != "propria" and self.sede_rif_id is not None

    @property
    def secondarie(self):
        """Sedi secondarie di un partner (non per le sedi della concessionaria, che hanno i piazzali)."""
        if self.tipo == "propria" or self.id is None:
            return []
        return Sede.query.filter(Sede.sede_rif_id == self.id, Sede.eliminata.isnot(True)).order_by(Sede.nome).all()

    @property
    def societa(self):
        """Luogo di un'altra azienda (fornitore, esposizione): servono P. IVA e codice fiscale."""
        return self.tipo in self.FORNITORI + self.COMMERCIO + ("esposizione",)

    @property
    def dove(self):
        """Riga sotto il nome: comune e provincia (per sapere dove si trova); senza, il tipo di luogo."""
        return ConIndirizzo.dove.fget(self) or self.TIPI.get(self.tipo, "")


class GiornoChiuso(PerOrganizzazione, db.Model):
    """Giorno senza preparazioni né consegne oltre alle festività nazionali (patrono, ferie, ponti)."""
    __table_args__ = (db.UniqueConstraint("org_id", "data"),)

    id = db.Column(db.Integer, primary_key=True)
    data = db.Column(db.Date, nullable=False)
    motivo = db.Column(db.String(120), default="")


class CatalogoAuto(PerOrganizzazione, db.Model):
    """Catalogo delle vetture caricato da Gestione (15/11/2026): marca, modello e versione scritti come li vuole
    la concessionaria. È la base per correggere i dati delle auto e per le opzioni proposte (uniforma.py).
    Versione vuota = riga che dà solo marca e modello."""
    id = db.Column(db.Integer, primary_key=True)
    marca = db.Column(db.String(80), nullable=False)
    modello = db.Column(db.String(120), nullable=False)
    versione = db.Column(db.String(120), default="")


class Vettore(PerOrganizzazione, ConIndirizzo, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(200), nullable=False)
    piva = db.Column(db.String(30), default="")
    indirizzo = db.Column(db.String(300), default="")
    codice_fiscale = db.Column(db.String(16), default="")
    cap = db.Column(db.String(10), default="")
    comune = db.Column(db.String(120), default="")
    provincia = db.Column(db.String(4), default="")
    stato = db.Column(db.String(60), default="Italia")
    lat = db.Column(db.Float)
    lon = db.Column(db.Float)
    attivo = db.Column(db.Boolean, default=True)
    # vettore della concessionaria (mezzi propri): creato con il cliente, segue i dati aziendali
    proprio = db.Column(db.Boolean, default=False)
    # vettore di un fornitore (es. la carrozzeria che riporta l'auto con un suo autista)
    sede_id = db.Column(db.Integer, db.ForeignKey("sede.id"))
    # 22/11/2026: timbro e sigla del legale rappresentante, copiati in automatico sul DDT (servizi.firma_vettore)
    firma = db.Column(db.Text)


class Veicolo(PerOrganizzazione, db.Model):
    STATI = {"in_sede": "In sede", "in_viaggio": "In viaggio", "consegnato": "Consegnato"}
    TIPOLOGIE = {"vettura": "Vettura", "commerciale": "Veicolo commerciale"}
    # 23/11/2026, richiesta dell'utente: anche "importato" (auto d'importazione); usate e importate hanno i km
    CONDIZIONI = {"nuovo": "Nuovo", "usato": "Usato", "importato": "Importato"}
    CON_KM = ("usato", "importato")
    ATTESE = {"arrivo": "In arrivo dal costruttore", "localizzare": "Da localizzare"}
    KM_MASSIMI = 2_000_000
    # alimentazione (13/11/2026): come sul libretto (campo P.3), con le ibride distinte
    ALIMENTAZIONI = ("Benzina", "Diesel", "Ibrida benzina", "Ibrida diesel", "Ibrida plug-in", "Elettrica", "GPL", "Metano",
                     "Idrogeno")

    __table_args__ = (db.UniqueConstraint("org_id", "vin"),)

    id = db.Column(db.Integer, primary_key=True)
    vin = db.Column(db.String(17), nullable=False, index=True)
    marca = db.Column(db.String(80), default="")
    modello = db.Column(db.String(120), default="")
    versione = db.Column(db.String(120), default="")  # allestimento / motorizzazione (obbligatoria dal 13/11/2026)
    alimentazione = db.Column(db.String(30), default="")  # una di ALIMENTAZIONI (obbligatoria dal 13/11/2026)
    anno = db.Column(db.Integer)  # anno modello: dal VIN quando lo codifica, altrimenti scelto (obbligatorio dal 13/11/2026)
    colore = db.Column(db.String(80), default="")
    targa = db.Column(db.String(12), default="")  # facoltativa: le auto nuove di solito non l'hanno
    tipologia = db.Column(db.String(20), nullable=False, default="vettura")
    condizione = db.Column(db.String(10), default="")  # nuovo / usato / importato: scelto all'ingresso in stock
    km = db.Column(db.Integer)  # chilometri, obbligatori per usate e importate (23/11/2026)
    # 24/12/2026, richiesta dell'utente: veicolo nuovo Km 0 (anche "demo"), dalla colonna Linea del gestionale
    km0 = db.Column(db.Boolean, default=False)
    immatricolata_il = db.Column(db.Date)  # 23/12/2026: data di immatricolazione (dal file del gestionale o a mano)
    # 23/12/2026, richiesta dell'utente: veicolo caricato dal file del gestionale e non ancora visto da nessuno.
    # "arrivo" = viaggiante, in arrivo dal costruttore; "localizzare" = in una sede secondo il gestionale.
    # Finché non ha la prima posizione (tocco, foto del telaio, QR) sta in "Da localizzare", non in stock e non conta
    # per la fee (servizi.localizza). Vuoto = veicolo normale.
    attesa = db.Column(db.String(12), default="")
    # 27/12/2026: veicoli "In arrivo" (in_arrivo.py): giorno previsto e "non più nel file del gestionale"
    arrivo_previsto_il = db.Column(db.Date)
    arrivo_da_verificare = db.Column(db.Boolean, default=False)
    # 24/12/2026, richiesta dell'utente: importato dal gestionale direttamente in un piazzale perché l'ubicazione del
    # file è il suo indirizzo. È in stock lì, ma non ha ancora una posizione sua: si spegne al primo tocco, QR o foto
    # del telaio (servizi.registra_evento).
    posizione_da_aggiornare = db.Column(db.Boolean, default=False)
    stato = db.Column(db.String(20), nullable=False, default="in_sede")
    sede_id = db.Column(db.Integer, db.ForeignKey("sede.id"))
    # Ultima posizione nota (aggiornata a ogni tap e a ogni arrivo)
    lat = db.Column(db.Float)
    lon = db.Column(db.Float)
    posizione_at = db.Column(db.DateTime)
    # 12/12/2026, richiesta dell'utente: indirizzo scritto dell'ultima posizione rilevata (dalla mappa, letto dal
    # browser la prima volta che serve: /api/veicolo/<id>/indirizzo-posizione). Si svuota quando la posizione cambia.
    posizione_indirizzo = db.Column(db.String(300), default="")
    creato_at = db.Column(db.DateTime, default=adesso)
    consegnato_at = db.Column(db.DateTime)
    venduta_il = db.Column(db.Date)  # data di vendita al cliente (analisi: dalla vendita alla consegna)
    # impronta del bene (marchio v1.0, getvingo/impronte.py): numero d'ordine unico su tutto il portale, dato
    # all'ingresso in stock (il più basso libero); torna libero solo se l'auto viene eliminata
    impronta = db.Column(db.Integer, unique=True)
    # auto pronta: dove e quando verrà consegnata al cliente (l'ultimo DDT la porta lì)
    consegna_sede_id = db.Column(db.Integer, db.ForeignKey("sede.id"))
    consegna_prevista_at = db.Column(db.DateTime)
    # note interne della concessionaria: mai sul DDT né ai fornitori (es. cliente e venditore)
    cliente_nome = db.Column(db.String(200), default="")
    venditore_id = db.Column(db.Integer, db.ForeignKey("utente.id"))
    note_interne = db.Column(db.Text, default="")
    trasferita_a = db.Column(db.String(200), default="")  # 21/11/2026: passata a un altro dealer Getvingo

    sede = db.relationship("Sede", foreign_keys="Veicolo.sede_id")
    venditore = db.relationship("Utente", foreign_keys=[venditore_id])
    consegna_sede = db.relationship("Sede", foreign_keys=[consegna_sede_id])

    @property
    def km_testo(self):
        """"45.300 km" (separatore delle migliaia all'italiana), vuoto se non indicati."""
        return f"{self.km:,} km".replace(",", ".") if self.km is not None else ""

    @property
    def descrizione(self):
        # nome negli elenchi: marca e modello (il colore sta nella carta dell'auto e nel DDT)
        return " ".join(p for p in (self.marca, self.modello) if p) or "Veicolo"

    def _movimento(self, stato):
        # comprese le lavorazioni senza DDT (auto messa dal fornitore dall'amministratore)
        # 24/12/2026 sera: letti una volta per pagina per tutti i veicoli caricati (vedi _memo)
        return _memo(self, "mov", _carica_movimenti).get(stato)

    @property
    def movimento_aperto(self):
        return self._movimento("aperto")

    @property
    def movimento_predisposto(self):
        return self._movimento("predisposto")

    @property
    def ultimo_arrivo(self):
        return self._movimento("chiuso")

    @property
    def arrivo_qui(self):
        """L'ultimo arrivo, solo se l'ha portata dove si trova adesso. None se l'amministratore
        l'ha spostata dopo con "Modifica dati" (senza DDT): niente lavorazione né giorni da mostrare."""
        m = self.ultimo_arrivo
        return m if m is not None and self.sede_id is not None and m.sede_arrivo_effettiva.id == self.sede_id else None

    @property
    def usa_preparazione(self):
        """12/12/2026: il dealer ha la preparazione nel pacchetto (senza, le preparazioni non si vedono né contano)."""
        from . import funzioni
        return funzioni.del_dealer("preparazione", self.org_id)

    @property
    def preparazione_attiva(self):
        if not self.usa_preparazione:
            return None
        return _memo(self, "prep", _carica_preparazioni)[0]

    # oltre questa distanza dal suo luogo l'auto risulta spostata senza DDT (come il raggio dell'arrivo)
    FUORI_POSTO_M = 200

    @property
    def fuori_posto(self):
        """12/12/2026, richiesta dell'utente: metri tra l'ultima posizione rilevata (GPS) e il luogo indicato, se l'auto
        è ferma e oltre FUORI_POSTO_M: è stata spostata senza DDT. None se è dove deve essere (o non si sa)."""
        s = self.sede
        if self.stato != "in_sede" or self.attesa == "arrivo" or s is None or None in (self.lat, self.lon, s.lat, s.lon):
            return None
        from .servizi import distanza_m
        d = distanza_m(self.lat, self.lon, s.lat, s.lon)
        return round(d) if d > self.FUORI_POSTO_M else None

    @property
    def chi_lha_trovata(self):
        """13/12/2026: chi ha toccato l'adesivo per ultimo (l'evento che ha rilevato l'auto fuori posto): a lui
        compare in Home l'attività per regolarizzare lo spostamento senza DDT."""
        e = self.ultima_posizione
        return e.utente if e is not None else None

    @property
    def ultima_posizione(self):
        """Ultimo aggiornamento della posizione: chi, quando e come (con quale DDT o a mano)."""
        return (Evento.query.filter(Evento.veicolo_id == self.id, Evento.lat.isnot(None))
                .order_by(Evento.at.desc(), Evento.id.desc()).first())

    @property
    def codice_adesivo(self):
        """28/12/2026, richiesta di Enrico: il numero dell'adesivo si vede solo quando un QR è stato davvero abbinato al
        telaio. Il codice interno dato all'ingresso in stock (origine "digitale") non si mostra: sembrava già abbinato."""
        return self.tag.codice if self.tag is not None and self.tag.origine != "digitale" else ""

    @property
    def etichetta_abbinata(self):
        """L'adesivo (etichetta stampata o NFC, non il codice digitale) è stato abbinato sul veicolo, con la posizione."""
        return bool(self.tag is not None and self.tag.origine != "digitale" and _memo(self, "abbinato", _carica_abbinati))

    @property
    def impronta_visibile(self):
        """24/12/2026 sera, richiesta dell'utente: l'impronta del veicolo compare solo dopo il primo abbinamento con la
        posizione (etichetta stampata prima o adesivo NFC inquadrati sul veicolo), mai col solo codice digitale dato
        all'ingresso: prima l'impronta non è ancora attaccata a niente."""
        from . import impronte
        return self.impronta if impronte.VISIBILE and self.etichetta_abbinata else None

    @property
    def danni_aperti(self):
        return [d for d in self.danni if d.aperto]

    @property
    def ultima_preparazione(self):
        if not self.usa_preparazione:
            return None
        return _memo(self, "prep", _carica_preparazioni)[1]

    @property
    def senza_consegna(self):
        """27/12/2026, richiesta di Enrico: un usato è già targato e non per forza venduto, quindi non ha il percorso
        "Consegna al cliente". Resta solo se il giorno è già stato fissato con il cliente (calendario Consegne)."""
        return self.condizione == "usato" and self.consegna_prevista_at is None

    @property
    def fase(self):
        """Fase del ciclo vista dalla concessionaria:
        consegnato · in_viaggio · lavorazione · da_ritirare · preparazione · pronta · in_sede"""
        if self.stato in ("consegnato", "in_viaggio"):
            return self.stato
        if self.sede and self.sede.esterna:
            m = self.arrivo_qui
            return "da_ritirare" if m and m.lavorazione_completata_at else "lavorazione"
        # 12/12/2026: dealer senza preparazione (es. Autosile): le preparazioni partite prima non contano
        if self.preparazione_attiva:
            return "preparazione"
        prep = self.ultima_preparazione
        if prep and prep.completata_at and not self.senza_consegna:  # l'usato preparato torna disponibile in sede
            return "pronta"
        return "in_sede"

    @property
    def stato_dal(self):
        """Da quando l'auto è nella fase attuale (colonna "Da" dello Stock)."""
        f = self.fase
        if f == "in_viaggio":
            m = self.movimento_aperto
            return m.partenza_at if m else None
        if f in ("lavorazione", "da_ritirare"):
            m = self.arrivo_qui
            if not m:
                return None
            return m.lavorazione_completata_at if f == "da_ritirare" and m.lavorazione_completata_at else m.arrivo_at
        if f == "preparazione":
            return self.preparazione_attiva.creata_at
        if f == "pronta":
            return self.ultima_preparazione.completata_at
        arrivo = self.ultimo_arrivo
        return arrivo.arrivo_at if arrivo and arrivo.arrivo_at else self.creato_at

    @property
    def verso_consegna(self):
        """Pronta e in viaggio con l'ultimo DDT verso la sede di consegna: resta tra le pronte
        (e in stock) finché non è consegnata al cliente."""
        if self.stato != "in_viaggio" or self.consegna_sede_id is None:
            return False
        prep, m = self.ultima_preparazione, self.movimento_aperto
        return bool(prep and prep.completata_at and m and m.a_sede_id == self.consegna_sede_id)

    @property
    def da_consegnare(self):
        """Pronta per la consegna, ferma o già in viaggio verso la sede di consegna."""
        return self.fase == "pronta" or self.verso_consegna

    FASI = {
        "in_viaggio": "In viaggio",
        "lavorazione": "In lavorazione",
        "da_ritirare": "Da ritirare",
        "preparazione": "In preparazione",
        "pronta": "Pronta per la consegna",
        "in_sede": "In sede",
        "consegnato": "Consegnata",
    }

    def stato_per(self, utente):
        """(chiave css, etichetta) dal punto di vista di chi guarda: per un fornitore
        l'auto che ha in officina è "in sede", per la concessionaria è "in lavorazione"."""
        if self.attesa == "arrivo":
            from . import in_arrivo
            if in_arrivo.atteso(self):
                return "in_viaggio", "In arrivo"
        fase = self.fase
        if utente is not None and not utente.interno and self.sede is not None \
                and self.sede.id in utente.sedi_ids \
                and fase in ("lavorazione", "da_ritirare"):
            return ("in_sede", "In sede da voi") if fase == "lavorazione" else ("pronta", "Pronta, attesa ritiro")
        return fase, self.FASI[fase]


class Tag(PerOrganizzazione, db.Model):
    """Adesivo NFC: contiene l'URL /t/<codice>, oppure il link unico /t?uid= con il numero di serie (UID mirror)."""
    id = db.Column(db.Integer, primary_key=True)
    codice = db.Column(db.String(16), unique=True, nullable=False, index=True)
    # 20/11/2026: numero di serie dell'adesivo (14 cifre esadecimali), unico su tutto il portale (uq_tag_uid)
    uid = db.Column(db.String(20))
    # 21/11/2026, registro degli adesivi: come è nato (ORIGINI), chi e quando, primo abbinamento, ultima auto
    origine = db.Column(db.String(20), default="")
    preparato_da_id = db.Column(db.Integer, db.ForeignKey("utente.id"))
    preparato_at = db.Column(db.DateTime)
    primo_abbinamento_at = db.Column(db.DateTime)
    primo_abbinamento_da_id = db.Column(db.Integer, db.ForeignKey("utente.id"))
    primo_vin = db.Column(db.String(17), default="")
    ultimo_veicolo_id = db.Column(db.Integer)  # resta dopo la consegna: l'adesivo è ancora su quell'auto
    # trasferimento a un altro dealer Getvingo: qui resta il ricordo, l'adesivo vive col codice nuovo dell'altro
    trasferito_at = db.Column(db.DateTime)
    trasferito_a = db.Column(db.String(200), default="")
    codice_precedente = db.Column(db.String(16))  # sull'adesivo del nuovo dealer: il link vecchio ancora scritto
    # 24/12/2026 sera, scelta dell'utente: etichette stampate prima, libere. L'etichetta ha già la sua impronta
    # (numero riservato, che passa al veicolo all'abbinamento); sul codice digitale sostituito da un'etichetta resta
    # il codice dell'etichetta (il vecchio codice non vale più e non si riusa)
    impronta = db.Column(db.Integer)
    sostituito_da = db.Column(db.String(16))

    ORIGINI = {"scritto": "Scritto dal telefono con Getvingo", "prepara": "Preparato dal telefono", "link_unico": "Link unico, registrato al primo uso",
               "manuale": "Creato a mano da computer", "trasferito": "Arrivato con l'auto da un altro dealer",
               "iphone": "Link generato per iPhone (scritto con un'app)",
               "digitale": "In attesa dell'etichetta con il QR",
               "stampato": "Etichetta stampata libera, abbinata con la foto del telaio"}

    preparato_da = db.relationship("Utente", foreign_keys=[preparato_da_id])
    primo_abbinamento_da = db.relationship("Utente", foreign_keys=[primo_abbinamento_da_id])

    @property
    def mai_usato(self):
        """Mai finito su un'auto né trasferito: solo questi si danno a un adesivo nuovo."""
        return (self.veicolo_id is None and self.primo_abbinamento_at is None and self.ultimo_veicolo_id is None
                and self.trasferito_at is None)
    veicolo_id = db.Column(db.Integer, db.ForeignKey("veicolo.id"), unique=True)
    abbinato_at = db.Column(db.DateTime)
    creato_at = db.Column(db.DateTime, default=adesso)

    veicolo = db.relationship("Veicolo", backref=db.backref("tag", uselist=False))


class Movimento(PerOrganizzazione, db.Model):
    @classmethod
    def valido(cls):
        """Filtro: movimenti senza DDT o con un DDT non annullato. Dal 27/12/2026 i DDT annullati restano nel database:
        chi conta o cerca movimenti direttamente deve escluderli."""
        return ~cls.ddt.has(Ddt.annullato_at.isnot(None))

    CAUSALI = [
        "Trasferimento interno",  # tra sedi e piazzali della concessionaria (23/11/2026, prima "Spostamento")
        "Invio lavorazione",     # verso carrozzeria, officina, altro fornitore
        "Reso lavorazione",      # dal fornitore indietro alla concessionaria
        "Conto esposizione",     # verso una fiera o uno showroom esterno
        "Reso esposizione",      # dall'esposizione indietro alla concessionaria
        "Consegna a cliente",
        "Conto visione",         # verso un altro concessionario/rivenditore, l'auto può tornare
        "Reso",                  # dal concessionario/rivenditore indietro
        "Vendita",               # ceduta a un concessionario/rivenditore: all'arrivo esce dallo stock
    ]
    CAUSALI_RIVENDITORE = ("Conto visione", "Vendita")
    # causali dei DDT emessi prima dell'08/11/2026: restano valide sui documenti già fatti
    CAUSALI_STORICHE = ["Trasferimento tra sedi", "Conto lavorazione", "Conto riparazione", "Rientro da lavorazione",
                        "Spostamento"]  # "Spostamento": DDT interni emessi fino al 23/11/2026
    LAVORAZIONI = [
        "Nessuna (solo trasferimento)",
        "Carrozzeria",
        "Meccanica / tagliando",
        "Preparazione alla consegna",
        "Lavaggio / detailing",
        "Montaggio accessori",
        "Pellicole / oscuramento vetri",
        "Revisione",
        "Allestimento (veicoli commerciali)",
        "Altro",
    ]
    NESSUNA = LAVORAZIONI[0]
    # giorni di lavorazione stimati per tipo (si possono cambiare auto per auto: lavorazione_stima_giorni)
    GIORNI_STIMATI = {"Carrozzeria": 5, "Meccanica / tagliando": 2, "Preparazione alla consegna": 2,
                      "Lavaggio / detailing": 1, "Montaggio accessori": 2, "Pellicole / oscuramento vetri": 2,
                      "Revisione": 1, "Allestimento (veicoli commerciali)": 10, "Altro": 3}
    # come viaggia l'auto (scritto nel DDT)
    MEZZI = ["Su strada (guidata)", "Bisarca", "Carro attrezzi", "Furgone / carrello", "Altro"]
    # predisposto: creato dall'ufficio, in attesa di presa in carico
    STATI = {"predisposto": "Da ritirare", "aperto": "In viaggio", "chiuso": "Arrivato"}

    id = db.Column(db.Integer, primary_key=True)
    veicolo_id = db.Column(db.Integer, db.ForeignKey("veicolo.id"), nullable=False)
    da_sede_id = db.Column(db.Integer, db.ForeignKey("sede.id"))
    a_sede_id = db.Column(db.Integer, db.ForeignKey("sede.id"), nullable=False)
    causale = db.Column(db.String(80), nullable=False)
    vettore_id = db.Column(db.Integer, db.ForeignKey("vettore.id"), nullable=False)
    # Persona che sposta fisicamente il mezzo (può non essere un utente del portale)
    conducente = db.Column(db.String(120), nullable=False, default="")
    lavorazione = db.Column(db.String(80), nullable=False, default="")
    lavorazione_note = db.Column(db.String(300), default="")
    mezzo = db.Column(db.String(40), default="")  # modalità di trasporto (Movimento.MEZZI)
    stato = db.Column(db.String(12), nullable=False, default="aperto")
    # DDT che accompagna il movimento: uno per auto, oppure uno solo per più auto (DDT multiplo)
    ddt_id = db.Column(db.Integer, db.ForeignKey("ddt.id", use_alter=True, name="fk_movimento_ddt"), index=True)

    # DDT predisposto: entro quando va preso in carico e da chi (solo lui lo prende in carico, sul posto)
    ritiro_entro_at = db.Column(db.DateTime)
    assegnato_a_id = db.Column(db.Integer, db.ForeignKey("utente.id"))

    partenza_at = db.Column(db.DateTime)
    partenza_utente_id = db.Column(db.Integer, db.ForeignKey("utente.id"))
    partenza_lat = db.Column(db.Float)
    partenza_lon = db.Column(db.Float)
    firma_conducente = db.Column(db.Text)
    # True se la firma del conducente è quella salvata nel suo profilo (partenza col tocco NFC)
    firma_salvata = db.Column(db.Boolean, default=False)

    arrivo_at = db.Column(db.DateTime)
    arrivo_utente_id = db.Column(db.Integer, db.ForeignKey("utente.id"))
    arrivo_lat = db.Column(db.Float)
    arrivo_lon = db.Column(db.Float)
    # Valorizzata solo se l'auto è arrivata in un luogo diverso da quello del DDT
    arrivo_sede_id = db.Column(db.Integer, db.ForeignKey("sede.id"))
    note_arrivo = db.Column(db.String(300), default="")
    # Firma del destinatario: dal 22/11/2026 col dito alla conferma di arrivo, sopra il timbro di chi riceve
    firma_destinatario = db.Column(db.Text)
    # 22/11/2026: copia di timbro e sigla del vettore alla partenza (il DDT non cambia se poi cambia il vettore)
    firma_vettore = db.Column(db.Text)
    # True se un amministratore ha confermato al posto del destinatario
    arrivo_per_conto = db.Column(db.Boolean, default=False)

    lavorazione_completata_at = db.Column(db.DateTime)
    lavorazione_completata_da_id = db.Column(db.Integer, db.ForeignKey("utente.id"))
    lavorazione_note_fine = db.Column(db.String(300), default="")
    lavorazione_stima_giorni = db.Column(db.Integer)  # stima del fornitore o della concessionaria (vuota = per tipo)
    # solo per le analisi (mai sul DDT): la prima stima della lavorazione, prima di ogni cambio, e la stima del
    # viaggio fissata alla partenza (per confrontare stimato e reale)
    lavorazione_stima_iniziale = db.Column(db.Integer)
    stima_viaggio_min = db.Column(db.Integer)
    stima_viaggio_km = db.Column(db.Float)

    veicolo = db.relationship("Veicolo", backref="movimenti")
    da_sede = db.relationship("Sede", foreign_keys=[da_sede_id])
    a_sede = db.relationship("Sede", foreign_keys=[a_sede_id])
    arrivo_sede = db.relationship("Sede", foreign_keys=[arrivo_sede_id])
    vettore = db.relationship("Vettore")
    partenza_utente = db.relationship("Utente", foreign_keys=[partenza_utente_id])
    assegnato_a = db.relationship("Utente", foreign_keys=[assegnato_a_id])
    arrivo_utente = db.relationship("Utente", foreign_keys=[arrivo_utente_id])
    lavorazione_completata_da = db.relationship("Utente", foreign_keys=[lavorazione_completata_da_id])
    ddt = db.relationship("Ddt", foreign_keys=[ddt_id], back_populates="movimenti", post_update=True)

    @property
    def sede_arrivo_effettiva(self):
        return self.arrivo_sede or self.a_sede

    @property
    def senza_ddt(self):
        """Lavorazione aperta dall'amministratore con "Modifica dati" (auto già dal fornitore): niente DDT."""
        return self.ddt_id is None and self.ddt is None

    @property
    def con_lavorazione(self):
        return bool(self.lavorazione) and self.lavorazione != self.NESSUNA

    @property
    def scaduto(self):
        """22/11/2026 (scelta dell'utente): il ritiro non scade più. L'orario resta un'indicazione: superarlo non
        blocca la presa in carico e non c'è niente da rinnovare (vedi oltre_orario)."""
        return False

    @property
    def oltre_orario(self):
        """Ritiro non ancora preso in carico dopo l'orario indicato: solo per segnalarlo."""
        return self.stato == "predisposto" and bool(self.ritiro_entro_at) and self.ritiro_entro_at < adesso()

    @property
    def stima_giorni(self):
        return self.lavorazione_stima_giorni or self.GIORNI_STIMATI.get(self.lavorazione, 3)

    @property
    def lavorazione_prevista_at(self):
        """Quando la lavorazione dovrebbe finire (14/11/2026): dall'arrivo, giorni stimati × 8 ore lavorative del
        fornitore (8–12, 13–17, senza weekend, feste e giorni chiusi), arrotondata alla mezz'ora per eccesso."""
        if not self.arrivo_at:
            return None
        chiave = (self.arrivo_at, self.stima_giorni, self.lavorazione_completata_at)
        memo = getattr(self, "_prevista_memo", None)
        if memo is None or memo[0] != chiave:
            from .servizi import fini_lavori_della_sede, fine_lavori_prevista
            fine = None
            v = self.veicolo
            if not self.lavorazione_completata_at and v is not None and v.sede_id:
                # 23/11/2026: mai due fini lavori alla stessa ora nello stesso luogo
                fine = fini_lavori_della_sede(v.sede_id).get(self.id)
            memo = (chiave, fine or fine_lavori_prevista(self.arrivo_at, self.stima_giorni))
            self._prevista_memo = memo
        return memo[1]

    @property
    def avanzamento_lavorazione(self):
        """% del tempo stimato già passato (100 se finita). Può superare 100 se in ritardo: si limita a 100."""
        if self.lavorazione_completata_at:
            return 100
        if not self.arrivo_at:
            return 0
        from .servizi import ORE_GIORNO_FORNITORE, ore_lavorate_fornitore
        totale = self.stima_giorni * ORE_GIORNO_FORNITORE * 3600  # ore lavorative stimate (15/11/2026)
        return max(0, min(100, round(100 * ore_lavorate_fornitore(self.arrivo_at, adesso()).total_seconds() / totale)))

    @property
    def giorno_lavorazione(self):
        """A che giorno lavorativo di lavorazione si è (1 = primo): ogni 8 ore lavorate dal fornitore un giorno.
        Arrivata venerdì alle 16, lunedì alle 10 → giorno 2 (prima contava i giorni di calendario: "giorno 4")."""
        if not self.arrivo_at:
            return 0
        from .servizi import ORE_GIORNO_FORNITORE, ore_lavorate_fornitore
        fine = self.lavorazione_completata_at or adesso()
        return int(ore_lavorate_fornitore(self.arrivo_at, fine).total_seconds() // (ORE_GIORNO_FORNITORE * 3600)) + 1

    @property
    def giorni_ritardo(self):
        """Giorni lavorativi oltre la fine prevista senza che il fornitore abbia segnato la fine (0 = in tempo)."""
        if self.lavorazione_completata_at or not self.arrivo_at or adesso() <= self.lavorazione_prevista_at:
            return 0
        from .servizi import giorni_lavorativi_tra
        return max(1, giorni_lavorativi_tra(self.lavorazione_prevista_at, adesso()))

    @property
    def sollecito_aperto(self):
        return next((s for s in sorted(self.solleciti, key=lambda s: s.at, reverse=True) if not s.risposta_at), None)

    @property
    def ultimo_sollecito(self):
        return max(self.solleciti, key=lambda s: s.at) if self.solleciti else None

    @property
    def giorni_lavorazione(self):
        """Giorni lavorativi dall'arrivo dal fornitore alla fine lavorazione (o a oggi)."""
        if self.stato != "chiuso" or not self.con_lavorazione or not self.sede_arrivo_effettiva.esterna:
            return None
        from .servizi import giorni_lavorativi_tra
        return giorni_lavorativi_tra(self.arrivo_at, self.lavorazione_completata_at or adesso())


class Ddt(PerOrganizzazione, db.Model):
    __table_args__ = (db.UniqueConstraint("org_id", "anno", "numero"),)

    id = db.Column(db.Integer, primary_key=True)
    anno = db.Column(db.Integer, nullable=False)
    numero = db.Column(db.Integer, nullable=False)
    movimento_id = db.Column(db.Integer, db.ForeignKey("movimento.id"), unique=True, nullable=False)
    emesso_at = db.Column(db.DateTime, nullable=False, default=adesso)
    creato_da_id = db.Column(db.Integer, db.ForeignKey("utente.id"), nullable=False)
    revisione = db.Column(db.Integer, nullable=False, default=0)
    # Copia della firma del mittente al momento della creazione
    firma_mittente = db.Column(db.Text)
    # Dati di mittente, destinatario e vettore fissati all'emissione: modificare un'anagrafica
    # dopo non cambia i DDT già emessi. {"mittente": [nome, indirizzo, piva], ...}
    dati_fissi = db.Column(db.JSON)

    # Annullamento (il DDT non si cancella fisicamente: il numero resta occupato)
    annullato_at = db.Column(db.DateTime)
    annullato_da_id = db.Column(db.Integer, db.ForeignKey("utente.id"))
    motivo_annullamento = db.Column(db.String(300), default="")
    # copia del DDT firmato mandata in automatico alle due parti alla chiusura (prova dell'invio)
    copie_inviate_at = db.Column(db.DateTime)
    copie_inviate_a = db.Column(db.String(500), default="")

    # movimento capofila (il primo): per un DDT di una sola auto è l'unico
    movimento = db.relationship("Movimento", foreign_keys=[movimento_id])
    movimenti = db.relationship("Movimento", foreign_keys="Movimento.ddt_id", back_populates="ddt",
                                order_by="Movimento.id", post_update=True)
    creato_da = db.relationship("Utente", foreign_keys=[creato_da_id])
    annullato_da = db.relationship("Utente", foreign_keys=[annullato_da_id])

    @property
    def sigla(self):
        return f"{self.numero}/{self.anno}"

    @property
    def a_posteriori(self):
        """13/12/2026: DDT emesso dopo uno spostamento fatto senza DDT (regolarizzazione): {"spostata_il",
        "rilevata_il", "motivo", "rilevata_da"}. None per i DDT normali."""
        p = (self.dati_fissi or {}).get("a_posteriori")
        if not p:
            return None
        p = dict(p)
        try:
            p["spostata"] = datetime.fromisoformat(p.get("spostata_il", ""))
        except ValueError:
            p["spostata"] = None
        return p

    @property
    def multiplo(self):
        return len(self.movimenti) > 1

    @property
    def revisioni_ordinate(self):
        return sorted(self.revisioni, key=lambda r: r.at)

    @property
    def stato(self):
        """(chiave css, etichetta) del DDT."""
        if self.annullato_at:
            return "annullato", "Annullato"
        if self.movimento.scaduto:
            return "scaduto", "Ritiro scaduto"
        return self.movimento.stato, Movimento.STATI[self.movimento.stato]


class Sollecito(PerOrganizzazione, db.Model):
    """Richiesta della concessionaria al fornitore quando la lavorazione supera il tempo stimato:
    il fornitore risponde con il motivo del ritardo e, se serve, una nuova stima."""
    id = db.Column(db.Integer, primary_key=True)
    movimento_id = db.Column(db.Integer, db.ForeignKey("movimento.id"), nullable=False, index=True)
    utente_id = db.Column(db.Integer, db.ForeignKey("utente.id"), nullable=False)
    at = db.Column(db.DateTime, nullable=False, default=adesso)
    messaggio = db.Column(db.String(500), nullable=False)
    risposta = db.Column(db.String(500))
    risposta_at = db.Column(db.DateTime)
    risposta_utente_id = db.Column(db.Integer, db.ForeignKey("utente.id"))
    nuova_stima_giorni = db.Column(db.Integer)

    movimento = db.relationship("Movimento", backref="solleciti")
    utente = db.relationship("Utente", foreign_keys=[utente_id])
    risposta_utente = db.relationship("Utente", foreign_keys=[risposta_utente_id])


class DdtRevisione(PerOrganizzazione, db.Model):
    """Ogni modifica a un DDT emesso: chi, quando, cosa (prima -> dopo)."""
    id = db.Column(db.Integer, primary_key=True)
    ddt_id = db.Column(db.Integer, db.ForeignKey("ddt.id"), nullable=False)
    numero = db.Column(db.Integer, nullable=False)
    utente_id = db.Column(db.Integer, db.ForeignKey("utente.id"), nullable=False)
    at = db.Column(db.DateTime, nullable=False, default=adesso)
    modifiche = db.Column(db.JSON, nullable=False)  # [{"campo", "prima", "dopo"}]

    ddt = db.relationship("Ddt", backref="revisioni")
    utente = db.relationship("Utente")


class DdtArchivio(PerOrganizzazione, db.Model):
    """Copia PDF fissa di una versione del DDT, salvata nell'archivio (S3 o cartella locale).
    Una riga per ogni versione diversa: le copie precedenti non si sovrascrivono mai."""
    id = db.Column(db.Integer, primary_key=True)
    ddt_id = db.Column(db.Integer, db.ForeignKey("ddt.id"), nullable=False, index=True)
    at = db.Column(db.DateTime, nullable=False, default=adesso)
    impronta = db.Column(db.String(64), nullable=False)  # sha256 del PDF
    chiave = db.Column(db.String(300), nullable=False)   # percorso nell'archivio

    # eliminando un DDT (solo in demo) spariscono le righe, non i PDF già in archivio
    ddt = db.relationship("Ddt", backref=db.backref("archiviazioni", order_by="DdtArchivio.id",
                                                    cascade="all, delete-orphan"))


class Preparazione(PerOrganizzazione, db.Model):
    """Lista di preparazione per le auto rientrate da una lavorazione esterna."""
    FASI = ["Controllo rientro", "Preparazione", "Lavaggio", "Pronta"]

    id = db.Column(db.Integer, primary_key=True)
    veicolo_id = db.Column(db.Integer, db.ForeignKey("veicolo.id"), nullable=False)
    movimento_id = db.Column(db.Integer, db.ForeignKey("movimento.id"))  # rientro che l'ha generata
    creata_at = db.Column(db.DateTime, nullable=False, default=adesso)
    completata_at = db.Column(db.DateTime)
    pronta_entro_at = db.Column(db.DateTime)  # quando deve essere pronta (calendario della preparazione)
    # passo segnato "fatto" in attesa della conferma col tocco NFC: chi, quando, quale passo
    conferma_utente_id = db.Column(db.Integer, db.ForeignKey("utente.id"))
    conferma_at = db.Column(db.DateTime)
    conferma_indice = db.Column(db.Integer)

    veicolo = db.relationship("Veicolo", backref="preparazioni")
    movimento = db.relationship("Movimento")

    @property
    def fasi_fatte(self):
        return sorted(self.fasi, key=lambda f: f.indice)

    @property
    def prossima_fase(self):
        n = len(self.fasi)
        return self.FASI[n] if n < len(self.FASI) else None

    @property
    def avanzamento(self):
        return round(100 * len(self.fasi) / len(self.FASI))

    @property
    def tempi(self):
        """Durata di ogni fase del ciclo, dalla lavorazione esterna alla preparazione:
        [(nome, inizio, fine, durata timedelta o None se in corso)]."""
        righe = []
        rientro = self.movimento
        if rientro is not None and rientro.da_sede is not None:
            andata = (Movimento.query.join(Ddt, Movimento.ddt_id == Ddt.id).filter(
                Movimento.veicolo_id == self.veicolo_id, Movimento.stato == "chiuso",
                Movimento.arrivo_at <= rientro.partenza_at, Ddt.annullato_at.is_(None),
                Movimento.id != rientro.id).order_by(Movimento.arrivo_at.desc()).first())
            if andata is not None and andata.lavorazione_completata_at:
                righe.append((f"Lavorazione · {andata.sede_arrivo_effettiva.nome}",
                               andata.arrivo_at, andata.lavorazione_completata_at))
                righe.append(("Attesa ritiro", andata.lavorazione_completata_at, rientro.partenza_at))
            righe.append(("Viaggio di rientro", rientro.partenza_at, rientro.arrivo_at))
        inizio = self.creata_at
        for f in self.fasi_fatte:
            righe.append((f.nome, inizio, f.at))
            inizio = f.at
        if self.prossima_fase:
            righe.append((self.prossima_fase, inizio, None))
        return [(n, a, b, (b - a) if a and b else None) for n, a, b in righe]

    @property
    def tappe(self):
        """Rientro e ogni passo fatto, con la data e i giorni passati da allora."""
        oggi = adesso().date()
        righe = [("Rientro", self.creata_at)] + [(f.nome, f.at) for f in self.fasi_fatte]
        from .servizi import giorni_lavorativi_tra
        return [{"nome": n, "data": d, "giorni_fa": giorni_lavorativi_tra(d, oggi)} for n, d in righe]

    @property
    def riepilogo(self):
        """Versione semplice dei tempi: giorni lavorativi di lavorazione esterna e interna, data di fine."""
        from .servizi import giorni_lavorativi_tra
        esterni = fornitore = None
        rientro = self.movimento
        if rientro is not None:
            andata = (Movimento.query.join(Ddt, Movimento.ddt_id == Ddt.id).filter(
                Movimento.veicolo_id == self.veicolo_id, Movimento.stato == "chiuso",
                Movimento.arrivo_at <= rientro.partenza_at, Ddt.annullato_at.is_(None),
                Movimento.id != rientro.id).order_by(Movimento.arrivo_at.desc()).first())
            if andata is not None and andata.sede_arrivo_effettiva.esterna:
                fine = andata.lavorazione_completata_at or rientro.partenza_at
                esterni = giorni_lavorativi_tra(andata.arrivo_at, fine)
                fornitore = andata.sede_arrivo_effettiva.nome
        interni = giorni_lavorativi_tra(self.creata_at, self.completata_at or adesso())
        return {"esterni": esterni, "fornitore": fornitore, "interni": interni,
                "completata_at": self.completata_at}

    @property
    def durata_totale(self):
        t = self.tempi
        if not t or not t[0][1]:
            return None
        fine = self.completata_at or adesso()
        return fine - t[0][1]


class PreparazioneFase(PerOrganizzazione, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    preparazione_id = db.Column(db.Integer, db.ForeignKey("preparazione.id"), nullable=False)
    indice = db.Column(db.Integer, nullable=False)
    utente_id = db.Column(db.Integer, db.ForeignKey("utente.id"), nullable=False)
    at = db.Column(db.DateTime, nullable=False, default=adesso)

    preparazione = db.relationship("Preparazione", backref="fasi")
    utente = db.relationship("Utente")

    @property
    def nome(self):
        return Preparazione.FASI[self.indice]


class Danno(PerOrganizzazione, db.Model):
    """Danno riscontrato su un veicolo: in piazzale o all'arrivo di uno spostamento."""
    ZONE = ["Anteriore", "Posteriore", "Lato sinistro", "Lato destro", "Tetto", "Cofano",
            "Cerchi / gomme", "Vetri / specchi", "Interni", "Altro"]
    CONTESTI = {"piazzale": "In piazzale", "arrivo": "All'arrivo"}

    id = db.Column(db.Integer, primary_key=True)
    veicolo_id = db.Column(db.Integer, db.ForeignKey("veicolo.id"), nullable=False)
    movimento_id = db.Column(db.Integer, db.ForeignKey("movimento.id"))  # se rilevato all'arrivo
    contesto = db.Column(db.String(12), nullable=False, default="piazzale")
    zona = db.Column(db.String(40), nullable=False)
    descrizione = db.Column(db.String(500), nullable=False)
    segnalato_da_id = db.Column(db.Integer, db.ForeignKey("utente.id"), nullable=False)
    segnalato_at = db.Column(db.DateTime, nullable=False, default=adesso)
    risolto_at = db.Column(db.DateTime)
    risolto_da_id = db.Column(db.Integer, db.ForeignKey("utente.id"))
    nota_risoluzione = db.Column(db.String(300), default="")
    rimosso = db.Column(db.Boolean, default=False)  # ripristino della segnalazione da parte dell'admin

    veicolo = db.relationship("Veicolo", backref="danni")
    movimento = db.relationship("Movimento")
    segnalato_da = db.relationship("Utente", foreign_keys=[segnalato_da_id])
    risolto_da = db.relationship("Utente", foreign_keys=[risolto_da_id])

    @property
    def aperto(self):
        return self.risolto_at is None and not self.rimosso

    @property
    def foto_segnalazione(self):
        return [f for f in self.foto if not f.risoluzione]

    @property
    def foto_risoluzione(self):
        return [f for f in self.foto if f.risoluzione]


class DannoFoto(PerOrganizzazione, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    danno_id = db.Column(db.Integer, db.ForeignKey("danno.id"), nullable=False)
    file = db.Column(db.String(80), nullable=False, unique=True)  # nome nella cartella foto
    # False: foto della segnalazione · True: foto che conferma la riparazione
    risoluzione = db.Column(db.Boolean, nullable=False, default=False)

    danno = db.relationship("Danno", backref="foto")


class Azione(PerOrganizzazione, db.Model):
    """Registro di ciò che fanno gli utenti: l'amministratore può ripristinare l'ultima
    azione fatta su un'auto."""
    NOMI = {
        "partenza": "DDT emesso e partenza",
        "predisposizione": "DDT predisposto",
        "regolarizzazione": "DDT a posteriori (spostata senza DDT)",
        "presa_in_carico": "Presa in carico",
        "arrivo": "Arrivo confermato",
        "lavorazione_completata": "Lavorazione completata",
        "preparazione_fase": "Attività di preparazione",
        "consegna": "Consegna al cliente",
        "annullamento": "DDT annullato",
        "danno": "Danno segnalato",
        "danno_risolto": "Danno risolto",
    }

    id = db.Column(db.Integer, primary_key=True)
    tipo = db.Column(db.String(30), nullable=False)
    utente_id = db.Column(db.Integer, db.ForeignKey("utente.id"), nullable=False)
    veicolo_id = db.Column(db.Integer, db.ForeignKey("veicolo.id"), nullable=False)
    ddt_id = db.Column(db.Integer, db.ForeignKey("ddt.id"))
    dati = db.Column(db.JSON, default=dict)  # ciò che serve per tornare indietro
    at = db.Column(db.DateTime, nullable=False, default=adesso)
    ripristinata_at = db.Column(db.DateTime)
    ripristinata_da_id = db.Column(db.Integer, db.ForeignKey("utente.id"))

    utente = db.relationship("Utente", foreign_keys=[utente_id])
    ripristinata_da = db.relationship("Utente", foreign_keys=[ripristinata_da_id])
    veicolo = db.relationship("Veicolo")
    ddt = db.relationship("Ddt")

    @property
    def nome(self):
        return self.NOMI.get(self.tipo, self.tipo)


# 18/12/2026 sera, scelta dell'utente: tolte dal codice le nuove idee. Le loro tabelle (riepilogo_giornata, inventario,
# verbale_consegna, cornice_vin, lettura_cornice, ingresso_ddt) restano nel database senza modello: si tolgono a
# parte. Finché ci sono, svuota.TABELLE_ORFANE ne cancella le righe della concessionaria che si svuota.


class ImportazioneGestionale(PerOrganizzazione, db.Model):
    """24/12/2026, richiesta dell'utente: archivio delle importazioni dal gestionale. Ogni conferma (anche di un veicolo
    solo) lascia una riga con data, ora, chi l'ha fatta, i file caricati (copia fissa nella cartella dei dati) e i
    veicoli entrati o segnati consegnati."""
    id = db.Column(db.Integer, primary_key=True)
    at = db.Column(db.DateTime, nullable=False, default=adesso, index=True)
    utente_id = db.Column(db.Integer, db.ForeignKey("utente.id"))
    utente_nome = db.Column(db.String(200), default="")  # copia fissa: resta anche se l'account viene eliminato
    file = db.Column(db.Text, default="[]")  # JSON [{"tipo", "nome", "percorso", "byte"}]
    veicoli = db.Column(db.Text, default="[]")  # JSON [{"id", "vin", "nome", "come"}]: come = importato · consegnato
    importati = db.Column(db.Integer, default=0)
    consegnati = db.Column(db.Integer, default=0)
    solo = db.Column(db.Boolean, default=False)  # "Importa" di un singolo veicolo

    utente = db.relationship("Utente")

    @property
    def elenco_file(self):
        import json
        try:
            return json.loads(self.file or "[]")
        except ValueError:
            return []

    @property
    def elenco_veicoli(self):
        import json
        try:
            return json.loads(self.veicoli or "[]")
        except ValueError:
            return []


class Evento(PerOrganizzazione, db.Model):
    """Registro di ogni tap: abbinamento, partenza, arrivo, riposizionamento."""
    id = db.Column(db.Integer, primary_key=True)
    veicolo_id = db.Column(db.Integer, db.ForeignKey("veicolo.id"), nullable=False)
    tipo = db.Column(db.String(20), nullable=False)
    utente_id = db.Column(db.Integer, db.ForeignKey("utente.id"))
    lat = db.Column(db.Float)
    lon = db.Column(db.Float)
    # 13/12/2026: precisione del GPS in metri (raggio dichiarato dal telefono); vuota per le posizioni di prima
    precisione = db.Column(db.Integer)
    at = db.Column(db.DateTime, nullable=False, default=adesso)

    ddt_id = db.Column(db.Integer, db.ForeignKey("ddt.id"))

    veicolo = db.relationship("Veicolo", backref="eventi")
    utente = db.relationship("Utente")
    ddt = db.relationship("Ddt")

    # 28/12/2026, richiesta di Enrico: caricare un veicolo o abbinargli l'etichetta non è un riconoscimento
    INGRESSI = ("inserimento", "fatturata", "abbinamento")

    @hybrid_property
    def riconosciuto(self):
        return self.tipo not in self.INGRESSI

    @riconosciuto.inplace.expression
    @classmethod
    def _riconosciuto_sql(cls):
        return cls.tipo.notin_(cls.INGRESSI)

    @property
    def come(self):
        """Descrizione breve di come è stata aggiornata la posizione."""
        if self.ddt is not None and self.tipo == "regolarizzazione":
            return f"con il DDT a posteriori {self.ddt.sigla}"
        if self.ddt is not None:
            return f"{'arrivo' if self.tipo == 'arrivo' else 'partenza'} con DDT {self.ddt.sigla}"
        return {"riposizionamento": "a mano (“Parcheggiata qui”)", "abbinamento": "all'abbinamento dell'adesivo",
                "inserimento": "all'inserimento in stock",
                "fatturata": "dal file dei veicoli fatturati",
                "tocco": "inquadrando l'adesivo o il telaio",
                "fine_lavorazione": "alla fine della lavorazione",
                "regolarizzazione": "con il DDT a posteriori"}.get(self.tipo, "a mano")


# 23/12/2026: i veicoli davvero in stock (non consegnati e non più in attesa di essere localizzati)
Veicolo.in_stock = and_(Veicolo.stato != "consegnato", func.coalesce(Veicolo.attesa, "") == "")


# ---------------------------------------------------------------------------------------------------
# 24/12/2026 sera, richiesta dell'utente ("perché il sito è così lento?"): lo stato di ogni veicolo (fase, preparazione,
# ultimo DDT) chiedeva al database una riga alla volta, decine di migliaia di volte per pagina con mille veicoli in stock.
# Ora si legge una volta sola per tutti i veicoli caricati nella pagina e si ricorda finché nel database non cambia
# niente: ogni scrittura (flush, commit, rollback, update in blocco) fa ripartire il giro, e con modifiche non ancora
# salvate nella sessione si rilegge sempre dal database come prima.
# ---------------------------------------------------------------------------------------------------
_GIRO = [0]


def _giro_nuovo(*_a, **_k):
    _GIRO[0] += 1


for _ev in ("after_flush", "after_commit", "after_rollback", "after_soft_rollback"):
    event.listen(Session, _ev, _giro_nuovo)


@event.listens_for(Session, "do_orm_execute")
def _giro_dopo_scrittura(stato):
    if not stato.is_select:
        _giro_nuovo()


def _memo(v, chiave, carica):
    """Il valore `chiave` del veicolo, letto con `carica(sessione, veicoli)` → {id: valore} per tutti i veicoli della
    sessione che non l'hanno ancora in questo giro."""
    from sqlalchemy.orm import object_session
    sess = object_session(v)
    if sess is None or v.id is None or not sess._is_clean():
        return carica(sess or db.session, [v])[v.id] if v.id is not None else carica(None, [])
    m = v.__dict__.get("_memo_giro")
    if m is None or m[0] != _GIRO[0]:
        m = (_GIRO[0], {})
        v.__dict__["_memo_giro"] = m
    if chiave not in m[1]:
        giro = _GIRO[0]
        altri = [o for o in list(sess.identity_map.values()) if isinstance(o, Veicolo) and o.id is not None]
        valori = carica(sess, altri)
        if _GIRO[0] != giro:  # la lettura ha scritto qualcosa (non dovrebbe): niente memoria
            return valori.get(v.id) if v.id in valori else carica(sess, [v])[v.id]
        for o in altri:
            mo = o.__dict__.get("_memo_giro")
            if mo is None or mo[0] != giro:
                mo = (giro, {})
                o.__dict__["_memo_giro"] = mo
            mo[1].setdefault(chiave, valori[o.id])
    return m[1][chiave]


def _a_pezzi(ids, quanti=500):
    ids = sorted(set(ids))
    for i in range(0, len(ids), quanti):
        yield ids[i:i + quanti]


def _carica_movimenti(_sess, veicoli):
    """{id veicolo: {stato: ultimo movimento non annullato in quello stato}} (aperto, predisposto, chiuso)."""
    out = {v.id: {} for v in veicoli}
    if not veicoli:
        return {None: {}}
    for pezzo in _a_pezzi(out):
        q = (Movimento.query.outerjoin(Ddt, Movimento.ddt_id == Ddt.id)
             .filter(Movimento.veicolo_id.in_(pezzo), Movimento.stato.in_(("aperto", "predisposto", "chiuso")),
                     or_(Movimento.ddt_id.is_(None), Ddt.annullato_at.is_(None)))
             .order_by(Movimento.id))
        for m in q:
            out[m.veicolo_id][m.stato] = m  # in ordine di id: resta l'ultimo
    return out


def _carica_abbinati(_sess, veicoli):
    """{id veicolo: True se ha un abbinamento (o un inserimento con l'adesivo) con la posizione}."""
    out = {v.id: False for v in veicoli}
    if not veicoli:
        return {None: False}
    for pezzo in _a_pezzi(out):
        for (vid,) in (db.session.query(Evento.veicolo_id).filter(
                Evento.veicolo_id.in_(pezzo), Evento.tipo.in_(("abbinamento", "inserimento")), Evento.lat.isnot(None))
                .distinct()):
            out[vid] = True
    return out


def _carica_preparazioni(_sess, veicoli):
    """{id veicolo: (preparazione in corso, ultima preparazione)}."""
    out = {v.id: (None, None) for v in veicoli}
    if not veicoli:
        return {None: (None, None)}
    for pezzo in _a_pezzi(out):
        for p in Preparazione.query.filter(Preparazione.veicolo_id.in_(pezzo)).order_by(Preparazione.id):
            attiva, _ = out[p.veicolo_id]
            out[p.veicolo_id] = (attiva or (p if p.completata_at is None else None), p)
    return out


@event.listens_for(Session, "before_flush")
def _impronta_alle_auto_nuove(sessione, contesto, istanze):
    """Ogni auto che entra (tocco, Stock, import, demo) prende subito la sua impronta: il numero libero più basso."""
    nuove = [o for o in sessione.new if isinstance(o, Veicolo) and o.impronta is None]
    if not nuove:
        return
    from . import impronte
    with sessione.no_autoflush:
        usati = impronte.numeri_usati()
    usati |= {o.impronta for o in sessione.new if isinstance(o, Veicolo) and o.impronta is not None}
    gen = impronte.liberi(usati)
    for v in nuove:
        v.impronta = next(gen)



# ---------------------------------------------------------------------------------------------------
# Console Getvingo (02/12/2026): dati del gestore della piattaforma. NON sono PerOrganizzazione: le
# concessionarie non li vedono mai (tranne Comunicazione e RichiestaAccesso, lette solo per la propria).
# ---------------------------------------------------------------------------------------------------

class Piano(db.Model):
    """Piano pronto: insieme di funzioni, limiti e prezzo da applicare a un cliente con un clic."""
    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(60), nullable=False, unique=True)
    descrizione = db.Column(db.String(300), default="")
    canone_cent = db.Column(db.Integer, default=0)
    attivazione_cent = db.Column(db.Integer, default=0)
    limite_auto = db.Column(db.Integer)
    limite_utenti = db.Column(db.Integer)
    funzioni = db.Column(db.Text)  # JSON {chiave: bool}; mancanti = accese
    creato_at = db.Column(db.DateTime, default=adesso)
    # 02/12/2026: pacchetti completi
    ruoli = db.Column(db.Text)                 # JSON [ruolo, …] mansioni comprese (admin sempre); vuoto = tutte
    per_sede_cent = db.Column(db.Integer)      # ogni sede in più oltre quelle comprese
    sedi_incluse = db.Column(db.Integer)
    adesivi_inclusi = db.Column(db.Integer)
    destinato = db.Column(db.String(20), default="tutti")   # tutti · concessionaria · rivenditore
    ordine = db.Column(db.Integer, default=0)
    # 03/12/2026, scelta dell'utente: niente fisso; per auto in stock (con un minimo) + per adesivo NFC attivato
    per_auto_cent = db.Column(db.Integer)
    per_nfc_cent = db.Column(db.Integer)
    auto_minime = db.Column(db.Integer)
    fasce = db.Column(db.Text)                 # 27/12/2026: fee mensile fissa a fasce di stock (prezzi.py)

    @property
    def fasce_prezzo(self):
        from . import prezzi
        return prezzi.leggi(self.fasce)

    def prezzo_per(self, auto_stock=0, ingressi_mese=0):
        """Stima del mese in centesimi (08/12/2026): fisso facoltativo + ingressi al mese compresi × prezzo per ingresso
        (per_nfc_cent) + veicoli in stock (almeno il minimo) × prezzo per veicolo."""
        if self.fasce_prezzo:
            from . import prezzi
            return (self.canone_cent or 0) + prezzi.fascia(self.fasce_prezzo, auto_stock)[1]
        auto = max(auto_stock or 0, self.auto_minime or 0)
        return (self.canone_cent or 0) + round(auto * (self.per_auto_cent or 0)) + (ingressi_mese or 0) * (self.per_nfc_cent or 0)


class Fattura(db.Model):
    """Fattura emessa a un cliente: il file (PDF o immagine) resta nella cartella dei dati del portale."""
    id = db.Column(db.Integer, primary_key=True)
    cliente_id = db.Column(db.Integer, db.ForeignKey("organizzazione.id"), nullable=False, index=True)
    pagamento_id = db.Column(db.Integer, db.ForeignKey("pagamento.id"))
    numero = db.Column(db.String(40), default="")
    data = db.Column(db.Date)
    importo_cent = db.Column(db.Integer)
    descrizione = db.Column(db.String(200), default="")
    file = db.Column(db.String(200), nullable=False)        # percorso relativo nella cartella fatture
    nome_file = db.Column(db.String(200), default="")
    caricata_at = db.Column(db.DateTime, default=adesso)
    caricata_da = db.Column(db.String(200), default="")

    cliente = db.relationship("Organizzazione")
    pagamento = db.relationship("Pagamento", backref="fatture")


class Pagamento(db.Model):
    """Rata o fattura di un cliente: registro manuale, predisposto per Stripe (stripe_id)."""
    METODI = ["Bonifico", "RID/SEPA", "Carta", "Stripe", "Altro"]
    id = db.Column(db.Integer, primary_key=True)
    cliente_id = db.Column(db.Integer, db.ForeignKey("organizzazione.id"), nullable=False, index=True)
    periodo = db.Column(db.String(7))            # "2026-12" per i canoni mensili
    descrizione = db.Column(db.String(200), default="")
    importo_cent = db.Column(db.Integer, nullable=False)
    scadenza = db.Column(db.Date, nullable=False)
    pagato_il = db.Column(db.Date)
    metodo = db.Column(db.String(20), default="")
    fattura = db.Column(db.String(40), default="")
    stripe_id = db.Column(db.String(80))
    note = db.Column(db.String(300), default="")
    creato_at = db.Column(db.DateTime, default=adesso)

    cliente = db.relationship("Organizzazione")

    @property
    def stato(self):
        if self.pagato_il:
            return "pagato"
        return "scaduto" if self.scadenza < adesso().date() else "da_pagare"


class NotaCliente(db.Model):
    """Storico del rapporto con il cliente: chiamate, richieste, cambi di piano (scritto dal gestore)."""
    TIPI = {"nota": "Nota", "chiamata": "Chiamata", "richiesta": "Richiesta del cliente", "piano": "Piano e prezzo",
            "problema": "Problema risolto"}
    id = db.Column(db.Integer, primary_key=True)
    cliente_id = db.Column(db.Integer, db.ForeignKey("organizzazione.id"), nullable=False, index=True)
    at = db.Column(db.DateTime, nullable=False, default=adesso)
    autore = db.Column(db.String(200), default="")
    tipo = db.Column(db.String(20), default="nota")
    testo = db.Column(db.Text, nullable=False)


class RichiestaAccesso(db.Model):
    """Il gestore chiede di entrare per assistenza; un amministratore del cliente approva (a tempo) o rifiuta."""
    id = db.Column(db.Integer, primary_key=True)
    cliente_id = db.Column(db.Integer, db.ForeignKey("organizzazione.id"), nullable=False, index=True)
    chiesta_at = db.Column(db.DateTime, nullable=False, default=adesso)
    chiesta_da = db.Column(db.String(200), default="")
    motivo = db.Column(db.String(500), default="")
    ore = db.Column(db.Integer, default=24)
    stato = db.Column(db.String(12), default="attesa")  # attesa · approvata · rifiutata · annullata
    decisa_at = db.Column(db.DateTime)
    decisa_da = db.Column(db.String(120), default="")
    scade_at = db.Column(db.DateTime)

    @property
    def aperta(self):
        return self.stato == "approvata" and self.scade_at is not None and self.scade_at > adesso()


class Prospect(db.Model):
    """Concessionaria da acquisire (dati inseriti a mano dal gestore), con la fase della trattativa."""
    # 14/12/2026, rifacimento fase 6: le richieste di demo arrivate dal modulo pubblico (auth.richiedi_demo)
    NOTA_DAL_SITO = "Richiesta dalla pagina di accesso"

    @property
    def dal_sito(self):
        return (self.note or "").startswith(self.NOTA_DAL_SITO)
    FASI = {"da_contattare": "Da contattare", "contattata": "Contattata", "demo": "Demo fatta",
            "offerta": "Offerta inviata", "vinta": "Cliente", "persa": "Chiusa"}
    # 09/12/2026, richiesta dell'utente: lo stato si cambia dalla riga e dalla scheda; "chiusa" = non più recuperabile
    APERTE = ("da_contattare", "contattata", "demo", "offerta")
    MOTIVI_CHIUSURA = {"prezzo": "Prezzo troppo alto", "concorrente": "Ha scelto un altro sistema",
                       "non_ora": "Non è il momento", "non_risponde": "Non risponde più",
                       "non_serve": "Non gli serve", "altro": "Altro"}
    PROBABILITA = {"da_contattare": 5, "contattata": 15, "demo": 35, "offerta": 60, "vinta": 100, "persa": 0}
    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(200), nullable=False)
    comune = db.Column(db.String(120), default="")
    provincia = db.Column(db.String(4), default="")
    marchi = db.Column(db.String(200), default="")
    auto_stimate = db.Column(db.Integer)
    sedi = db.Column(db.Integer)
    concorrente = db.Column(db.String(120), default="")   # cosa usano oggi (gestionale, carta, altro software)
    fase = db.Column(db.String(20), default="da_contattare")
    valore_cent = db.Column(db.Integer)                   # canone mensile stimato
    contatto = db.Column(db.String(200), default="")
    prossimo_passo = db.Column(db.String(200), default="")
    prossimo_il = db.Column(db.Date)
    note = db.Column(db.Text, default="")
    cliente_id = db.Column(db.Integer, db.ForeignKey("organizzazione.id"))
    creato_at = db.Column(db.DateTime, default=adesso)
    aggiornato_at = db.Column(db.DateTime, default=adesso)
    # 02/12/2026: scheda commerciale (pre-onboarding, demo, valore, proposta, onboarding)
    tipo_cliente = db.Column(db.String(20), default="concessionaria")
    sedi_nomi = db.Column(db.Text, default="")             # una sede o piazzale per riga
    movimentazioni_mese = db.Column(db.Integer)            # spostamenti con documento al mese
    ricerche_giorno = db.Column(db.Integer)                # volte al giorno che si cerca un'auto in piazzale
    partner_n = db.Column(db.Integer)                      # carrozzerie, officine, detailing con cui lavora
    persone_n = db.Column(db.Integer)                      # persone che spostano o preparano le auto
    problemi = db.Column(db.Text, default="")              # cosa li fa perdere tempo oggi (dalle loro parole)
    piano_id = db.Column(db.Integer, db.ForeignKey("piano.id"))
    demo_id = db.Column(db.Integer, db.ForeignKey("organizzazione.id"))
    onboarding = db.Column(db.Text)                        # JSON {passo: data}
    analisi = db.Column(db.Text)                           # 03/12/2026: JSON dei dati per gli argomenti della trattativa
    chiusa_motivo = db.Column(db.String(30))               # 09/12/2026: chiave di MOTIVI_CHIUSURA
    chiusa_nota = db.Column(db.String(300), default="")
    chiusa_at = db.Column(db.DateTime)


class Comunicazione(db.Model):
    """Avviso di Getvingo ai clienti, mostrato in cima al portale nel periodo indicato."""
    TIPI = {"novita": "Novità", "manutenzione": "Manutenzione", "importante": "Importante"}
    id = db.Column(db.Integer, primary_key=True)
    titolo = db.Column(db.String(120), nullable=False)
    testo = db.Column(db.String(600), default="")
    tipo = db.Column(db.String(20), default="novita")
    dal = db.Column(db.DateTime, nullable=False, default=adesso)
    al = db.Column(db.DateTime)
    solo_admin = db.Column(db.Boolean, default=False)
    clienti = db.Column(db.Text)   # JSON [id, …]; vuoto = tutti
    creato_at = db.Column(db.DateTime, default=adesso)
    creato_da = db.Column(db.String(200), default="")


class AzioneGestore(db.Model):
    """Registro di ogni modifica fatta dalla console (chi, quando, su quale cliente, cosa)."""
    id = db.Column(db.Integer, primary_key=True)
    at = db.Column(db.DateTime, nullable=False, default=adesso, index=True)
    gestore = db.Column(db.String(200), default="")
    cliente_id = db.Column(db.Integer, db.ForeignKey("organizzazione.id"))
    cosa = db.Column(db.String(300), nullable=False)

    cliente = db.relationship("Organizzazione")



class TrasferimentoDealer(db.Model):
    """27/12/2026: proposta di passare un veicolo a un altro dealer Getvingo. Il veicolo entra nel suo stock solo se
    accetta. Sta tra due aziende, quindi non ha il filtro automatico: si legge solo da servizi (…_trasferimento), che
    controlla sempre da quale lato si guarda."""
    __tablename__ = "trasferimento_dealer"
    STATI = {"attesa": "In attesa", "accettato": "Accettato", "rifiutato": "Rifiutato", "ritirato": "Ritirato"}
    id = db.Column(db.Integer, primary_key=True)
    da_org_id = db.Column(db.Integer, nullable=False, index=True)
    a_org_id = db.Column(db.Integer, nullable=False, index=True)
    da_nome = db.Column(db.String(200), nullable=False)
    a_nome = db.Column(db.String(200), nullable=False)
    veicolo_id = db.Column(db.Integer, nullable=False, index=True)   # del dealer che lo propone
    veicolo = db.Column(db.String(300), default="")                  # descrizione al momento della proposta
    marca = db.Column(db.String(60), default="")
    vin = db.Column(db.String(17), default="")
    stato = db.Column(db.String(12), nullable=False, default="attesa")
    creato_at = db.Column(db.DateTime, nullable=False, default=adesso)
    creato_da_id = db.Column(db.Integer, nullable=False)
    deciso_at = db.Column(db.DateTime)
    deciso_da = db.Column(db.String(200), default="")


class SessioneChiusa(db.Model):
    """Sessioni terminate con "Esci": una copia del cookie non riapre più l'accesso. Si tiene solo l'impronta."""
    __tablename__ = "sessione_chiusa"
    impronta = db.Column(db.String(64), primary_key=True)
    at = db.Column(db.DateTime, nullable=False, default=adesso, index=True)


class InvitoLink(PerOrganizzazione, db.Model):
    """22/12/2026, richiesta di Enrico: link d'invito creato dall'amministratore con il ruolo già scelto (e il partner,
    per i Partner lavorazioni). Chi lo riceve lo apre o lo incolla nella pagina di accesso, scrive nome, cognome ed
    email, sceglie la password ed entra: l'account nasce dentro l'azienda dell'invito, mai in un'altra. Vale una volta
    sola e scade dopo accessi.GIORNI_INVITO_LINK giorni; l'amministratore può annullarlo prima."""
    __tablename__ = "invito_link"
    id = db.Column(db.Integer, primary_key=True)
    codice = db.Column(db.String(64), unique=True, nullable=False, index=True)
    ruolo = db.Column(db.String(20), nullable=False)      # tipologia (chiave di funzioni: base o "t1"…)
    sede_id = db.Column(db.Integer, db.ForeignKey("sede.id"))  # solo Partner lavorazioni: il partner per cui lavora
    nota = db.Column(db.String(120), default="")          # per chi è, scritto dall'amministratore (facoltativo)
    creato_da = db.Column(db.String(200), default="")
    creato_at = db.Column(db.DateTime, nullable=False, default=adesso)
    scade_at = db.Column(db.DateTime, nullable=False)
    usato_at = db.Column(db.DateTime)
    utente_id = db.Column(db.Integer)                     # l'account nato dall'invito
    annullato_at = db.Column(db.DateTime)

    sede = db.relationship("Sede")
    organizzazione = db.relationship("Organizzazione")

    @property
    def valido(self):
        return self.usato_at is None and self.annullato_at is None and self.scade_at > adesso()

def assistenza_aperta(org):
    """Il gestore può entrare: consenso fisso del cliente oppure una richiesta approvata e non scaduta."""
    if org.assistenza_consentita or org.demo_valida or org.di_test:  # 03/12/2026: senza consenso solo demo e test
        return True
    return RichiestaAccesso.query.filter(RichiestaAccesso.cliente_id == org.id, RichiestaAccesso.stato == "approvata",
                                         RichiestaAccesso.scade_at > adesso()).first() is not None


@event.listens_for(Veicolo.lat, "set")
@event.listens_for(Veicolo.lon, "set")
def _posizione_nuova(v, nuovo, vecchio, _):
    """Posizione cambiata: l'indirizzo scritto di prima non vale più (si rilegge alla prossima pagina)."""
    if nuovo != vecchio:
        v.posizione_indirizzo = ""

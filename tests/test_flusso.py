"""Test dei flussi Getvingo: abbinamento, DDT, firme, fornitori, preparazione, annullamento."""
import io
import tempfile
import time
import unittest
from datetime import datetime, timedelta

from getvingo import archivio, auth, create_app, servizi
from getvingo.demo import _png_firma
from flask import appcontext_pushed, g

from getvingo.models import (Azienda, Azione, Danno, Ddt, DdtArchivio, Movimento, Organizzazione, Preparazione, Sede,
                            Sollecito, Tag, Utente, Veicolo, Vettore, adesso, db)
from getvingo.vin import normalizza, valido

VIN = "WVWZZZ1KZAW000123"
POS = {"lat": "45.0", "lon": "12.0"}  # posizione del telefono al tocco dell'adesivo: in Sede A (13/12/2026: lontano sarebbe «spostata senza DDT»)
# indirizzo completo trovato sulla mappa e dati fiscali validi (obbligatori per ogni società)
INDIRIZZO = {"indirizzo": "Via Roma 12", "cap": "31050", "comune": "Ponzano Veneto", "provincia": "TV",
             "stato": "Italia", "lat": "45.7089", "lon": "12.2101"}
FISCALI = {"piva": "01234567897", "codice_fiscale": "01234567897"}
FIRMA = _png_firma(1)

import re as _re
from flask.testing import FlaskClient

# 22/11/2026: partenza, presa in carico e arrivo vogliono la firma col dito. Il client dei test firma come farebbe
# il telefono (campo "firma") se la prova non la scrive già; senza_firma=True per provarne il rifiuto.
_SERVE_FIRMA = _re.compile(r"/(arrivo|presa-in-carico|sposta|partenza)$|^/ddt/multiplo$")


class ClientConFirma(FlaskClient):
    def open(self, *args, **kw):
        senza = kw.pop("senza_firma", False)
        url = args[0] if args and isinstance(args[0], str) else ""
        if kw.get("method") == "POST" and not senza and _SERVE_FIRMA.search(url.split("?")[0]):
            dati = kw.get("data")
            if dati is None:
                kw["data"] = {"firma": FIRMA}
            elif isinstance(dati, dict) and "firma" not in dati:
                kw["data"] = {**dati, "firma": FIRMA}
        # 13/12/2026: il telefono manda sempre la precisione del GPS (app.js); nei test una posizione esatta
        if kw.get("method") == "POST":
            for chiave in ("data", "json"):
                d = kw.get(chiave)
                if isinstance(d, dict) and "lat" in d and "acc" not in d:
                    kw[chiave] = {**d, "acc": "8"}
        return super().open(*args, **kw)


def usa_org_1(app):
    """Nei test i dati creati fuori da una richiesta appartengono all'organizzazione 1
    (nelle richieste vale quella dell'utente collegato)."""
    def imposta(sender, **kw):
        g.org_id = 1
    appcontext_pushed.connect(imposta, app, weak=False)


class Base(unittest.TestCase):
    def setUp(self):
        self.app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://",
                               "CSRF_ATTIVO": False, "SECRET_KEY": "test", "FOTO_DIR": tempfile.mkdtemp(),
                               "ARCHIVIO_DIR": tempfile.mkdtemp()})
        self.app.test_client_class = ClientConFirma
        usa_org_1(self.app)
        auth._falliti.clear()
        with self.app.app_context():
            db.create_all()
            db.session.add(Organizzazione(id=1, nome="Test S.r.l."))
            db.session.add(Azienda(ragione_sociale="Test S.r.l.", indirizzo="Via Test 1", piva="123",
                                   firma=FIRMA))
            carr = Sede(nome="Carrozzeria B", tipo="carrozzeria", lat=45.1, lon=12.1, firma=FIRMA)
            db.session.add_all([
                Tag(codice="ABCD2345"), Sede(nome="Sede A", tipo="propria", lat=45.0, lon=12.0), carr,
                Sede(nome="Cliente C", tipo="cliente", lat=45.3, lon=12.3),
                Sede(nome="Officina D", tipo="officina", lat=45.4, lon=12.4),
                Vettore(nome="Vettore X", firma=FIRMA),  # timbro e sigla del legale rappresentante
            ])
            db.session.flush()
            for nome, ruolo, sede in [("admin", "admin", None), ("ufficio", "backoffice", None),
                                      ("autista", "consegne", None), ("carr", "fornitore", carr)]:
                u = Utente(nome=nome.capitalize(), email=f"{nome}@t.it", ruolo=ruolo, sede=sede)
                u.imposta_password("pw")
                db.session.add(u)
            db.session.commit()
        self.c = self.app.test_client()
        self.entra("admin")

    def entra(self, chi):
        self.c.post("/logout")
        self.c.post("/login", data={"email": f"{chi}@t.it", "password": "pw"})
        if f"{chi}@t.it" in (self.app.config.get("GESTORI") or ""):
            # 02/12/2026: il gestore atterra sulla console; per lavorare da concessionaria apre la sua vista
            self.c.post("/piattaforma/1/entra")

    def _id(self, modello, **filtro):
        with self.app.app_context():
            return modello.query.filter_by(**filtro).first().id

    def abbina(self):
        r = self.c.post("/abbina/ABCD2345", data={
            "vin": "wvwzzz1kzaw000123", "marca": "Volkswagen", "modello": "Golf", "colore": "Bianco", "condizione": "nuovo",
            "versione": "1.5 eTSI Life", "anno": "2024", "alimentazione": "Benzina",
            "sede_id": self._id(Sede, nome="Sede A"), "lat": "45.0", "lon": "12.0"})
        self.assertEqual(r.status_code, 302)
        return self._id(Veicolo, vin=VIN)

    def dati(self, sede, causale="Conto riparazione", lavorazione="Carrozzeria", **extra):
        d = {"a_sede_id": self._id(Sede, nome=sede), "causale": causale,
             "vettore_id": self._id(Vettore, nome="Vettore X"), "conducente": "Mario Rossi",
             "lavorazione": lavorazione, "lavorazione_note": "paraurti", "firma": FIRMA,
             "mezzo": "Su strada (guidata)", "assegnato_id": str(self._id(Utente, email="autista@t.it"))}
        d.update(extra)
        return d

    def arrivo(self, ddt_id, **data):
        """Conferma l'arrivo dal punto della destinazione (il telefono è dentro l'area)."""
        with self.app.app_context():
            dest = db.session.get(Ddt, ddt_id).movimento.a_sede
            data = {"lat": str(dest.lat), "lon": str(dest.lon), **data}
        return self.c.post(f"/ddt/{ddt_id}/arrivo", data=data)

    def fine_lavori(self, ddt_id, data=None, **kw):
        """Il fornitore conferma la fine dei lavori dal posto (il telefono manda la posizione del fornitore);
        il rientro, se preparato, è assegnato all'autista della concessionaria."""
        with self.app.app_context():
            sede = db.session.get(Ddt, ddt_id).movimento.sede_arrivo_effettiva
            dove = {"lat": str(sede.lat), "lon": str(sede.lon)}
        dove["chi_riporta"] = str(self._id(Utente, email="autista@t.it"))
        return self.c.post(f"/ddt/{ddt_id}/lavorazione-completata", data={**dove, **(data or {})}, **kw)

    def presa(self, ddt_id, data=None, **kw):
        """Presa in carico vicino all'auto (il telefono manda la posizione del punto di partenza)."""
        with self.app.app_context():
            da = db.session.get(Ddt, ddt_id).movimento.da_sede
            dove = {"lat": str(da.lat), "lon": str(da.lon)}
        return self.c.post(f"/ddt/{ddt_id}/presa-in-carico", data={**dove, **(data or {})}, **kw)

    def parti(self, vid, sede, **kw):
        return self.c.post(f"/veicolo/{vid}/partenza", data=self.dati(sede, **kw))

    def ddt(self, **filtro):
        with self.app.app_context():
            return Ddt.query.filter_by(**filtro).order_by(Ddt.id.desc()).first().id

    def mov(self, ddt_id):
        return db.session.get(Ddt, ddt_id).movimento

    def avanza(self, prep_id, codice="ABCD2345"):
        """Un passo della preparazione: tocco dell'adesivo, poi "fatto" nella schermata del tocco."""
        with self.app.app_context():
            vid = db.session.get(Preparazione, prep_id).veicolo_id
        self.c.post(f"/t/{codice}", data=POS)
        return self.c.post(f"/veicolo/{vid}/tocco/passo")


class TestVinEAbbinamento(Base):
    def test_vin(self):
        self.assertEqual(normalizza(" wvw-zzz1kzaw00O123 "), VIN)
        self.assertTrue(valido(VIN))
        self.assertFalse(valido("WVWZZZ1KZAW00012"))

    def test_tap_tag_libero_porta_ad_abbinamento(self):
        self.assertIn("/abbina/ABCD2345", self.c.post("/t/abcd2345", data=POS).headers["Location"])

    def test_posizione_chiesta_solo_al_tocco(self):
        """Il GPS si chiede al tocco; l'abbinamento che segue usa quella posizione senza richiederla."""
        from getvingo.models import Evento
        self.c.post("/t/ABCD2345", data={"lat": "45.5", "lon": "12.5"})
        r = self.c.post("/abbina/ABCD2345", data={
            "vin": VIN, "marca": "Volkswagen", "modello": "Golf", "colore": "Bianco", "condizione": "nuovo",
            "versione": "1.5 eTSI Life", "anno": "2024", "alimentazione": "Benzina", "sede_id": self._id(Sede, nome="Sede A")})
        self.assertEqual(r.status_code, 302)
        with self.app.app_context():
            e = Evento.query.filter_by(tipo="abbinamento").one()
            self.assertEqual((e.lat, e.lon), (45.5, 12.5))
        # un nuovo tocco senza posizione non usa quella vecchia: si ferma a chiedere il GPS
        r = self.c.post("/t/ABCD2345", data={})
        self.assertEqual(r.status_code, 200)
        # le pagine del portale non chiedono più la posizione
        self.assertNotIn("blocco-gps", self.c.get("/").get_data(as_text=True))

    def test_posizione_del_tocco_scade(self):
        from getvingo import routes
        self.c.post("/t/ABCD2345", data=POS)
        with self.c.session_transaction() as s:
            s["posizione_tocco"]["at"] -= routes.VALIDITA_TOCCO_S + 1
        self.c.post("/abbina/ABCD2345", data={
            "vin": VIN, "marca": "Volkswagen", "modello": "Golf", "colore": "Bianco", "condizione": "nuovo",
            "versione": "1.5 eTSI Life", "anno": "2024", "alimentazione": "Benzina", "sede_id": self._id(Sede, nome="Sede A")})
        from getvingo.models import Evento
        with self.app.app_context():
            self.assertIsNone(Evento.query.filter_by(tipo="abbinamento").one().lat)

    def test_vin_non_valido_rifiutato(self):
        self.assertEqual(self.c.post("/abbina/ABCD2345", data={"vin": "CORTO", "sede_id": 1}).status_code, 200)
        with self.app.app_context():
            self.assertEqual(Veicolo.query.count(), 0)

    def test_import_csv_e_precompilazione(self):
        csv = f"vin;marca;modello;colore\n{VIN};Volkswagen;Golf;Nero\nERRATO;X;Y;Z\n".encode()
        self.c.post("/admin/import", data={"file": (io.BytesIO(csv), "stock.csv")},
                    content_type="multipart/form-data")
        self.assertEqual(self.c.get(f"/api/veicolo?vin={VIN}").json["modello"], "Golf")
        self.abbina()
        with self.app.app_context():
            self.assertEqual(Veicolo.query.count(), 1)


class TestPartenzaEArrivo(Base):
    def test_serve_la_firma_del_conducente(self):
        vid = self.abbina()
        self.parti(vid, "Sede A", firma="")
        self.parti(vid, "Carrozzeria B", firma="data:image/png;base64,bm9uLXBuZw==")
        with self.app.app_context():
            self.assertEqual(Ddt.query.count(), 0)

    def test_firme_automatiche_e_pdf(self):
        vid = self.abbina()
        r = self.parti(vid, "Carrozzeria B")
        d = self.ddt()
        self.assertIn(f"/ddt/{d}", r.headers["Location"])
        with self.app.app_context():
            documento = db.session.get(Ddt, d)
            self.assertEqual(documento.firma_mittente, FIRMA)
            self.assertEqual(documento.movimento.firma_conducente, FIRMA)
            self.assertEqual(documento.creato_da.email, "admin@t.it")
        self.assertTrue(self.c.get(f"/ddt/{d}.pdf").data.startswith(b"%PDF"))

    def test_arrivo_si_chiude_entro_200_metri(self):
        vid = self.abbina()
        self.entra("autista")
        self.parti(vid, "Carrozzeria B")
        d = self.ddt()
        self.c.post(f"/ddt/{d}/arrivo")  # senza posizione del telefono non si chiude
        self.c.post(f"/ddt/{d}/arrivo", data={"lat": "45.1030", "lon": "12.1"})  # ~330 m: fuori dall'area
        with self.app.app_context():
            self.assertEqual(self.mov(d).stato, "aperto")
        # chiunque sia dentro l'area chiude, anche l'autista presso un fornitore esterno
        self.c.post(f"/ddt/{d}/arrivo", data={"lat": "45.1015", "lon": "12.1", "note": "ok"})  # ~170 m
        with self.app.app_context():
            m = self.mov(d)
            self.assertEqual((m.stato, m.veicolo.sede.nome), ("chiuso", "Carrozzeria B"))
            self.assertEqual((m.veicolo.lat, m.veicolo.lon), (45.1015, 12.1))
            self.assertEqual(m.firma_destinatario, FIRMA)
            self.assertFalse(m.arrivo_per_conto)

    def test_arrivo_solo_nel_raggio_anche_per_admin(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        d = self.ddt()
        r = self.c.post(f"/ddt/{d}/arrivo", data={"lat": "45.2", "lon": "12.2"})  # admin in ufficio, lontano
        with self.app.app_context():
            self.assertEqual(self.mov(d).stato, "aperto")
        self.c.post(f"/ddt/{d}/arrivo", data={"lat": "45.1", "lon": "12.1"})  # sul posto
        with self.app.app_context():
            self.assertEqual(self.mov(d).stato, "chiuso")

    def test_il_fornitore_destinatario_conferma_da_ovunque(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        d = self.ddt()
        self.entra("carr")
        self.c.post(f"/ddt/{d}/arrivo")  # senza posizione del telefono: no, ogni passo la registra
        with self.app.app_context():
            self.assertEqual(self.mov(d).stato, "aperto")
        self.c.post(f"/ddt/{d}/arrivo", data={"lat": "45.66", "lon": "12.24"})  # da lontano sì
        with self.app.app_context():
            m = self.mov(d)
            self.assertEqual(m.stato, "chiuso")
            self.assertEqual((m.arrivo_lat, m.veicolo.lat), (45.66, 45.1))  # l'auto prende le coordinate della destinazione

    def test_arrivo_solo_nella_destinazione_del_ddt(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        d = self.ddt()
        self.c.post(f"/ddt/{d}/arrivo", data={"arrivo_sede_id": self._id(Sede, nome="Sede A")})
        with self.app.app_context():
            self.assertEqual(self.mov(d).stato, "aperto")

    def test_nota_nel_luogo_del_ddt(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        d = self.ddt()
        self.arrivo(d, note="graffio sul cofano")
        with self.app.app_context():
            self.assertEqual(self.mov(d).note_arrivo, "graffio sul cofano")

    def test_consegna_cliente_libera_adesivo(self):
        vid = self.abbina()
        self.parti(vid, "Cliente C", causale="Consegna a cliente")  # senza targa non parte verso il cliente
        with self.app.app_context():
            self.assertEqual(Ddt.query.count(), 0)
        self.c.post(f"/veicolo/{vid}/dati", data={"targa": "GH123AB"})
        self.parti(vid, "Cliente C", causale="Consegna a cliente")
        self.arrivo(self.ddt())
        with self.app.app_context():
            self.assertEqual(db.session.get(Veicolo, vid).stato, "consegnato")
            self.assertIsNone(Tag.query.filter_by(codice="ABCD2345").one().veicolo_id)
        # 09/12/2026: abbinamento definitivo, l'adesivo liberato non va su un altro telaio
        r = self.c.post("/abbina/ABCD2345", data={
            "vin": "WVWZZZ1KZAW000999", "marca": "Volkswagen", "modello": "Golf", "colore": "Bianco",
            "condizione": "nuovo", "versione": "1.5 eTSI Life", "anno": "2024", "alimentazione": "Benzina",
            "sede_id": self._id(Sede, nome="Sede A")})
        self.assertEqual(r.status_code, 200)
        self.assertIn("definitivo", r.get_data(as_text=True))
        with self.app.app_context():
            self.assertIsNone(Veicolo.query.filter_by(vin="WVWZZZ1KZAW000999").first())


class TestSpostamentoColTocco(Base):
    """Tocco NFC -> "Inizia spostamento" -> solo la destinazione; lavorazione entro la chiusura."""
    def profilo(self, chi="autista"):
        self.entra(chi)
        self.c.post("/profilo-guida", data={"vettore_id": self._id(Vettore, nome="Vettore X"),
                                            "mezzo": "Bisarca", "firma": FIRMA})

    def test_tocco_mostra_dati_e_azioni(self):
        vid = self.abbina()
        self.entra("autista")
        r = self.c.post("/t/ABCD2345", data=POS)
        self.assertIn(f"/veicolo/{vid}/tocco", r.headers["Location"])
        pagina = self.c.get(f"/veicolo/{vid}/tocco").get_data(as_text=True)
        self.assertIn("Dove la porti?", pagina)  # dal 12/11/2026 le destinazioni stanno già qui
        self.assertIn('class="auto-breve', pagina)  # carta compatta dell'auto subito in alto

    def test_tocco_anteprima_dati_preparazione_e_danno(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        self.arrivo(self.ddt())
        self.entra("carr")
        self.fine_lavori(self.ddt(), data={"rientro": "1"})
        self.entra("autista")
        self.presa(self.ddt(), data={"conducente": "Mario", "firma": FIRMA,
                                                                 "mezzo": "Bisarca"})
        self.arrivo(self.ddt())  # rientro in Sede A: parte da sola la preparazione
        with self.app.app_context():
            prep = Preparazione.query.one()
            prep.completata_at = prep.creata_at  # simula: già pronta e consegnabile in futuro
            db.session.get(Veicolo, vid).versione = "1.5 eTSI Life"
            db.session.commit()
        self.c.post("/t/ABCD2345", data=POS)
        pagina = self.c.get(f"/veicolo/{vid}/tocco").get_data(as_text=True)
        for testo in ('class="auto-breve', "Segnala un danno", "Volkswagen Golf", "AW000123", "Sede A"):
            self.assertIn(testo, pagina)
        self.assertNotIn("Metti in preparazione", pagina)  # già pronta

    def test_tocco_metti_in_preparazione_senza_ddt(self):
        vid = self.abbina()
        self.entra("autista")
        pagina = self.c.get(f"/veicolo/{vid}/tocco").get_data(as_text=True)
        self.assertIn("Metti in preparazione", pagina)
        self.assertIn("Segnala un danno", pagina)  # dal 12/11/2026 sera: sul posto solo preparazione e danno
        self.c.post(f"/veicolo/{vid}/preparazione")
        with self.app.app_context():
            self.assertEqual((db.session.get(Veicolo, vid).fase, Ddt.query.count()), ("preparazione", 0))

    def test_senza_profilo_si_chiede_una_volta(self):
        vid = self.abbina()
        self.entra("autista")
        self.assertIn("/profilo-guida", self.c.get(f"/veicolo/{vid}/sposta").headers["Location"])
        self.profilo()
        pagina = self.c.get(f"/veicolo/{vid}/sposta").get_data(as_text=True)
        self.assertIn("Dove la porti?", pagina)
        self.assertIn("Carrozzeria B", pagina)

    def test_partenza_con_un_tocco_e_lavorazione_prima_della_chiusura(self):
        vid = self.abbina()
        self.profilo()
        r = self.c.post(f"/veicolo/{vid}/sposta", data={"a_sede_id": self._id(Sede, nome="Carrozzeria B")})
        self.assertIn("/ddt/", r.headers["Location"])
        d = self.ddt()
        with self.app.app_context():
            m = self.mov(d)
            self.assertEqual((m.stato, m.causale, m.conducente, m.vettore.nome, m.mezzo),
                             ("aperto", "Invio lavorazione", "Autista", "Vettore X", "Bisarca"))
            self.assertEqual((m.firma_conducente, m.firma_salvata, m.lavorazione), (FIRMA, False, ""))  # 22/11/2026: firma col dito
            self.assertEqual((m.partenza_lat, m.partenza_lon), (45.0, 12.0))  # posizione del tocco
        self.assertTrue(self.c.get(f"/ddt/{d}.pdf").data.startswith(b"%PDF"))
        # senza lavorazione il DDT non si chiude, nemmeno sul posto
        self.arrivo(d)
        with self.app.app_context():
            self.assertEqual(self.mov(d).stato, "aperto")
        self.c.post(f"/ddt/{d}/lavorazione", data={"lavorazione": "Carrozzeria", "lavorazione_note": ""})
        with self.app.app_context():
            self.assertEqual(self.mov(d).lavorazione, "")  # servono i dettagli
        self.c.post(f"/ddt/{d}/lavorazione", data={"lavorazione": "Carrozzeria", "lavorazione_note": "paraurti"})
        self.arrivo(d)
        with self.app.app_context():
            m = self.mov(d)
            self.assertEqual((m.stato, m.lavorazione, m.lavorazione_note), ("chiuso", "Carrozzeria", "paraurti"))
            self.assertEqual(m.ddt.revisioni[0].modifiche[0]["campo"], "Lavorazione")

    def test_tra_sedi_proprie_nessuna_lavorazione(self):
        vid = self.abbina()
        with self.app.app_context():
            db.session.add(Sede(nome="Sede E", tipo="propria", lat=45.5, lon=12.5))
            db.session.commit()
        self.profilo()
        self.c.post(f"/veicolo/{vid}/sposta", data={"a_sede_id": self._id(Sede, nome="Sede E")})
        d = self.ddt()
        with self.app.app_context():
            self.assertEqual((self.mov(d).causale, self.mov(d).lavorazione),
                             ("Trasferimento interno", Movimento.NESSUNA))
        self.arrivo(d)
        with self.app.app_context():
            self.assertEqual(self.mov(d).stato, "chiuso")

    def test_destinazione_scritta_a_mano_con_indirizzo_sulla_mappa(self):
        vid = self.abbina()
        self.profilo()
        # senza indirizzo trovato sulla mappa e senza dati fiscali non si parte
        self.c.post(f"/veicolo/{vid}/sposta", data={"nuova_destinazione": "Garage Verdi", "tipo": "officina"})
        with self.app.app_context():
            self.assertIsNone(Sede.query.filter_by(nome="Garage Verdi").first())
        self.c.post(f"/veicolo/{vid}/sposta", data={"nuova_destinazione": "  Garage   Verdi ", "tipo": "officina",
                                                    **INDIRIZZO, **FISCALI})
        d = self.ddt()
        with self.app.app_context():
            m = self.mov(d)
            self.assertEqual((m.a_sede.nome, m.a_sede.tipo, m.a_sede.lat, m.causale),
                             ("Garage Verdi", "officina", 45.7089, "Invio lavorazione"))
            self.assertEqual(m.a_sede.indirizzo_completo, "Via Roma 12, 31050 Ponzano Veneto (TV), Italia")
            self.assertEqual(m.ddt.dati_fissi["destinatario"][1], "Via Roma 12, 31050 Ponzano Veneto (TV), Italia")
        self.c.post(f"/ddt/{d}/lavorazione", data={"lavorazione": "Revisione", "lavorazione_note": "annuale"})
        self.c.post(f"/ddt/{d}/arrivo", data={"lat": "45.7089", "lon": "12.2101"})
        with self.app.app_context():
            self.assertEqual(self.mov(d).stato, "chiuso")
        # stesso nome scritto di nuovo: si riusa il luogo, niente doppioni
        with self.app.app_context():
            self.assertEqual(servizi.destinazione_scritta("garage verdi").id, self.mov(d).a_sede_id)
        self.c.post(f"/veicolo/{vid}/sposta", data={"nuova_destinazione": "ab"})  # troppo corto
        with self.app.app_context():
            self.assertEqual(Ddt.query.count(), 1)

    def test_tocco_su_auto_in_preparazione_un_tocco_un_passo(self):
        vid = self.abbina()
        self.c.post(f"/veicolo/{vid}/preparazione")
        self.entra("autista")
        fasi = lambda: [f.nome for f in Preparazione.query.one().fasi_fatte]
        # senza tocco non si aggiorna nulla: la schermata chiede di toccare l'adesivo
        self.c.post(f"/veicolo/{vid}/tocco/passo")
        with self.app.app_context():
            self.assertEqual(fasi(), [])
        self.assertIn("Tocca l'adesivo NFC per la prossima attività", self.c.get(f"/veicolo/{vid}/tocco").get_data(as_text=True))
        self.assertIn(f"/veicolo/{vid}/tocco", self.c.post("/t/ABCD2345", data=POS).headers["Location"])
        pagina = self.c.get(f"/veicolo/{vid}/tocco").get_data(as_text=True)
        self.assertIn("Controllo rientro fatto", pagina)
        self.assertIn("data-anello", pagina)
        r = self.c.post(f"/veicolo/{vid}/tocco/passo")  # subito dopo il tocco: il passo si chiude
        self.assertIn("fatto=0&da=0", r.headers["Location"])
        self.assertIn("confermato col tocco", self.c.get(r.headers["Location"]).get_data(as_text=True))
        self.c.post(f"/veicolo/{vid}/tocco/passo")  # stesso tocco: il passo dopo non si chiude
        with self.app.app_context():
            self.assertEqual(fasi(), ["Controllo rientro"])
        self.c.post("/t/ABCD2345", data=POS)  # nuovo tocco, nuovo passo
        self.c.post(f"/veicolo/{vid}/tocco/passo")
        with self.app.app_context():
            self.assertEqual(fasi(), ["Controllo rientro", "Preparazione"])

    def test_rientro_dal_fornitore_entro_200_metri(self):
        """Dal fornitore il rientro lo crea il suo account da ovunque; la concessionaria solo sul posto
        (entro 200 m), anche se la lavorazione non è ancora segnata come finita."""
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        self.arrivo(self.ddt())
        self.profilo()  # autista della concessionaria
        sede_a = self._id(Sede, nome="Sede A")
        # lontano dalla carrozzeria (45.1, 12.1): né il modulo completo né "Inizia spostamento"
        self.parti(vid, "Sede A", causale="Reso lavorazione", lavorazione="Nessuna (solo trasferimento)",
                   lat="45.66", lon="12.24")
        self.c.post("/t/ABCD2345", data=POS)
        self.assertIn("Sei a", self.c.post(f"/veicolo/{vid}/sposta", data={"a_sede_id": sede_a},
                                           follow_redirects=True).get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(Ddt.query.count(), 1)
        # senza posizione del telefono neppure
        with self.c.session_transaction() as sessione:
            sessione.pop("posizione_tocco", None)
        self.c.post(f"/veicolo/{vid}/sposta", data={"a_sede_id": sede_a})
        with self.app.app_context():
            self.assertEqual(Ddt.query.count(), 1)
        # tocco sul posto (circa 50 m): si parte, mittente il fornitore
        self.c.post("/t/ABCD2345", data={"lat": "45.1004", "lon": "12.1"})
        pagina = self.c.get(f"/veicolo/{vid}/sposta").get_data(as_text=True)
        self.assertIn("Partenza · non modificabile", pagina)
        self.c.post(f"/veicolo/{vid}/sposta", data={"a_sede_id": sede_a})
        with self.app.app_context():
            m = self.mov(self.ddt())
            self.assertEqual((m.da_sede.nome, m.causale, m.stato), ("Carrozzeria B", "Reso lavorazione", "aperto"))
            self.assertEqual(servizi.mittente(m)[0], "Carrozzeria B")  # il mittente resta il fornitore

    def test_rientro_da_ritirare_si_predispone_dall_ufficio(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        self.arrivo(self.ddt())
        andata = self.ddt()
        self.entra("autista")  # lontano dal fornitore, senza tocco
        rientro = {**self.dati("Sede A", causale="Reso lavorazione", lavorazione="Nessuna (solo trasferimento)"),
                   "azione": "predisponi", "ore_ritiro": "24"}
        self.c.post(f"/veicolo/{vid}/partenza", data=rientro)  # lavori non ancora conclusi: no
        with self.app.app_context():
            self.assertEqual(Ddt.query.count(), 1)
        self.entra("carr")
        self.fine_lavori(andata)  # senza preparare il rientro
        self.entra("autista")
        self.c.post(f"/veicolo/{vid}/partenza", data={**rientro, "assegnato_id": ""})  # senza incaricato: no
        with self.app.app_context():
            self.assertEqual(Ddt.query.count(), 1)
        self.c.post(f"/veicolo/{vid}/partenza", data=rientro)
        with self.app.app_context():
            m = self.mov(self.ddt())
            self.assertEqual((m.da_sede.nome, m.a_sede.nome, m.stato), ("Carrozzeria B", "Sede A", "predisposto"))

    def test_rientro_lo_crea_il_fornitore_da_ovunque(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        self.arrivo(self.ddt())
        self.profilo("carr")
        self.c.post(f"/veicolo/{vid}/sposta", data={"a_sede_id": self._id(Sede, nome="Sede A"),
                                                     "lat": "45.66", "lon": "12.24"})
        with self.app.app_context():
            self.assertEqual(self.mov(self.ddt()).da_sede.nome, "Carrozzeria B")
            self.assertEqual(Ddt.query.count(), 2)

    def test_anteprima_e_tocchi_del_viaggio(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        d = self.ddt()
        pagina = self.c.get(f"/ddt/{d}/anteprima").get_data(as_text=True)
        self.assertIn("Scarica PDF", pagina)
        self.assertIn('data-pdf="/ddt/', pagina)  # 16/11/2026: l'anteprima mostra il PDF vero
        self.c.post("/t/ABCD2345", data=POS)  # tocco durante il viaggio
        self.arrivo(d)
        with self.app.app_context():
            nomi = [t["nome"] for t in servizi.tocchi_viaggio(self.mov(d))]
        self.assertEqual(nomi, ["Partenza", "Tocco dell'adesivo", "Arrivo"])
        # il documento è essenziale: i tempi del viaggio stanno nella pagina del DDT, non nell'anteprima
        self.assertNotIn("Viaggio durato", self.c.get(f"/ddt/{d}/anteprima").get_data(as_text=True))
        pagina = self.c.get(f"/ddt/{d}").get_data(as_text=True)
        self.assertIn("Viaggio durato", pagina)
        self.assertNotIn("data-in-viaggio", pagina)

    def test_ddt_si_scarica(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        r = self.c.get(f"/ddt/{self.ddt()}.pdf?scarica=1")
        self.assertTrue(r.headers["Content-Disposition"].startswith("attachment"))
        self.assertIn("data-condividi-pdf", self.c.get(f"/arrivo/{self.ddt()}").get_data(as_text=True))


class TestPredisposto(Base):
    def test_ufficio_predispone_autista_prende_in_carico(self):
        vid = self.abbina()
        self.entra("ufficio")
        self.parti(vid, "Carrozzeria B", azione="predisponi", conducente="", firma="", ore_ritiro="8")
        d = self.ddt()
        with self.app.app_context():
            m = self.mov(d)
            self.assertEqual((m.stato, m.partenza_at), ("predisposto", None))
            self.assertEqual(m.veicolo.stato, "in_sede")

        self.entra("autista")
        self.presa(d, data={"conducente": "Luca", "firma": ""})
        with self.app.app_context():
            self.assertEqual(self.mov(d).stato, "predisposto")  # senza firma non parte
        self.presa(d, data={"conducente": "Luca", "firma": FIRMA})
        with self.app.app_context():
            m = self.mov(d)
            # il conducente è la persona incaricata del ritiro
            self.assertEqual((m.stato, m.conducente, m.veicolo.stato), ("aperto", m.assegnato_a.nome, "in_viaggio"))
            self.assertEqual(m.partenza_utente.email, "autista@t.it")
            self.assertEqual(db.session.get(Ddt, d).creato_da.email, "ufficio@t.it")

    def test_ritiro_in_ritardo_si_prende_lo_stesso(self):
        # 22/11/2026: il ritiro non scade più; oltre l'orario è "in ritardo" ma si prende in carico
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B", azione="predisponi")
        d = self.ddt()
        with self.app.app_context():
            # 10 giorni: il ritiro scade in orario d'ufficio, di sabato anche a inizio della settimana dopo
            self.mov(d).ritiro_entro_at -= timedelta(days=10)
            db.session.commit()
            self.assertTrue(self.mov(d).oltre_orario)
            self.assertFalse(self.mov(d).scaduto)
        self.entra("autista")
        self.presa(d, data={"conducente": "Luca", "firma": FIRMA})
        with self.app.app_context():
            self.assertEqual(self.mov(d).stato, "aperto")


class TestLavorazioniEPreparazione(Base):
    def arriva_in_carrozzeria(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        andata = self.ddt()
        self.entra("carr")
        self.arrivo(andata)
        return vid, andata

    def test_ciclo_fornitore_rientro_preparazione_consegna(self):
        vid, andata = self.arriva_in_carrozzeria()
        with self.app.app_context():
            self.assertEqual(self.mov(andata).giorni_lavorazione, 0)
            # compare solo il fornitore che ha auto: l'officina vuota no
            self.assertEqual([s.nome for s, _ in servizi.presso_fornitori()], ["Carrozzeria B"])
            v = db.session.get(Veicolo, vid)
            self.assertEqual(v.fase, "lavorazione")
            # lo stesso stato visto dal fornitore è "in sede da voi"
            self.assertEqual(v.stato_per(Utente.query.filter_by(email="carr@t.it").one())[0], "in_sede")

        # la concessionaria non può emettere la bolla di rientro: il mittente è la carrozzeria
        self.entra("autista")
        self.parti(vid, "Sede A", causale="Rientro da lavorazione", lavorazione="Nessuna (solo trasferimento)")
        with self.app.app_context():
            self.assertEqual(Ddt.query.count(), 1)

        # la carrozzeria completa e prepara il DDT di rientro (mittente = carrozzeria)
        self.entra("carr")
        self.fine_lavori(andata, data={"note": "fatto", "rientro": "1"})
        with self.app.app_context():
            v = db.session.get(Veicolo, vid)
            self.assertEqual(v.fase, "da_ritirare")
            rientro = v.movimento_predisposto
            self.assertEqual((rientro.a_sede.nome, rientro.ddt.creato_da.email), ("Sede A", "carr@t.it"))
            self.assertEqual(servizi.mittente(rientro)[0], "Carrozzeria B")
            rientro_id = rientro.ddt.id

        # l'autista ritira: tocca, firma, parte; all'arrivo il DDT si chiude e l'auto va in preparazione
        self.entra("autista")
        self.presa(rientro_id, data={"conducente": "Mario", "firma": FIRMA})  # manca la modalità
        with self.app.app_context():
            self.assertEqual(self.mov(rientro_id).stato, "predisposto")
        self.presa(rientro_id, data={"conducente": "Mario", "firma": FIRMA,
                                                                 "mezzo": "Carro attrezzi"})
        self.assertIn(f"/arrivo/{rientro_id}", self.c.post("/t/ABCD2345", data=POS).headers["Location"])
        r = self.arrivo(rientro_id)
        self.assertIn("/preparazione", r.headers["Location"])
        with self.app.app_context():
            self.assertEqual(servizi.presso_fornitori(), [])
            self.assertEqual(db.session.get(Veicolo, vid).fase, "preparazione")
            prep_id = Preparazione.query.one().id
        for _ in Preparazione.FASI:
            self.avanza(prep_id)
        with self.app.app_context():
            prep = db.session.get(Preparazione, prep_id)
            self.assertEqual((prep.avanzamento, prep.veicolo.fase), (100, "pronta"))
            tappe = [t["nome"] for t in prep.tappe]
            self.assertEqual(tappe, ["Rientro"] + Preparazione.FASI)
            self.assertEqual(prep.tappe[0]["giorni_fa"], 0)
            r = prep.riepilogo
            self.assertEqual((r["esterni"], r["fornitore"], r["interni"]), (0, "Carrozzeria B", 0))
            self.assertIsNotNone(r["completata_at"])
            nomi = [t[0] for t in prep.tempi]
            self.assertEqual(nomi[:3], ["Lavorazione · Carrozzeria B", "Attesa ritiro", "Viaggio di rientro"])
            self.assertTrue(all(t[3] is not None for t in prep.tempi))
        pagina = self.c.get(f"/veicolo/{vid}").get_data(as_text=True)
        self.assertIn("Lavorazione esterna", pagina)
        self.assertIn("Completata il", pagina)

        self.c.post(f"/veicolo/{vid}/consegna", data={"lat": "45.0", "lon": "12.0"})  # senza sede di consegna non si consegna
        with self.app.app_context():
            self.assertEqual(db.session.get(Veicolo, vid).fase, "pronta")
        self.c.post(f"/veicolo/{vid}/consegna/sede", data={"sede_id": self._id(Sede, nome="Sede A")})
        self.c.post(f"/veicolo/{vid}/dati", data={"targa": "GH123AB"})  # senza targa non si consegna
        self.c.post(f"/veicolo/{vid}/consegna", data={"lat": "45.0", "lon": "12.0"})
        with self.app.app_context():
            v = db.session.get(Veicolo, vid)
            self.assertEqual((v.fase, v.tag), ("consegnato", None))
            self.assertIsNotNone(v.consegnato_at)
        self.assertIn("Volkswagen Golf", self.c.get("/preparazione?vista=consegnate").get_data(as_text=True))
        self.assertNotIn("Volkswagen Golf", self.c.get("/preparazione?vista=pronte").get_data(as_text=True))

    def test_solo_il_fornitore_completa_la_lavorazione(self):
        _, andata = self.arriva_in_carrozzeria()
        self.entra("autista")
        self.fine_lavori(andata)
        with self.app.app_context():
            self.assertIsNone(self.mov(andata).lavorazione_completata_at)

    def test_filtro_tipo_lavorazione(self):
        self.arriva_in_carrozzeria()
        self.entra("ufficio")
        self.assertIn("Volkswagen Golf", self.c.get("/lavorazioni?lavorazione=Carrozzeria").get_data(as_text=True))
        self.assertNotIn("Volkswagen Golf", self.c.get("/lavorazioni?lavorazione=Revisione").get_data(as_text=True))

    def test_tap_in_viaggio_mostra_solo_arrivo(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        d = self.ddt()
        self.entra("autista")
        r = self.c.post("/t/ABCD2345", data=POS)
        self.assertIn(f"/arrivo/{d}", r.headers["Location"])
        pagina = self.c.get(f"/arrivo/{d}").get_data(as_text=True)
        self.assertNotIn("Inizia spostamento", pagina)
        self.assertIn("Arrivato a destinazione", pagina)  # lo chiude chi è sul posto (controllo GPS)
        self.entra("carr")
        self.assertIn("Arrivato a destinazione", self.c.get(f"/arrivo/{d}").get_data(as_text=True))


class TestCercaSimili(Base):
    def test_filtri_marca_modello(self):
        vid = self.abbina()
        with self.app.app_context():
            db.session.add(Veicolo(vin="WVWZZZ1KZAW000999", marca="Volkswagen", modello="Golf", colore="Nero",
                                   sede_id=1))
            db.session.add(Veicolo(vin="ZFA31200000123456", marca="Fiat", modello="500", sede_id=1))
            db.session.commit()
        pagina = self.c.get("/cerca", query_string={"marca": "Volkswagen", "modello": "Golf"}).get_data(as_text=True)
        self.assertEqual(pagina.count('class="voce fase'), 2)
        self.assertIn("1 simile<", self.c.get(f"/veicolo/{vid}").get_data(as_text=True))


class TestFiltriAdattivi(Base):
    def test_opzioni_solo_se_presenti(self):
        vid = self.abbina()
        pagina = self.c.get("/stock").get_data(as_text=True)
        self.assertIn("Volkswagen Golf", pagina)
        # il menu c'è anche con un solo valore, ma elenca solo i valori presenti
        self.assertIn('name="tipologia"', pagina)
        self.assertNotIn("Veicolo commerciale", pagina)
        self.assertIn('name="fase"', pagina)
        with self.app.app_context():
            db.session.add(Veicolo(vin="ZFA25000002K98765", marca="Fiat", modello="Ducato",
                                   tipologia="commerciale", sede_id=1))
            db.session.commit()
        pagina = self.c.get("/stock").get_data(as_text=True)
        self.assertIn("Veicolo commerciale", pagina)
        solo_comm = self.c.get("/stock?tipologia=commerciale").get_data(as_text=True)
        self.assertIn("Ducato", solo_comm)
        self.assertNotIn("Volkswagen Golf", solo_comm)
        # archivio DDT: nessun DDT cancellato -> niente pillola "Cancellati"
        self.parti(vid, "Carrozzeria B")
        self.assertNotIn("Cancellati", self.c.get("/ddt").get_data(as_text=True))


class _Blocco:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class _ClienteFinto:
    """Sostituisce l'SDK Anthropic: restituisce le risposte preparate in ordine."""
    def __init__(self, risposte):
        self.risposte, self.richieste = list(risposte), []
        self.beta = self
        self.messages = self

    def create(self, **kw):
        self.richieste.append(kw)
        return self.risposte.pop(0)


def _risposta(*blocchi, stop="end_turn"):
    return _Blocco(content=list(blocchi), stop_reason=stop)


class TestAssistenteIA(Base):
    def setUp(self):
        super().setUp()
        from getvingo import ia
        self.ia = ia
        self.originale = ia._cliente

    def tearDown(self):
        self.ia._cliente = self.originale

    def finto(self, *risposte):
        cliente = _ClienteFinto(risposte)
        self.ia._cliente = lambda: cliente
        return cliente

    def test_panoramica_con_trova_al_posto_della_chat(self):
        # 11/11/2026: per il momento la barra è solo "Trova" (la chat torna con routes.CHAT_PANORAMICA)
        import os
        os.environ.pop("ANTHROPIC_API_KEY", None)
        pagina = self.c.get("/").get_data(as_text=True)
        self.assertNotIn('id="trova-testo"', pagina)  # 16/12/2026: doppione di Cerca ⌘K, tolta
        self.assertIn('id="palette"', pagina)
        self.assertNotIn('id="chat-msg"', pagina)

    def test_trova_auto_ddt_e_adesivi(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        r = self.c.get("/api/trova?q=000123").get_json()  # ultime cifre del VIN
        self.assertEqual([a["url"] for a in r["auto"]], [f"/veicolo/{vid}"])
        self.assertIn("In viaggio", r["auto"][0]["sotto"])
        self.assertEqual(self.c.get("/api/trova?q=golf").get_json()["auto"][0]["titolo"], "Volkswagen Golf")
        d = self.c.get(f"/api/trova?q=1/{adesso().year}").get_json()["ddt"]
        self.assertEqual(d[0]["titolo"], f"DDT 1/{adesso().year}")
        self.assertEqual(self.c.get("/api/trova?q=abcd23").get_json()["adesivi"][0]["titolo"], "ABCD2345")
        self.assertEqual(self.c.get("/api/trova?q=x").get_json()["auto"], [])  # almeno 2 caratteri
        self.entra("carr")
        self.assertNotEqual(self.c.get("/api/trova?q=golf").status_code, 200)  # solo personale interno

    def test_senza_chiave_messaggio_chiaro(self):
        import os
        vid = self.abbina()
        os.environ.pop("ANTHROPIC_API_KEY", None)
        r = self.c.post("/api/assistente/ddt", json={"veicolo_id": vid, "testo": "porto l'auto"})
        self.assertEqual(r.status_code, 503)
        self.assertIn("chiave", r.json["errore"])

    def test_compila_ddt_da_frase(self):
        import json
        vid = self.abbina()
        carr = self._id(Sede, nome="Carrozzeria B")
        campi = {"conducente": "Luca", "a_sede_id": carr, "lavorazione": "Carrozzeria",
                 "lavorazione_note": "cerchi verniciati neri", "causale": "Conto riparazione",
                 "vettore_id": 0, "riepilogo": "Luca porta l'auto in carrozzeria per i cerchi neri", "dubbi": ""}
        cliente = self.finto(_risposta(_Blocco(type="text", text=json.dumps(campi))))
        r = self.c.post("/api/assistente/ddt", json={"veicolo_id": vid,
                        "testo": "sono Luca e sto portando questa auto a fare i cerchi neri dalla carrozzeria B"})
        self.assertEqual(r.status_code, 200, r.json)
        self.assertEqual((r.json["campi"]["a_sede_id"], r.json["campi"]["conducente"]), (carr, "Luca"))
        self.assertTrue(r.json["campi"]["vettore_id"])  # vettore 0 -> si propone quello di default
        richiesta = cliente.richieste[0]
        self.assertEqual(richiesta["model"], "claude-opus-5-5")
        schema = richiesta["output_config"]["format"]["schema"]
        # la sede in cui l'auto si trova non è una destinazione possibile
        self.assertNotIn(self._id(Sede, nome="Sede A"), schema["properties"]["a_sede_id"]["enum"])

    def test_compila_ddt_solo_chi_puo_emettere(self):
        vid = self.abbina()
        self.entra("carr")
        r = self.c.post("/api/assistente/ddt", json={"veicolo_id": vid, "testo": "x"})
        self.assertEqual(r.status_code, 403)

    def test_chat_usa_gli_strumenti(self):
        vid = self.abbina()
        self.finto(
            _risposta(_Blocco(type="tool_use", id="t1", name="cerca_veicoli",
                              input={"testo": "golf", "tipologia": "", "stato": "", "includi_consegnati": False}),
                      stop="tool_use"),
            _risposta(_Blocco(type="text", text="La Golf 000123 è in Sede A.")))
        r = self.c.post("/api/assistente/chat", json={"messaggi": [{"ruolo": "utente", "testo": "dov'è la golf?"}]})
        self.assertEqual(r.status_code, 200, r.json)
        self.assertIn("Sede A", r.json["risposta"])
        self.assertEqual(r.json["veicoli"][0]["url"], f"/veicolo/{vid}")

    def _segna_beta(self, piano=None):
        from getvingo.models import Organizzazione
        with self.app.app_context():
            o = db.session.get(Organizzazione, 1)
            o.demo_getvingo, o.prova, o.piano = True, True, piano
            db.session.commit()

    def test_chat_prepara_azioni_solo_in_beta(self):
        """BETA 23/12/2026: l'assistente prepara l'azione (pulsante), non la fa; fuori dalla Beta lo strumento non c'è."""
        vid = self.abbina()
        azione = {"azione": "sposta", "veicolo_id": vid, "telaio": "", "pagina": ""}
        domanda = {"messaggi": [{"ruolo": "utente", "testo": "sposta la golf"}]}
        cliente = self.finto(_risposta(_Blocco(type="tool_use", id="t1", name="prepara_azione", input=azione), stop="tool_use"),
                             _risposta(_Blocco(type="text", text="Tocca il pulsante per scegliere dove portarla.")))
        r = self.c.post("/api/assistente/chat", json=domanda).json
        self.assertEqual(r["azioni"], [])  # fuori dalla Beta
        self.assertNotIn("prepara_azione", [t["name"] for t in cliente.richieste[0]["tools"]])
        self._segna_beta()
        cliente = self.finto(_risposta(_Blocco(type="tool_use", id="t1", name="prepara_azione", input=azione), stop="tool_use"),
                             _risposta(_Blocco(type="text", text="Tocca il pulsante per scegliere dove portarla.")))
        r = self.c.post("/api/assistente/chat", json=domanda).json
        self.assertEqual(r["azioni"][0]["url"], f"/veicolo/{vid}/sposta")
        self.assertIn("prepara_azione", [t["name"] for t in cliente.richieste[0]["tools"]])
        # una pagina, e un'azione che la mansione non può fare
        from getvingo import domande
        from getvingo.models import Utente
        with self.app.test_request_context():
            from flask import g
            g.org_id = 1
            admin = Utente.query.filter_by(ruolo="admin").first()
            self.assertEqual(domande.prepara_azione(admin, "pagina", 0, "", "danni")["azione_pronta"]["url"], "/danni")
            self.assertIn("errore", domande.prepara_azione(admin, "sposta", 999999, "", ""))
        # nella Beta con Start niente assistente
        self._segna_beta("Start")
        self.assertEqual(self.c.post("/api/assistente/chat", json=domanda).status_code, 403)

    def test_chat_rifiuto(self):
        self.finto(_risposta(stop="refusal"))
        r = self.c.post("/api/assistente/chat", json={"messaggi": [{"ruolo": "utente", "testo": "ciao"}]})
        self.assertEqual(r.status_code, 503)

    def test_chat_vietata_ai_fornitori(self):
        self.entra("carr")
        self.assertEqual(self.c.post("/api/assistente/chat", json={"messaggi": []}).status_code, 403)


JPEG = b"\xff\xd8\xff\xe0" + b"0" * 200


class TestDanni(Base):
    def segnala(self, vid, **extra):
        dati = {"zona": "Lato sinistro", "descrizione": "graffio portiera",
                "foto": [(io.BytesIO(JPEG), "a.jpg")], **extra}
        return self.c.post(f"/veicolo/{vid}/danno", data=dati, content_type="multipart/form-data")

    def test_danno_in_piazzale_con_foto_e_allerta(self):
        vid = self.abbina()
        self.entra("autista")
        # senza foto non si segnala
        self.c.post(f"/veicolo/{vid}/danno", data={"zona": "Tetto", "descrizione": "x"},
                    content_type="multipart/form-data")
        # un file che non è un'immagine viene rifiutato
        self.c.post(f"/veicolo/{vid}/danno", data={"zona": "Tetto", "descrizione": "x",
                    "foto": [(io.BytesIO(b"%PDF-1.4"), "a.pdf")]}, content_type="multipart/form-data")
        with self.app.app_context():
            self.assertEqual(Danno.query.count(), 0)
        self.segnala(vid)
        with self.app.app_context():
            d = Danno.query.one()
            self.assertEqual((d.contesto, len(d.foto), d.aperto), ("piazzale", 1, True))
            nome = d.foto[0].file
        self.assertIn('aria-label="1 da verificare"', self.c.get("/").get_data(as_text=True))  # Danni nel menu
        self.assertEqual(self.c.get(f"/foto/{nome}").data, JPEG)
        self.entra("carr")
        self.assertEqual(self.c.get(f"/foto/{nome}").status_code, 403)  # auto non sua
        self.entra("ufficio")
        # negli elenchi solo i dati: le foto si vedono aprendo il danno
        self.assertNotIn(f"/foto/{nome}", self.c.get("/danni").get_data(as_text=True))
        self.assertIn(f"/foto/{nome}", self.c.get("/danno/1").get_data(as_text=True))
        # 23/11/2026: lo verifica il preparatore (o l'amministratore); per chiuderlo serve la foto della riparazione
        self.entra("admin")
        self.c.post("/danno/1/risolvi", data={"nota": "era già presente"})
        self.assertIn('aria-label="1 da verificare"', self.c.get("/").get_data(as_text=True))
        self.c.post("/danno/1/risolvi", data={"nota": "era già presente", "foto": [(io.BytesIO(JPEG), "ok.jpg")]},
                    content_type="multipart/form-data")
        with self.app.app_context():
            self.assertEqual(len(db.session.get(Danno, 1).foto_risoluzione), 1)
        self.assertNotIn('aria-label="1 da verificare"', self.c.get("/").get_data(as_text=True))
        self.assertIn("era già presente", self.c.get("/danni?vista=risolti").get_data(as_text=True))

    def test_danno_all_arrivo(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        d = self.ddt()
        self.entra("carr")
        r = self.arrivo(d, danno="1")
        self.assertIn(f"/veicolo/{vid}/danno?movimento=", r.headers["Location"])
        with self.app.app_context():
            mid = self.mov(d).id
        self.segnala(vid, movimento=str(mid))
        with self.app.app_context():
            danno = Danno.query.one()
            self.assertEqual((danno.contesto, danno.movimento_id), ("arrivo", mid))


class TestRipristino(Base):
    def test_admin_annulla_arrivo_di_un_altro(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        d = self.ddt()
        self.entra("carr")
        self.arrivo(d)
        with self.app.app_context():
            ultima = Azione.query.order_by(Azione.id.desc()).first()
            self.assertEqual((ultima.tipo, ultima.utente.email), ("arrivo", "carr@t.it"))
            aid = ultima.id
        self.entra("ufficio")
        self.assertNotIn("Annulla arrivo", self.c.get(f"/ddt/{d}").get_data(as_text=True))
        self.c.post(f"/azione/{aid}/ripristina")  # solo l'admin
        with self.app.app_context():
            self.assertEqual(self.mov(d).stato, "chiuso")
        self.entra("admin")
        # la correzione sta nella cronologia del DDT, accanto all'arrivo
        self.assertIn(f"/azione/{aid}/ripristina", self.c.get(f"/ddt/{d}").get_data(as_text=True))
        self.c.post(f"/azione/{aid}/ripristina")
        with self.app.app_context():
            m = self.mov(d)
            self.assertEqual((m.stato, m.arrivo_at, m.veicolo.stato), ("aperto", None, "in_viaggio"))

    def test_solo_l_ultima_azione_e_ripristino_completamento(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        d = self.ddt()
        self.entra("carr")
        self.arrivo(d)
        self.fine_lavori(d, data={"rientro": "1"})
        self.entra("admin")
        with self.app.app_context():
            arrivo = Azione.query.filter_by(tipo="arrivo").one().id
            completata = Azione.query.filter_by(tipo="lavorazione_completata").one().id
        lav = self.c.get("/lavorazioni").get_data(as_text=True)
        self.assertIn(f"/azione/{completata}/ripristina", lav)  # in Lavorazioni, sull'auto
        self.assertNotIn(f"/azione/{arrivo}/ripristina", self.c.get(f"/ddt/{d}").get_data(as_text=True))
        with self.app.app_context():
            self.assertFalse(Azione.query.filter_by(tipo="predisposizione").count())
        self.c.post(f"/azione/{arrivo}/ripristina")  # non è l'ultima: rifiutata
        with self.app.app_context():
            self.assertEqual(self.mov(d).stato, "chiuso")
        self.c.post(f"/azione/{completata}/ripristina")
        with self.app.app_context():
            v = db.session.get(Veicolo, vid)
            self.assertEqual((v.fase, v.movimento_predisposto), ("lavorazione", None))
        self.c.post(f"/azione/{arrivo}/ripristina")  # ora sì
        with self.app.app_context():
            self.assertEqual(self.mov(d).stato, "aperto")
        self.assertEqual(self.c.get("/registro").status_code, 404)  # niente pagina separata

    def test_ddt_eliminato_non_si_ripristina(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        d = self.ddt()
        self.c.post(f"/ddt/{d}/annulla")
        with self.app.app_context():
            self.assertIsNone(db.session.get(Ddt, d))
            self.assertEqual(Azione.query.filter_by(tipo="annullamento").count(), 0)



class TestPiazzaleMappa(Base):
    def test_un_punto_per_sede_esatti_se_filtro(self):
        self.abbina()
        with self.app.app_context():
            db.session.add(Veicolo(vin="WVWZZZ1KZAW000999", marca="Volkswagen", modello="Golf", sede_id=1,
                                   lat=45.0001, lon=12.0001))
            db.session.commit()
        pagina = self.c.get("/stock").get_data(as_text=True)
        self.assertIn('"n": 2', pagina)              # un punto per piazzale con 2 auto
        self.assertEqual(pagina.count('"fase":'), 2)  # le singole auto per la vista ravvicinata
        self.assertNotIn("45.000000", pagina)        # niente coordinate scritte nell'elenco
        self.assertIn('data-sede="1"', self.c.get("/stock?sede=1").get_data(as_text=True))


class TestStockEDati(Base):
    def test_nuova_auto_solo_con_adesivo(self):
        # 21/12/2026, NFC digitale: senza adesivo fisico il veicolo entra col codice digitale (tests/test_nfc_digitale);
        # qui l'adesivo fisico scelto e un adesivo non libero rifiutato
        dati = {"vin": VIN, "marca": "Volkswagen", "modello": "Golf", "targa": "gh 123 ab", "condizione": "usato", "km": "30000",
                "colore": "Bianco", "versione": "1.5 eTSI Life", "anno": "2024", "alimentazione": "Benzina",
                "tipologia": "commerciale", "sede_id": self._id(Sede, nome="Sede A")}
        self.c.post("/piazzale/nuova", data=dict(dati, tag="NONESISTE-1"))  # adesivo che non c'è: non entra
        with self.app.app_context():
            self.assertEqual(Veicolo.query.count(), 0)
        self.c.post("/piazzale/nuova", data=dict(dati, tag="ABCD2345"))
        with self.app.app_context():
            v = Veicolo.query.one()
            self.assertEqual((v.targa, v.tipologia, v.sede.nome, v.tag.codice), ("GH123AB", "commerciale", "Sede A", "ABCD2345"))
        self.assertIn("Volkswagen Golf", self.c.get("/stock?q=gh123").get_data(as_text=True))

    def test_modifica_dati_e_preparazione_diretta(self):
        vid = self.abbina()
        self.c.post(f"/veicolo/{vid}/dati", data={"marca": "Volkswagen", "modello": "Golf GTI", "colore": "Rosso",
                                                  "targa": "AB123CD", "tipologia": "vettura"})
        self.c.post(f"/veicolo/{vid}/dati", data={"targa": "ZZ999ZZ"})  # la targa inserita non si cambia
        with self.app.app_context():  # il prossimo giorno lavorativo alle 16 (una data fissa finisce nel passato)
            giorno = servizi.giorno_lavorativo(2).isoformat()
        self.c.post(f"/veicolo/{vid}/preparazione", data={"pronta_entro": f"{giorno}T16:00"})
        with self.app.app_context():
            v = db.session.get(Veicolo, vid)
            # i dati restano quelli dell'ingresso: si aggiunge solo la targa
            self.assertEqual((v.modello, v.targa, v.fase), ("Golf", "AB123CD", "preparazione"))
            self.assertEqual(v.preparazione_attiva.pronta_entro_at.hour, 16)
        pagina = self.c.get(f"/veicolo/{vid}").get_data(as_text=True)
        self.assertIn("posizione aggiornata", pagina)
        self.assertIn("abbinamento dell&#39;adesivo", pagina)
        self.assertNotIn("45.000000", pagina)  # niente coordinate in gradi

    def test_preparazione_diretta_non_dai_fornitori(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        self.entra("carr")
        self.arrivo(self.ddt())
        self.entra("admin")
        self.c.post(f"/veicolo/{vid}/preparazione")
        with self.app.app_context():
            self.assertEqual(db.session.get(Veicolo, vid).fase, "lavorazione")

    def test_posizione_aggiornata_con_ddt(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        self.entra("carr")
        self.arrivo(self.ddt())
        self.entra("admin")
        self.assertIn("arrivo con DDT 1/", self.c.get(f"/veicolo/{vid}").get_data(as_text=True))


class TestGruppiAziende(Base):
    def test_utenti_del_fornitore_condividono_dati_e_firma(self):
        carr = self._id(Sede, nome="Carrozzeria B")
        self.c.post(f"/admin/aziende/fornitore/{carr}", data={"azione": "utente", "nome": "Sara", "email": "sara@t.it",
                                                               "password": "Xsegreta1!"})
        with self.app.app_context():
            sara = Utente.query.filter_by(email="sara@t.it").one()
            self.assertEqual((sara.ruolo, sara.sede_id), ("fornitore", carr))
            sara_id = sara.id
        # un'unica firma per tutto il gruppo: la usa anche il nuovo utente
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        self.c.post("/logout")
        self.c.post("/login", data={"email": "sara@t.it", "password": "Xsegreta1!"})
        self.arrivo(self.ddt())
        with self.app.app_context():
            self.assertEqual(self.mov(self.ddt()).firma_destinatario, FIRMA)
        self.entra("admin")
        self.c.post(f"/admin/utenti/{sara_id}", data={"nome": "Sara Bianchi", "email": "sara@t.it", "sede_id": carr})
        with self.app.app_context():
            u = db.session.get(Utente, sara_id)
            self.assertEqual((u.nome, u.attivo), ("Sara Bianchi", False))  # spunta "attivo" tolta

    def test_modifica_vettore_non_cambia_i_ddt_emessi(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        self.c.post("/admin/vettori/1", data={"nome": "Nuovo Nome Trasporti", "attivo": "1"})
        pagina = self.c.get(f"/ddt/{self.ddt()}").get_data(as_text=True)
        with self.app.app_context():
            from getvingo.servizi import dati_ddt
            self.assertEqual(dati_ddt(db.session.get(Ddt, self.ddt()))[2][0], "Vettore X")


class TestCsrfAttivo(unittest.TestCase):
    """Con la protezione attiva i bottoni devono funzionare davvero (bug del token vuoto)."""
    def test_i_moduli_hanno_il_token(self):
        import re
        app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://", "SECRET_KEY": "t",
                          "ARCHIVIO_DIR": tempfile.mkdtemp()})
        usa_org_1(app)
        with app.app_context():
            db.create_all()
            db.session.add(Organizzazione(id=1, nome="T"))
            u = Utente(nome="A", email="a@t.it", ruolo="admin")
            u.imposta_password("pw")
            db.session.add_all([u, Sede(nome="S", tipo="propria")])
            db.session.flush()
            v = Veicolo(vin=VIN, sede_id=1)
            db.session.add(v)
            db.session.flush()
            servizi.avvia_preparazione(v)
            db.session.commit()
        c = app.test_client()
        token = lambda html: re.search(r'name="csrf" value="([0-9a-f]*)"', html).group(1)
        c.post("/login", data={"email": "a@t.it", "password": "pw",
                               "csrf": token(c.get("/login").get_data(as_text=True))})
        html = c.get("/lavorazioni?vista=preparazione").get_data(as_text=True)
        self.assertTrue(token(html))
        c.post("/preparazione/1/scadenza", data={"csrf": token(html), "pronta_entro": "2030-01-01T10:00"})
        with app.app_context():
            self.assertIsNotNone(db.session.get(Preparazione, 1).pronta_entro_at)
        # token sbagliato: niente errore 400, si torna indietro con un avviso
        r = c.post("/preparazione/1/scadenza", data={"csrf": "sbagliato"})
        self.assertEqual(r.status_code, 302)


class TestDdtGestione(Base):
    def test_modifica_con_revisioni_e_permessi(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        d = self.ddt()
        self.entra("ufficio")
        self.c.post(f"/ddt/{d}/modifica", data={"conducente": ""})
        dati = self.dati("Sede A", causale="Spostamento", lavorazione="Lavaggio / detailing",
                         conducente="Luca Bianchi")
        self.c.post(f"/ddt/{d}/modifica", data=dati)
        self.c.post(f"/ddt/{d}/modifica", data=dati)  # nessun cambiamento: nessuna revisione
        with self.app.app_context():
            documento = db.session.get(Ddt, d)
            self.assertEqual(documento.revisione, 1)
            campi = {c["campo"]: (c["prima"], c["dopo"]) for c in documento.revisioni[0].modifiche}
            self.assertEqual(campi["Conducente"], ("Mario Rossi", "Luca Bianchi"))
        # l'admin modifica senza lasciare revisioni
        self.entra("admin")
        self.c.post(f"/ddt/{d}/modifica", data=dict(dati, conducente="Anna Verdi"))
        with self.app.app_context():
            documento = db.session.get(Ddt, d)
            self.assertEqual((documento.revisione, len(documento.revisioni)), (1, 1))
            self.assertEqual(documento.movimento.conducente, "Anna Verdi")
        self.arrivo(d)
        # 22/11/2026: dopo l'arrivo correggono il DDT solo backoffice, resp. commerciale e admin; consegne e fornitore no
        self.entra("autista")
        self.assertEqual(self.c.get(f"/ddt/{d}/modifica").status_code, 403)
        self.entra("ufficio")
        self.assertEqual(self.c.get(f"/ddt/{d}/modifica").status_code, 200)
        self.entra("carr")
        self.assertEqual(self.c.post(f"/ddt/{d}/modifica", data=dati).status_code, 403)

    def test_eliminazione_solo_admin_senza_motivo_e_senza_traccia(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        d = self.ddt()
        self.entra("ufficio")
        self.c.post(f"/ddt/{d}/annulla", data={"motivo": "errore"})
        with self.app.app_context():
            self.assertIsNotNone(db.session.get(Ddt, d))
        self.entra("admin")
        self.c.post(f"/ddt/{d}/annulla")  # motivo non richiesto
        with self.app.app_context():
            self.assertIsNone(db.session.get(Ddt, d))  # sparito del tutto
            self.assertEqual(Movimento.query.count(), 0)
            self.assertEqual(DdtArchivio.query.count(), 0)
            self.assertEqual(db.session.get(Veicolo, vid).stato, "in_sede")  # torna all'origine
        self.c.get("/")  # consuma i messaggi di conferma
        self.assertNotIn(f'href="/ddt/{d}"', self.c.get("/ddt?stato=annullati").get_data(as_text=True))

    def test_filtri_archivio(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B", conducente="Giulia Verdi")
        def trovati(**q):
            return self.c.get("/ddt", query_string=q).get_data(as_text=True).count('class="riga-stock ddt-')  # elenco a righe (13/11/2026)
        self.assertEqual(trovati(conducente="giulia"), 1)
        self.assertEqual(trovati(conducente="mario"), 0)
        self.assertEqual(trovati(vin="000123"), 1)
        self.assertEqual(trovati(mezzo="golf"), 1)
        self.assertEqual(trovati(lavorazione="Carrozzeria"), 1)
        self.assertEqual(trovati(destinazione=str(self._id(Sede, nome="Sede A"))), 0)
        self.assertEqual(trovati(dal="2000-01-01", al="2000-01-02"), 0)
        self.assertEqual(trovati(stato="chiuso"), 0)


class TestFornitoreVedeSoloIlSuo(Base):
    def test_permessi_fornitore(self):
        vid = self.abbina()
        self.parti(vid, "Officina D", lavorazione="Meccanica / tagliando")
        d = self.ddt()
        self.entra("carr")
        self.assertEqual(self.c.get(f"/ddt/{d}").status_code, 403)
        self.assertEqual(self.c.get("/cerca").status_code, 403)
        self.assertEqual(self.c.get("/admin/").status_code, 403)
        self.assertEqual(self.c.get("/ddt").get_data(as_text=True).count('class="riga-stock ddt-'), 0)
        self.assertEqual(self.c.get("/").status_code, 200)

    def test_pagine_si_aprono_per_ogni_ruolo(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        d = self.ddt()
        interne = ["/", "/cerca", "/cerca?q=000123", f"/veicolo/{vid}", "/ddt", "/ddt?stato=tutti&q=golf",
                   f"/ddt/{d}", f"/arrivo/{d}", "/lavorazioni", "/preparazione", "/preparazione?vista=pronte",
                   "/preparazione?vista=consegnate", "/stock", "/stock?tipologia=vettura",
                   "/cerca?marca=Volkswagen&fase=in_viaggio"]
        for url in interne + [f"/ddt/{d}/modifica", "/admin/", "/admin/sedi", "/admin/sedi/2",
                              "/admin/vettori", "/admin/vettori/1", "/admin/aziende", "/admin/aziende/concessionaria",
                              "/admin/aziende/fornitore/2", "/admin/utenti/1", "/admin/tag",
                              "/admin/import", "/ddt?stato=annullati", "/piazzale/nuova"]:
            self.assertEqual(self.c.get(url).status_code, 200, url)
        self.entra("autista")
        for url in interne:
            self.assertEqual(self.c.get(url).status_code, 200, url)
        self.entra("carr")
        for url in ["/", "/ddt", f"/ddt/{d}", f"/ddt/{d}.pdf", f"/arrivo/{d}", "/mia-firma"]:
            self.assertEqual(self.c.get(url).status_code, 200, url)
        self.assertIn(f"/arrivo/{d}", self.c.post("/t/ABCD2345", data=POS).headers["Location"])
        self.entra("ufficio")
        self.assertEqual(self.c.get("/admin/").status_code, 403)  # la gestione è solo dell'admin


if __name__ == "__main__":
    unittest.main()


class TestEliminaAuto(Base):
    def test_senza_ddt_l_admin_elimina_e_libera_l_adesivo(self):
        vid = self.abbina()
        self.c.post(f"/veicolo/{vid}/danno", data={"zona": "Tetto", "descrizione": "graffio",
                    "foto": (io.BytesIO(JPEG), "f.jpg")}, content_type="multipart/form-data")
        with self.app.app_context():
            self.assertEqual(Danno.query.count(), 1)
        self.entra("autista")
        self.c.post(f"/veicolo/{vid}/elimina")
        with self.app.app_context():
            self.assertIsNotNone(db.session.get(Veicolo, vid))  # solo l'admin
        self.entra("admin")
        self.assertIn("Elimina questa auto", self.c.get(f"/veicolo/{vid}").get_data(as_text=True))
        self.assertEqual(self.c.post(f"/veicolo/{vid}/elimina").status_code, 302)
        with self.app.app_context():
            self.assertIsNone(db.session.get(Veicolo, vid))
            self.assertEqual(Danno.query.count(), 0)
            self.assertIsNone(Tag.query.filter_by(codice="ABCD2345").first().veicolo_id)

    def test_con_ddt_solo_in_demo(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        self.assertNotIn("Elimina questa auto", self.c.get(f"/veicolo/{vid}").get_data(as_text=True))
        self.c.post(f"/veicolo/{vid}/elimina")
        with self.app.app_context():
            self.assertIsNotNone(db.session.get(Veicolo, vid))
        self.app.config["DEMO"] = True
        self.assertIn("vengono eliminati anche 1 DDT", self.c.get(f"/veicolo/{vid}").get_data(as_text=True))
        self.c.post(f"/veicolo/{vid}/elimina")
        with self.app.app_context():
            self.assertIsNone(db.session.get(Veicolo, vid))
            self.assertEqual(Ddt.query.count() + Movimento.query.count() + Azione.query.count(), 0)


class TestPiuClienti(Base):
    """Due concessionarie sullo stesso portale: nessuna vede i dati dell'altra."""
    def setUp(self):
        super().setUp()
        with self.app.app_context():
            org2 = servizi.crea_organizzazione("Altra Auto S.p.A.", "admin@altra.it", "Xpassword2!")
            db.session.add_all([Sede(nome="Sede Altra", tipo="propria"), Sede(nome="Carrozzeria Altra", tipo="carrozzeria"),
                                Vettore(nome="Vettore Altra", firma=FIRMA), Tag(codice="ZZZZ9999")])
            db.session.commit()
            self.org2 = org2.id

    def _id2(self, modello, **filtro):
        with self.app.app_context():
            g.org_id = self.org2
            return modello.query.filter_by(**filtro).first().id

    def test_dati_separati_e_numerazione_ddt_propria(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        self.c.post("/logout")
        self.c.post("/login", data={"email": "admin@altra.it", "password": "Xpassword2!"})
        # l'altra concessionaria non vede auto, DDT, sedi né adesivi della prima
        self.assertEqual(self.c.get(f"/veicolo/{vid}").status_code, 404)
        self.assertEqual(self.c.get(f"/ddt/{self.ddt()}").status_code, 404)
        # 29/11/2026: l'adesivo di un'altra concessionaria mostra solo i dati pubblici del veicolo, senza azioni
        pub = self.c.post("/t/ABCD2345", data=POS).get_data(as_text=True)
        self.assertIn("dati pubblici", pub)
        self.assertNotIn("Test S.r.l.", pub)
        self.assertNotIn("Dove la porti", pub)
        html = self.c.get("/stock").get_data(as_text=True)
        self.assertNotIn("Golf", html)
        self.assertNotIn("<b>Sede A</b>", self.c.get("/admin/sedi").get_data(as_text=True))
        # stesso VIN ammesso in un'altra concessionaria, e il suo primo DDT è il n. 1
        r = self.c.post("/abbina/ZZZZ9999", data={"vin": VIN, "marca": "Volkswagen", "modello": "Polo", "colore": "Blu", "condizione": "usato", "km": "30000", "targa": "GH123AB", "versione": "1.5 eTSI Life", "anno": "2024", "alimentazione": "Benzina",
                                                 "sede_id": self._id2(Sede, nome="Sede Altra")})
        self.assertEqual(r.status_code, 302)
        with self.app.app_context():
            g.org_id = self.org2
            vid2 = Veicolo.query.filter_by(vin=VIN).one().id
        d = {"a_sede_id": self._id2(Sede, nome="Carrozzeria Altra"), "causale": "Conto riparazione",
             "vettore_id": self._id2(Vettore, nome="Vettore Altra"), "conducente": "Luca", "lavorazione": "Carrozzeria",
             "lavorazione_note": "fiancata", "mezzo": "Bisarca", "firma": FIRMA}
        self.assertEqual(self.c.post(f"/veicolo/{vid2}/partenza", data=d).status_code, 302)
        with self.app.app_context():
            numeri = sorted((x.org_id, x.numero) for x in
                            Ddt.query.execution_options(tutte_le_organizzazioni=True).all())
            self.assertEqual(numeri, [(1, 1), (self.org2, 1)])

    def test_email_unica_su_tutto_il_portale(self):
        with self.app.app_context():
            with self.assertRaises(servizi.Vietato):
                servizi.crea_organizzazione("Terza", "admin@t.it", "Xpassword3!")


class TestSicurezza(Base):
    def test_blocco_dopo_troppi_tentativi(self):
        self.c.post("/logout")
        for _ in range(auth.MAX_TENTATIVI):
            self.c.post("/login", data={"email": "admin@t.it", "password": "sbagliata"})
        r = self.c.post("/login", data={"email": "admin@t.it", "password": "pw"})
        self.assertEqual(r.status_code, 429)  # anche con la password giusta, finché dura il blocco

    def test_cambio_password(self):
        r = self.c.post("/password", data={"attuale": "pw", "nuova": "corta", "conferma": "corta"})
        self.assertIn("non è abbastanza sicura", r.get_data(as_text=True))
        self.c.post("/password", data={"attuale": "pw", "nuova": "Xnuovapass1!", "conferma": "Xnuovapass1!"})
        self.c.post("/logout")
        self.c.post("/login", data={"email": "admin@t.it", "password": "Xnuovapass1!"})
        self.assertEqual(self.c.get("/").status_code, 200)

    def test_privacy_pubblica_e_intestazioni(self):
        self.c.post("/logout")
        r = self.c.get("/privacy")
        self.assertEqual(r.status_code, 200)
        self.assertIn("GDPR", r.get_data(as_text=True))
        self.assertEqual(r.headers["X-Frame-Options"], "DENY")


class TestArchivioDdt(Base):
    def versioni(self, d):
        with self.app.app_context():
            return [a.chiave for a in DdtArchivio.query.filter_by(ddt_id=d).order_by(DdtArchivio.id)]

    def test_una_copia_per_ogni_versione(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        d = self.ddt()
        self.assertEqual(len(self.versioni(d)), 1)  # emissione
        self.c.get(f"/ddt/{d}")  # consultare non crea copie
        self.assertEqual(len(self.versioni(d)), 1)
        self.entra("ufficio")  # una modifica dell'ufficio è una revisione con la sua copia
        self.c.post(f"/ddt/{d}/modifica", data=self.dati("Carrozzeria B", conducente="Luca Bianchi"))
        chiavi = self.versioni(d)
        self.assertEqual(len(chiavi), 2)
        self.assertIn("-rev1", chiavi[1])
        cartella = self.app.config["ARCHIVIO_DIR"]
        for k in chiavi:
            with open(f"{cartella}/{k}", "rb") as f:
                self.assertTrue(f.read().startswith(b"%PDF"))
        # l'admin corregge senza traccia: in archivio resta solo la versione nuova, senza revisione
        self.entra("admin")
        self.c.post(f"/ddt/{d}/modifica", data=self.dati("Carrozzeria B", conducente="Anna Verdi"))
        chiavi_dopo = self.versioni(d)
        self.assertEqual(len(chiavi_dopo), 1)
        self.assertIn("-rev1", chiavi_dopo[0])
        import os
        self.assertFalse(any(os.path.exists(f"{cartella}/{k}") for k in chiavi))

    def test_recupero_dopo_invio_fallito(self):
        class Guasto:
            def salva(self, chiave, dati):
                raise OSError("rete assente")
        originale = archivio.destinazione
        archivio.destinazione = lambda: Guasto()
        try:
            vid = self.abbina()
            r = self.parti(vid, "Carrozzeria B")
        finally:
            archivio.destinazione = originale
        self.assertEqual(r.status_code, 302)  # il DDT viene emesso comunque
        d = self.ddt()
        self.assertEqual(self.versioni(d), [])
        with self.app.app_context():
            self.assertEqual(archivio.archivia_tutti()[0], 1)
            self.assertEqual(archivio.archivia_tutti()[0], 0)  # già in archivio: niente doppioni

    def test_invio_s3(self):
        inviati = []
        class ClienteFinto:
            def put_object(self, **kw):
                inviati.append(kw)
        import boto3
        originale = boto3.client
        boto3.client = lambda *a, **kw: ClienteFinto()
        self.app.config["ARCHIVIO_S3_BUCKET"] = "ddt-test"
        try:
            vid = self.abbina()
            self.parti(vid, "Carrozzeria B")
        finally:
            boto3.client = originale
        self.assertEqual(len(inviati), 1)
        self.assertEqual((inviati[0]["Bucket"], inviati[0]["ContentType"]), ("ddt-test", "application/pdf"))
        self.assertTrue(inviati[0]["Body"].startswith(b"%PDF"))


class BaseMultiplo(Base):
    """Tre auto in Sede A pronte per un DDT multiplo."""
    VINS = ["WVWZZZ1KZAW000201", "WVWZZZ1KZAW000202", "WVWZZZ1KZAW000203"]

    def setUp(self):
        super().setUp()
        with self.app.app_context():
            sede = Sede.query.filter_by(nome="Sede A").first()
            for n, vin in enumerate(self.VINS):
                db.session.add(Veicolo(vin=vin, marca="Volkswagen", modello=f"Golf {n}", sede=sede, stato="in_sede"))
            db.session.commit()
            self.ids = [Veicolo.query.filter_by(vin=v).first().id for v in self.VINS]

    def emetti(self, ids=None, sede="Carrozzeria B", **kw):
        dati = self.dati(sede, **kw)
        dati["veicolo"] = self.ids if ids is None else ids
        dati.setdefault("da_sede_id", self._id(Sede, nome="Sede A"))
        return self.c.post("/ddt/multiplo", data=dati)


class TestDdtMultiplo(BaseMultiplo):
    def test_tasto_solo_nella_pagina_ddt_e_creazione(self):
        self.assertIn("/ddt/multiplo", self.c.get("/ddt").get_data(as_text=True))
        vid = self.ids[0]
        # 14/12/2026, fase 2: il DDT multiplo resta tra le azioni della ricerca ⌘K (JSON della palette), non come tasto
        self.assertNotIn('href="/ddt/multiplo"', self.c.get(f"/veicolo/{vid}").get_data(as_text=True))
        self.assertEqual(self.c.get("/ddt/multiplo").status_code, 200)
        r = self.emetti()
        self.assertEqual(r.status_code, 302)
        with self.app.app_context():
            self.assertEqual(Ddt.query.count(), 1)  # un solo numero per tutte le auto
            d = Ddt.query.first()
            self.assertTrue(d.multiplo)
            self.assertEqual(sorted(m.veicolo_id for m in d.movimenti), sorted(self.ids))
            self.assertTrue(all(db.session.get(Veicolo, i).stato == "in_viaggio" for i in self.ids))
        pagina = self.c.get(f"/ddt/{d.id}").get_data(as_text=True)
        self.assertIn("3 auto", pagina)
        pdf = self.c.get(f"/ddt/{d.id}.pdf")
        self.assertEqual(pdf.status_code, 200)
        self.assertTrue(pdf.data.startswith(b"%PDF"))

    def test_regole(self):
        self.emetti(ids=self.ids[:1])  # una sola auto: non è un multiplo
        self.emetti(sede="Sede A")      # destinazione = luogo di partenza
        self.emetti(firma="")           # serve la firma
        with self.app.app_context():
            self.assertEqual(Ddt.query.count(), 0)
            # auto in un altro luogo: tutte devono partire dallo stesso
            db.session.get(Veicolo, self.ids[2]).sede = Sede.query.filter_by(nome="Officina D").first()
            db.session.commit()
        self.emetti()
        with self.app.app_context():
            self.assertEqual(Ddt.query.count(), 0)
        self.entra("carr")  # il fornitore non emette bolle per auto che non sono da lui
        self.emetti(ids=self.ids[:2], da_sede_id=self._id(Sede, nome="Carrozzeria B"))
        with self.app.app_context():
            self.assertEqual(Ddt.query.count(), 0)

    def test_arrivo_insieme_lavorazione_auto_per_auto(self):
        self.emetti()
        d = self.ddt()
        self.entra("carr")
        self.arrivo(d)
        with self.app.app_context():
            documento = db.session.get(Ddt, d)
            self.assertTrue(all(m.stato == "chiuso" for m in documento.movimenti))
            self.assertTrue(all(m.veicolo.sede.nome == "Carrozzeria B" for m in documento.movimenti))
            secondo = documento.movimenti[1]
            mid, vid = secondo.id, secondo.veicolo_id
        self.fine_lavori(d, data={"movimento_id": mid, "rientro": "1"})
        with self.app.app_context():
            documento = db.session.get(Ddt, d)
            fatte = [m.veicolo_id for m in documento.movimenti if m.lavorazione_completata_at]
            self.assertEqual(fatte, [vid])  # solo l'auto scelta
            self.assertIsNotNone(db.session.get(Veicolo, vid).movimento_predisposto)  # rientro pronto

    def test_eliminazione_per_tutte(self):
        self.emetti()
        d = self.ddt()
        self.c.post(f"/ddt/{d}/annulla")
        with self.app.app_context():
            self.assertIsNone(db.session.get(Ddt, d))
            self.assertTrue(all(db.session.get(Veicolo, i).stato == "in_sede" for i in self.ids))

    def test_annulla_arrivo_solo_se_ultimo_per_tutte(self):
        self.emetti()
        d = self.ddt()
        self.arrivo(d)
        with self.app.app_context():
            arrivo = Azione.query.filter_by(tipo="arrivo", veicolo_id=self.ids[0]).first()
            admin = Utente.query.filter_by(email="admin@t.it").first()
            self.assertTrue(servizi.puo_ripristinare(arrivo, admin))
            # una lavorazione chiusa su un'altra auto blocca l'annullo dell'arrivo collettivo
            m = db.session.get(Ddt, d).movimenti[2]
            g.org_id = 1
            carr = Utente.query.filter_by(email="carr@t.it").first()  # la fine lavorazione la segna il fornitore
            servizi.completa_lavorazione(m, carr, prepara_rientro=False, lat=45.1, lon=12.1)
            db.session.commit()
            self.assertFalse(servizi.puo_ripristinare(arrivo, admin))

    def test_pdf_su_piu_pagine(self):
        from getvingo import ddt as ddt_pdf
        with self.app.app_context():
            sede = Sede.query.filter_by(nome="Sede A").first()
            for n in range(14):
                db.session.add(Veicolo(vin=f"WVWZZZ1KZAW0003{n:02d}", marca="Fiat", modello="Ducato",
                                       sede=sede, stato="in_sede"))
            db.session.commit()
            tutti = [v.id for v in Veicolo.query.filter_by(stato="in_sede")]
        self.emetti(ids=tutti)
        with self.app.app_context():
            documento = Ddt.query.first()
            self.assertEqual(len(documento.movimenti), 17)
            dati = ddt_pdf.pdf(documento)
            self.assertGreaterEqual(dati.count(b"/Type /Page\n") + dati.count(b"/Type /Page "), 2)


class TestDdtMultiploAdesivi(BaseMultiplo):
    """Aggiunta delle auto al DDT multiplo toccando gli adesivi NFC."""
    def setUp(self):
        super().setUp()
        with self.app.app_context():
            for n, vid in enumerate(self.ids):
                db.session.add(Tag(codice=f"MULT{n}", veicolo_id=vid))
            db.session.commit()

    def test_partenza_scelta_e_sedi_vuote_visibili(self):
        pagina = self.c.get("/ddt/multiplo").get_data(as_text=True)
        self.assertIn("Partenza da", pagina)
        self.assertIn("Sede A · 3 auto disponibili", pagina)
        self.assertNotIn("Carrozzeria B ·", pagina)  # la concessionaria non emette da un fornitore

    def test_tocco_senza_raccolta_apre_la_scheda(self):
        r = self.c.post("/t/MULT0", data=POS)
        self.assertIn(f"/veicolo/{self.ids[0]}", r.headers["Location"])

    def test_tocchi_aggiungono_e_si_emette(self):
        self.c.post("/ddt/multiplo/raccolta", data={"azione": "avvia"})
        for n in range(3):
            r = self.c.post(f"/t/MULT{n}", data=POS)
            self.assertTrue(r.headers["Location"].endswith("/ddt/multiplo"))
        self.c.post("/t/MULT0", data=POS)  # secondo tocco: nessun doppione
        pagina = self.c.get("/ddt/multiplo").get_data(as_text=True)
        self.assertEqual(pagina.count('name="veicolo" value="') , 3)
        self.assertEqual(pagina.count("checked>"), 3)
        dati = self.dati("Carrozzeria B")
        dati.update(da_sede_id=self._id(Sede, nome="Sede A"), veicolo=self.ids)
        self.c.post("/ddt/multiplo", data=dati)
        with self.app.app_context():
            self.assertEqual(len(Ddt.query.first().movimenti), 3)
        # emesso il DDT la raccolta si chiude: il tocco torna a fare il solito
        self.assertNotIn("/ddt/multiplo", self.c.post("/t/MULT0", data=POS).headers["Location"])

    def test_tocco_di_auto_in_altra_sede_rifiutato(self):
        with self.app.app_context():
            sede = Sede(nome="Sede E", tipo="propria")
            db.session.add(sede)
            db.session.flush()
            db.session.get(Veicolo, self.ids[2]).sede = sede
            db.session.commit()
        self.c.post("/ddt/multiplo/raccolta", data={"azione": "avvia"})
        self.c.post("/t/MULT0", data=POS)
        self.c.post("/t/MULT2", data=POS)
        with self.c.session_transaction() as sess:
            self.assertEqual(sess["multiplo"]["auto"], [self.ids[0]])

    def test_lettura_dalla_pagina_android(self):
        self.c.post("/ddt/multiplo/raccolta", data={"azione": "avvia"})
        self.assertFalse(self.c.post("/api/ddt-multiplo", json={"codice": "mult1"}).json["ok"])  # serve il GPS
        r = self.c.post("/api/ddt-multiplo", json={"codice": "mult1", "lat": 45.0, "lon": 12.0})  # in Sede A, dove è l'auto
        self.assertTrue(r.json["ok"])
        self.assertFalse(self.c.post("/api/ddt-multiplo", json={"codice": "NESSUNO"}).json["ok"])
        with self.c.session_transaction() as sess:
            self.assertEqual(sess["multiplo"]["auto"], [self.ids[1]])


class TestRegoleNuove(Base):
    """Tocco con posizione obbligatoria, danni che bloccano lavaggio/pronta, stock e panoramica."""
    def test_tocco_chiede_posizione_e_la_salva(self):
        vid = self.abbina()
        self.assertIn("Rilevo la posizione", self.c.get("/t/ABCD2345").get_data(as_text=True))
        self.assertEqual(self.c.post("/t/ABCD2345").status_code, 200)  # senza GPS non si prosegue
        self.c.post("/t/ABCD2345", data={"lat": "45.7001", "lon": "12.2502"})
        with self.app.app_context():
            v = db.session.get(Veicolo, vid)
            self.assertEqual((v.lat, v.lon, v.ultima_posizione.tipo), (45.7001, 12.2502, "tocco"))

    def test_preparazione_si_aggiorna_solo_col_tocco(self):
        vid = self.abbina()
        self.c.post(f"/veicolo/{vid}/preparazione")
        with self.app.app_context():
            pid = Preparazione.query.one().id
        fasi = lambda: len(db.session.get(Preparazione, pid).fasi)
        # dal portale solo lo stato di avanzamento: niente tasto "fatto" né "prossimo passo"
        for url in (f"/veicolo/{vid}", "/preparazione"):
            pagina = self.c.get(url).get_data(as_text=True)
            self.assertNotIn("btn-fatto", pagina)
            self.assertNotIn("Prossimo passo", pagina)
            self.assertRegex(pagina, r"passi-(nomi|riga)")  # i 4 passi (a righe dal 13/11/2026)
        self.assertEqual(self.c.post(f"/preparazione/{pid}/avanza").status_code, 404)  # non esiste più
        self.c.post("/t/ABCD2345", data=POS)  # il tocco da solo non chiude il passo
        with self.app.app_context():
            self.assertEqual(fasi(), 0)
        r = self.avanza(pid)
        self.assertIn("/tocco?fatto=0&da=0", r.headers["Location"])
        with self.app.app_context():
            self.assertEqual(fasi(), 1)

    def test_danno_blocca_solo_pronta_e_consegna(self):
        vid = self.abbina()
        self.c.post(f"/veicolo/{vid}/preparazione")
        with self.app.app_context():
            prep = Preparazione.query.one()
            pid = prep.id
            db.session.add(Danno(veicolo_id=vid, zona="Tetto", descrizione="grandine", segnalato_da_id=1))
            db.session.commit()
        self.avanza(pid)  # Controllo rientro: consentito
        self.avanza(pid)  # Preparazione: consentito
        self.avanza(pid)  # Lavaggio: consentito anche con il danno aperto
        self.avanza(pid)  # Pronta: bloccata dal danno
        with self.app.app_context():
            self.assertEqual(db.session.get(Preparazione, pid).prossima_fase, "Pronta")
        self.assertIn("Pronta: in attesa", self.c.get("/preparazione").get_data(as_text=True))

    def test_stock_fino_a_pronta_e_conteggi(self):
        vid = self.abbina()
        self.assertIn("Volkswagen Golf", self.c.get("/stock").get_data(as_text=True))
        self.c.post(f"/veicolo/{vid}/preparazione")
        self.c.get("/")  # consuma il messaggio di conferma
        stock = self.c.get("/stock").get_data(as_text=True)
        self.assertIn("Zona preparazione", stock)  # in preparazione resta in stock, nella sua zona
        self.assertIn("Attività 1 di 4 · Controllo rientro", stock)
        self.assertIn("Volkswagen Golf", stock)
        self.assertEqual(self.c.get("/piazzale").status_code, 302)  # vecchio indirizzo
        pagina = self.c.get("/?mie=0").get_data(as_text=True)
        # 14/12/2026, fase 2: "Veicoli per stato" (con Da ritirare) è in cima a Veicoli in stock, non nella barra
        self.assertIn("<b>Da ritirare</b>", self.c.get("/stock").get_data(as_text=True))
        self.assertNotIn("Da completare", pagina)  # 14/11 sera: le preparazioni regolari non sono "da fare"
        with self.app.app_context():
            prep = Preparazione.query.one()
            prep.completata_at = prep.creata_at  # pronta per la consegna: resta in stock fino alla consegna
            db.session.commit()
        stock = self.c.get("/stock").get_data(as_text=True)
        self.assertIn("Pronte per la consegna", stock)
        self.assertIn("Volkswagen Golf", stock)

    def test_stock_tiene_lavorazioni_esterne_e_viaggi(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        stock = self.c.get("/stock").get_data(as_text=True)
        self.assertIn("In viaggio", stock)
        self.assertIn("Volkswagen Golf", stock)
        self.arrivo(self.ddt())
        stock = self.c.get("/stock").get_data(as_text=True)
        self.assertIn("Lavorazioni esterne", stock)
        self.assertIn("Volkswagen Golf", stock)
        pagina = self.c.get(f"/veicolo/{vid}").get_data(as_text=True)
        self.assertIn("Portami qui", pagina)  # solo dai fornitori esterni
        self.assertNotIn("Parcheggiata qui", pagina)


class TestLavorazioniStimaESolleciti(Base):
    """Avanzamento delle lavorazioni esterne sul tempo stimato; sollecito se il tempo finisce."""
    def in_carrozzeria(self, giorni_fa):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        d = self.ddt()
        self.arrivo(d)
        with self.app.app_context():
            m = self.mov(d)
            m.arrivo_at = adesso() - timedelta(days=giorni_fa)
            db.session.commit()
            return vid, m.id

    def test_avanzamento_sulla_stima(self):
        vid, mid = self.in_carrozzeria(2)
        with self.app.app_context():
            m = db.session.get(Movimento, mid)
            # 14/11/2026: 5 giorni lavorativi del fornitore (8 ore, 8–12 e 13–17) dall'arrivo, orario alla mezz'ora
            self.assertEqual((m.stima_giorni, m.giorni_ritardo), (5, 0))
            self.assertEqual(m.lavorazione_prevista_at, servizi.fine_lavori_prevista(m.arrivo_at, 5))
            self.assertIn(m.lavorazione_prevista_at.minute, (0, 30))
            self.assertTrue(0 <= m.avanzamento_lavorazione < 100)  # ore lavorative: nel weekend resta ferma
        self.c.post(f"/movimento/{mid}/stima", data={"giorni": "1"})  # stima più corta: già oltre la fine
        with self.app.app_context():
            m = db.session.get(Movimento, mid)
            self.assertEqual(m.stima_giorni, 1)
            self.assertEqual(m.avanzamento_lavorazione, 100 if m.lavorazione_prevista_at <= adesso() else m.avanzamento_lavorazione)
        stock = self.c.get("/stock").get_data(as_text=True)
        self.assertRegex(self.c.get("/lavorazioni").get_data(as_text=True), r"lavoro-(corso|ritardo)")  # riga colorata per stato
        self.assertIn("lavoro-breve", self.c.get(f"/veicolo/{vid}/tocco").get_data(as_text=True))  # dal 12/11/2026 barra compatta

    def test_sollecito_solo_in_ritardo_e_risposta_del_fornitore(self):
        vid, mid = self.in_carrozzeria(2)
        self.c.post(f"/movimento/{mid}/sollecito")  # ancora in tempo: niente sollecito
        with self.app.app_context():
            self.assertEqual(Sollecito.query.count(), 0)
        with self.app.app_context():
            # 20 giorni fa: oltre la stima di 5 giorni lavorativi anche con weekend e feste (con 8 giorni, a dicembre
            # con l'Immacolata la fine prevista cadeva ancora nel futuro)
            db.session.get(Movimento, mid).arrivo_at = adesso() - timedelta(days=20)
            db.session.commit()
        pagina = self.c.get("/lavorazioni").get_data(as_text=True)
        with self.app.app_context():
            n = db.session.get(Movimento, mid).giorni_ritardo  # giorni oltre la fine prevista (orari dei fornitori)
        self.assertGreater(n, 0)
        self.assertIn(f"In ritardo di {n} {'giorno' if n == 1 else 'giorni'}", pagina)
        # 29/11/2026: dalla pagina Lavorazioni si apre la schermata dedicata del sollecito
        self.assertIn(f"/lavorazione/{mid}/sollecito", pagina)
        self.assertIn("Invia sollecito", self.c.get(f"/lavorazione/{mid}/sollecito").get_data(as_text=True))
        self.c.post(f"/movimento/{mid}/sollecito")
        self.c.post(f"/movimento/{mid}/sollecito")  # una sola richiesta aperta alla volta
        with self.app.app_context():
            self.assertEqual(Sollecito.query.count(), 1)
            sid = Sollecito.query.one().id
        self.entra("carr")
        home = self.c.get("/").get_data(as_text=True)
        self.assertIn("Solleciti della concessionaria", home)  # sezione solo se ci sono solleciti aperti
        self.assertIn("La concessionaria chiede notizie", self.c.get(f"/lavorazione/{mid}/sollecito").get_data(as_text=True))
        self.c.post(f"/sollecito/{sid}/risposta", data={"risposta": "Manca il ricambio", "nuova_stima": "2"})
        with self.app.app_context():
            m = db.session.get(Movimento, mid)
            # "pronta tra 2 giorni" = 2 giorni lavorativi da oggi (15/11/2026: prima 2 giorni di calendario)
            self.assertEqual((Sollecito.query.one().risposta, m.giorni_ritardo), ("Manca il ricambio", 0))
            self.assertGreaterEqual(m.lavorazione_prevista_at.date(), servizi.giorno_lavorativo(2))
            self.assertLess(servizi.fine_lavori_prevista(m.arrivo_at, m.stima_giorni - 1).date(), servizi.giorno_lavorativo(2))
        self.assertNotIn("Solleciti della concessionaria", self.c.get("/").get_data(as_text=True))
        self.entra("admin")
        # lo storico di richieste e risposte resta nella scheda dell'auto
        scheda = self.c.get(f"/veicolo/{vid}").get_data(as_text=True)
        self.assertIn("Richieste ai partner", scheda)
        self.assertIn("Manca il ricambio", scheda)

    def test_niente_sollecito_se_finita(self):
        vid, mid = self.in_carrozzeria(9)
        self.entra("carr")
        self.fine_lavori(self.ddt(), data={"note": "ok"})
        self.entra("admin")
        self.c.post(f"/movimento/{mid}/sollecito")
        with self.app.app_context():
            self.assertEqual(Sollecito.query.count(), 0)
        self.assertIn("Finita, da ritirare", self.c.get("/lavorazioni").get_data(as_text=True))


class TestCalendarioPreparazione(Base):
    """Preparazione avviata: in calendario a 10 giorni, slot da 30 minuti lun-ven 8:30-12:30 e 14:30-18:30."""
    def test_slot_utili(self):
        from datetime import datetime as dt
        with self.app.app_context():
            slot = servizi.primo_slot_libero
            self.assertEqual(slot(dt(2026, 11, 16, 17, 0)), dt(2026, 11, 16, 17, 0))    # lunedì, slot giusto
            self.assertEqual(slot(dt(2026, 11, 16, 17, 10)), dt(2026, 11, 16, 17, 30))  # si va allo slot dopo
            self.assertEqual(slot(dt(2026, 11, 16, 12, 40)), dt(2026, 11, 16, 14, 30))  # pausa pranzo
            self.assertEqual(slot(dt(2026, 11, 16, 18, 45)), dt(2026, 11, 17, 8, 30))   # dopo l'orario
            self.assertEqual(slot(dt(2026, 11, 14, 10, 0)), dt(2026, 11, 16, 8, 30))    # sabato -> lunedì
            self.assertEqual(len(servizi._slot_del_giorno(dt(2026, 11, 16).date())), 16)  # 8 + 8 al giorno

    def test_avvio_mette_in_calendario_e_scala_se_occupato(self):
        vid = self.abbina()
        with self.app.app_context():
            v2 = Veicolo(vin="WVWZZZ1KZAW000999", marca="Volkswagen", modello="Polo", sede=Sede.query.filter_by(nome="Sede A").one(),
                         condizione="nuovo")
            db.session.add(v2)
            db.session.commit()
            vid2 = v2.id
        self.c.post(f"/veicolo/{vid}/preparazione")
        self.c.post(f"/veicolo/{vid2}/preparazione")
        with self.app.app_context():
            a, b = (Preparazione.query.filter_by(veicolo_id=x).one().pronta_entro_at for x in (vid, vid2))
            self.assertGreaterEqual(a, adesso() + timedelta(days=10) - timedelta(minutes=1))
            self.assertLess(a.weekday(), 5)
            self.assertIn((a.hour, a.minute), [(t.hour, t.minute) for t in servizi._slot_del_giorno(a.date())])
            self.assertGreater(b, a)  # stesso momento: la seconda scala allo slot libero successivo
        self.assertRegex(self.c.get("/preparazione").get_data(as_text=True), r"\d{2}:\d{2}–\d{2}:\d{2}")  # orario in calendario


class TestConsegna(Base):
    """Auto pronta: sede di consegna, ultimo DDT se è altrove, consegna e archivio con calendario."""
    def pronta(self):
        vid = self.abbina()
        self.c.post(f"/veicolo/{vid}/preparazione")
        with self.app.app_context():
            pid = Preparazione.query.one().id
        for _ in range(4):
            self.avanza(pid)
        with self.app.app_context():
            self.assertEqual(db.session.get(Veicolo, vid).fase, "pronta")
        return vid

    def test_in_preparazione_niente_ddt(self):
        vid = self.abbina()
        self.c.post(f"/veicolo/{vid}/preparazione")
        self.assertNotIn("Sposta l'auto", self.c.get(f"/veicolo/{vid}").get_data(as_text=True))
        self.parti(vid, "Carrozzeria B")
        with self.app.app_context():
            self.assertEqual(Ddt.query.count(), 0)

    def test_ultimo_ddt_verso_la_sede_di_consegna(self):
        vid = self.pronta()
        with self.app.app_context():
            altra = Sede(nome="Sede E", tipo="propria", lat=45.3, lon=12.3)
            db.session.add(altra)
            db.session.commit()
            eid = altra.id
        self.c.post(f"/veicolo/{vid}/consegna/sede", data={"sede_id": eid})
        pagina = self.c.get(f"/veicolo/{vid}").get_data(as_text=True)
        self.assertIn("Emetti l'ultimo DDT", pagina)
        self.parti(vid, "Carrozzeria B")  # un'auto pronta non va altrove
        with self.app.app_context():
            self.assertEqual(Ddt.query.count(), 0)
        self.c.post(f"/veicolo/{vid}/consegna", data={"lat": "45.0", "lon": "12.0"})  # non è ancora nella sede di consegna
        self.c.post(f"/veicolo/{vid}/partenza", data=dict(self.dati("Sede E", causale="Trasferimento tra sedi",
                                                                    lavorazione="Nessuna (solo trasferimento)")))
        d = self.ddt()
        # in viaggio con l'ultimo DDT resta tra le pronte e in stock: esce solo alla consegna
        pronte = self.c.get("/preparazione?vista=pronte").get_data(as_text=True)
        self.assertIn("Volkswagen Golf", pronte)
        self.assertIn("con l'ultimo DDT", pronte)
        self.assertIn("ultimo DDT, poi consegna", self.c.get("/stock").get_data(as_text=True))
        self.assertIn("in viaggio con l'ultimo DDT", self.c.get(f"/veicolo/{vid}").get_data(as_text=True))
        self.arrivo(d)
        with self.app.app_context():
            v = db.session.get(Veicolo, vid)
            self.assertEqual((v.fase, v.sede.nome), ("pronta", "Sede E"))
        self.assertIn("Inserisci la targa", self.c.get(f"/veicolo/{vid}").get_data(as_text=True))
        self.c.post(f"/veicolo/{vid}/consegna", data={"lat": "45.0", "lon": "12.0"})  # senza targa non si consegna
        with self.app.app_context():
            self.assertEqual(db.session.get(Veicolo, vid).stato, "in_sede")
        self.c.post(f"/veicolo/{vid}/dati", data={"targa": "GH123AB"})
        self.c.post(f"/veicolo/{vid}/consegna", data={"lat": "45.0", "lon": "12.0"})
        with self.app.app_context():
            v = db.session.get(Veicolo, vid)
            self.assertEqual(v.stato, "consegnato")
            mese = f"{v.consegnato_at:%Y-%m}"
        cal = self.c.get(f"/preparazione?vista=consegnate&modo=calendario&mese={mese}").get_data(as_text=True)
        self.assertIn("cal-auto", cal)
        self.assertIn("Volkswagen Golf", self.c.get("/preparazione?vista=consegnate&q=000123").get_data(as_text=True))
        self.assertIn("Nessuna auto consegnata con questi filtri",
                      self.c.get("/preparazione?vista=consegnate&dal=2000-01-01&al=2000-01-02").get_data(as_text=True))


class TestRegole0311Sera(Base):
    """Orario della preparazione fisso, appuntamenti a slot, numeri che filtrano, filtri a pulsanti."""
    def test_orario_preparazione_non_si_sposta_e_ritardo(self):
        vid = self.abbina()
        self.c.post(f"/veicolo/{vid}/preparazione")
        with self.app.app_context():
            prep = Preparazione.query.one()
            fissato = prep.pronta_entro_at
            self.assertIsNotNone(fissato)
            pid = prep.id
        self.c.post(f"/preparazione/{pid}/scadenza", data={"pronta_entro": "2030-01-07T10:00"})
        with self.app.app_context():
            self.assertEqual(db.session.get(Preparazione, pid).pronta_entro_at, fissato)
            prep = db.session.get(Preparazione, pid)
            prep.pronta_entro_at = datetime(2020, 1, 6, 9, 0)  # orario passato: in ritardo
            db.session.commit()
        pagina = self.c.get("/preparazione").get_data(as_text=True)
        self.assertIn("in ritardo di", pagina.lower())
        self.assertNotIn('name="pronta_entro" value="2020', pagina)  # niente campo per spostarlo
        self.assertIn("In preparazione", pagina)  # colonna "da quanto" (14/11/2026)
        self.assertIn("Volkswagen Golf", self.c.get("/preparazione?stato=ritardo").get_data(as_text=True))

    def test_consegna_senza_appuntamento(self):
        """Getvingo calendarizza solo le preparazioni: per la consegna si indica la sede, il giorno lo
        fissa la concessionaria in un altro portale."""
        vid = TestConsegna.pronta(self)
        sid = self._id(Sede, nome="Sede A")
        pagina = self.c.get(f"/veicolo/{vid}").get_data(as_text=True)
        self.assertNotIn("data-scegli-slot", pagina)
        self.assertIn("Indica la sede di consegna", pagina)
        self.c.post(f"/veicolo/{vid}/consegna/sede", data={"sede_id": sid, "prevista": "2030-01-07T09:30"})
        with self.app.app_context():
            v = db.session.get(Veicolo, vid)
            self.assertEqual((v.consegna_sede_id, v.consegna_prevista_at), (sid, None))
        cal = self.c.get("/preparazione?vista=corso&modo=calendario&mese=2030-01").get_data(as_text=True)
        self.assertNotIn("consegna_prevista", cal)
        self.assertNotIn("Consegna prevista", self.c.get("/").get_data(as_text=True))

    def test_numeri_lavorazioni_filtrano(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        self.arrivo(self.ddt())
        self.assertIn("Volkswagen Golf", self.c.get("/lavorazioni?stato=corso").get_data(as_text=True))
        vuota = self.c.get("/lavorazioni?stato=ritardo").get_data(as_text=True)
        self.assertIn("Nessuna auto in ritardo", vuota)
        self.assertIn('class="stato-voce ritardo attivo', vuota)
        self.assertNotIn("dai fornitori</span>", vuota)  # il totale non c'è più: solo i 3 stati
        self.assertIn('class="pillole-tipi"', vuota)  # tipi di lavorazione a pillole (14/11/2026)
        self.assertNotIn("<span>in preparazione</span>", self.c.get("/preparazione").get_data(as_text=True))

    def test_stock_sedi_a_pulsanti_filtri_a_menu(self):
        self.abbina()
        stock = self.c.get("/stock").get_data(as_text=True)
        self.assertIn('class="pillole-sedi" id="scegli-piazzale"', stock)  # sedi a pillole (14/11/2026)
        self.assertNotIn('<select name="marca"', stock)  # 13/11/2026: marca, modello, colore si cercano
        self.assertIn('id="cerca-stock"', stock)


class TestCalendarioETarga(Base):
    def test_feste_e_giorni_chiusi_saltati(self):
        from getvingo.models import GiornoChiuso
        with self.app.app_context():
            # 24/12/2026 è giovedì: dopo l'ultimo slot, 25 e 26 sono feste, poi sabato e domenica
            self.assertEqual(servizi.primo_slot_libero(datetime(2026, 12, 24, 19, 0)), datetime(2026, 12, 28, 8, 30))
            self.assertEqual(servizi.festivita(datetime(2027, 3, 29).date()), "Lunedì dell'Angelo")
            db.session.add(GiornoChiuso(data=datetime(2026, 12, 28).date(), motivo="Ponte"))
            db.session.commit()
            self.assertEqual(servizi.primo_slot_libero(datetime(2026, 12, 24, 19, 0)), datetime(2026, 12, 29, 8, 30))
        r = self.c.post("/admin/chiusure", data={"dal": "2030-04-26", "al": "2030-04-27", "motivo": "Patrono"})
        self.assertEqual(r.status_code, 302)
        with self.app.app_context():
            self.assertEqual(GiornoChiuso.query.filter(GiornoChiuso.motivo == "Patrono").count(), 2)
        pagina = self.c.get("/admin/chiusure").get_data(as_text=True)
        self.assertIn("Patrono", pagina)
        self.assertIn("Natale", pagina)

    def test_targa_con_formato_insolito_va_confermata(self):
        vid = self.abbina()
        self.c.post(f"/veicolo/{vid}/dati", data={"targa": "TV123456"})
        with self.app.app_context():
            self.assertFalse(db.session.get(Veicolo, vid).targa)  # non salvata senza conferma
        self.c.post(f"/veicolo/{vid}/dati", data={"targa": "TV123456", "targa_ok": "1"})
        with self.app.app_context():
            self.assertEqual(db.session.get(Veicolo, vid).targa, "TV123456")


class TestRegoleLavorazioneECalendario(Base):
    def test_la_concessionaria_non_chiude_la_lavorazione(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        d = self.ddt()
        self.arrivo(d)
        self.fine_lavori(d)  # admin della concessionaria: non può
        with self.app.app_context():
            self.assertIsNone(self.mov(d).lavorazione_completata_at)
        pagina = self.c.get(f"/veicolo/{vid}").get_data(as_text=True)
        self.assertIn("paraurti", pagina)  # si vede la lavorazione in corso
        self.assertNotIn("Lavorazione completata</button>", pagina)
        self.entra("carr")
        self.fine_lavori(d)
        with self.app.app_context():
            self.assertIsNotNone(self.mov(d).lavorazione_completata_at)

    def test_calendario_preparazione_e_oggi_in_panoramica(self):
        from getvingo.models import adesso
        vid = self.abbina()
        with self.app.app_context():
            # l'orario scelto a mano va dal prossimo giorno lavorativo (14/11/2026, servizi.intervallo_slot_scelta):
            # prima il test proponeva oggi e passava solo quando oggi non restavano slot
            slot = servizi.primo_slot_libero(servizi.intervallo_slot_scelta()[0])
        self.c.post(f"/veicolo/{vid}/preparazione", data={"pronta_entro": slot.strftime("%Y-%m-%dT%H:%M")})
        with self.app.app_context():
            self.assertEqual(Preparazione.query.one().pronta_entro_at, slot)
        cal = self.c.get(f"/preparazione?vista=corso&modo=calendario&mese={slot:%Y-%m}").get_data(as_text=True)
        self.assertIn("cal-auto ev pronta_entro", cal)
        if slot.date() == adesso().date():
            home = self.c.get("/").get_data(as_text=True)
            self.assertIn("cal-voce preparazione", home)  # 14/11 sera: sta in "Pronte oggi", non in Da fare

    def test_preparazione_solo_negli_slot_di_30_minuti(self):
        vid = self.abbina()
        with self.app.app_context():
            giorno = servizi.giorno_lavorativo(3)  # 14/11/2026: si sceglie tra 1 e 10 giorni lavorativi
            lontano = servizi.giorno_lavorativo(15)
        g_ = giorno.isoformat()
        for fuori in (g_ + "T08:00", g_ + "T12:30", g_ + "T13:00", g_ + "T09:15", g_ + "T18:30",  # fuori dagli slot
                      lontano.isoformat() + "T09:00"):                                          # oltre 10 giorni lavorativi
            self.c.post(f"/veicolo/{vid}/preparazione", data={"modo_orario": "scelgo", "pronta_entro": fuori})
            with self.app.app_context():
                self.assertEqual(Preparazione.query.count(), 0, fuori)
        with self.app.app_context():
            slot = servizi._slot_del_giorno(datetime(2030, 1, 7).date())  # un lunedì
            self.assertEqual(len(slot), 16)  # 8 la mattina e 8 il pomeriggio
            self.assertEqual((slot[0].time(), slot[7].time(), slot[8].time(), slot[15].time()),
                             (datetime(1, 1, 1, 8, 30).time(), datetime(1, 1, 1, 12, 0).time(),
                              datetime(1, 1, 1, 14, 30).time(), datetime(1, 1, 1, 18, 0).time()))
        self.c.post(f"/veicolo/{vid}/preparazione", data={"modo_orario": "scelgo", "pronta_entro": g_ + "T18:00"})  # ultimo slot
        with self.app.app_context():
            self.assertEqual(Preparazione.query.one().pronta_entro_at, datetime.combine(giorno, datetime(1, 1, 1, 18, 0).time()))

    def test_orario_automatico_a_10_giorni_lavorativi_ed_elimina(self):
        vid = self.abbina()
        self.c.post(f"/veicolo/{vid}/preparazione", data={"modo_orario": "auto"})
        with self.app.app_context():
            p = Preparazione.query.one()
            self.assertEqual(p.pronta_entro_at.date(), servizi.giorno_lavorativo(10))
            pid = p.id
        self.c.post(f"/preparazione/{pid}/elimina")  # amministratore: la preparazione sparisce
        with self.app.app_context():
            self.assertEqual(Preparazione.query.count(), 0)
            self.assertEqual(db.session.get(Veicolo, vid).fase, "in_sede")


class TestLoghiMarche(Base):
    def test_logo_di_una_marca_nuova_si_scarica_da_solo(self):
        from getvingo import marchi
        self.app.instance_path = tempfile.mkdtemp()  # i loghi scaricati non toccano la cartella vera
        self.app.config["MARCHI_SCARICA"] = True
        chiesti = []
        originale = marchi._scarica
        marchi._scarica = lambda indirizzo: (chiesti.append(indirizzo), b"<svg xmlns='http://www.w3.org/2000/svg'/>")[1]
        try:
            self.c.post("/piazzale/nuova", data={"vin": VIN, "marca": "Lynk & Co", "modello": "01", "tag": "ABCD2345", "condizione": "nuovo",
                                                 "colore": "Nero", "versione": "1.5 PHEV", "anno": "2024", "alimentazione": "Benzina",
                                                 "sede_id": self._id(Sede, nome="Sede A")})
        finally:
            marchi._scarica = originale
        self.assertTrue(chiesti and "simple-icons" in chiesti[0])
        self.assertIn("/marchi/lynk-co.svg", self.c.get("/stock").get_data(as_text=True))
        self.assertEqual(self.c.get("/marchi/lynk-co.svg").status_code, 200)


class TestLoghiUfficiali(Base):
    def test_carica_logo_ufficiale_e_precedenza(self):
        self.app.instance_path = tempfile.mkdtemp()
        self.abbina()  # Volkswagen
        pagina = self.c.get("/admin/marchi").get_data(as_text=True)
        self.assertIn("Volkswagen", pagina)
        svg = b"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 10 10'><circle r='5'/></svg>"
        self.c.post("/admin/marchi", data={"marca": "Volkswagen", "file": (io.BytesIO(svg), "vw.svg")},
                    content_type="multipart/form-data")
        self.assertIn("Ufficiale · caricato in Gestione", self.c.get("/admin/marchi").get_data(as_text=True))
        self.assertIn("/marchi/ufficiali/volkswagen.svg", self.c.get("/stock").get_data(as_text=True))
        r = self.c.get("/marchi/ufficiali/volkswagen.svg")
        self.assertEqual(r.status_code, 200)
        self.assertIn("default-src 'none'", r.headers["Content-Security-Policy"])
        # un SVG con codice viene rifiutato
        cattivo = b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>"
        self.c.post("/admin/marchi", data={"marca": "Volkswagen", "file": (io.BytesIO(cattivo), "x.svg")},
                    content_type="multipart/form-data")
        self.assertEqual(self.c.get("/marchi/ufficiali/volkswagen.svg").data, svg)
        self.entra("ufficio")
        self.assertNotEqual(self.c.get("/admin/marchi").status_code, 200)  # solo admin


class TestCampiDdtEFiltri(Base):
    def test_ddt_solo_con_tutti_i_campi(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B", mezzo="")                      # manca la modalità di trasporto
        self.parti(vid, "Carrozzeria B", lavorazione_note="")           # c'è una lavorazione ma niente dettagli
        with self.app.app_context():
            self.assertEqual(Ddt.query.count(), 0)
        self.parti(vid, "Carrozzeria B", mezzo="Bisarca")
        d = self.ddt()
        with self.app.app_context():
            self.assertEqual(self.mov(d).mezzo, "Bisarca")
        self.assertIn("Bisarca", self.c.get(f"/ddt/{d}").get_data(as_text=True))

    def test_arrivati_fuori_da_in_corso_e_lavorazioni_senza_trasferimenti(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B", causale="Trasferimento tra sedi", lavorazione="Nessuna (solo trasferimento)",
                   lavorazione_note="")
        d = self.ddt()
        self.arrivo(d)
        self.assertNotIn(f"/ddt/{d}\"", self.c.get("/ddt").get_data(as_text=True))          # "In corso"
        # 16/11/2026: arrivato da un partner → "Arrivati a destinazione", non negli altri arrivati
        self.assertIn(f"/ddt/{d}\"", self.c.get("/ddt?stato=a_lavorazione").get_data(as_text=True))
        self.assertNotIn(f"/ddt/{d}\"", self.c.get("/ddt?stato=chiuso").get_data(as_text=True))
        self.assertNotIn(f"/ddt/{d}\"", self.c.get("/ddt?stato=in_sede").get_data(as_text=True))
        self.assertNotIn(f"/ddt/{d}\"", self.c.get("/ddt?stato=archiviati").get_data(as_text=True))
        self.assertNotIn("Volkswagen Golf", self.c.get("/lavorazioni").get_data(as_text=True))       # solo trasferimento

    def test_filtro_vetture_commerciali_in_preparazione(self):
        vid = self.abbina()
        self.c.post(f"/veicolo/{vid}/preparazione")
        self.assertIn("Volkswagen Golf", self.c.get("/preparazione?tipologia=vettura").get_data(as_text=True))
        self.assertNotIn("Volkswagen Golf", self.c.get("/preparazione?tipologia=commerciale").get_data(as_text=True))


class TestNuovoUsato(Base):
    def test_scelta_obbligatoria_e_mostrata_ovunque(self):
        dati = {"vin": VIN, "marca": "Volkswagen", "modello": "Golf", "tag": "ABCD2345", "sede_id": self._id(Sede, nome="Sede A"),
                "colore": "Bianco", "versione": "1.5 eTSI Life", "anno": "2024", "alimentazione": "Benzina"}
        self.c.post("/piazzale/nuova", data=dati)  # senza nuova/usata non entra
        with self.app.app_context():
            self.assertEqual(Veicolo.query.count(), 0)
        self.c.post("/piazzale/nuova", data=dict(dati, condizione="usato", km="30000", targa="GH124AB"))
        with self.app.app_context():
            vid = Veicolo.query.one().id
        self.assertIn("badge usato", self.c.get("/stock").get_data(as_text=True))          # al posto di "In sede"
        self.assertIn('badge usato', self.c.get(f"/veicolo/{vid}").get_data(as_text=True))  # nella carta dell'auto
        self.parti(vid, "Carrozzeria B")
        d = self.ddt()
        self.assertIn('class="condizione usato"', self.c.get(f"/ddt/{d}").get_data(as_text=True))
        self.assertTrue(self.c.get(f"/ddt/{d}.pdf").data.startswith(b"%PDF"))


class TestDemo(unittest.TestCase):
    """La demo usa i servizi veri: se una regola nuova la rompe, questo test lo dice subito."""
    def test_la_demo_si_carica_con_ogni_situazione(self):
        from getvingo import demo
        app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://", "SECRET_KEY": "t",
                          "FOTO_DIR": tempfile.mkdtemp(), "ARCHIVIO_DIR": tempfile.mkdtemp()})
        with app.app_context():
            demo.carica()
            g.org_id = 1
            fasi = {v.fase for v in Veicolo.query}
            self.assertEqual(fasi, {"in_sede", "in_viaggio", "da_ritirare", "lavorazione", "preparazione", "pronta",
                                    "consegnato"})
            self.assertTrue(any(d.multiplo for d in Ddt.query))
            self.assertEqual({v.condizione for v in Veicolo.query}, {"nuovo", "usato", "importato"})


class TestPagineDemoPulite(unittest.TestCase):
    """Ogni ruolo apre le pagine principali e le schede delle auto che vede: niente errori né "None" a video,
    e il pulsante Indietro del fornitore non porta allo Stock (che per lui è vietato)."""
    def test_pagine_per_ruolo(self):
        import re
        from getvingo import demo
        app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://", "SECRET_KEY": "t",
                          "CSRF_ATTIVO": False, "FOTO_DIR": tempfile.mkdtemp(), "ARCHIVIO_DIR": tempfile.mkdtemp()})
        with app.app_context():
            demo.carica()
        auth._falliti.clear()
        for ruolo in ("admin", "ufficio", "autista", "venditore", "preparatore", "responsabile", "carrozzeria", "officina"):
            c = app.test_client()
            c.post("/login", data={"email": f"{ruolo}@demo.it", "password": "demo"})
            home = c.get("/").get_data(as_text=True)
            pagine = ["/", "/ddt", "/password"] + (["/stock", "/lavorazioni", "/preparazione", "/danni"]
                                                  if ruolo not in ("carrozzeria", "officina", "venditore") else [])
            if ruolo == "venditore":  # 23/11/2026: niente movimentazioni né gestione dello stock
                pagine += ["/stock", "/consegne"]
                for vietata in ("/lavorazioni", "/preparazione", "/danni"):
                    self.assertEqual(c.get(vietata).status_code, 403, vietata)
            pagine += sorted(set(re.findall(r'href="(/veicolo/\d+)"', home)))[:8]
            pagine += sorted(set(re.findall(r'href="(/ddt/\d+)"', c.get("/ddt").get_data(as_text=True))))[:8]
            for p in pagine:
                r = c.get(p)
                self.assertEqual(r.status_code, 200, f"{ruolo} {p}")
                testo = re.sub(r"<[^>]+>", " ", r.get_data(as_text=True))
                self.assertNotRegex(testo, r"\bNone\b|\bundefined\b|\bnan\b", f"{ruolo} {p}")
                if ruolo in ("carrozzeria", "officina") and p.startswith("/veicolo/"):
                    self.assertNotIn('class="torna-indietro" href="/stock"', r.get_data(as_text=True))


class TestAccessi(Base):
    """Recupero password, inviti, sessioni dopo il cambio password, Pannello Getvingo e sospensione."""
    def setUp(self):
        super().setUp()
        self.app.config.update(POSTA_ATTIVA=True, GESTORI="admin@t.it", BASE_URL="https://getvingo.com")
        self.c.post("/piattaforma/1/entra")  # il gestore apre la vista della sua concessionaria
        self.posta = self.app.extensions.setdefault("posta_inviata", [])
        self.posta.clear()

    def _link(self, email):
        import re
        ultima = [m for m in self.posta if m["a"] == email][-1]
        return re.search(r"https://getvingo\.com(/imposta-password/\S+)", ultima["testo"]).group(1)

    def test_recupero_password(self):
        self.c.post("/logout")
        r = self.c.post("/password-dimenticata", data={"email": "Autista@t.it"})
        self.assertIn("tra poco ti arriva", r.get_data(as_text=True))
        link = self._link("autista@t.it")
        # stessa risposta per un'email sconosciuta, e nessuna email
        n = len(self.posta)
        r = self.c.post("/password-dimenticata", data={"email": "nessuno@t.it"})
        self.assertIn("tra poco ti arriva", r.get_data(as_text=True))
        self.assertEqual(len(self.posta), n)
        self.assertEqual(self.c.get(link).status_code, 200)
        self.assertEqual(self.c.post(link, data={"nuova": "corta", "conferma": "corta"}).status_code, 200)
        r = self.c.post(link, data={"nuova": "Xnuovapass1!", "conferma": "Xnuovapass1!"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.c.get("/").status_code, 200)  # è dentro
        self.assertEqual(self.posta[-1]["oggetto"], "Getvingo: la tua password è stata cambiata")
        # il link si usa una volta sola, la vecchia password non vale più, la nuova sì
        r = self.c.get(link)
        self.assertEqual(r.status_code, 410)
        self.assertIn("già stato usato", r.get_data(as_text=True))
        self.c.post("/logout")
        self.c.post("/login", data={"email": "autista@t.it", "password": "pw"})
        self.assertEqual(self.c.get("/ddt").status_code, 302)
        self.c.post("/login", data={"email": "autista@t.it", "password": "Xnuovapass1!"})
        self.assertEqual(self.c.get("/").status_code, 200)

    def test_link_scaduto_e_falso(self):
        from getvingo import accessi
        self.c.post("/password-dimenticata", data={"email": "autista@t.it"})
        link = self._link("autista@t.it")
        vecchia = accessi.DURATA["recupero"]
        accessi.DURATA["recupero"] = -1
        try:
            self.assertIn("scaduto", self.c.get(link).get_data(as_text=True))
        finally:
            accessi.DURATA["recupero"] = vecchia
        self.assertEqual(self.c.get(link[:-3] + "abc").status_code, 410)

    def test_link_sempre_con_indirizzo_pubblico(self):
        """Un Host falso nella richiesta non deve finire nel link dell'email."""
        self.c.post("/password-dimenticata", data={"email": "autista@t.it"}, headers={"Host": "sito-falso.com",
                                                                                    "X-Forwarded-Host": "sito-falso.com"})
        self.assertNotIn("sito-falso", self.posta[-1]["testo"])
        self.assertIn("https://getvingo.com/imposta-password/", self.posta[-1]["testo"])

    def test_senza_email_configurata(self):
        self.app.config["POSTA_ATTIVA"] = False
        r = self.c.get("/password-dimenticata")
        self.assertIn("Chiedi all'amministratore", r.get_data(as_text=True))
        self.c.post("/password-dimenticata", data={"email": "autista@t.it"})
        self.assertEqual(self.posta, [])
        # l'admin crea un utente: niente email, ma il link da copiare
        r = self.c.post("/admin/aziende/concessionaria", data={"azione": "utente", "nome": "Nuovo Autista",
                                                              "email": "nuovo@t.it", "ruolo": "consegne"})
        testo = r.get_data(as_text=True)
        self.assertIn("non è ancora attivo", testo)
        self.assertIn("https://getvingo.com/imposta-password/", testo)

    def test_invito_utente_nuovo(self):
        r = self.c.post("/admin/aziende/concessionaria", data={"azione": "utente", "nome": "Luca Bianchi",
                                                              "email": "Luca@t.it", "ruolo": "backoffice"})
        self.assertIn("Email mandata", r.get_data(as_text=True))
        with self.app.app_context():
            u = Utente.query.filter_by(email="luca@t.it").one()
            self.assertTrue(u.invito_in_attesa)
            self.assertEqual(u.ruolo, "backoffice")
        self.assertIn("Invito in attesa", self.c.get("/admin/aziende/concessionaria").get_data(as_text=True))
        link = self._link("luca@t.it")
        self.c.post("/logout")
        self.assertIn("Benvenuto, Luca Bianchi", self.c.get(link).get_data(as_text=True))
        n = len(self.posta)
        self.c.post(link, data={"nuova": "Xchiave-L1!", "conferma": "Xchiave-L1!"})
        self.assertEqual(len(self.posta), n)  # al primo accesso niente avviso di "password cambiata"
        self.assertEqual(self.c.get("/").status_code, 200)
        with self.app.app_context():
            u = Utente.query.filter_by(email="luca@t.it").one()
            self.assertFalse(u.invito_in_attesa)
            self.assertIsNotNone(u.ultimo_accesso_at)

    def test_invito_fornitore_e_rinvio(self):
        carr = self._id(Sede, nome="Carrozzeria B")
        self.c.post(f"/admin/aziende/fornitore/{carr}", data={"azione": "utente", "nome": "Gino", "email": "gino@t.it"})
        uid = self._id(Utente, email="gino@t.it")
        with self.app.app_context():
            self.assertEqual(db.session.get(Utente, uid).ruolo, "fornitore")
            self.assertEqual(db.session.get(Utente, uid).sede_id, carr)
        r = self.c.post(f"/admin/utenti/{uid}", data={"azione": "link"})
        self.assertIn("Invito per Gino", r.get_data(as_text=True))
        # utente già entrato: il link è per una nuova password
        r = self.c.post(f"/admin/utenti/{self._id(Utente, email='autista@t.it')}", data={"azione": "link"})
        self.assertIn("Nuova password per Autista", r.get_data(as_text=True))
        self.assertEqual(self.posta[-1]["oggetto"], "Getvingo: reimposta la tua password")

    def test_cambio_password_scollega_gli_altri_dispositivi(self):
        altro = self.app.test_client()
        altro.post("/login", data={"email": "admin@t.it", "password": "pw"})
        self.assertEqual(altro.get("/piattaforma/").status_code, 200)  # il gestore atterra sulla console
        self.c.post("/password", data={"attuale": "pw", "nuova": "Xnuovapw12!", "conferma": "Xnuovapw12!"})
        self.assertEqual(self.c.get("/").status_code, 200)   # chi l'ha cambiata resta dentro
        self.assertIn("/login", altro.get("/piattaforma/").headers.get("Location", ""))  # l'altro dispositivo è fuori

    def test_pannello_solo_per_il_gestore(self):
        self.entra("ufficio")
        self.assertEqual(self.c.get("/piattaforma/").status_code, 404)
        self.assertNotIn("Console Getvingo", self.c.get("/").get_data(as_text=True))
        self.entra("admin")
        self.assertIn("Torna alla console Getvingo", self.c.get("/").get_data(as_text=True))
        self.assertEqual(self.c.get("/piattaforma/").status_code, 200)

    def test_nuova_concessionaria_separata_e_sospesa(self):
        self.abbina()  # un'auto nella concessionaria del gestore
        r = self.c.post("/piattaforma/nuova", data={"ragione_sociale": "Rossi Auto S.r.l.", "nome": "Mara Rossi",
                                                    "email": "mara@rossi.it", **INDIRIZZO, **FISCALI})
        self.assertIn("Invito per Mara Rossi", r.get_data(as_text=True))
        with self.app.app_context():
            org = Organizzazione.query.filter_by(nome="Rossi Auto S.r.l.").one()
            admin = Utente.query.execution_options(tutte_le_organizzazioni=True).filter_by(email="mara@rossi.it").one()
            self.assertEqual((admin.org_id, admin.ruolo, admin.invito_in_attesa), (org.id, "admin", True))
            az = Azienda.query.execution_options(tutte_le_organizzazioni=True).filter_by(org_id=org.id).one()
            self.assertEqual((az.piva, az.indirizzo, az.comune), ("01234567897", "Via Roma 12", "Ponzano Veneto"))
            legale = Sede.query.execution_options(tutte_le_organizzazioni=True).filter_by(org_id=org.id, sede_legale=True).one()
            self.assertEqual((legale.tipo, legale.indirizzo_completo), ("propria", "Via Roma 12, 31050 Ponzano Veneto (TV), Italia"))
            org_id = org.id
        # il gestore resta nella sua concessionaria
        self.assertIn("Golf", self.c.get("/stock").get_data(as_text=True))
        pannello = self.c.get("/piattaforma/").get_data(as_text=True)
        self.assertIn("Rossi Auto S.r.l.", pannello)
        # l'amministratore nuovo entra dal link e non vede nulla dell'altra concessionaria
        link = self._link("mara@rossi.it")
        mara = self.app.test_client()
        mara.post(link, data={"nuova": "Xchiave-M1!", "conferma": "Xchiave-M1!"})
        self.assertEqual(mara.get("/").status_code, 200)
        self.assertNotIn("Golf", mara.get("/stock").get_data(as_text=True))
        self.assertEqual(mara.get(f"/veicolo/{self._id(Veicolo, vin=VIN)}").status_code, 404)
        self.assertEqual(mara.get("/piattaforma/").status_code, 404)
        # sospesa: fuori subito, non rientra e i link non valgono
        self.c.post(f"/piattaforma/{org_id}/stato")
        self.assertEqual(mara.get("/ddt").status_code, 302)
        r = mara.post("/login", data={"email": "mara@rossi.it", "password": "Xchiave-M1!"})
        self.assertIn("sospeso", r.get_data(as_text=True))
        self.c.post("/password-dimenticata", data={"email": "mara@rossi.it"})
        self.assertEqual(len([m for m in self.posta if m["a"] == "mara@rossi.it"]), 1)  # solo l'invito iniziale
        # riattivata: rientra
        self.c.post(f"/piattaforma/{org_id}/stato")
        mara.post("/login", data={"email": "mara@rossi.it", "password": "Xchiave-M1!"})
        self.assertEqual(mara.get("/").status_code, 200)

    def test_il_gestore_non_sospende_la_propria(self):
        self.c.post("/piattaforma/1/stato")
        with self.app.app_context():
            self.assertTrue(db.session.get(Organizzazione, 1).attiva)

    def test_email_duplicata_nuova_concessionaria(self):
        r = self.c.post("/piattaforma/nuova", data={"ragione_sociale": "Doppia", "nome": "X", "email": "autista@t.it",
                                                    **INDIRIZZO, **FISCALI})
        self.assertIn("Email già registrata", r.get_data(as_text=True))
        with self.app.app_context():
            self.assertIsNone(Organizzazione.query.filter_by(nome="Doppia").first())


class TestUtenzaMaster(Base):
    """Il gestore entra in qualsiasi concessionaria come amministratore ("Supporto Getvingo"), vede e
    modifica tutto, e torna al Pannello. Nessun altro può usare quell'accesso."""
    def setUp(self):
        super().setUp()
        self.app.config.update(POSTA_ATTIVA=False, GESTORI="admin@t.it", BASE_URL="https://getvingo.com")
        self.c.post("/piattaforma/1/entra")  # il gestore apre la vista della sua concessionaria
        with self.app.app_context():
            org2 = servizi.crea_organizzazione("Altra Auto S.r.l.", "admin@altra.it", "Xpassword2!")
            db.session.add_all([Sede(nome="Sede Altra", tipo="propria"), Tag(codice="ZZZZ9999")])
            db.session.add(Veicolo(vin="ZFA31200000123456", marca="Fiat", modello="Panda", condizione="nuovo",
                                   sede=Sede.query.filter_by(nome="Sede Altra").first(), stato="in_sede"))
            db.session.commit()
            org2.assistenza_consentita = True  # il cliente ha consentito l'assistenza (test del consenso a parte)
            db.session.commit()
            self.org2 = org2.id
            self.v2 = Veicolo.query.filter_by(vin="ZFA31200000123456").one().id

    def test_entra_vede_modifica_e_torna(self):
        self.abbina()
        self.assertEqual(self.c.get(f"/veicolo/{self.v2}").status_code, 404)  # da gestore, nella sua: non la vede
        r = self.c.post(f"/piattaforma/{self.org2}/entra")
        self.assertEqual(r.status_code, 302)
        home = self.c.get("/").get_data(as_text=True)
        self.assertIn("Sei dentro <b>Altra Auto S.r.l.</b> come Supporto Getvingo", home)
        stock = self.c.get("/stock").get_data(as_text=True)
        self.assertIn("Panda", stock)
        self.assertNotIn("Golf", stock)  # i dati della concessionaria del gestore restano fuori
        self.assertEqual(self.c.get(f"/veicolo/{self.v2}").status_code, 200)
        # modifica: aggiunge un utente al cliente (resta del cliente)
        self.c.post("/admin/aziende/concessionaria", data={"azione": "utente", "nome": "Nuovo Altra",
                                                          "email": "nuovo@altra.it", "ruolo": "backoffice"})
        with self.app.app_context():
            u = Utente.query.execution_options(tutte_le_organizzazioni=True).filter_by(email="nuovo@altra.it").one()
            self.assertEqual(u.org_id, self.org2)
            sup = Utente.query.execution_options(tutte_le_organizzazioni=True).filter_by(supporto=True).one()
            self.assertEqual((sup.org_id, sup.ruolo, sup.nome), (self.org2, "admin", "Supporto Getvingo"))
        # il cliente vede il supporto nel suo elenco, ma non può aprirlo
        gruppo = self.c.get("/admin/aziende/concessionaria").get_data(as_text=True)
        self.assertIn("Accesso dell'assistenza Getvingo", gruppo)
        self.assertEqual(self.c.get(f"/admin/utenti/{sup.id}").status_code, 302)
        # torna al Pannello con il proprio account
        self.assertEqual(self.c.post("/piattaforma/torna").headers["Location"], f"/piattaforma/cliente/{self.org2}?scheda=assistenza")
        self.assertEqual(self.c.get("/stock").status_code, 302)  # di nuovo nella console
        self.c.post("/piattaforma/1/entra")                       # vista della propria concessionaria
        self.assertIn("Golf", self.c.get("/stock").get_data(as_text=True))
        self.assertEqual(self.c.get(f"/veicolo/{self.v2}").status_code, 404)

    def test_solo_il_gestore_puo_entrare(self):
        self.entra("ufficio")
        self.assertEqual(self.c.post(f"/piattaforma/{self.org2}/entra").status_code, 404)
        self.assertEqual(self.c.get(f"/veicolo/{self.v2}").status_code, 404)

    def test_il_supporto_non_entra_con_password_ne_link(self):
        self.c.post(f"/piattaforma/{self.org2}/entra")
        self.c.post("/piattaforma/torna")
        with self.app.app_context():
            sup = Utente.query.execution_options(tutte_le_organizzazioni=True).filter_by(supporto=True).one()
            sup.imposta_password("conosciuta1")
            db.session.commit()
            email = sup.email
        altro = self.app.test_client()
        altro.post("/login", data={"email": email, "password": "conosciuta1"})
        self.assertEqual(altro.get("/ddt").status_code, 302)
        self.app.config["POSTA_ATTIVA"] = True
        self.app.extensions.setdefault("posta_inviata", []).clear()
        altro.post("/password-dimenticata", data={"email": email})
        self.assertEqual(self.app.extensions["posta_inviata"], [])

    def test_se_non_e_piu_gestore_esce_subito(self):
        self.c.post(f"/piattaforma/{self.org2}/entra")
        self.app.config["GESTORI"] = ""
        self.assertEqual(self.c.get("/ddt").status_code, 302)
        self.assertEqual(self.c.get(f"/veicolo/{self.v2}").status_code, 302)

    def test_entra_anche_in_un_cliente_sospeso(self):
        self.c.post(f"/piattaforma/{self.org2}/stato")  # sospesa
        self.c.post(f"/piattaforma/{self.org2}/entra")
        testo = self.c.get("/").get_data(as_text=True)
        self.assertIn("accesso sospeso", testo)
        cliente = self.app.test_client()
        cliente.post("/login", data={"email": "admin@altra.it", "password": "Xpassword2!"})
        self.assertEqual(cliente.get("/ddt").status_code, 302)  # il cliente resta fuori

    def test_supporto_non_conta_tra_gli_utenti_del_cliente(self):
        self.c.post(f"/piattaforma/{self.org2}/entra")
        self.c.post("/piattaforma/torna")
        pannello = self.c.get("/piattaforma/").get_data(as_text=True)
        self.assertNotIn("supporto-", pannello)

    def _cliente(self):
        c = self.app.test_client()
        c.post("/login", data={"email": "admin@altra.it", "password": "Xpassword2!"})
        return c

    def test_senza_consenso_non_si_entra(self):
        cliente = self._cliente()
        cliente.post("/admin/assistenza", data={"consenti": "0"})
        r = self.c.post(f"/piattaforma/{self.org2}/entra")
        self.assertEqual(r.headers["Location"], f"/piattaforma/cliente/{self.org2}?scheda=assistenza")
        self.assertEqual(self.c.get(f"/veicolo/{self.v2}").status_code, 404)
        self.assertIn("non ha consentito l'assistenza",
                      self.c.get(f"/piattaforma/cliente/{self.org2}?scheda=assistenza").get_data(as_text=True).replace("&#39;", "'"))
        # il cliente lo riattiva: si entra
        cliente.post("/admin/assistenza", data={"consenti": "1"})
        self.c.post(f"/piattaforma/{self.org2}/entra")
        self.assertEqual(self.c.get(f"/veicolo/{self.v2}").status_code, 200)

    def test_tolto_il_consenso_il_gestore_torna_al_suo_account(self):
        self.abbina()
        self.c.post(f"/piattaforma/{self.org2}/entra")
        self._cliente().post("/admin/assistenza", data={"consenti": "0"})
        r = self.c.get("/stock")
        self.assertEqual(r.status_code, 302)  # di nuovo col suo account: la console
        self.assertIn("ha tolto il consenso", self.c.get(r.headers["Location"]).get_data(as_text=True))
        self.c.post("/piattaforma/1/entra")
        testo = self.c.get("/stock").get_data(as_text=True)
        self.assertIn("Golf", testo)            # la sua concessionaria
        self.assertNotIn("Panda", testo)

    def test_ingressi_registrati_e_visibili_al_cliente(self):
        self.app.config["POSTA_ATTIVA"] = True
        posta = self.app.extensions.setdefault("posta_inviata", [])
        posta.clear()
        self.c.post(f"/piattaforma/{self.org2}/entra")
        self.assertEqual([m["a"] for m in posta], ["admin@altra.it"])
        self.assertIn("accesso dell'assistenza", posta[0]["oggetto"])
        self.c.post("/piattaforma/torna")
        self.c.post("/piattaforma/1/entra")
        pagina = self._cliente().get("/admin/assistenza").get_data(as_text=True)
        self.assertIn("admin@t.it", pagina)
        self.assertIn("Assistenza consentita", pagina)
        # il registro è del cliente: non compare nella concessionaria del gestore
        self.assertIn("L'assistenza Getvingo non è mai entrata", self.c.get("/admin/assistenza").get_data(as_text=True))

    def test_il_supporto_non_cambia_il_consenso(self):
        self.c.post(f"/piattaforma/{self.org2}/entra")
        self.c.post("/admin/assistenza", data={"consenti": "0"})
        with self.app.app_context():
            self.assertTrue(db.session.get(Organizzazione, self.org2).assistenza_consentita)

    def test_consenso_spento_di_base(self):
        r = self.c.post("/piattaforma/nuova", data={"ragione_sociale": "Nuova S.r.l.", "nome": "N", "email": "n@nuova.it",
                                                    **INDIRIZZO, **FISCALI})
        with self.app.app_context():
            self.assertFalse(Organizzazione.query.filter_by(nome="Nuova S.r.l.").one().assistenza_consentita)


class TestGoogle(Base):
    """Anteprima nei risultati di Google: la pagina d'ingresso è pubblica e descritta, il resto no."""
    def test_pagina_principale_con_testi_per_google(self):
        self.c.post("/logout")
        r = self.c.get("/")
        self.assertEqual(r.status_code, 200)  # niente rimando a /login: Google vede getvingo.com
        t = r.get_data(as_text=True)
        self.assertIn("<title>Getvingo · Gestione auto con il VIN per concessionarie</title>", t)
        self.assertIn('<meta name="description" content="Spostamenti con DDT automatico', t)
        self.assertIn('<link rel="canonical" href="https://getvingo.com/">', t)
        self.assertIn('"@type": "WebSite", "name": "Getvingo"', t)
        self.assertIn('og:image" content="https://getvingo.com/static/icone/anteprima-condivisione.png"', t)
        self.assertNotIn("X-Robots-Tag", r.headers)
        # il modulo della pagina principale entra davvero
        r = self.c.post("/login", data={"email": "admin@t.it", "password": "pw"})
        self.assertEqual(r.headers["Location"], "/")
        self.assertEqual(self.c.get("/").status_code, 200)

    def test_pagine_interne_e_link_personali_mai_indicizzati(self):
        self.assertEqual(self.c.get("/").headers.get("X-Robots-Tag"), "noindex, nofollow")  # collegato
        self.assertEqual(self.c.get("/ddt").headers.get("X-Robots-Tag"), "noindex, nofollow")
        self.c.post("/logout")
        self.assertEqual(self.c.get("/imposta-password/qualcosa").headers.get("X-Robots-Tag"), "noindex, nofollow")
        self.assertEqual(self.c.get("/password-dimenticata").headers.get("X-Robots-Tag"), "noindex, nofollow")
        self.assertIsNone(self.c.get("/privacy").headers.get("X-Robots-Tag"))

    def test_robots_sitemap_favicon(self):
        r = self.c.get("/robots.txt", base_url="https://getvingo.com")
        self.assertIn("Allow: /$", r.get_data(as_text=True))
        self.assertIn("Sitemap: https://getvingo.com/sitemap.xml", r.get_data(as_text=True))
        tecnico = self.c.get("/robots.txt", base_url="https://getvingo.onrender.com").get_data(as_text=True)
        self.assertEqual(tecnico, "User-agent: *\nDisallow: /\n")
        self.assertIn("<loc>https://getvingo.com/</loc>", self.c.get("/sitemap.xml").get_data(as_text=True))
        r = self.c.get("/favicon.ico")
        self.assertEqual(r.status_code, 200)
        r.close()


class TestProfiloEGestione(Base):
    """Menu dell'avatar con "Il mio profilo"; Gestione divisa per argomento; dati aziendali con chiusure e loghi."""
    def test_menu_e_il_mio_profilo_per_ogni_ruolo(self):
        for chi in ("admin", "ufficio", "autista", "carr"):
            self.entra(chi)
            home = self.c.get("/").get_data(as_text=True)
            self.assertIn("Il mio profilo", home, chi)
            self.assertIn(f"{chi}@t.it", home, chi)  # email nell'intestazione del menu
            self.assertEqual("Gestione</a>" in home, chi == "admin", chi)
            r = self.c.get("/profilo")
            self.assertEqual(r.status_code, 200, chi)
            t = r.get_data(as_text=True)
            self.assertIn("Profilo di guida", t)
            self.assertIn("Da completare", t)  # profilo di guida non ancora impostato
            self.assertEqual("Firma di Carrozzeria B" in t, chi == "carr", chi)

    def test_firma_del_fornitore_torna_al_profilo(self):
        self.entra("carr")
        r = self.c.post("/mia-firma", data={"firma": FIRMA})
        self.assertEqual(r.headers["Location"], "/profilo")

    def test_dati_aziendali(self):
        r = self.c.get("/admin/azienda")
        t = r.get_data(as_text=True)
        self.assertIn("Giorni di chiusura", t)
        self.assertIn("Loghi delle marche", t)
        self.c.post("/admin/azienda", data={"ragione_sociale": "Nuova Ragione S.p.A.", **INDIRIZZO, **FISCALI})
        with self.app.app_context():
            a = Azienda.query.one()
            self.assertEqual((a.ragione_sociale, a.indirizzo, a.piva), ("Nuova Ragione S.p.A.", "Via Roma 12", "01234567897"))
            self.assertEqual(a.firma, FIRMA)  # senza una firma nuova resta quella di prima
        self.c.post("/admin/azienda", data={"ragione_sociale": ""})
        with self.app.app_context():
            self.assertEqual(Azienda.query.one().ragione_sociale, "Nuova Ragione S.p.A.")
        # i dati non stanno più nella pagina degli utenti della concessionaria, che rimanda qui
        gruppo = self.c.get("/admin/aziende/concessionaria").get_data(as_text=True)
        self.assertNotIn('name="ragione_sociale"', gruppo)
        self.assertIn("/admin/azienda", gruppo)
        # chiusure e loghi tornano ai dati aziendali
        # 14/12/2026: Indietro porta alla pagina superiore del menu: Gestione, dove ora stanno anche chiusure e loghi
        self.assertIn('href="/admin/" data-indietro', self.c.get("/admin/chiusure").get_data(as_text=True))
        self.assertIn('href="/admin/" data-indietro', self.c.get("/admin/marchi").get_data(as_text=True))

    def test_gestione_divisa_per_argomento(self):
        t = self.c.get("/admin/").get_data(as_text=True)
        for gruppo in ("Azienda e persone", "Luoghi", "Trasporto e adesivi", "Dati dei veicoli", "Giorni di chiusura"):
            self.assertIn(gruppo, t)
        self.entra("ufficio")
        self.assertEqual(self.c.get("/admin/azienda").status_code, 403)



class TestConfigurazioneConcessionaria(Base):
    """Vettore della concessionaria, adesivi progressivi con sigla, comune dei luoghi, venditore."""
    def test_nuova_concessionaria_ha_vettore_e_sigla(self):
        with self.app.app_context():
            org = servizi.crea_organizzazione("Rossi Auto S.r.l.", "a@rossi.it", "Xpassword9!")
            self.assertEqual(org.sigla, "RAUTO")
            v = Vettore.query.filter_by(org_id=org.id, proprio=True).one()
            self.assertEqual(v.nome, "Rossi Auto S.r.l.")
            org2 = servizi.crea_organizzazione("Rossi Auto S.p.A.", "b@rossi.it", "Xpassword9!")
            self.assertNotEqual(org2.sigla, "RAUTO")  # unica su tutto il portale
            self.assertEqual(servizi.genera_sigla("Concessionaria Demo S.r.l."), "CDEMO")

    def test_vettore_compilato_dall_azienda(self):
        self.entra("autista")
        t = self.c.get("/profilo-guida").get_data(as_text=True)
        with self.app.app_context():
            proprio = Vettore.query.filter_by(proprio=True).one()  # creato al bisogno con i dati aziendali
            self.assertEqual(proprio.nome, "Test S.r.l.")
            self.assertIn(f'<option value="{proprio.id}" selected>', t)
        self.entra("carr")
        t = self.c.get("/profilo-guida").get_data(as_text=True)
        with self.app.app_context():
            suo = Vettore.query.filter_by(sede_id=self._id(Sede, nome="Carrozzeria B")).one()
            self.assertEqual(suo.nome, "Carrozzeria B")
            self.assertIn(f'<option value="{suo.id}" selected>', t)
            u = Utente.query.filter_by(email="carr@t.it").one()
            self.assertNotIn("vettore", servizi.profilo_guida_mancante(u))

    def test_dati_aziendali_aggiornano_il_vettore(self):
        self.c.post("/admin/azienda", data={"ragione_sociale": "Nuovo Nome S.r.l.", "sigla": "NNOME", **INDIRIZZO, **FISCALI})
        with self.app.app_context():
            v = Vettore.query.filter_by(proprio=True).one()
            self.assertEqual((v.nome, v.piva, v.comune), ("Nuovo Nome S.r.l.", "01234567897", "Ponzano Veneto"))
            self.assertEqual(db.session.get(Organizzazione, 1).sigla, "NNOME")

    def test_adesivi_progressivi_con_sigla(self):
        self.c.post("/admin/azienda", data={"ragione_sociale": "Test S.r.l.", "sigla": "tst", **INDIRIZZO, **FISCALI})
        for n in range(5):  # i codici nascono al primo tocco del link unico; 09/12/2026: sempre nuovi (ABCD2345 resta libero)
            self.c.get(f"/t?uid=04A23B1C5D6E8{n}")
        with self.app.app_context():
            codici = sorted(t.codice for t in Tag.query if t.codice.startswith("TST-"))
            self.assertEqual(codici, ["TST-0001", "TST-0002", "TST-0003", "TST-0004", "TST-0005"])
        # il tocco funziona con il codice nuovo (anche scritto in minuscolo)
        self.assertIn("/abbina/TST-0001", self.c.post("/t/tst-0001", data=POS).headers["Location"])

    def test_scrivi_adesivi_dal_telefono(self):
        """25/11/2026: il telefono scrive il link con il numero di serie e l'adesivo entra subito nel registro."""
        self.c.post("/admin/azienda", data={"ragione_sociale": "Test S.r.l.", "sigla": "tst", **INDIRIZZO, **FISCALI})
        t = self.c.get("/admin/adesivi/scrivi").get_data(as_text=True)
        self.assertIn("Scrivi adesivi", t)
        self.assertIn("/t?uid=", t)
        r = self.c.post("/admin/adesivi/registra", data={"uid": "04:a2:3b:1c:5d:6e:80"})
        self.assertEqual(r.status_code, 200)
        j = r.get_json()
        self.assertTrue(j["nuovo"])
        # riappoggiato: stesso codice, nessun adesivo nuovo
        j2 = self.c.post("/admin/adesivi/registra", data={"uid": "04A23B1C5D6E80"}).get_json()
        self.assertEqual((j2["codice"], j2["nuovo"]), (j["codice"], False))
        self.assertEqual(self.c.post("/admin/adesivi/registra", data={"uid": "00000000000000"}).status_code, 400)
        with self.app.app_context():
            tag = Tag.query.filter_by(uid="04A23B1C5D6E80").one()
            self.assertEqual(tag.origine, "scritto")
        # il link scritto sull'adesivo porta all'adesivo registrato
        self.assertIn(f"/t/{j['codice']}", self.c.get("/t?uid=04A23B1C5D6E80").headers["Location"])

    def test_sigla_non_valida_o_gia_usata(self):
        with self.app.app_context():
            servizi.crea_organizzazione("Altra S.r.l.", "x@altra.it", "Xpassword9!")
            altra = Organizzazione.query.filter_by(nome="Altra S.r.l.").one().sigla
        for sbagliata in ("A1", "TROPPOLUNGA", altra):
            self.c.post("/admin/azienda", data={"ragione_sociale": "Test S.r.l.", "sigla": sbagliata, **INDIRIZZO, **FISCALI})
            with self.app.app_context():
                self.assertNotEqual(db.session.get(Organizzazione, 1).sigla, sbagliata.upper())

    def test_luoghi_con_comune_e_posizione(self):
        n = lambda: self._conta(Sede)
        prima = n()
        senza_mappa = {k: v for k, v in INDIRIZZO.items() if k not in ("lat", "lon")}
        self.c.post("/admin/sedi", data={"nome": "Piazzale Nord", "tipo": "propria", "comune": "Villorba"})
        self.c.post("/admin/sedi", data={"nome": "Piazzale Nord", "tipo": "propria", **senza_mappa})  # via non trovata
        self.assertEqual(n(), prima)
        self.c.post("/admin/sedi", data={"nome": "Piazzale Nord", "tipo": "propria", **INDIRIZZO, "comune": "Villorba",
                                         "cap": "31020", "lat": "45.70", "lon": "12.24"})
        sid = self._id(Sede, nome="Piazzale Nord")
        with self.app.app_context():
            s = db.session.get(Sede, sid)
            self.assertEqual((s.comune, s.provincia, s.lat, s.dove), ("Villorba", "TV", 45.70, "Villorba (TV)"))
            self.assertEqual(s.indirizzo_completo, "Via Roma 12, 31020 Villorba (TV), Italia")
        t = self.c.get(f"/admin/sedi/{sid}").get_data(as_text=True)
        self.assertNotIn("Firma predefinita del destinatario", t)  # sede propria: vale la firma aziendale
        self.assertIn("Dati aziendali", t)
        self.c.post(f"/admin/sedi/{sid}", data={"nome": "Piazzale Nord", "tipo": "propria", **INDIRIZZO, "comune": ""})
        with self.app.app_context():
            self.assertEqual(db.session.get(Sede, sid).comune, "Villorba")  # senza comune non si salva
        # nel caricamento dell'auto: solo i piazzali della concessionaria, con il comune
        nuova = self.c.get("/piazzale/nuova").get_data(as_text=True)
        self.assertIn("Piazzale Nord · Villorba (TV)", nuova)
        self.assertNotIn("Carrozzeria B</option>", nuova)
        self.assertNotIn("Cliente C</option>", nuova)

    def _conta(self, modello):
        with self.app.app_context():
            return modello.query.count()

    def test_venditore(self):
        self.c.post("/admin/aziende/concessionaria", data={"azione": "utente", "nome": "Giulia Vendite",
                                                          "email": "giulia@t.it", "ruolo": "venditore",
                                                          "password": "Xchiave-V12!"})
        with self.app.app_context():
            u = Utente.query.filter_by(email="giulia@t.it").one()
            self.assertEqual(u.ruolo, "venditore")
            self.assertTrue(u.interno)
            # 23/11/2026: il venditore scrive le note interne (delle sue auto); consegne e sede di consegna no
            self.assertFalse(u.gestione)
            self.assertTrue(u.puo("note_interne"))
            self.assertFalse(u.puo("consegnare") or u.puo("fissare_consegne") or u.puo("risolvere_danni"))
            self.assertFalse(u.puo("modificare_auto") or u.puo("fornitori") or u.puo("predisporre"))
        vid = self.abbina()
        self.c.post("/logout")
        self.c.post("/login", data={"email": "giulia@t.it", "password": "Xchiave-V12!"})
        for pagina in ("/", "/stock", "/ddt", "/consegne", f"/veicolo/{vid}"):
            self.assertEqual(self.c.get(pagina).status_code, 200, pagina)
        self.assertEqual(self.c.get("/admin/").status_code, 403)
        # 23/11/2026: niente movimentazioni né gestione dello stock: non sposta auto e non predispone DDT
        for pagina in ("/preparazione", "/lavorazioni", "/danni", "/profilo-guida"):
            self.assertEqual(self.c.get(pagina).status_code, 403, pagina)
        r = self.c.post(f"/veicolo/{vid}/sposta", data={"a_sede_id": self._id(Sede, nome="Carrozzeria B")})
        self.assertEqual(r.status_code, 403)
        r = self.c.post(f"/veicolo/{vid}/partenza", data=self.dati("Carrozzeria B"))
        self.assertEqual(r.status_code, 403)
        with self.app.app_context():
            self.assertEqual(Movimento.query.count(), 0)


class TestAnagraficaEDDT(Base):
    """Indirizzi completi verificati, P. IVA e codice fiscale, sede legale, causali nuove, stima del viaggio, VIN."""
    def test_controlli_fiscali(self):
        from getvingo.anagrafica import cf_valido, piva_valida
        self.assertTrue(piva_valida("01234567897"))
        self.assertFalse(piva_valida("01234567890"))  # cifra di controllo sbagliata
        self.assertTrue(cf_valido("RSSMRA80A01H501U"))
        self.assertFalse(cf_valido("RSSMRA80A01H501X"))
        self.assertTrue(cf_valido("01234567897"))

    def _conta(self, **filtro):
        with self.app.app_context():
            return Sede.query.filter_by(**filtro).count()

    def test_destinazioni_esterne_con_dati_fiscali(self):
        base = {"nome": "Carrozzeria Nuova S.n.c.", "tipo": "carrozzeria", "gruppo": "esterne", **INDIRIZZO}
        self.c.post("/admin/sedi", data=base)  # senza P. IVA e C.F.: rifiutata
        self.c.post("/admin/sedi", data={**base, "piva": "01234567890", "codice_fiscale": "01234567890"})  # P. IVA errata
        self.assertEqual(self._conta(nome="Carrozzeria Nuova S.n.c."), 0)
        self.c.post("/admin/sedi", data={**base, **FISCALI})
        self.assertEqual(self._conta(nome="Carrozzeria Nuova S.n.c."), 1)
        # cliente privato: basta il codice fiscale
        self.c.post("/admin/sedi", data={"nome": "Mario Rossi", "tipo": "cliente", "gruppo": "esterne", **INDIRIZZO,
                                         "codice_fiscale": "RSSMRA80A01H501U"})
        self.assertEqual(self._conta(nome="Mario Rossi"), 1)
        # le due liste sono separate
        proprie = self.c.get("/admin/sedi?gruppo=proprie").get_data(as_text=True)
        esterne = self.c.get("/admin/sedi?gruppo=esterne").get_data(as_text=True)
        self.assertIn("Sede A", proprie)
        self.assertNotIn("<h3>Carrozzeria Nuova", proprie)
        for testo in ("Partner lavorazioni", "Clienti", "Carrozzeria Nuova", "Mario Rossi"):
            self.assertIn(testo, esterne)
        self.assertNotIn("<h2>Esposizioni</h2>", esterne)  # 13/12/2026 sera: le sezioni vuote non compaiono
        self.assertNotIn(">Sede A<", esterne)

    def test_sede_legale_creata_dai_dati_aziendali(self):
        self.c.post("/admin/azienda", data={"ragione_sociale": "Test S.r.l.", "sigla": "TEST", **INDIRIZZO, **FISCALI})
        self.c.post("/admin/azienda", data={"ragione_sociale": "Test S.r.l.", "sigla": "TEST", **INDIRIZZO, **FISCALI,
                                            "indirizzo": "Via Roma 14"})
        with self.app.app_context():
            legale = Sede.query.filter_by(sede_legale=True).one()  # una sola, aggiornata
            self.assertEqual((legale.tipo, legale.indirizzo, legale.lat), ("propria", "Via Roma 14", 45.7089))
            self.assertEqual(Azienda.query.one().indirizzo_completo, "Via Roma 14, 31050 Ponzano Veneto (TV), Italia")
        # i dati sbagliati non si salvano
        self.c.post("/admin/azienda", data={"ragione_sociale": "Test S.r.l.", "sigla": "TEST", **INDIRIZZO,
                                            "piva": "123", "codice_fiscale": "01234567897"})
        with self.app.app_context():
            self.assertEqual(Azienda.query.one().piva, "01234567897")

    def test_vettore_con_dati_obbligatori(self):
        self.c.post("/admin/vettori", data={"nome": "Trasporti Veloci S.r.l."})
        with self.app.app_context():
            self.assertIsNone(Vettore.query.filter_by(nome="Trasporti Veloci S.r.l.").first())
        self.c.post("/admin/vettori", data={"nome": "Trasporti Veloci S.r.l.", **INDIRIZZO, **FISCALI})
        with self.app.app_context():
            v = Vettore.query.filter_by(nome="Trasporti Veloci S.r.l.").one()
            self.assertEqual(v.indirizzo_completo, "Via Roma 12, 31050 Ponzano Veneto (TV), Italia")

    def test_causali_nuove(self):
        with self.app.app_context():
            a, carr, cli = (Sede.query.filter_by(nome=n).one() for n in ("Sede A", "Carrozzeria B", "Cliente C"))
            expo = Sede(nome="Fiera Verona", tipo="esposizione")
            self.assertEqual(servizi.causale_per(a, carr), "Invio lavorazione")
            self.assertEqual(servizi.causale_per(carr, a), "Reso lavorazione")
            self.assertEqual(servizi.causale_per(a, expo), "Conto esposizione")
            self.assertEqual(servizi.causale_per(expo, a), "Reso esposizione")
            self.assertEqual(servizi.causale_per(a, a), "Trasferimento interno")
            self.assertEqual(servizi.causale_per(a, cli), "Consegna a cliente")
            self.assertFalse(expo.esterna)  # l'esposizione non è una lavorazione: niente lavorazione da indicare

    def test_ddt_vecchio_tiene_la_sua_causale(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B", causale="Conto riparazione")  # causale di prima: resta valida
        d = self.ddt()
        with self.app.app_context():
            self.assertEqual(db.session.get(Ddt, d).movimento.causale, "Conto riparazione")

    def test_stima_del_viaggio(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B", causale="Invio lavorazione")
        d = self.ddt()
        with self.app.app_context():
            m = db.session.get(Ddt, d).movimento
            st = servizi.stima_viaggio(m)
            self.assertGreater(st["km"], 5)       # Sede A (45.0, 12.0) → Carrozzeria B (45.1, 12.1)
            self.assertGreater(st["minuti"], 10)
        self.assertIn("arrivo previsto", self.c.get(f"/ddt/{d}").get_data(as_text=True))

    def test_marca_dal_vin(self):
        r = self.c.get("/api/veicolo?vin=WAUZZZGY5RA037752")
        self.assertEqual((r.status_code, r.json["marca"]), (200, "Audi"))
        self.assertEqual(self.c.get("/api/veicolo?vin=XXX00000000000000").status_code, 404)
        # se la marca non è scritta, al salvataggio la prende dal VIN
        self.c.post("/abbina/ABCD2345", data={"vin": "ZFA31200000123456", "modello": "Panda", "condizione": "nuovo",
                                              "colore": "Bianco", "versione": "1.0 Hybrid", "anno": "2024", "alimentazione": "Benzina",
                                              "sede_id": self._id(Sede, nome="Sede A")})
        with self.app.app_context():
            self.assertEqual(Veicolo.query.filter_by(vin="ZFA31200000123456").one().marca, "Fiat")
        self.assertIn('maxlength="17"', self.c.get("/piazzale/nuova").get_data(as_text=True))

    def test_mappa_stock_anche_senza_auto(self):
        with self.app.app_context():
            for s in Sede.query.filter_by(tipo="propria"):
                s.lat = s.lon = None
            db.session.commit()
        t = self.c.get("/stock").get_data(as_text=True)
        self.assertNotIn('id="mappa-piazzale"', t)
        self.assertIn("La mappa compare appena i piazzali hanno la loro posizione", t)
        with self.app.app_context():
            Sede.query.filter_by(nome="Sede A").one().lat, Sede.query.filter_by(nome="Sede A").one().lon = 45.0, 12.0
            s = Sede.query.filter_by(nome="Sede A").one(); s.lat, s.lon = 45.0, 12.0
            db.session.commit()
        self.assertIn('id="mappa-piazzale"', self.c.get("/stock").get_data(as_text=True))  # piazzale vuoto ma sulla mappa

    def test_ddt_emessi_non_cambiano_con_i_dati_nuovi(self):
        """I DDT emessi tengono la copia dei dati di quel momento: modifiche ad azienda, luoghi e vettori
        (e gli aggiornamenti del portale) non li toccano."""
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B", causale="Invio lavorazione")
        d = self.ddt()
        with self.app.app_context():
            prima = dict(db.session.get(Ddt, d).dati_fissi)
        self.c.post("/admin/azienda", data={"ragione_sociale": "Nome Cambiato S.r.l.", "sigla": "NCAMB", **INDIRIZZO, **FISCALI})
        with self.app.app_context():
            ddt = db.session.get(Ddt, d)
            self.assertEqual(ddt.dati_fissi, prima)
            self.assertEqual(ddt.dati_fissi["mittente"][0], "Test S.r.l.")


class TestNovitaAdmin(Base):
    """Rivenditori e allestitori, eliminazione di account e fornitori, note interne, password generata, ora di Roma."""
    def _sede(self, nome, tipo):
        with self.app.app_context():
            s = Sede(nome=nome, tipo=tipo, lat=45.2, lon=12.2, comune="Treviso", provincia="TV")
            db.session.add(s); db.session.commit()
            return s.id

    def test_rivenditore_conto_visione_o_vendita(self):
        riv = self._sede("Auto Bianchi S.r.l.", "rivenditore")
        vid = self.abbina()
        self.entra("autista")
        self.c.post("/profilo-guida", data={"vettore_id": self._id(Vettore, nome="Vettore X"), "mezzo": "Bisarca", "firma": FIRMA})
        self.c.post("/t/ABCD2345", data=POS)
        t = self.c.get(f"/veicolo/{vid}/sposta").get_data(as_text=True)
        self.assertIn(f'value="{riv}|Conto visione"', t)
        self.assertIn(f'value="{riv}|Vendita"', t)
        self.c.post(f"/veicolo/{vid}/sposta", data={"a_sede_causale": f"{riv}|Vendita"})
        d = self.ddt()
        with self.app.app_context():
            self.assertEqual(self.mov(d).causale, "Vendita")
        self.c.post(f"/ddt/{d}/arrivo", data={"lat": "45.2", "lon": "12.2"})
        with self.app.app_context():
            self.assertEqual(db.session.get(Veicolo, vid).stato, "consegnato")  # venduta: esce dallo stock
            a, r = Sede.query.filter_by(nome="Sede A").one(), db.session.get(Sede, riv)
            self.assertEqual(servizi.causale_per(a, r), "Conto visione")
            self.assertEqual(servizi.causale_per(r, a), "Reso")

    def test_allestitore_e_una_lavorazione(self):
        allest = self._sede("Allestimenti Rossi", "allestitore")
        with self.app.app_context():
            s = db.session.get(Sede, allest)
            self.assertTrue(s.esterna)
            self.assertEqual(servizi.causale_per(Sede.query.filter_by(nome="Sede A").one(), s), "Invio lavorazione")
            self.assertIn("Allestimento (veicoli commerciali)", Movimento.LAVORAZIONI)

    def test_elimina_utente(self):
        self.c.post("/admin/aziende/concessionaria", data={"azione": "utente", "nome": "Da Togliere",
                                                          "email": "togli@t.it", "ruolo": "consegne", "password": "Xpassword1!"})
        uid = self._id(Utente, email="togli@t.it")
        self.c.post(f"/admin/utenti/{uid}", data={"azione": "elimina"})
        with self.app.app_context():
            self.assertIsNone(db.session.get(Utente, uid))  # mai usato: cancellato del tutto
        # un account con DDT nello storico: non entra più, sparisce dagli elenchi, l'email torna libera
        self.entra("autista")
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        self.entra("admin")
        aid = self._id(Utente, email="autista@t.it")
        self.c.post(f"/admin/utenti/{aid}", data={"azione": "elimina"})
        with self.app.app_context():
            u = db.session.get(Utente, aid)
            self.assertTrue(u.eliminato and not u.attivo)
            self.assertNotEqual(u.email, "autista@t.it")
        self.assertNotIn("autista@t.it", self.c.get("/admin/aziende/concessionaria").get_data(as_text=True))
        self.c.post("/admin/aziende/concessionaria", data={"azione": "utente", "nome": "Nuovo", "email": "autista@t.it",
                                                          "ruolo": "consegne", "password": "Xpassword1!"})
        with self.app.app_context():
            self.assertEqual(Utente.query.filter_by(email="autista@t.it").count(), 1)
        # non si elimina sé stessi
        self.c.post(f"/admin/utenti/{self._id(Utente, email='admin@t.it')}", data={"azione": "elimina"})
        with self.app.app_context():
            self.assertIsNotNone(Utente.query.filter_by(email="admin@t.it").first())

    def test_elimina_fornitore(self):
        nuovo = self._sede("Officina Vuota", "officina")
        self.c.post(f"/admin/aziende/fornitore/{nuovo}", data={"azione": "utente", "nome": "Gino", "email": "gino@t.it",
                                                              "password": "Xpassword1!"})
        self.c.post(f"/admin/aziende/fornitore/{nuovo}", data={"azione": "elimina_fornitore"})
        with self.app.app_context():
            self.assertIsNone(db.session.get(Sede, nuovo))
            self.assertIsNone(Utente.query.filter_by(email="gino@t.it").first())
        # con auto ancora da lui non si elimina
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        self.arrivo(self.ddt())
        carr = self._id(Sede, nome="Carrozzeria B")
        self.c.post(f"/admin/aziende/fornitore/{carr}", data={"azione": "elimina_fornitore"})
        with self.app.app_context():
            self.assertFalse(db.session.get(Sede, carr).eliminata)

    def test_note_interne(self):
        vid = self.abbina()
        aid = self._id(Utente, email="autista@t.it")
        self.c.post(f"/veicolo/{vid}/note", data={"cliente_nome": "Mario Bianchi", "venditore_id": aid,
                                                  "note_interne": "richiama martedì"})
        with self.app.app_context():
            v = db.session.get(Veicolo, vid)
            self.assertEqual((v.cliente_nome, v.venditore_id, v.note_interne), ("Mario Bianchi", aid, "richiama martedì"))
        self.assertIn("Mario Bianchi", self.c.get(f"/veicolo/{vid}").get_data(as_text=True))
        self.parti(vid, "Carrozzeria B")
        d = self.ddt()
        for pagina in (f"/ddt/{d}", f"/ddt/{d}/anteprima"):
            self.assertNotIn("Mario Bianchi", self.c.get(pagina).get_data(as_text=True))
        self.assertNotIn(b"Mario Bianchi", self.c.get(f"/ddt/{d}.pdf").data)
        self.entra("carr")  # il fornitore non le vede né le cambia
        self.assertNotIn("Mario Bianchi", self.c.get(f"/veicolo/{vid}").get_data(as_text=True))
        self.assertEqual(self.c.post(f"/veicolo/{vid}/note", data={"cliente_nome": "x"}).status_code, 403)

    def test_password_generata_una_volta(self):
        aid = self._id(Utente, email="autista@t.it")
        t = self.c.post(f"/admin/utenti/{aid}", data={"azione": "genera_password"}).get_data(as_text=True)
        import re
        pw = re.search(r'id="pw-generata"[^>]*value="([^"]+)"', t).group(1)
        self.assertEqual(len(pw), 12)  # 22/12/2026: password generate con le regole di sicurezza
        altro = self.app.test_client()
        altro.post("/login", data={"email": "autista@t.it", "password": pw})
        self.assertEqual(altro.get("/ddt").status_code, 200)
        self.assertNotIn(pw, self.c.get(f"/admin/utenti/{aid}").get_data(as_text=True))  # non si rilegge

    def test_ora_di_roma(self):
        import os, time
        from getvingo.models import adesso
        vecchio = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"; time.tzset()
        try:
            from datetime import datetime
            from zoneinfo import ZoneInfo
            atteso = datetime.now(ZoneInfo("Europe/Rome")).replace(tzinfo=None, microsecond=0)
            self.assertLess(abs((adesso() - atteso).total_seconds()), 2)
        finally:
            if vecchio is None: os.environ.pop("TZ", None)
            else: os.environ["TZ"] = vecchio
            time.tzset()

    def test_concessionario_e_rivenditore_distinti(self):
        conc = self._sede("Concessionaria Verdi", "concessionario")
        with self.app.app_context():
            a, c = Sede.query.filter_by(nome="Sede A").one(), db.session.get(Sede, conc)
            self.assertEqual(Sede.TIPI["concessionario"], "Concessionario")
            self.assertEqual(Sede.TIPI["rivenditore"], "Rivenditore")
            self.assertEqual((servizi.causale_per(a, c), servizi.causale_per(c, a)), ("Conto visione", "Reso"))
            self.assertTrue(c.societa)
        esterne = self.c.get("/admin/sedi?gruppo=esterne").get_data(as_text=True)
        self.assertIn('value="concessionario"', esterne)
        self.assertIn('value="rivenditore"', esterne)
        self.assertIn("<h2>Concessionari</h2>", esterne)
        self.assertNotIn("<h2>Rivenditori</h2>", esterne)  # 13/12/2026 sera: nessun rivenditore, sezione nascosta

    def test_preparazione_in_tempo(self):
        with self.app.app_context():
            sede = Sede.query.filter_by(nome="Sede A").one()
            for n, entro in enumerate((adesso() + timedelta(days=3), adesso() - timedelta(days=1))):
                v = Veicolo(vin=f"WVWZZZ1KZAW00{n}999", marca="Volkswagen", modello=f"Prova{n}", sede=sede, stato="in_sede")
                db.session.add(v); db.session.flush()
                db.session.add(Preparazione(veicolo=v, pronta_entro_at=entro))
            db.session.commit()
        t = self.c.get("/preparazione").get_data(as_text=True)
        self.assertRegex(t, r'(?s)stato-voce tempo[^>]*>\s*<span class="stato-riga">.*?<b>1</b>.*?Nei tempi')
        self.assertRegex(t, r'(?s)stato-voce ritardo[^>]*>\s*<span class="stato-riga">.*?<b>1</b>.*?In ritardo')
        tempo = self.c.get("/preparazione?vista=corso&stato=tempo").get_data(as_text=True)
        self.assertIn("Prova0", tempo)
        self.assertNotIn("Prova1", tempo)


class TestNovita1011(TestLavorazioniStimaESolleciti):
    """10/11/2026: mansioni della concessionaria, calendario delle lavorazioni, filtri di stato, ✕ sull'anteprima."""
    def test_mansioni_e_conversione_dei_ruoli_vecchi(self):
        from getvingo import migrazioni
        self.assertEqual(set(Utente.RUOLI_INTERNI),
                         {"backoffice", "venditore", "consegne", "preparatore", "resp_commerciale", "admin"})
        self.assertTrue(all(len(k) <= 20 for k in Utente.RUOLI))  # la colonna ruolo è di 20 caratteri
        with self.app.app_context():
            u = Utente.query.filter_by(email="autista@t.it").one()
            u.ruolo = "autista"  # come prima del 10/11/2026
            db.session.commit()
            self.assertEqual(migrazioni.aggiorna_ruoli(), 1)
            db.session.expire_all()
            u = Utente.query.filter_by(email="autista@t.it").one()
            self.assertEqual(u.ruolo, "consegne")
            self.assertTrue(u.interno and u.puo("predisporre") and not u.gestione)
        scheda = self.c.get("/admin/aziende/concessionaria").get_data(as_text=True)
        for nome in ("Backoffice", "Venditore", "Consegne", "Preparatore", "Responsabile commerciale"):
            self.assertIn(nome, scheda)
        self.c.post("/admin/aziende/concessionaria", data={"azione": "utente", "nome": "Elena", "email": "elena@t.it",
                                                          "ruolo": "resp_commerciale", "password": "Xpassword1!"})
        with self.app.app_context():
            self.assertEqual(Utente.query.filter_by(email="elena@t.it").one().ruolo, "resp_commerciale")
        # tutte le mansioni vedono tutto, Gestione resta all'amministratore
        self.c.post("/logout")
        self.c.post("/login", data={"email": "elena@t.it", "password": "Xpassword1!"})
        for pagina in ("/", "/stock", "/lavorazioni", "/preparazione", "/ddt", "/danni"):
            self.assertEqual(self.c.get(pagina).status_code, 200, pagina)
        self.assertEqual(self.c.get("/admin/").status_code, 403)

    def test_calendario_lavorazioni_e_fine_con_data(self):
        vid, mid = self.in_carrozzeria(2)
        with self.app.app_context():
            arrivo = db.session.get(Movimento, mid).arrivo_at
        fine = (arrivo + timedelta(days=7)).strftime("%Y-%m-%d")
        self.c.post(f"/movimento/{mid}/stima", data={"fine": fine})
        with self.app.app_context():
            # la stima è in giorni lavorativi: il numero più piccolo che fa finire i lavori in quel giorno
            stima = db.session.get(Movimento, mid).stima_giorni
            self.assertGreaterEqual(servizi.fine_lavori_prevista(arrivo, stima).date(), arrivo.date() + timedelta(days=7))
            self.assertLess(servizi.fine_lavori_prevista(arrivo, stima - 1).date(), arrivo.date() + timedelta(days=7))
        self.c.post(f"/movimento/{mid}/stima", data={"fine": arrivo.strftime("%Y-%m-%d")})  # non prima dell'arrivo
        with self.app.app_context():
            self.assertEqual(db.session.get(Movimento, mid).stima_giorni, stima)
        mese = (arrivo + timedelta(days=7)).strftime("%Y-%m")
        cal = self.c.get(f"/lavorazioni?modo=calendario&mese={mese}").get_data(as_text=True)
        self.assertIn("cal-auto ev fine_prevista", cal)
        self.assertIn("Lavorazione da finire", cal)
        self.assertNotIn("barra-lavoro", cal)  # in calendario niente carte
        elenco = self.c.get("/lavorazioni").get_data(as_text=True)
        self.assertIn("Cambia la fine prevista", elenco)
        self.assertIn('class="stato-filtri"', elenco)
        self.assertIn("Nei tempi", elenco)
        # niente collegamento in Panoramica
        home = self.c.get("/").get_data(as_text=True)
        self.assertNotIn("/lavorazioni?modo=calendario", home)
        self.assertNotIn("/lavorazioni?stato", home)

    def test_preparazione_senza_scheda_in_preparazione_e_anteprima_con_chiudi(self):
        prep = self.c.get("/preparazione").get_data(as_text=True)
        self.assertNotIn('>In preparazione <span class="n">', prep)  # le schede doppie dei filtri non ci sono più
        for testo in ("Nei tempi", "In ritardo", "Pronte", "Consegnate"):
            self.assertIn(testo, prep)
        pronte = self.c.get("/preparazione?vista=pronte").get_data(as_text=True)
        self.assertIn('aria-current="true"', pronte)  # il filtro attivo si toglie toccandolo di nuovo
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        anteprima = self.c.get(f"/ddt/{self.ddt()}/anteprima").get_data(as_text=True)
        self.assertIn('aria-label="Chiudi l\'anteprima"', anteprima)
        self.assertIn("data-scarica-pdf", anteprima)


class TestSistemaDesign(Base):
    """10/11/2026: schede di filtro nel selettore segmentato, versione di CSS e JS, solo trasferimento dal fornitore."""
    def test_schede_filtro_e_versione_statici(self):
        ddt = self.c.get("/ddt").get_data(as_text=True)
        self.assertIn('class="interruttore filtro-gruppo in-riga schede-filtro"', ddt)
        self.assertRegex(ddt, r'style\.css\?v=\d+')
        self.assertIn('class="interruttore filtro-gruppo in-riga schede-filtro"', self.c.get("/danni").get_data(as_text=True))

    def test_solo_trasferimento_dal_fornitore(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B", lavorazione="Nessuna (solo trasferimento)", causale="Invio lavorazione")
        self.arrivo(self.ddt())
        scheda = self.c.get(f"/veicolo/{vid}").get_data(as_text=True)
        if "Presso Carrozzeria B" in scheda:
            self.assertIn("Solo trasferimento · nessuna lavorazione", scheda)
            self.assertNotIn("In lavorazione presso", scheda)

    def test_avviso_danni_proporzionato_e_riquadri_in_ordine(self):
        vid = self.abbina()
        with self.app.app_context():
            db.session.add(Danno(veicolo_id=vid, zona="Tetto", descrizione="grandine", segnalato_da_id=1))
            db.session.commit()
        # 22/11/2026, design B1: i danni da verificare stanno nel menu laterale (Danni con il numero);
        # "Vetture per stato" in ordine: In viaggio · Dai fornitori · Da ritirare · In preparazione · Consegnate oggi
        home = self.c.get("/").get_data(as_text=True)
        self.assertIn('aria-label="1 da verificare"', home)
        stock = self.c.get("/stock").get_data(as_text=True)  # 14/12/2026, fase 2: gli stati sono in cima allo Stock
        ordine = [stock.index(f"<b>{n}</b>") for n in ("In viaggio", "Dai partner", "Da ritirare", "In preparazione", "Consegnate")]
        self.assertEqual(ordine, sorted(ordine))


class TestDdtEssenzialeEAnalisi(TestLavorazioniStimaESolleciti):
    """11/11/2026: DDT senza dati interni, copia firmata alle due parti, dati e pagina per le analisi."""
    def test_pdf_e_anteprima_senza_storico(self):
        from getvingo import ddt as ddt_pdf
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        d = self.ddt()
        self.c.post(f"/ddt/{d}/modifica", data=self.dati("Carrozzeria B", conducente="Luca Bianchi"))
        with self.app.app_context():
            documento = db.session.get(Ddt, d)
            pdf = ddt_pdf.pdf(documento, invariante=True)
        self.assertNotIn(b"STORICO MODIFICHE", pdf)
        self.assertNotIn(b"Emesso da", pdf)
        anteprima = self.c.get(f"/ddt/{d}/anteprima").get_data(as_text=True)
        self.assertNotIn("Rev. 1", anteprima)
        self.assertNotIn("Tocchi del viaggio", anteprima)
        self.assertIn('class="pagina-anteprima"', anteprima)

    def test_copia_firmata_alle_due_parti_e_download(self):
        self.app.config["POSTA_ATTIVA"] = True
        self.c.post("/admin/azienda", data={})  # niente: l'email si imposta sotto
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        d = self.ddt()
        self.arrivo(d)  # senza la spunta in Dati aziendali non parte nessuna email
        self.assertFalse([e for e in self.app.extensions.get("posta_inviata", []) if "firmato" in e["oggetto"]])
        pagina = self.c.get(f"/ddt/{d}").get_data(as_text=True)
        self.assertIn("data-scarica-subito", pagina)  # il PDF firmato si scarica da solo, una volta sola
        self.assertNotIn("data-scarica-subito", self.c.get(f"/ddt/{d}").get_data(as_text=True))
        with self.app.app_context():
            Azienda.query.first().invia_copie_ddt = True
            Azienda.query.first().email_ddt = "ddt@concessionaria.it"
            Sede.query.filter_by(nome="Carrozzeria B").one().email_ddt = "ddt@carrozzeria.it"
            db.session.commit()
        with self.app.test_request_context():
            from flask import g as _g
            from getvingo import copie
            _g.utente = Utente.query.filter_by(email="admin@t.it").one()
            copie.invia(db.session.get(Ddt, d))  # con la spunta la copia parte
        inviate = self.app.extensions.get("posta_inviata", [])
        # mittente, destinatario, backoffice (ufficio@t.it) e autista: chi ha avviato il trasporto (admin nel test)
        self.assertEqual(sorted(e["a"] for e in inviate if "firmato" in e["oggetto"]),
                         ["admin@t.it", "ddt@carrozzeria.it", "ddt@concessionaria.it", "ufficio@t.it"])
        self.assertTrue(all(e["allegati"] == [f"DDT_{1}_{adesso().year}.pdf"] for e in inviate if "firmato" in e["oggetto"]))
        with self.app.app_context():
            self.assertIsNotNone(db.session.get(Ddt, d).copie_inviate_at)

    def test_dati_per_le_analisi_e_pagina(self):
        vid, mid = self.in_carrozzeria(2)
        self.c.post(f"/movimento/{mid}/stima", data={"giorni": "9"})
        with self.app.app_context():
            m = db.session.get(Movimento, mid)
            self.assertEqual((m.lavorazione_stima_iniziale, m.stima_giorni), (5, 9))  # la prima stima resta
        self.c.post(f"/veicolo/{vid}/note", data={"venduta_il": "2026-11-01"})
        with self.app.app_context():
            self.assertEqual(str(db.session.get(Veicolo, vid).venduta_il), "2026-11-01")
        pagina = self.c.get("/analisi?periodo=tutto")
        self.assertEqual(pagina.status_code, 200)
        testo = pagina.get_data(as_text=True)
        self.assertIn("Le fasi, in media", testo)
        self.assertIn("Viaggi per tratta", testo)
        self.entra("carr")
        self.assertNotEqual(self.c.get("/analisi").status_code, 200)



class TestCorreggiPosizione(Base):
    """In "Modifica dati" l'amministratore sposta un'auto in stock senza DDT e senza lasciare traccia."""
    def setUp(self):
        super().setUp()
        with self.app.app_context():
            db.session.add(Sede(nome="Piazzale B", tipo="propria", lat=45.5, lon=12.5))
            db.session.commit()
        self.vid = self.abbina()

    def manda(self, **extra):
        d = {"vin": VIN, "condizione": "nuovo", "tipologia": "vettura", "marca": "Volkswagen", "modello": "Golf",
             "colore": "Bianco", "versione": "1.5 eTSI Life", "anno": "2024", "alimentazione": "Benzina", "in_stock_dal": adesso().date().isoformat(),
             "sede_id": self._id(Sede, nome="Piazzale B")}
        d.update(extra)
        return self.c.post(f"/veicolo/{self.vid}/modifica", data=d)

    def _conta(self):
        from getvingo.models import Evento
        with self.app.app_context():
            return (Evento.query.filter_by(veicolo_id=self.vid).count(), Azione.query.filter_by(veicolo_id=self.vid).count(),
                    Ddt.query.count(), db.session.get(Veicolo, self.vid).posizione_at)

    def test_admin_cambia_sede_e_punto_senza_traccia(self):
        prima = self._conta()
        self.assertIn("Sede, piazzale o partner lavorazioni", self.c.get(f"/veicolo/{self.vid}/modifica").get_data(as_text=True))
        self.assertEqual(self.manda(lat="45.5001", lon="12.5002").status_code, 302)
        with self.app.app_context():
            v = db.session.get(Veicolo, self.vid)
            self.assertEqual((v.sede.nome, v.lat, v.lon), ("Piazzale B", 45.5001, 12.5002))
        self.assertEqual(self._conta(), prima)

    def test_senza_punto_vale_la_sede(self):
        self.manda()
        with self.app.app_context():
            v = db.session.get(Veicolo, self.vid)
            self.assertEqual((v.lat, v.lon), (45.5, 12.5))

    def test_solo_admin_sedi_proprie_e_fornitori(self):
        self.manda(sede_id=self._id(Sede, nome="Cliente C"))  # un cliente no
        with self.app.app_context():
            self.assertEqual(db.session.get(Veicolo, self.vid).sede.nome, "Sede A")
        self.manda(sede_id=self._id(Sede, nome="Carrozzeria B"), lavorazione="Carrozzeria",
                   lavorazione_note="paraurti")  # un fornitore sì (con la lavorazione), e si può riportarla indietro
        with self.app.app_context():
            self.assertEqual(db.session.get(Veicolo, self.vid).sede.nome, "Carrozzeria B")
        # senza DDT d'arrivo le pagine si aprono lo stesso (prima la Panoramica andava in errore)
        for p in ("/", "/stock", "/lavorazioni", f"/veicolo/{self.vid}", f"/veicolo/{self.vid}/tocco", "/analisi"):
            self.assertEqual(self.c.get(p).status_code, 200, p)
        self.manda(sede_id=self._id(Sede, nome="Sede A"))
        self.entra("ufficio")
        self.assertNotIn("Sede, piazzale o partner lavorazioni", self.c.get(f"/veicolo/{self.vid}/modifica").get_data(as_text=True))
        self.manda(modello="Polo")  # gli altri dati sì, la sede no
        with self.app.app_context():
            v = db.session.get(Veicolo, self.vid)
            self.assertEqual((v.sede.nome, v.modello), ("Sede A", "Polo"))

    def test_non_in_viaggio(self):
        self.parti(self.vid, "Carrozzeria B")
        self.assertNotIn("Sede, piazzale o partner lavorazioni", self.c.get(f"/veicolo/{self.vid}/modifica").get_data(as_text=True))
        self.manda()
        with self.app.app_context():
            self.assertEqual(db.session.get(Veicolo, self.vid).stato, "in_viaggio")

class TestModificaDatiAuto(Base):
    """Un solo "Modifica dati": gli stessi campi dell'ingresso in stock, per tutto il personale interno."""
    def dati_auto(self, **extra):
        d = {"vin": VIN, "condizione": "usato", "km": "30000", "tipologia": "commerciale", "targa": "GH123AB", "marca": "Volkswagen",
             "modello": "Polo", "versione": "1.0 TSI  Life", "colore": "Nero", "anno": "2024", "alimentazione": "Benzina", "in_stock_dal": "2026-10-01"}
        d.update(extra)
        return d

    def test_interni_cambiano_tutto(self):
        vid = self.abbina()
        # 22/11/2026: i dati dell'auto li modificano backoffice, resp. commerciale e admin; consegne no
        self.entra("autista")
        self.assertNotIn(f"/veicolo/{vid}/modifica", self.c.get(f"/veicolo/{vid}").get_data(as_text=True))
        self.assertEqual(self.c.get(f"/veicolo/{vid}/modifica").status_code, 403)
        self.entra("ufficio")
        self.assertIn(f"/veicolo/{vid}/modifica", self.c.get(f"/veicolo/{vid}").get_data(as_text=True))
        self.assertIn('value="Golf"', self.c.get(f"/veicolo/{vid}/modifica").get_data(as_text=True))
        r = self.c.post(f"/veicolo/{vid}/modifica", data=self.dati_auto(vin="WVWZZZ1KZAW000999"))
        self.assertEqual(r.status_code, 302)
        with self.app.app_context():
            v = db.session.get(Veicolo, vid)
            self.assertEqual((v.vin, v.condizione, v.tipologia, v.targa, v.modello, v.versione, v.colore,
                              v.creato_at.date().isoformat(), v.sede.nome),
                             ("WVWZZZ1KZAW000999", "usato", "commerciale", "GH123AB", "Polo", "1.0 TSI Life", "Nero",
                              "2026-10-01", "Sede A"))

    def test_controlli(self):
        vid = self.abbina()
        with self.app.app_context():
            db.session.add(Veicolo(vin="WVWZZZ1KZAW000777", marca="Volkswagen", modello="Up"))
            db.session.commit()
        for sbagliato in ({"vin": "WVWZZZ1KZAW000777"}, {"vin": "CORTO"}, {"in_stock_dal": "2999-01-01"},
                          {"modello": ""}, {"targa": "X1"}):
            self.c.post(f"/veicolo/{vid}/modifica", data=self.dati_auto(**sbagliato))
        with self.app.app_context():
            self.assertEqual(db.session.get(Veicolo, vid).modello, "Golf")
        self.c.post(f"/veicolo/{vid}/modifica", data=self.dati_auto(targa="X1", targa_ok="1"))
        with self.app.app_context():
            self.assertEqual(db.session.get(Veicolo, vid).targa, "X1")

    def test_fornitore_no(self):
        vid = self.abbina()
        self.entra("carr")
        self.assertEqual(self.c.post(f"/veicolo/{vid}/modifica", data=self.dati_auto()).status_code, 403)


class TestHomeFornitore(Base):
    """Home di chi esegue le lavorazioni esterne: in arrivo, poi Nei tempi · In ritardo · Completate."""
    in_carrozzeria = TestLavorazioniStimaESolleciti.in_carrozzeria

    def test_elenco_filtri_e_fine_lavori_sul_posto(self):
        vid, mid = self.in_carrozzeria(15)  # carrozzeria: stima 5 giorni lavorativi, quindi in ritardo (anche con festivi e weekend)
        self.entra("admin")
        self.parti(self.abbina_altra(), "Carrozzeria B")  # in viaggio verso la carrozzeria
        self.entra("carr")
        pagina = self.c.get("/").get_data(as_text=True)
        for testo in ("<h1>Lavorazioni</h1>", "In arrivo da voi", "Nei tempi", "In ritardo", "Completate",
                      "Carrozzeria", "Conferma la conclusione dei lavori", "In ritardo di"):
            self.assertIn(testo, pagina)
        self.assertNotIn("None", pagina)
        self.assertNotIn("Conferma la conclusione", self.c.get("/?stato=finita").get_data(as_text=True))
        # lontano dalla carrozzeria (45.1, 12.1) o senza posizione: non si chiude
        for lontano in ({"lat": "45.66", "lon": "12.24"}, {}):
            self.c.post(f"/movimento/{mid}/lavorazione-completata", data={**lontano, "rientro": "1", "torna": "/"})
            with self.app.app_context():
                self.assertIsNone(db.session.get(Movimento, mid).lavorazione_completata_at)
        # sul posto: chiusa, posizione dell'auto aggiornata subito, rientro pronto, si torna alla home
        r = self.c.post(f"/movimento/{mid}/lavorazione-completata",
                        data={"lat": "45.1003", "lon": "12.1", "note": "fatto", "rientro": "1", "torna": "/",
                              "chi_riporta": str(self._id(Utente, email="autista@t.it"))})
        self.assertEqual(r.headers["Location"], "/")
        with self.app.app_context():
            v = db.session.get(Veicolo, vid)
            self.assertIsNotNone(db.session.get(Movimento, mid).lavorazione_completata_at)
            self.assertEqual((v.lat, v.lon), (45.1003, 12.1))
            self.assertEqual(v.ultima_posizione.come, "alla fine della lavorazione")
            self.assertIsNotNone(v.movimento_predisposto)
        pagina = self.c.get("/?stato=finita").get_data(as_text=True)
        self.assertIn("Lavori conclusi", pagina)
        self.assertIn("DDT di rientro", pagina)

    def test_admin_mette_dal_fornitore_con_lavorazione_obbligatoria(self):
        vid = self.abbina()
        base = {"vin": VIN, "condizione": "nuovo", "tipologia": "vettura", "marca": "Volkswagen", "modello": "Golf",
                "colore": "Bianco", "versione": "1.5 eTSI Life", "anno": "2024", "alimentazione": "Benzina", "in_stock_dal": adesso().date().isoformat(),
                "sede_id": self._id(Sede, nome="Carrozzeria B")}
        self.c.post(f"/veicolo/{vid}/modifica", data=base)  # senza lavorazione: no
        with self.app.app_context():
            self.assertEqual(db.session.get(Veicolo, vid).sede.nome, "Sede A")
        self.c.post(f"/veicolo/{vid}/modifica", data={**base, "lavorazione": "Nessuna (solo trasferimento)",
                                                      "lavorazione_note": "x"})  # deve essere una lavorazione vera
        with self.app.app_context():
            self.assertEqual(db.session.get(Veicolo, vid).sede.nome, "Sede A")
        self.c.post(f"/veicolo/{vid}/modifica", data={**base, "lavorazione": "Carrozzeria",
                                                      "lavorazione_note": "Graffio portiera"})
        with self.app.app_context():
            v = db.session.get(Veicolo, vid)
            self.assertEqual((v.sede.nome, v.fase), ("Carrozzeria B", "lavorazione"))
            self.assertTrue(v.arrivo_qui.senza_ddt)
            mid = v.arrivo_qui.id
            self.assertEqual(Ddt.query.count(), 0)
        for p in ("/", "/stock", "/lavorazioni", f"/veicolo/{vid}"):
            self.assertEqual(self.c.get(p).status_code, 200, p)
        self.assertIn("Graffio portiera", self.c.get("/lavorazioni").get_data(as_text=True))
        # il fornitore la vede in lavorazione, con il tipo, e la chiude sul posto
        self.entra("carr")
        pagina = self.c.get("/").get_data(as_text=True)
        self.assertIn("Graffio portiera", pagina)
        self.assertIn("Conferma la conclusione dei lavori", pagina)
        self.c.post(f"/movimento/{mid}/lavorazione-completata", data={"lat": "45.1", "lon": "12.1", "rientro": "1",
                                                                     "chi_riporta": str(self._id(Utente, email="autista@t.it"))})
        with self.app.app_context():
            v = db.session.get(Veicolo, vid)
            self.assertEqual(v.fase, "da_ritirare")
            rientro = v.movimento_predisposto
            self.assertEqual((rientro.da_sede.nome, rientro.a_sede.nome), ("Carrozzeria B", "Sede A"))
        self.assertEqual(self.c.get(f"/veicolo/{vid}").status_code, 200)
        # l'admin annulla il completamento dal punto giusto
        self.entra("admin")
        with self.app.app_context():
            azione = Azione.query.filter_by(veicolo_id=vid, tipo="lavorazione_completata").one()
            self.assertIn("Annulla completamento", self.c.get(f"/veicolo/{vid}").get_data(as_text=True))
        self.c.post(f"/azione/{azione.id}/ripristina")
        with self.app.app_context():
            v = db.session.get(Veicolo, vid)
            self.assertEqual(v.fase, "lavorazione")
            self.assertIsNone(v.movimento_predisposto)

    def test_la_lavorazione_la_indica_solo_la_concessionaria(self):
        vid = self.abbina()
        self.entra("autista")  # "Inizia spostamento": la lavorazione resta da indicare
        self.c.post("/profilo-guida", data={"vettore_id": self._id(Vettore, nome="Vettore X"),
                                            "mezzo": "Bisarca", "firma": FIRMA})
        self.c.post("/t/ABCD2345", data=POS)
        self.c.post(f"/veicolo/{vid}/sposta", data={"a_sede_id": self._id(Sede, nome="Carrozzeria B")})
        self.entra("carr")
        d = self.ddt()
        self.assertIn("La indica la concessionaria", self.c.get(f"/ddt/{d}").get_data(as_text=True))
        self.c.post(f"/ddt/{d}/lavorazione", data={"lavorazione": "Carrozzeria", "lavorazione_note": "x"})
        with self.app.app_context():
            self.assertEqual(self.mov(d).lavorazione, "")
        self.entra("autista")
        self.c.post(f"/ddt/{d}/lavorazione", data={"lavorazione": "Carrozzeria", "lavorazione_note": "x"})
        with self.app.app_context():
            self.assertEqual(self.mov(d).lavorazione, "Carrozzeria")

    def _finita_senza_rientro(self):
        vid, mid = self.in_carrozzeria(2)
        self.entra("carr")
        self.c.post(f"/movimento/{mid}/lavorazione-completata", data={"lat": "45.1", "lon": "12.1"})
        return vid, mid

    def test_rientro_preparato_dal_fornitore_per_se(self):
        vid, mid = self._finita_senza_rientro()
        pagina = self.c.get("/?stato=finita").get_data(as_text=True)
        self.assertIn("Chi riporta l'auto?", pagina)
        self.c.post(f"/movimento/{mid}/rientro", data={"chi_riporta": str(self._id(Utente, email="carr@t.it"))})
        with self.app.app_context():
            r = db.session.get(Veicolo, vid).movimento_predisposto
            self.assertEqual((r.da_sede.nome, r.a_sede.nome, r.conducente), ("Carrozzeria B", "Sede A", "Carr"))
            self.assertEqual(r.vettore.sede_id, self._id(Sede, nome="Carrozzeria B"))  # vettore della carrozzeria
            rid = r.ddt_id
        # presa in carico: senza posizione no; con la posizione parte e sparisce dalle completate
        self.c.post(f"/ddt/{rid}/presa-in-carico", data={"conducente": "Carr", "firma": FIRMA, "mezzo": "Bisarca"})
        with self.app.app_context():
            self.assertEqual(db.session.get(Veicolo, vid).stato, "in_sede")
        self.c.post(f"/ddt/{rid}/presa-in-carico", data={"conducente": "Carr", "firma": FIRMA, "mezzo": "Bisarca",
                                                         "lat": "45.1", "lon": "12.1"})
        with self.app.app_context():
            self.assertEqual(db.session.get(Veicolo, vid).stato, "in_viaggio")
        self.assertNotIn("Lavori conclusi", self.c.get("/?stato=finita").get_data(as_text=True))
        self.assertIn("Uscite da voi", self.c.get("/").get_data(as_text=True))
        self.entra("admin")
        self.assertNotIn("Golf", self.c.get("/lavorazioni?stato=finita").get_data(as_text=True))

    def test_rientro_preparato_per_un_dipendente(self):
        vid, mid = self._finita_senza_rientro()
        dip = self._id(Utente, email="autista@t.it")
        self.c.post(f"/movimento/{mid}/rientro", data={"chi_riporta": str(dip)})
        with self.app.app_context():
            r = db.session.get(Veicolo, vid).movimento_predisposto
            u = db.session.get(Utente, dip)
            self.assertEqual(r.conducente, u.nome)
            self.assertTrue(r.vettore.proprio or r.vettore_id == u.vettore_id)
        # un secondo rientro no
        self.c.post(f"/movimento/{mid}/rientro", data={"chi_riporta": ""})
        with self.app.app_context():
            self.assertEqual(Ddt.query.count(), 2)  # andata + rientro

    def test_lavorazioni_nel_menu_del_fornitore(self):
        self.entra("carr")
        pagina = self.c.get("/").get_data(as_text=True)
        self.assertIn("<h1>Lavorazioni</h1>", pagina)
        self.assertNotIn("Le mie auto", pagina)
        self.assertNotIn("vi affida", pagina)

    def abbina_altra(self):
        with self.app.app_context():
            db.session.add(Tag(codice="ALTRA234"))
            db.session.commit()
        r = self.c.post("/abbina/ALTRA234", data={
            "vin": "WVWZZZ1KZAW000999", "marca": "Volkswagen", "modello": "Polo", "colore": "Nero", "condizione": "nuovo",
            "versione": "1.5 eTSI Life", "anno": "2024", "alimentazione": "Benzina",
            "sede_id": self._id(Sede, nome="Sede A"), "lat": "45.0", "lon": "12.0"})
        self.assertEqual(r.status_code, 302)
        return self._id(Veicolo, vin="WVWZZZ1KZAW000999")


class TestPagineErrore(Base):
    def test_errori_in_italiano(self):
        self.entra("carr")
        r = self.c.get("/lavorazioni")  # riservata alla concessionaria
        self.assertEqual(r.status_code, 403)
        self.assertIn("Pagina non disponibile per il tuo account", r.get_data(as_text=True))
        self.assertNotIn("Forbidden", r.get_data(as_text=True))
        r = self.c.get("/non-esiste")
        self.assertEqual(r.status_code, 404)
        self.assertIn("Pagina non trovata", r.get_data(as_text=True))


class TestRitiroAssegnato(Base):
    """DDT da ritirare: si predispone da ovunque, assegnato a una persona; solo lei lo prende in carico,
    entro 200 m dal punto di partenza."""
    def test_solo_l_incaricato_e_solo_sul_posto(self):
        vid = self.abbina()
        self.entra("ufficio")
        self.assertIn("Assegna il ritiro a", self.c.get(f"/veicolo/{vid}").get_data(as_text=True))
        self.parti(vid, "Carrozzeria B", azione="predisponi", conducente="", firma="", ore_ritiro="8")
        d = self.ddt()
        with self.app.app_context():
            self.assertEqual(self.mov(d).assegnato_a.email, "autista@t.it")
        # un altro dipendente (anche l'admin) non lo prende in carico
        self.entra("admin")
        self.presa(d, data={"conducente": "Admin", "firma": FIRMA})
        with self.app.app_context():
            self.assertEqual(self.mov(d).stato, "predisposto")
        self.assertIn("Ritiro assegnato a", self.c.get(f"/ddt/{d}").get_data(as_text=True))
        # l'incaricato lontano dalla partenza (Sede A: 45.0, 12.0) no, sul posto sì
        self.entra("autista")
        self.c.post(f"/ddt/{d}/presa-in-carico", data={"conducente": "X", "firma": FIRMA, "lat": "45.66", "lon": "12.24"})
        with self.app.app_context():
            self.assertEqual(self.mov(d).stato, "predisposto")
        self.presa(d, data={"conducente": "X", "firma": FIRMA})
        with self.app.app_context():
            m = self.mov(d)
            self.assertEqual((m.stato, m.conducente), ("aperto", m.assegnato_a.nome))

    def test_admin_elimina_destinazione_senza_ddt(self):
        officina = self._id(Sede, nome="Officina D")
        carrozzeria = self._id(Sede, nome="Carrozzeria B")
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")  # la carrozzeria ha un DDT collegato
        self.assertIn("non si può eliminare", self.c.get(f"/admin/sedi/{carrozzeria}").get_data(as_text=True))
        self.c.post(f"/admin/sedi/{carrozzeria}/elimina")
        self.assertIn("Elimina Officina D", self.c.get(f"/admin/sedi/{officina}").get_data(as_text=True))
        self.c.post(f"/admin/sedi/{officina}/elimina")
        with self.app.app_context():
            self.assertIsNotNone(db.session.get(Sede, carrozzeria))
            self.assertIsNone(db.session.get(Sede, officina))


class TestQui(Base):
    """Chi è già dove si trova l'auto vede "Qui" e non "Portami qui"."""
    def test_fornitore_vede_qui_la_concessionaria_portami_qui(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        self.arrivo(self.ddt())
        self.entra("ufficio")  # in ufficio: la carrozzeria è altrove
        pagina = self.c.get(f"/veicolo/{vid}").get_data(as_text=True)
        self.assertIn("Portami qui", pagina)
        self.assertIn("info-striscia", pagina)  # dove si trova: striscia compatta (13/11/2026)
        self.entra("carr")  # l'auto è da loro
        pagina = self.c.get(f"/veicolo/{vid}").get_data(as_text=True)
        self.assertNotIn("Portami qui", pagina)
        self.assertNotIn("Dove si trova", pagina)
        self.assertIn("<b>Qui</b>", pagina)
        # la concessionaria dopo un tocco sul posto vede "Qui"
        self.entra("ufficio")
        self.c.post("/t/ABCD2345", data={"lat": "45.1", "lon": "12.1"})
        pagina = self.c.get(f"/veicolo/{vid}").get_data(as_text=True)
        self.assertNotIn("Portami qui", pagina)
        self.assertIn("vicino a te", pagina)

    def test_sezioni_del_fornitore(self):
        self.entra("carr")
        pagina = self.c.get("/").get_data(as_text=True)
        for testo in ("In arrivo da voi · 0", "Nessuna auto in viaggio verso di voi", "In lavorazione",
                      "Completate · da ritirare"):
            self.assertIn(testo, pagina)
        self.assertNotIn("Completate · da ritirare", self.c.get("/?stato=ritardo").get_data(as_text=True))


class TestDaFareSoloLeMie(Base):
    """"Solo le mie" a sinistra di "Tutte". 23/12/2026: un solo filtro per tutta la Home (?mie=), di base per mansione."""
    def test_vista_iniziale_per_mansione(self):
        # amministratore e preparatore partono da "Tutte", le altre mansioni da "Solo le mie"
        home = self.c.get("/?panoramica=1").get_data(as_text=True)  # admin
        # 14/12/2026, rifacimento fase 8 (axe): i link del segmentato usano aria-current, non aria-pressed
        self.assertIn('mie=0" aria-current="true">Tutte', home)
        self.assertLess(home.index(">Solo le mie<"), home.index(">Tutte<"))
        self.assertEqual(home.count('aria-label="Quali attività"'), 1)
        self.entra("autista")
        self.assertIn('mie=1" aria-current="true">Solo le mie', self.c.get("/?panoramica=1").get_data(as_text=True))
        self.assertIn('mie=0" aria-current="true">Tutte', self.c.get("/?panoramica=1&mie=0").get_data(as_text=True))


class TestControlliDellaSera(Base):
    """Viaggi in ritardo da verificare, Analisi solo all'admin, ricezione in sede solo dalla concessionaria."""
    def test_viaggio_oltre_un_ora_dall_arrivo_stimato(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        self.assertNotIn("Arrivo in ritardo", self.c.get("/").get_data(as_text=True))
        with self.app.app_context():
            m = self.mov(self.ddt())
            m.partenza_at = adesso() - timedelta(minutes=(m.stima_viaggio_min or 20) + 90)
            db.session.commit()
        pagina = self.c.get("/").get_data(as_text=True)
        self.assertIn("Arrivo in ritardo", pagina)  # 22/11/2026: nell'agenda, sotto l'attività
        self.assertIn("Movimentazioni di oggi", pagina)

    def test_viaggio_dal_fornitore_senza_stima(self):
        """Rientro da un fornitore senza posizione sulla mappa: l'arrivo non si stima, ma dopo 3 ore è da verificare."""
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        with self.app.app_context():
            m = self.mov(self.ddt())
            m.a_sede.lat = m.a_sede.lon = None  # destinazione senza posizione: niente stima
            m.stima_viaggio_min = None
            m.partenza_at = adesso() - timedelta(hours=2)
            db.session.commit()
        self.assertNotIn("Arrivo in ritardo", self.c.get("/").get_data(as_text=True))
        with self.app.app_context():
            m = self.mov(self.ddt())
            m.partenza_at = adesso() - timedelta(hours=4)
            db.session.commit()
        pagina = self.c.get("/").get_data(as_text=True)
        self.assertIn("Arrivo in ritardo", pagina)
        self.assertIn("arrivo non stimabile", pagina)  # 22/11/2026: nell'agenda della Home

    def test_analisi_solo_admin(self):
        self.assertEqual(self.c.get("/analisi").status_code, 200)
        self.entra("ufficio")
        self.assertEqual(self.c.get("/analisi").status_code, 403)
        self.assertNotIn("Analisi dei tempi", self.c.get("/").get_data(as_text=True))

    def test_ricezione_in_sede_la_conferma_la_concessionaria(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        self.arrivo(self.ddt())
        self.entra("carr")  # la carrozzeria la riporta lei, col suo DDT
        self.c.post("/profilo-guida", data={"vettore_id": self._id(Vettore, nome="Vettore X"),
                                            "mezzo": "Bisarca", "firma": FIRMA})
        self.c.post(f"/veicolo/{vid}/sposta", data={"a_sede_id": self._id(Sede, nome="Sede A"),
                                                     "lat": "45.1", "lon": "12.1"})
        d = self.ddt()
        with self.app.app_context():
            self.assertEqual(self.mov(d).stato, "aperto")
        self.assertIn("La ricezione la conferma", self.c.get(f"/ddt/{d}").get_data(as_text=True))
        self.arrivo(d)  # il fornitore arrivato in Sede A non chiude il DDT
        with self.app.app_context():
            self.assertEqual(self.mov(d).stato, "aperto")
        self.entra("ufficio")
        self.arrivo(d)
        with self.app.app_context():
            self.assertEqual(self.mov(d).stato, "chiuso")


class TestUniforma(Base):
    """Vetture e furgoni caricati tutti allo stesso modo: le scritture diverse si correggono da sole."""
    def test_regole_di_scrittura(self):
        from getvingo import uniforma
        self.assertEqual(uniforma.formatta("  grigio   moonstone "), "Grigio Moonstone")
        self.assertEqual(uniforma.formatta("GOLF 8 etsi"), "Golf 8 eTSI")
        self.assertEqual(uniforma.formatta("x3 xdrive"), "X3 xDrive")
        self.assertEqual(uniforma.formatta("golf 8 eTSI"), "Golf 8 eTSI")  # lettere miste: restano
        self.assertEqual(uniforma.formatta("a3 sportback tdi"), "A3 Sportback TDI")
        self.assertEqual(uniforma.formatta("cx-30"), "CX-30")
        self.assertEqual(uniforma.formatta("q4 e-tron"), "Q4 e-tron")
        for giusto in ("Serie 1 118i", "Formentor VZ", "600e La Prima", "Renegade 4xe", "Ypsilon LX", "C-HR", "Qashqai e-Power"):
            self.assertEqual(uniforma.formatta(giusto), giusto)  # nomi già scritti bene non si toccano
        with self.app.app_context():
            self.assertEqual(uniforma.valore("marca", "vw"), "Volkswagen")
            self.assertEqual(uniforma.valore("marca", "mercedes benz"), "Mercedes-Benz")
            self.assertEqual(uniforma.valore("marca", "bmw"), "BMW")

    def test_riusa_la_scrittura_gia_presente(self):
        vid = self.abbina()  # VW Golf Bianco
        base = {"vin": VIN, "condizione": "nuovo", "tipologia": "vettura", "in_stock_dal": adesso().date().isoformat(), "anno": "2024", "alimentazione": "Benzina"}
        self.c.post(f"/veicolo/{vid}/modifica", data={**base, "marca": "volkswagen", "modello": "golf",
                                                      "versione": "1.5 etsi life", "colore": "bianco PURO"})
        with self.app.app_context():
            v = db.session.get(Veicolo, vid)
            self.assertEqual((v.marca, v.modello, v.versione, v.colore), ("Volkswagen", "Golf", "1.5 eTSI Life", "Bianco Puro"))
            v2 = Veicolo(vin="WVWZZZ1KZAW000777", marca="  VOLKSWAGEN", modello="GOLF ", versione="1.5 ETSI LIFE",
                         colore="bianco  puro")
            db.session.add(v2)
            from getvingo import uniforma
            uniforma.auto(v2)
            self.assertEqual((v2.marca, v2.modello, v2.versione, v2.colore), ("Volkswagen", "Golf", "1.5 eTSI Life", "Bianco Puro"))
            self.assertEqual(v.descrizione, "Volkswagen Golf")  # il colore non è nel nome


class TestUniformaEsistenti(Base):
    """Gestione → Uniforma i dati delle auto: anteprima delle correzioni, poi si applicano col pulsante."""
    def test_anteprima_e_applica(self):
        with self.app.app_context():
            g.org_id = 1
            db.session.add_all([
                Veicolo(vin="WVWZZZ1KZAW000801", marca="VW", modello="golf", colore="bianco", sede_id=1),
                Veicolo(vin="WVWZZZ1KZAW000802", marca="Volkswagen", modello="Golf", colore="Bianco", sede_id=1),
                Veicolo(vin="WVWZZZ1KZAW000803", marca="volkswagen ", modello="GOLF", versione="1.5 etsi", colore="BIANCO", sede_id=1)])
            db.session.commit()
        pagina = self.c.get("/admin/uniforma").get_data(as_text=True)
        self.assertIn("Uniforma i dati delle auto", pagina)
        self.assertIn("“VW”", pagina)
        with self.app.app_context():
            self.assertEqual(Veicolo.query.filter_by(marca="VW").count(), 1)  # l'anteprima non cambia niente
        self.c.post("/admin/uniforma")
        with self.app.app_context():
            dati = {(v.marca, v.modello, v.colore) for v in Veicolo.query.filter(Veicolo.vin.like("%0008%"))}
            self.assertEqual(dati, {("Volkswagen", "Golf", "Bianco")})
            self.assertEqual(Veicolo.query.filter_by(vin="WVWZZZ1KZAW000803").one().versione, "1.5 eTSI")
        self.assertIn("Niente da correggere", self.c.get("/admin/uniforma").get_data(as_text=True))


class TestCatalogoVetture(Base):
    """Gestione → Catalogo delle vetture (15/11/2026): file CSV o Excel con marca, modello e versione;
    al salvataggio vince la sua scrittura e le sue versioni sono le prime proposte."""
    CSV = ("Marca;Modello;Versione\nVolkswagen;T-Roc;1.5 eTSI 150 CV Life\nVolkswagen;T-Roc;2.0 TDI R-Line\n"
           "volkswagen;t-roc;1.5 ETSI 150 cv life\nPeugeot;e-2008;GT 156 CV\n;Senza marca;x\n")

    def _xlsx(self):
        import zipfile
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("xl/sharedStrings.xml", '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                       '<si><t>marca</t></si><si><t>modello</t></si><si><t>allestimento</t></si>'
                       '<si><t>Peugeot</t></si><si><t>2008</t></si><si><t>Allure 1.2 PureTech 130</t></si></sst>')
            z.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                       '<sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c><c r="C1" t="s"><v>2</v></c></row>'
                       '<row r="2"><c r="A2" t="s"><v>3</v></c><c r="B2" t="s"><v>4</v></c><c r="C2" t="s"><v>5</v></c></row>'
                       '<row r="3"><c r="A3" t="s"><v>3</v></c><c r="B3"><v>3008</v></c></row></sheetData></worksheet>')
        return buf.getvalue()

    def test_carica_corregge_e_propone(self):
        r = self.c.post("/admin/catalogo", data={"file": (io.BytesIO(self.CSV.encode()), "catalogo.csv")},
                        content_type="multipart/form-data", follow_redirects=True)
        pagina = r.get_data(as_text=True)
        self.assertIn("2 marche", pagina)
        self.assertIn("saltate: 6", pagina)
        with self.app.app_context():
            from getvingo import uniforma
            from getvingo.models import CatalogoAuto
            self.assertEqual(CatalogoAuto.query.count(), 3)  # la riga ripetuta conta una volta
            self.assertEqual(uniforma.valore("modello", "troc", marca="volkswagen"), "T-Roc")
            self.assertEqual(uniforma.valore("versione", "2.0 tdi r line", marca="Volkswagen", modello="T-Roc"), "2.0 TDI R-Line")
            self.assertEqual(uniforma.valore("modello", "E 2008", marca="Peugeot"), "e-2008")
        d = self.c.get("/api/versioni?marca=volkswagen&modello=t-roc").get_json()
        self.assertEqual(d["catalogo"], ["1.5 eTSI 150 CV Life", "2.0 TDI R-Line"])
        d = self.c.get("/api/catalogo?marca=peugeot").get_json()
        self.assertEqual((d["marche"], d["modelli"]), (["Volkswagen", "Peugeot"], ["e-2008"]))
        self.assertIn("Dal catalogo", self.c.get("/static/datiauto.js").get_data(as_text=True))
        # un'auto caricata con una scrittura diversa prende quella del catalogo
        vid = self.abbina()
        base = {"vin": VIN, "condizione": "nuovo", "tipologia": "vettura", "in_stock_dal": adesso().date().isoformat(),
                "anno": "2024", "alimentazione": "Benzina", "colore": "Nero"}
        self.c.post(f"/veicolo/{vid}/modifica", data={**base, "marca": "VW", "modello": "troc", "versione": "2.0 tdi r-line"})
        with self.app.app_context():
            v = db.session.get(Veicolo, vid)
            self.assertEqual((v.marca, v.modello, v.versione), ("Volkswagen", "T-Roc", "2.0 TDI R-Line"))
        # Excel: sostituisce il catalogo, intestazione "allestimento", versione facoltativa, numeri come testo
        self.c.post("/admin/catalogo", data={"file": (io.BytesIO(self._xlsx()), "listino.xlsx")}, content_type="multipart/form-data")
        with self.app.app_context():
            from getvingo.models import CatalogoAuto
            self.assertEqual({(c.marca, c.modello, c.versione) for c in CatalogoAuto.query},
                             {("Peugeot", "2008", "Allure 1.2 PureTech 130"), ("Peugeot", "3008", "")})
        self.assertIn("marca;modello;versione", self.c.get("/admin/catalogo?scarica=1").get_data(as_text=True))
        self.c.post("/admin/catalogo", data={"azione": "svuota"})
        with self.app.app_context():
            from getvingo.models import CatalogoAuto
            self.assertEqual(CatalogoAuto.query.count(), 0)
        self.entra("ufficio")
        self.assertNotEqual(self.c.get("/admin/catalogo").status_code, 200)  # solo l'amministratore


class TestRichieste16Novembre(Base):
    """16/11/2026: loghi dal catalogo, filtro per attività in Preparazione, Da fare che segue Solo le mie / Tutte."""
    def test_loghi_dal_catalogo(self):
        self.app.instance_path = tempfile.mkdtemp()
        csv_ = "marca;modello\nVolkswagen;Golf\nAlfa Romeo;Tonale\n"
        self.c.post("/admin/catalogo", data={"file": (io.BytesIO(csv_.encode()), "c.csv")}, content_type="multipart/form-data")
        pagina = self.c.get("/admin/catalogo").get_data(as_text=True)
        self.assertIn("Carica più loghi insieme", pagina)
        svg = b"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 10 10'><circle r='5'/></svg>"
        r = self.c.post("/admin/catalogo/loghi", data={"loghi": [(io.BytesIO(svg), "alfa-romeo_logo.svg"),
                                                                  (io.BytesIO(svg), "volkswagen.svg"),
                                                                  (io.BytesIO(svg), "boh.svg")]},
                        content_type="multipart/form-data", follow_redirects=True).get_data(as_text=True)
        self.assertIn("Loghi caricati: Alfa Romeo, Volkswagen", r)
        self.assertIn("boh.svg", r)
        self.assertIn("/marchi/ufficiali/alfa-romeo.svg", self.c.get("/admin/catalogo").get_data(as_text=True))
        r = self.c.post("/admin/marchi", data={"marca": "Volkswagen", "torna": "catalogo",
                                               "file": (io.BytesIO(svg), "vw.svg")}, content_type="multipart/form-data")
        self.assertIn("/admin/catalogo", r.headers["Location"])

    def test_filtro_attivita_e_da_fare(self):
        vid = self.abbina()
        self.c.post(f"/veicolo/{vid}/preparazione", data={"torna": "/"})
        with self.app.app_context():
            self.assertEqual(Preparazione.query.count(), 1)
        p = self.c.get("/preparazione").get_data(as_text=True)
        self.assertIn("Attività da fare", p)
        self.assertIn("attivita=Controllo", p)
        self.assertIn("Volkswagen Golf", self.c.get("/preparazione?attivita=Controllo+rientro").get_data(as_text=True))
        self.assertNotIn("Volkswagen Golf", self.c.get("/preparazione?attivita=Lavaggio").get_data(as_text=True))
        home = self.c.get("/?mie=1").get_data(as_text=True)
        self.assertNotIn("Niente che tocchi a te", home)
        self.assertIn('id="i-contakm"', home)


class TestTelefonoSnello(Base):
    """Telefono snello (12/11/2026): il tocco mostra una cosa da fare, "scorri per confermare",
    "Annulla" per pochi secondi a chi ha appena fatto l'azione."""
    def profilo(self, chi="autista"):
        self.entra(chi)
        self.c.post("/profilo-guida", data={"vettore_id": self._id(Vettore, nome="Vettore X"),
                                            "mezzo": "Bisarca", "firma": FIRMA})

    def test_destinazioni_sotto_l_auto_e_lavorazione_scelta_alla_partenza(self):
        vid = self.abbina()
        self.profilo()
        self.c.post("/t/ABCD2345", data=POS)
        pagina = self.c.get(f"/veicolo/{vid}/tocco").get_data(as_text=True)
        for testo in ("Dove la porti?", "Carrozzeria B", "foglio-partenza", "data-scorri", "Nuova destinazione"):
            self.assertIn(testo, pagina)
        torna = f"/veicolo/{vid}/tocco"
        # lavorazione senza dettagli: non parte, si torna alla schermata del tocco
        r = self.c.post(f"/veicolo/{vid}/sposta", data={"a_sede_id": self._id(Sede, nome="Carrozzeria B"),
                                                        "lavorazione": "Carrozzeria", "torna": torna})
        self.assertEqual(r.headers["Location"], torna)
        with self.app.app_context():
            self.assertEqual(Ddt.query.count(), 0)
        self.c.post(f"/veicolo/{vid}/sposta", data={"a_sede_id": self._id(Sede, nome="Carrozzeria B"), "torna": torna,
                                                    "lavorazione": "Carrozzeria", "lavorazione_note": " paraurti  dietro "})
        d = self.ddt()
        with self.app.app_context():
            m = self.mov(d)
            self.assertEqual((m.lavorazione, m.lavorazione_note, m.causale), ("Carrozzeria", "paraurti dietro", "Invio lavorazione"))
        self.arrivo(d)  # con la lavorazione già indicata il DDT si chiude all'arrivo
        with self.app.app_context():
            self.assertEqual(self.mov(d).stato, "chiuso")

    def test_annulla_subito_solo_chi_ha_fatto_e_solo_per_pochi_secondi(self):
        vid = self.abbina()
        self.profilo()
        r = self.c.post(f"/veicolo/{vid}/sposta", data={"a_sede_id": self._id(Sede, nome="Officina D")})
        pagina = self.c.get(r.headers["Location"]).get_data(as_text=True)
        self.assertIn("annulla-subito", pagina)
        self.assertNotIn("annulla-subito", self.c.get(r.headers["Location"]).get_data(as_text=True))  # una volta sola
        with self.app.app_context():
            azione = Azione.query.filter_by(tipo="partenza").one().id
        self.entra("ufficio")  # un altro non può
        self.c.post(f"/azione/{azione}/ripristina")
        with self.app.app_context():
            self.assertIsNone(Ddt.query.one().annullato_at)
        self.entra("autista")
        self.c.post(f"/azione/{azione}/ripristina")
        with self.app.app_context():
            d, v = Ddt.query.one(), db.session.get(Veicolo, vid)
            self.assertIsNotNone(d.annullato_at)  # il DDT va tra i Cancellati, il numero non si riusa
            self.assertIn("Annullato subito da Autista", d.motivo_annullamento)
            self.assertEqual((v.stato, v.sede.nome), ("in_sede", "Sede A"))
        # passato il tempo non si annulla più
        self.c.post(f"/veicolo/{vid}/sposta", data={"a_sede_id": self._id(Sede, nome="Officina D")})
        with self.app.app_context():
            a = Azione.query.filter_by(tipo="partenza", ripristinata_at=None).one()
            a.at = a.at - timedelta(seconds=servizi.ANNULLA_SUBITO_S + 1)
            db.session.commit()
            azione = a.id
        self.c.post(f"/azione/{azione}/ripristina")
        with self.app.app_context():
            self.assertEqual(Ddt.query.filter(Ddt.annullato_at.is_(None)).count(), 1)

    def test_preparatore_il_tocco_vale_come_passo(self):
        vid = self.abbina()
        self.c.post(f"/veicolo/{vid}/preparazione")
        with self.app.app_context():
            u = Utente(nome="Prep", email="prep@t.it", ruolo="preparatore")
            u.imposta_password("pw")
            db.session.add(u)
            db.session.commit()
        fasi = lambda: [f.nome for f in Preparazione.query.one().fasi_fatte]
        self.entra("autista")  # le altre mansioni: il tocco da solo non chiude il passo
        self.c.post("/t/ABCD2345", data=POS)
        with self.app.app_context():
            self.assertEqual(fasi(), [])
        self.entra("prep")
        r = self.c.post("/t/ABCD2345", data=POS)
        self.assertIn("fatto=0", r.headers["Location"])
        self.assertIn("annulla-subito", self.c.get(r.headers["Location"]).get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(fasi(), ["Controllo rientro"])
            azione = Azione.query.filter_by(tipo="preparazione_fase").one().id
        self.c.post(f"/azione/{azione}/ripristina")  # toccato per sbaglio: si annulla subito
        with self.app.app_context():
            self.assertEqual(fasi(), [])

    def test_ritiro_assegnato_dal_tocco_con_la_firma_salvata(self):
        vid = self.abbina()
        self.entra("ufficio")
        self.parti(vid, "Carrozzeria B", azione="predisponi", conducente="", firma="", ore_ritiro="8")
        d = self.ddt()
        self.profilo()
        self.c.post("/t/ABCD2345", data={"lat": "45.0", "lon": "12.0"})  # sul posto, in Sede A
        pagina = self.c.get(f"/veicolo/{vid}/tocco").get_data(as_text=True)
        self.assertIn("Il ritiro è tuo", pagina)
        self.assertIn("Sei a 0 m da Sede A", pagina)
        self.c.post(f"/ddt/{d}/presa-in-carico", data={"firma_salvata": "1", "conducente": "Autista"})
        with self.app.app_context():
            m = self.mov(d)
            self.assertEqual((m.stato, m.firma_conducente, m.firma_salvata, m.mezzo), ("aperto", FIRMA, False, "Su strada (guidata)"))  # 22/11/2026: firma col dito, mai quella salvata; modalità: quella del DDT predisposto

    def test_partner_lavori_finiti_dal_tocco(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        d = self.ddt()
        self.entra("carr")
        self.arrivo(d)
        self.c.post("/t/ABCD2345", data={"lat": "45.1", "lon": "12.1"})
        pagina = self.c.get(f"/veicolo/{vid}/tocco").get_data(as_text=True)
        self.assertIn("Chi la riporta?", pagina)
        self.assertIn("Lavori finiti", pagina)
        self.c.post(f"/movimento/{self._id(Movimento, ddt_id=d)}/lavorazione-completata",
                    data={"rientro": "1", "chi_riporta": "altro", "chi_riporta_altro": str(self._id(Utente, email="autista@t.it"))})
        with self.app.app_context():
            self.assertIsNotNone(self.mov(d).lavorazione_completata_at)
            rientro = Movimento.query.filter_by(stato="predisposto").one()
            self.assertEqual(rientro.assegnato_a.email, "autista@t.it")

    def test_danno_senza_descrizione(self):
        vid = self.abbina()
        self.c.post(f"/veicolo/{vid}/danno", data={"zona": "Cofano", "foto": [(io.BytesIO(JPEG), "a.jpg")]},
                    content_type="multipart/form-data")
        with self.app.app_context():
            self.assertEqual((Danno.query.one().zona, Danno.query.one().descrizione), ("Cofano", ""))
        self.assertIn("Nessuna descrizione", self.c.get("/danno/1").get_data(as_text=True))

    def test_niente_dashboard_dal_telefono(self):
        # 14/12/2026: dal telefono niente "Per te / Dashboard", nemmeno per l'amministratore: solo la home essenziale
        for ruolo in ("admin", "autista"):
            self.entra(ruolo)
            pagina = self.c.get("/?vista=dashboard").get_data(as_text=True)
            self.assertNotIn('aria-label="Cosa vedere"', pagina)
            self.assertNotIn("y-home-tel", pagina)
            self.assertIn('class="y-home solo-computer"', pagina)
            self.assertIn("Da fare per te", pagina)

    def test_home_dal_telefono_cose_per_te(self):
        vid = self.abbina()
        self.entra("ufficio")
        self.parti(vid, "Carrozzeria B", azione="predisponi", conducente="", firma="", ore_ritiro="8")
        self.entra("autista")
        pagina = self.c.get("/").get_data(as_text=True)
        # 22/11/2026, telefono B1: Tocca l'adesivo e "Da fare per te" con l'azione e la destinazione
        for testo in ("data-leggi-nfc", "Da fare per te", "Porta a Carrozzeria B", "<h1>Home</h1>"):
            self.assertIn(testo, pagina)


class TestTelefonoEssenziale(Base):
    """Dal telefono (12/11/2026 sera): due voci di menu, pagine da computer con un avviso, ricerca, Trova l'auto."""
    def test_menu_e_pagine_da_computer(self):
        vid = self.abbina()
        self.entra("autista")
        home = self.c.get("/").get_data(as_text=True)
        self.assertIn("Da fare", home)  # 14/11 sera: "I tuoi lavori" compare solo se c'è altro oltre a Da fare
        self.assertIn('grid-template-columns:repeat(3, 1fr)', home)  # Home · Cerca · DDT
        for url in ("/stock", "/lavorazioni", "/preparazione", "/ddt", "/danni"):
            self.assertIn("Questa pagina si usa dal computer", self.c.get(url).get_data(as_text=True), url)
        cerca = self.c.get("/cerca?q=000123").get_data(as_text=True)
        self.assertIn("risultati-telefono", cerca)
        self.assertIn(f"/veicolo/{vid}", cerca)
        scheda = self.c.get(f"/veicolo/{vid}").get_data(as_text=True)
        self.assertIn("Trova l'auto", scheda)
        trova = self.c.get(f"/veicolo/{vid}/trova").get_data(as_text=True)
        self.assertIn("data-trova", trova)
        self.assertIn("Apri nelle mappe", trova)

    def test_cerca_per_parole_mappa_e_miei_ddt(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")  # DDT emesso dall'admin
        for q in ("Volkswagen Golf", "golf bianco", "ZZZ1KZ", "AW000123"):
            self.assertIn(f"/veicolo/{vid}", self.c.get(f"/cerca?q={q}&parziale=1").get_data(as_text=True), q)
        self.assertNotIn(f"/veicolo/{vid}", self.c.get("/cerca?q=golf+rosso&parziale=1").get_data(as_text=True))
        pagina = self.c.get("/cerca").get_data(as_text=True)
        self.assertIn("mappa-telefono", pagina)
        # 03/12/2026: dalla ricerca del telefono l'auto si vede sulla mappa e si trova con la freccia
        trovata = self.c.get("/cerca?q=golf").get_data(as_text=True)
        self.assertIn(f'data-auto-id="{vid}"', trovata)
        self.assertIn(f"/veicolo/{vid}/trova", trovata)
        self.assertIn("user-scalable=no", trovata)  # niente zoom della pagina dal telefono
        ddt = self.c.get("/miei-ddt").get_data(as_text=True)  # terza scheda: i DDT legati a chi guarda
        for testo in ("I tuoi DDT", "In corso · 1", "DDT 1/", "/miei-ddt/chiusi"):
            self.assertIn(testo, ddt)
        self.assertNotIn("Nessun DDT chiuso", ddt)  # 29/11/2026: i chiusi stanno nella pagina secondaria
        self.arrivo(self.ddt())
        self.assertIn("In corso · 0", self.c.get("/miei-ddt").get_data(as_text=True))
        chiusi = self.c.get("/miei-ddt/chiusi").get_data(as_text=True)
        for testo in ("DDT chiusi di recente", "DDT 1/", "torna-indietro"):
            self.assertIn(testo, chiusi)

    def test_home_fornitori_preparazioni_e_calendario(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        self.arrivo(self.ddt())
        # 22/11/2026 notte: in Home solo l'essenziale; fornitori esterni in Statistiche, stock per marca in Vetture
        home = self.c.get("/").get_data(as_text=True)
        for testo in ("Calendario della settimana", 'class="y-tel solo-telefono"', 'class="y-home solo-computer"'):
            self.assertIn(testo, home)
        for testo in ("Partner lavorazioni · ultimi", "Stock per marca"):
            self.assertNotIn(testo, home)
        self.assertIn("Carrozzeria B", self.c.get("/analisi").get_data(as_text=True))
        self.assertNotIn("Stock per marca", self.c.get("/stock").get_data(as_text=True))  # 13/12/2026 sera: tolto

    def test_admin_gestisce_gli_account_dal_telefono(self):
        pagina = self.c.get("/admin/aziende").get_data(as_text=True)
        self.assertNotIn("Questa pagina si usa dal computer", pagina)
        self.assertIn("Utenti e partner", self.c.get("/profilo").get_data(as_text=True))
        self.assertIn("Questa pagina si usa dal computer", self.c.get("/admin/sedi").get_data(as_text=True))


class TestDecodificaVin(unittest.TestCase):
    """Decodifica dal VIN (references/01_Guida_Struttura_VIN.md, 02_VIN_Knowledge_Base_AI.md): solo dati certi."""
    def test_esempi_delle_guide(self):
        from datetime import date
        from getvingo.vin import cifra_controllo, decodifica
        oggi = date(2026, 11, 13)
        d = decodifica("WVWZZZ1KZ6W000001", oggi)
        self.assertEqual((d["marca"], d["modello"], d["generazione"], d["anno_modello"], d["paese"]),
                         ("Volkswagen", "Golf", "V", 2006, "Germania"))
        d = decodifica("ZFA31200000123456", oggi)  # Fiat: progetto 312 = 500, anno non codificato
        self.assertEqual((d["marca"], d["modello"], d["anno_modello"], d["paese"]), ("Fiat", "500", None, "Italia"))
        self.assertEqual(cifra_controllo("1M8GDM9A_KP042788".replace("_", "0")), "X")
        d = decodifica("1M8GDM9AXKP042788", oggi)  # USA: posizione 7 numerica = ciclo 1980-2009
        self.assertEqual((d["anno_modello"], d["cifra_controllo"]["ok"], d["avvisi"]), (1989, True, []))
        self.assertEqual(decodifica("WAUZZZGY5RA037752", oggi)["anno_modello"], 2024)
        self.assertEqual(decodifica("ZFA25000001234567", oggi)["tipologia"], "commerciale")  # Ducato
        self.assertEqual(decodifica("WDD2050421F123456", oggi)["modello"], "Classe C")

    def test_niente_dati_inventati(self):
        from getvingo.vin import decodifica
        d = decodifica("VR3UHZKXZRJ456120")  # Peugeot: modello e anno non si ricavano in Europa
        self.assertEqual((d["marca"], d["modello"], d["anno_modello"], d["paese"]), ("Peugeot", "", None, "Francia"))
        self.assertEqual(decodifica("WF0XXXTTGXKA12345")["tipologia"], "")  # Ford fa auto e furgoni: non si indovina
        self.assertEqual(decodifica("WF0XXXTTGXKA12345")["alimentazione"], "")  # dal VIN non si sa
        self.assertEqual(decodifica("5YJ3E1EA7KF317000")["alimentazione"], "Elettrica")  # Tesla fa solo elettriche
        self.assertEqual(decodifica("XXX00000000000000")["marca"], "")

    def test_cifra_di_controllo_sbagliata_solo_proposta(self):
        from getvingo.vin import decodifica
        d = decodifica("1M8GDM9AXKP04278B")  # l'OCR ha letto B al posto di 8
        self.assertEqual(d["vin"], "1M8GDM9AXKP04278B")  # il VIN non cambia da solo
        self.assertEqual(d["proposta"], "1M8GDM9AXKP042788")
        self.assertIn("forse è 1M8GDM9AXKP042788", d["avvisi"][0])
        self.assertEqual(decodifica("WVWZZZ1KZ6W000001")["avvisi"], [])  # in Europa la posizione 9 è libera


class TestCivico(unittest.TestCase):
    def test_via_e_civico_puliti(self):
        from getvingo.anagrafica import pulisci_via
        for scritto, atteso in [("Via Roma, n. 12/a", "Via Roma 12/A"), ("via Roma n°12", "via Roma 12"),
                                ("Via Roma 12 A", "Via Roma 12/A"), ("Via Roma 12 BIS", "Via Roma 12 bis"),
                                ("Via 4 Novembre", "Via 4 Novembre"), ("Via 4 Novembre  7", "Via 4 Novembre 7"),
                                ("Via Roma s.n.c.", "Via Roma snc"), ("Via Roma 12/14", "Via Roma 12/14")]:
            self.assertEqual(pulisci_via(scritto), atteso, scritto)


class TestCompilaDalVin(Base):
    def test_api_e_salvataggio(self):
        r = self.c.get("/api/veicolo?vin=WVWZZZAUZFW123456").json
        self.assertEqual((r["marca"], r["modello"], r["tipologia"], r["anno_modello"], r["paese"]),
                         ("Volkswagen", "Golf", "vettura", 2015, "Germania"))
        self.assertEqual(r["fonti"], {"marca": "DAL VIN", "modello": "DAL VIN", "tipologia": "DAL VIN", "anno": "DAL VIN"})
        self.assertEqual(r["anno"], 2015)
        r = self.c.get("/api/veicolo?vin=1M8GDM9A0KP042788").json  # cifra di controllo sbagliata: avviso
        self.assertIn("non torna", r["avvisi"][0])
        # modello non scritto: al salvataggio quello del VIN
        self.c.post("/abbina/ABCD2345", data={"vin": "ZFA31200000654321", "condizione": "nuovo", "colore": "Rosso",
                                              "versione": "1.0 Hybrid", "anno": "2024", "alimentazione": "Benzina",
                                              "sede_id": self._id(Sede, nome="Sede A")})
        with self.app.app_context():
            v = Veicolo.query.filter_by(vin="ZFA31200000654321").one()
            self.assertEqual((v.marca, v.modello), ("Fiat", "500"))


class TestDatiAutoObbligatori(Base):
    def test_versione_anno_colore_obbligatori_e_scritti_uguali(self):
        base = {"vin": "WVWZZZAUZFW123456", "marca": "volkswagen", "modello": "GOLF", "condizione": "nuovo",
                "sede_id": self._id(Sede, nome="Sede A")}
        r = self.c.post("/abbina/ABCD2345", data=base)  # senza versione e colore non entra
        self.assertIn("manca versione, alimentazione, colore", r.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(Veicolo.query.count(), 0)
        # anno non scelto: dal VIN (Volkswagen lo codifica: F = 2015); colore e versione scritti uguali
        self.c.post("/abbina/ABCD2345", data=dict(base, versione="1.6 tdi highline", colore="BIANCO perla", alimentazione="Diesel"))
        with self.app.app_context():
            v = Veicolo.query.filter_by(vin="WVWZZZAUZFW123456").one()
            self.assertEqual((v.marca, v.modello, v.versione, v.colore, v.anno),
                             ("Volkswagen", "Golf", "1.6 TDI Highline", "Bianco perla", 2015))  # 24/12/2026: finitura minuscola
        d = self.c.get("/api/versioni?marca=Volkswagen&modello=Golf&anno=2015").json
        self.assertEqual((d["anno"], d["altre"], d["colori"]), (["1.6 TDI Highline"], [], ["Bianco perla"]))
        self.assertEqual(self.c.get("/api/versioni?marca=Volkswagen&modello=Golf&anno=2020").json["altre"], ["1.6 TDI Highline"])
        self.assertEqual(self.c.get("/api/formatta?campo=colore&testo=grigio NARDO").json["testo"], "Grigio Nardo")
        # un valore già presente scritto male non si ricopia: si corregge
        with self.app.app_context():
            v = Veicolo.query.one(); v.colore = "rosso corsa"; db.session.commit()
        self.assertEqual(self.c.get("/api/formatta?campo=colore&testo=ROSSO CORSA").json["testo"], "Rosso Corsa")


class TestRientroDaComputer(Base):
    def test_concessionaria_predispone_partner_crea(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        self.arrivo(self.ddt())
        with self.app.app_context():
            m = Movimento.query.filter_by(veicolo_id=vid).one()
            m.lavorazione_completata_at = adesso()
            db.session.commit()
        for url in (f"/veicolo/{vid}", "/lavorazioni"):
            pagina = self.c.get(url).get_data(as_text=True)
            self.assertNotIn("Crea DDT di rientro", pagina, url)  # vale solo sul posto: da computer no
        self.assertIn("Predisponi rientro", self.c.get("/lavorazioni").get_data(as_text=True))
        self.assertIn('id="predisponi"', self.c.get(f"/veicolo/{vid}").get_data(as_text=True))


class TestDestinazioniOrdinate(Base):
    """"Dove la porti?" dalla più probabile (13/11/2026 notte)."""
    def test_ordine_e_vedi_tutte(self):
        vid = self.abbina()  # Golf (vettura) in Sede A
        with self.app.app_context():
            db.session.add_all([Sede(nome="Sede E", tipo="propria", lat=45.5, lon=12.5),
                                Sede(nome="Allestimenti F", tipo="allestitore", lat=45.6, lon=12.6),
                                Sede(nome="Detailing G", tipo="altro", lat=45.7, lon=12.7)])
            db.session.commit()
        with self.app.app_context():
            g.utente = Utente.query.filter_by(email="admin@t.it").one()
            v = db.session.get(Veicolo, vid)
            nomi = [s.nome for s, _ in servizi.destinazioni_ordinate(v, g.utente)]
            self.assertEqual(nomi[0], "Sede E")                # prima le altre sedi della concessionaria
            self.assertEqual(nomi[-1], "Allestimenti F")       # un allestitore per una vettura: in fondo
        self.c.post("/profilo-guida", data={"vettore_id": self._id(Vettore, nome="Vettore X"), "mezzo": "Bisarca", "firma": FIRMA})
        self.c.post("/t/ABCD2345", data=POS)
        pagina = self.c.get(f"/veicolo/{vid}/tocco").get_data(as_text=True)
        self.assertIn('class="btn pieno vedi-tutte"', pagina)                 # più di 4: le altre con "Vedi tutte"
        self.assertEqual(pagina.count("data-in-piu hidden"), len(nomi) - 4)
        # dal fornitore: in testa il luogo da cui è arrivata
        self.parti(vid, "Carrozzeria B")
        self.arrivo(self.ddt())
        with self.app.app_context():
            g.utente = Utente.query.filter_by(email="admin@t.it").one()
            primo, motivo = servizi.destinazioni_ordinate(db.session.get(Veicolo, vid), g.utente)[0]
            self.assertEqual((primo.nome, motivo), ("Sede A", "da qui è arrivata"))

    def test_anagrafica_dell_auto(self):
        vid = self.abbina()
        self.c.post("/t/ABCD2345", data=POS)
        self.assertIn(f"/veicolo/{vid}/dati", self.c.get(f"/veicolo/{vid}/tocco").get_data(as_text=True))
        pagina = self.c.get(f"/veicolo/{vid}/dati").get_data(as_text=True)
        for testo in ("Telaio (VIN)", "Versione", "1.5 eTSI Life", "Alimentazione", "Benzina", "Anno", "2024", "Adesivo", "ABCD2345"):
            self.assertIn(testo, pagina)


class TestCalendarioPanoramica(Base):
    def test_preparazioni_e_lavorazioni_insieme(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        self.arrivo(self.ddt())
        home = self.c.get("/").get_data(as_text=True)
        self.assertIn("Calendario della settimana", home)  # 22/11/2026: Home B1
        self.assertIn("/calendario", home)
        cal = self.c.get("/calendario").get_data(as_text=True)  # il mese intero: preparazioni e lavorazioni insieme
        # 24/11/2026: a fine mese la fine lavori (5 giorni lavorativi) cade nel mese dopo: si guarda anche quello
        oggi = adesso().date()
        dopo = f"{oggi.year + (oggi.month == 12)}-{oggi.month % 12 + 1:02d}"
        cal += self.c.get(f"/calendario?mese={dopo}").get_data(as_text=True)
        self.assertIn('class="cal-voce lavorazione previsto', cal)
        self.assertIn("fine lavori", cal)


class TestFinePrevistaFornitori(unittest.TestCase):
    """Fine lavori con gli orari delle aziende esterne (14/11/2026): 8–12 e 13–17, giorni lavorativi, alla mezz'ora."""
    def test_calcolo(self):
        app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://", "SECRET_KEY": "t"})
        usa_org_1(app)
        with app.app_context():
            db.create_all()
            f = servizi.fine_lavori_prevista
            self.assertEqual(f(datetime(2026, 11, 16, 10, 10), 1), datetime(2026, 11, 17, 10, 30))  # 10:10 → arrotondata 10:30
            self.assertEqual(f(datetime(2026, 11, 14, 10, 0), 1), datetime(2026, 11, 16, 17, 0))    # arrivata sabato: lunedì
            self.assertEqual(f(datetime(2026, 11, 16, 16, 50), 2), datetime(2026, 11, 18, 17, 0))
            self.assertEqual(f(datetime(2026, 12, 23, 15, 20), 2), datetime(2026, 12, 28, 15, 30))  # Natale e Santo Stefano saltati


class TestImpronteDeiBeni(Base):
    """15/11/2026, manuale del marchio v1.0 sez. 05: un'impronta per auto, unica su tutto il portale, in sequenza
    di caricamento (il numero libero più basso), di nuovo libera solo se l'auto viene eliminata."""
    def test_regole_del_manuale(self):
        from getvingo import impronte as I
        visti = set()
        gen = I.liberi(set())
        for _ in range(400):
            c = I.celle(next(gen))
            self.assertNotIn(c, visti)
            visti.add(c)
            self.assertEqual(c.count("v"), 1)
            self.assertTrue(10 <= c.count("a") <= 18)
            righe = [c[i * 5:i * 5 + 5] for i in range(5)]
            self.assertNotIn(".....", righe)
            self.assertFalse(any(all(r[j] == "." for r in righe) for j in range(5)))
            self.assertGreater(sum(x != y for x, y in zip(c, I.BRAND)), 1)
        self.assertFalse(I.valida(I.BRAND))
        self.assertFalse(I.valida(I.PRECEDENTE))
        # la regola è fissa: lo stesso numero dà sempre lo stesso disegno, numeri diversi disegni diversi
        self.assertEqual(I.celle(12345), I.celle(12345))
        self.assertEqual(len({I.combinazione(n) for n in range(5000)}), 5000)

    def test_assegnate_in_sequenza_e_riusate_solo_dopo_eliminazione(self):
        from getvingo import impronte as I
        attese = I.liberi(set())
        primi = [next(attese) for _ in range(4)]
        with self.app.app_context():
            for k in range(3):
                db.session.add(Veicolo(vin=f"ZFA3120000012345{k}", marca="Fiat", modello="500", sede_id=1))
                db.session.commit()
            auto = Veicolo.query.order_by(Veicolo.id).all()
            self.assertEqual([v.impronta for v in auto], primi[:3])
            seconda = auto[1]
            servizi.elimina_veicolo(seconda, Utente.query.filter_by(email="admin@t.it").one())
            db.session.commit()
            nuova = Veicolo(vin="ZFA31200000999999", marca="Fiat", modello="Panda", sede_id=1)
            db.session.add(nuova)
            db.session.commit()
            self.assertEqual(nuova.impronta, primi[1])  # ripresa quella liberata
            altra = Veicolo(vin="ZFA31200000888888", marca="Fiat", modello="Tipo", sede_id=1)
            db.session.add(altra)
            db.session.commit()
            self.assertEqual(altra.impronta, primi[3])
            vid = nuova.id
        # 24/12/2026 sera: sulla pagina l'impronta compare solo dopo il primo abbinamento con la posizione
        segno = f'aria-label="Impronta Getvingo n. {primi[1] + 1}"'
        self.assertNotIn(segno, self.c.get(f"/veicolo/{vid}").get_data(as_text=True))
        with self.app.app_context():
            from getvingo.models import Evento
            tag = Tag.query.filter_by(veicolo_id=vid).first()
            if tag is None:  # l'adesivo già pronto della base di prova
                tag = Tag.query.filter_by(codice="ABCD2345").one()
                tag.veicolo_id = vid
            tag.origine = "digitale"
            db.session.add(Evento(veicolo_id=vid, tipo="abbinamento", lat=45.0, lon=12.0))
            db.session.commit()
            tid = tag.id
        self.assertNotIn(segno, self.c.get(f"/veicolo/{vid}").get_data(as_text=True))  # solo codice digitale: no
        with self.app.app_context():
            db.session.get(Tag, tid).origine = "stampato"
            db.session.commit()
        # 26/12/2026: l'impronta è spenta su tutto il portale (impronte.VISIBILE); riaccesa, compare
        self.assertNotIn(segno, self.c.get(f"/veicolo/{vid}").get_data(as_text=True))
        from unittest import mock
        with mock.patch.object(I, "VISIBILE", True):
            self.assertIn(segno, self.c.get(f"/veicolo/{vid}").get_data(as_text=True))

    def test_auto_gia_caricate_ricevono_impronta_in_ordine(self):
        from getvingo import impronte as I
        with self.app.app_context():
            for k in range(3):
                db.session.add(Veicolo(vin=f"WVWZZZ1KZAW00099{k}", marca="Volkswagen", modello="Golf", sede_id=1,
                                       impronta=None))
            db.session.commit()
            db.session.execute(db.text("UPDATE veicolo SET impronta = NULL"))
            db.session.commit()
            self.assertEqual(I.assegna_mancanti(), 3)
            gen = I.liberi(set())
            self.assertEqual([v.impronta for v in Veicolo.query.order_by(Veicolo.id)], [next(gen) for _ in range(3)])


class TestTempiLavorativi(Base):
    """15/11/2026: tutti i tempi sui giorni lavorativi. Caso dell'utente: dal fornitore "da 4 giorni" e
    "giorno 4 di 2" con un solo giorno di lavoro effettivo."""
    def test_lavorazione_su_giorni_e_ore_lavorative(self):
        from unittest import mock
        from getvingo import models
        venerdi = datetime(2026, 11, 13, 16, 0)   # arrivo venerdì alle 16
        lunedi = datetime(2026, 11, 16, 10, 0)    # oggi lunedì alle 10
        with self.app.app_context():
            m = Movimento(veicolo_id=None, stato="chiuso", lavorazione="Meccanica", lavorazione_stima_giorni=2,
                          arrivo_at=venerdi)
            with mock.patch.object(models, "adesso", return_value=lunedi), \
                    mock.patch.object(servizi, "adesso", return_value=lunedi):
                self.assertEqual(servizi.giorni_lavorativi_tra(venerdi, lunedi), 1)  # sabato e domenica non contano
                self.assertEqual(servizi.ore_lavorate_fornitore(venerdi, lunedi), timedelta(hours=3))  # 16–17 + 8–10
                self.assertEqual(m.giorno_lavorazione, 1)  # 3 ore di lavoro: ancora il primo giorno (prima "giorno 4")
                self.assertEqual(m.avanzamento_lavorazione, 19)  # 3 ore su 16
                self.assertEqual(m.giorni_ritardo, 0)
                # fine prevista: 16 ore lavorative dall arrivo (ven 1 h, lun 8 h, mar 7 h) → martedì alle 16
                self.assertEqual(m.lavorazione_prevista_at, datetime(2026, 11, 17, 16, 0))
            giovedi = datetime(2026, 11, 19, 9, 0)
            with mock.patch.object(models, "adesso", return_value=giovedi), \
                    mock.patch.object(servizi, "adesso", return_value=giovedi):
                self.assertEqual(m.giorni_ritardo, 2)  # mercoledì e giovedì
                self.assertEqual(m.giorno_lavorazione, 4)  # 26 ore lavorate: quarto giorno su 2 stimati

    def test_filtri_contano_solo_giorni_lavorativi(self):
        from unittest import mock
        from getvingo import filtri
        lunedi = datetime(2026, 11, 16, 10, 0)
        with self.app.app_context(), mock.patch.object(filtri, "adesso", return_value=lunedi):
            self.assertEqual(filtri.da_tempo(datetime(2026, 11, 13, 9, 0)), "da 1 giorno")    # da venerdì
            self.assertEqual(filtri.ritardo(datetime(2026, 11, 12, 18, 0)), "2 giorni")      # da giovedì sera
            self.assertEqual(filtri.resta(datetime(2026, 11, 18, 10, 0)), "2 giorni")        # a mercoledì
            self.assertEqual(filtri.resta(datetime(2026, 11, 17, 12, 0), fornitore=True), "1 giorno e 2 h")  # lun 10–17 (6 h) + mar 8–12 (4 h) = 10 h

    def test_analisi_in_tempi_lavorativi(self):
        from getvingo import analisi
        venerdi, lunedi = datetime(2026, 11, 13, 16, 0), datetime(2026, 11, 16, 10, 0)
        with self.app.app_context():
            self.assertEqual(servizi.ore_lavorate_concessionaria(venerdi, lunedi), timedelta(hours=4))  # 16–18:30 + 8:30–10
            self.assertEqual(analisi.durata(3), "3 h")
            self.assertEqual(analisi.durata(16), "2 giorni")          # 16 ore di lavoro = 2 giorni lavorativi
            self.assertEqual(analisi.durata(30, lavorativa=False), "1,2 giorni")  # i viaggi restano in tempo reale


class TestDaFareDettaglio(Base):
    """29/11/2026: ogni voce di "Da fare" della Home apre una schermata che spiega cosa succede e cosa fare."""

    def test_ritiro_apre_la_schermata_dedicata(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B", azione="predisponi", conducente="", firma="", ore_ritiro="8")
        home = self.c.get("/?mie=0").get_data(as_text=True)
        self.assertIn(f"/da-fare/{vid}", home)
        r = self.c.get(f"/da-fare/{vid}")
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        for c in ("Cosa fare", "I dati che servono adesso", "Perché conta", "Apri la scheda completa", "Carrozzeria B"):
            self.assertIn(c, html)

    def test_niente_da_fare(self):
        vid = self.abbina()
        self.assertIn("Niente da fare", self.c.get(f"/da-fare/{vid}").get_data(as_text=True))

    def test_firma_conferma_l_azione(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B", azione="predisponi", conducente="", firma="", ore_ritiro="8")
        self.entra("autista")  # il ritiro è suo: la presa in carico chiede la firma, che conferma l'apertura del DDT
        html = self.c.get(f"/ddt/{self.ddt()}").get_data(as_text=True)
        self.assertIn('data-conferma="Conferma e apri il DDT"', html)


class TestPaginaPubblicaAdesivo(Base):
    """29/11/2026: chi tocca l'adesivo senza accesso vede solo i dati del veicolo (mai la concessionaria)."""

    def test_senza_accesso_solo_dati_del_veicolo(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        self.c.post("/logout")
        r = self.c.get("/t/abcd2345")
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        for c in ("Golf", "Volkswagen", "1.5 eTSI Life", "Bianco", "Benzina", "2024", "<b>0123</b>", "Accedi"):
            self.assertIn(c, html)
        for c in (VIN, "Test S.r.l.", "Sede A", "Carrozzeria B", "DDT", "Mario Rossi", "Dove la porti"):
            self.assertNotIn(c, html)
        self.assertIn("next=/t/abcd2345", html.replace("%2F", "/"))
        # nessuna posizione salvata da chi non ha accesso: il POST torna alla pagina pubblica
        self.assertTrue(self.c.post("/t/ABCD2345", data=POS).headers["Location"].endswith("/t/ABCD2345"))

    def test_senza_accesso_link_unico_e_adesivo_libero(self):
        self.c.post("/logout")
        r = self.c.get("/t?uid=04A23B1C5D6E80")
        self.assertEqual(r.status_code, 200)
        self.assertIn("non è ancora su un veicolo", r.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(Tag.query.filter_by(uid="04A23B1C5D6E80").count(), 0)  # niente adesivi registrati
        self.assertIn("non è ancora su un veicolo", self.c.get("/t/ABCD2345").get_data(as_text=True))
        self.assertEqual(self.c.get("/t/NONESISTE").status_code, 404)

    def test_auto_consegnata_mostra_ancora_i_dati(self):
        vid = self.abbina()
        with self.app.app_context():
            v = db.session.get(Veicolo, vid)
            tag = Tag.query.filter_by(codice="ABCD2345").one()
            tag.veicolo = None
            v.stato = "consegnato"
            db.session.commit()
        self.c.post("/logout")
        self.assertIn("Golf", self.c.get("/t/ABCD2345").get_data(as_text=True))

    def test_con_accesso_resta_il_tocco_di_sempre(self):
        self.abbina()
        self.assertIn("Rilevo la posizione", self.c.get("/t/ABCD2345").get_data(as_text=True))


class TestAdesiviDaIphone(Base):
    """09/12/2026: i link da iPhone non si generano più; gli adesivi già scritti con /t/<codice> restano validi."""

    def test_pagina_iphone_porta_al_registro(self):
        r = self.c.post("/admin/adesivi/iphone", data={"quanti": "3"})
        self.assertIn("/admin/tag", r.headers["Location"])
        with self.app.app_context():
            self.assertEqual(Tag.query.filter_by(origine="iphone").count(), 0)
        html = self.c.get("/admin/tag").get_data(as_text=True)
        self.assertNotIn("Da iPhone", html)
        self.assertNotIn("TagWriter", html)
        self.assertNotIn("adesivi/iphone", self.c.get("/profilo").get_data(as_text=True))

    def test_adesivo_iphone_gia_scritto_funziona_e_non_si_riusa(self):
        with self.app.app_context():
            db.session.add(Tag(codice="ABCD0100", origine="iphone"))
            db.session.commit()
        self.assertIn("/abbina/ABCD0100", self.c.post("/t/ABCD0100", data=POS).headers["Location"])
        self.c.get("/t?uid=04A23B1C5D6E80")  # adesivo nuovo col link unico: codice nuovo
        with self.app.app_context():
            self.assertNotIn(Tag.query.filter_by(uid="04A23B1C5D6E80").one().codice, ("ABCD0100", "ABCD2345"))

    def test_solo_amministratore(self):
        self.entra("ufficio")
        self.assertEqual(self.c.get("/admin/adesivi/iphone").status_code, 403)


class TestLinkUnicoAdesivi(Base):
    """20/11/2026: un solo link per tutti gli adesivi, /t?uid=<numero di serie> (UID mirror)."""
    UID = "04A23B1C5D6E80"

    def test_primo_tocco_registra_l_adesivo_e_apre_nuova_auto(self):
        r = self.c.get(f"/t?uid={self.UID.lower()}")
        self.assertEqual(r.status_code, 302)
        with self.app.app_context():
            tag = Tag.query.filter_by(uid=self.UID).one()
            codice = tag.codice
        self.assertTrue(r.headers["Location"].endswith(f"/t/{codice}"))
        self.assertIn(f"/abbina/{codice}", self.c.post(f"/t/{codice}", data=POS).headers["Location"])
        # secondo tocco: stesso adesivo, nessun codice nuovo
        self.assertTrue(self.c.get(f"/t?uid={self.UID}").headers["Location"].endswith(f"/t/{codice}"))
        with self.app.app_context():
            self.assertEqual(Tag.query.filter_by(uid=self.UID).count(), 1)

    def test_contatore_e_due_punti_ignorati(self):
        self.c.get(f"/t?uid={self.UID}x000012")
        self.c.get("/t?uid=04:a2:3b:1c:5d:6e:80")
        with self.app.app_context():
            self.assertEqual(Tag.query.filter_by(uid=self.UID).count(), 1)

    def test_adesivo_abbinato_apre_l_auto(self):
        vid = self.abbina()
        with self.app.app_context():
            Tag.query.filter_by(codice="ABCD2345").one().uid = self.UID
            db.session.commit()
        self.assertTrue(self.c.get(f"/t?uid={self.UID}").headers["Location"].endswith("/t/ABCD2345"))
        self.assertIn(f"/veicolo/{vid}/tocco", self.c.post("/t/ABCD2345", data=POS).headers["Location"])

    def test_senza_numero_di_serie_spiega_cosa_fare(self):
        r = self.c.get("/t?uid=")
        self.assertEqual(r.status_code, 404)
        html = r.get_data(as_text=True)
        self.assertIn("Adesivo da completare", html)
        self.assertIn("Scrivi adesivi", html)  # 25/11/2026: si riscrive da Android (TagWriter resta un ripiego)
        self.assertNotIn("eliminati", html)
        self.assertIn("Leggi il numero di serie", html)  # 24/11/2026: da Android si apre lo stesso
        # un segnaposto di zeri non è un numero di serie
        self.assertEqual(self.c.get("/t?uid=00000000000000").status_code, 404)

    def test_numero_di_serie_altrove_nel_link(self):
        r = self.c.get("/t?uid=&x=04A23B1C5D6E80")
        self.assertEqual(r.status_code, 302)
        with self.app.app_context():
            self.assertEqual(Tag.query.filter_by(uid="04A23B1C5D6E80").count(), 1)

    def test_fornitore_non_registra_adesivi_nuovi(self):
        self.entra("carr")
        self.assertEqual(self.c.get(f"/t?uid={self.UID}").status_code, 403)

    def test_link_unico_in_gestione(self):  # 09/12/2026: il link sta in Scrivi adesivi, il registro porta lì
        self.assertIn("/admin/adesivi/scrivi", self.c.get("/admin/tag").get_data(as_text=True))
        self.assertIn("/t?uid=", self.c.get("/admin/adesivi/scrivi").get_data(as_text=True))


class TestAppIphone(Base):
    """09/12/2026: app iPhone (app-iphone/): link universali spenti finché non c'è il Team ID di Apple."""

    def test_link_universali_solo_col_team_id(self):
        import json, os
        self.assertEqual(self.c.get("/.well-known/apple-app-site-association").status_code, 404)
        os.environ["GETVINGO_APPLE_TEAM_ID"] = "ABCDE12345"
        try:
            r = self.c.get("/.well-known/apple-app-site-association")
        finally:
            del os.environ["GETVINGO_APPLE_TEAM_ID"]
        self.assertEqual((r.status_code, r.mimetype), (200, "application/json"))
        dettagli = json.loads(r.data)["applinks"]["details"][0]
        self.assertEqual(dettagli["appIDs"], ["ABCDE12345.com.getvingo.app"])
        self.assertIn({"/": "/t/*"}, dettagli["components"])

    def test_scrivi_adesivi_sa_dell_app(self):
        html = self.c.get("/admin/adesivi/scrivi").get_data(as_text=True)
        self.assertIn("getvingoNfcApp", html)
        self.assertIn("app Getvingo per iPhone", html)


class TestUnSoloModoPerGliAdesivi(Base):
    """24/11/2026, scelta dell'utente: gli adesivi si preparano solo col link unico (via Prepara adesivi e Forza)."""
    def tocca(self, seriale):
        return self.c.get(f"/t?uid={seriale}")

    def test_niente_prepara_adesivi_ne_forza(self):
        self.assertEqual(self.c.get("/admin/adesivi/prepara").status_code, 404)
        self.assertEqual(self.c.post("/admin/adesivi/prenota", json={"seriale": "04A23B1C5D6E80"}).status_code, 404)
        self.assertEqual(self.c.post("/admin/tag").status_code, 405)
        self.assertNotIn("Prepara adesivi", self.c.get("/profilo").get_data(as_text=True))
        html = self.c.get("/admin/tag").get_data(as_text=True)
        self.assertIn("Come preparare gli adesivi", html)
        self.assertIn("Scrivi adesivi", html)  # 25/11/2026: si riscrive da Android (TagWriter resta un ripiego)
        self.assertNotIn("Forza", html)

    def test_link_ufficiale_fuori_dal_computer_locale(self):
        from getvingo import admin
        with self.app.test_request_context(base_url="https://getvingo.onrender.com"):
            self.assertEqual(admin._base_adesivi(), ("https://getvingo.com", False))
        with self.app.test_request_context(base_url="http://127.0.0.1:5050"):
            self.assertEqual(admin._base_adesivi(), ("http://127.0.0.1:5050", True))

    def test_codici_gia_creati_non_si_riusano(self):
        """09/12/2026: un codice già creato può avere il suo link scritto su un altro adesivo: sempre codici nuovi."""
        with self.app.app_context():
            org = db.session.get(Organizzazione, 1)
            org.sigla = "TEST"
            db.session.add_all([Tag(codice="TEST-0002"), Tag(codice="TEST-0001"), Tag(codice="TEST-0010")])
            db.session.commit()
        codici = [self.tocca(f"04A23B1C5D6E8{n}").headers["Location"].rsplit("/", 1)[1] for n in range(3)]
        self.assertEqual(codici, ["TEST-0011", "TEST-0012", "TEST-0013"])


class TestRegistroAdesivi(Base):
    """21/11/2026: registro degli adesivi (chi li ha registrati e abbinati)."""
    def test_primo_abbinamento_registrato_e_codice_non_riusato(self):
        vid = self.abbina()
        with self.app.app_context():
            t = Tag.query.filter_by(codice="ABCD2345").one()
            self.assertEqual((t.primo_vin, t.primo_abbinamento_da.nome, t.ultimo_veicolo_id), (VIN, "Admin", vid))
            v = db.session.get(Veicolo, vid)
            v.tag.veicolo = None  # come alla consegna: l'adesivo si stacca ma resta sull'auto
            db.session.commit()
        # un adesivo nuovo non prende mai il codice di uno rimasto su un'auto consegnata
        codice = self.c.get("/t?uid=04A23B1C5D6E80").headers["Location"].rsplit("/", 1)[1]
        self.assertNotEqual(codice, "ABCD2345")
        html = self.c.get("/admin/tag?vista=consegnate").get_data(as_text=True)
        self.assertIn("ABCD2345", html)
        self.assertIn(VIN, html)

    def test_registro_mostra_chi_ha_registrato(self):
        codice = self.c.get("/t?uid=04A23B1C5D6E80").headers["Location"].rsplit("/", 1)[1]
        html = self.c.get("/admin/tag").get_data(as_text=True)
        self.assertIn(codice, html)
        self.assertIn("Link unico, registrato al primo tocco", html)
        self.assertIn("Admin", html)


class TestTrasferimentoDealer(TestPiuClienti):
    """21/11/2026: auto venduta a un altro dealer Getvingo, con i dati e l'adesivo (codice nuovo, link vecchio valido).
    22/11/2026: il dealer si cerca per nome; l'auto si toglie dallo stock solo dopo il DDT in uscita verso di lui."""
    def setUp(self):
        super().setUp()
        with self.app.app_context():
            db.session.get(Organizzazione, self.org2).sigla = "ALTRA"
            db.session.get(Organizzazione, 1).sigla = "TEST"
            g.org_id = self.org2
            Azienda.query.one().piva = "IT01234567890"
            g.org_id = 1
            # da noi il dealer è una destinazione esterna di tipo concessionario, con la sua P. IVA e un altro nome
            db.session.add(Sede(nome="Altra Auto Treviso", tipo="concessionario", piva="01234567890", lat=45.2, lon=12.2,
                                comune="Treviso", provincia="TV"))
            db.session.commit()

    def uscita(self, vid, arriva=False):
        self.parti(vid, "Altra Auto Treviso", causale="Vendita", lavorazione="Nessuna (solo trasferimento)")
        if arriva:
            self.arrivo(self.ddt())

    def test_ricerca_per_nome(self):
        self.assertEqual(self.c.get("/api/dealer?q=altra").get_json(), [{"id": self.org2, "nome": "Altra Auto S.p.A."}])
        self.assertEqual(self.c.get("/api/dealer?q=nessuno").get_json(), [])     # non configurato: nessun risultato
        self.assertEqual(self.c.get("/api/dealer?q=al").get_json(), [])          # servono 3 lettere
        self.assertEqual(self.c.get("/api/dealer?q=%25%25%25").get_json(), [])   # % non vale come jolly
        self.entra("ufficio")
        self.assertEqual(self.c.get("/api/dealer?q=altra").status_code, 403)

    def test_sotto_segnala_danno_e_pulsante_solo_dopo_il_ddt(self):
        vid = self.abbina()
        html = self.c.get(f"/veicolo/{vid}").get_data(as_text=True)
        self.assertLess(html.index("Segnala danno</a>"), html.index("Trasferisci a un altro dealer Getvingo"))
        self.assertIn("Nome della concessionaria", html)
        self.assertNotIn("Togli dallo stock", html)
        # scelto il dealer senza DDT: si spiega cosa manca, e il trasferimento è rifiutato
        r = self.c.post(f"/veicolo/{vid}/trasferisci", data={"dealer_id": self.org2})
        self.assertIn("Prima serve il DDT in uscita verso Altra Auto S.p.A.", r.get_data(as_text=True))
        r = self.c.post(f"/veicolo/{vid}/trasferisci", data={"dealer_id": self.org2, "conferma": "1"}, follow_redirects=True)
        self.assertIn("Prima serve il DDT in uscita", r.get_data(as_text=True))
        # col DDT in uscita (in viaggio) la scheda mostra il pulsante
        self.uscita(vid)
        html = self.c.get(f"/veicolo/{vid}").get_data(as_text=True)
        self.assertIn("Trasferimento a Altra Auto S.p.A.", html)
        self.assertIn("Togli dallo stock e trasferisci", html)

    def test_trasferimento_completo(self):
        vid = self.abbina()
        with self.app.app_context():
            Tag.query.filter_by(codice="ABCD2345").one().uid = "04A23B1C5D6E80"
            db.session.commit()
        self.uscita(vid, arriva=True)  # Vendita: all'arrivo l'auto è già consegnata, il pulsante resta
        self.assertIn("Togli dallo stock e trasferisci", self.c.get(f"/veicolo/{vid}").get_data(as_text=True))
        r = self.c.post(f"/veicolo/{vid}/trasferisci", data={"dealer_id": self.org2})
        self.assertIn("Trasferire a Altra Auto S.p.A.?", r.get_data(as_text=True))
        self.assertEqual(self.c.post(f"/veicolo/{vid}/trasferisci", data={"dealer_id": self.org2, "conferma": "1"}).status_code, 302)
        with self.app.app_context():
            v = db.session.get(Veicolo, vid)
            self.assertEqual((v.stato, v.trasferita_a, v.tag), ("consegnato", "Altra Auto S.p.A.", None))
            vecchio = Tag.query.filter_by(codice="ABCD2345").one()
            self.assertEqual((vecchio.trasferito_a, vecchio.uid), ("Altra Auto S.p.A.", None))
        self.assertNotIn("Togli dallo stock", self.c.get(f"/veicolo/{vid}").get_data(as_text=True))
        # da noi l'adesivo dice dove è andato
        self.assertIn("passato a Altra Auto", self.c.post("/t/ABCD2345", data=POS).get_data(as_text=True))
        # l'altro dealer ha l'auto con i dati e l'adesivo con la sua sigla; il link vecchio e il numero di serie portano lì
        self.c.post("/logout")
        self.c.post("/login", data={"email": "admin@altra.it", "password": "Xpassword2!"})
        with self.app.app_context():
            g.org_id = self.org2
            nuova = Veicolo.query.filter_by(vin=VIN).one()
            self.assertEqual((nuova.marca, nuova.modello, nuova.stato, nuova.tag.codice), ("Volkswagen", "Golf", "in_sede", "ALTRA-0001"))
            self.assertEqual(nuova.tag.uid, "04A23B1C5D6E80")
            self.assertEqual(Movimento.query.count(), 0)  # niente DDT né storico dell'altro dealer
        r = self.c.post("/t/ABCD2345", data=POS, follow_redirects=True)
        self.assertIn(f"/veicolo/{nuova.id}/tocco", r.request.path)
        self.assertTrue(self.c.get("/t?uid=04A23B1C5D6E80").headers["Location"].endswith("/t/ALTRA-0001"))

    def test_rifiuti(self):
        vid = self.abbina()
        r = self.c.post(f"/veicolo/{vid}/trasferisci", data={"dealer_id": "1"}, follow_redirects=True)
        self.assertIn("È la tua concessionaria", r.get_data(as_text=True))
        r = self.c.post(f"/veicolo/{vid}/trasferisci", data={"dealer_id": "999"}, follow_redirects=True)
        self.assertIn("Nessun risultato trovato", r.get_data(as_text=True))
        self.uscita(vid)
        self.entra("ufficio")
        r = self.c.post(f"/veicolo/{vid}/trasferisci", data={"dealer_id": self.org2, "conferma": "1"}, follow_redirects=True)
        self.assertIn("Solo un amministratore", r.get_data(as_text=True))
        self.assertNotIn("Togli dallo stock", self.c.get(f"/veicolo/{vid}").get_data(as_text=True))


class TestNuovaAutoAPassi(Base):
    """22/11/2026: pagina Nuova auto a passi; VIN già in stock → Vedi i dati · Crea DDT · Metti in preparazione."""
    def test_pagina_a_passi(self):
        html = self.c.get("/abbina/ABCD2345").get_data(as_text=True)
        for testo in ("Leggi il VIN", "Inquadra l'etichetta del VIN", "Scrivi il VIN a mano", "È giusto?",
                      "Non riesco a leggerlo", "Targa", "nuova-auto.js"):
            self.assertIn(testo, html)
        self.assertNotIn("tesseract.min.js", html)  # l'OCR si scarica solo quando si scatta la foto

    def test_vin_gia_in_stock(self):
        vid = self.abbina()
        with self.app.app_context():
            db.session.add(Tag(codice="NUOVO123"))
            db.session.commit()
        d = self.c.get(f"/api/veicolo?vin={VIN}").get_json()
        self.assertEqual((d["esistente"]["id"], d["esistente"]["adesivo"]), (vid, "ABCD2345"))
        self.assertTrue(d["esistente"]["puo_preparare"])
        self.assertIsNone(self.c.get("/api/veicolo?vin=ZFA31200000999999").get_json().get("esistente"))
        # Vedi i dati
        r = self.c.post("/abbina/NUOVO123/esistente", data={"vin": VIN, "azione": "dati"})
        self.assertIn(f"/veicolo/{vid}/dati", r.headers["Location"])
        # Crea DDT: la lettura sul posto vale come tocco dell'auto
        r = self.c.post("/abbina/NUOVO123/esistente", data={"vin": VIN, "azione": "sposta"})
        self.assertTrue(r.headers["Location"].endswith(f"/veicolo/{vid}/tocco"))
        with self.c.session_transaction() as s:
            self.assertEqual(s["ultimo_tocco"]["veicolo"], vid)
        # Metti in preparazione
        self.c.post("/abbina/NUOVO123/esistente", data={"vin": VIN, "azione": "prepara"})
        with self.app.app_context():
            self.assertIsNotNone(db.session.get(Veicolo, vid).preparazione_attiva)
            self.assertIsNone(Tag.query.filter_by(codice="NUOVO123").one().veicolo_id)  # l'adesivo nuovo resta libero
        # VIN sconosciuto: si torna alla nuova auto
        r = self.c.post("/abbina/NUOVO123/esistente", data={"vin": "ZFA31200000999999", "azione": "dati"})
        self.assertTrue(r.headers["Location"].endswith("/abbina/NUOVO123"))


class TestSvuota(TestPiuClienti):
    """22/11/2026: Gestione → Svuota per un nuovo test (solo admin, solo la propria concessionaria, scrivendo SVUOTA)."""
    def test_svuota_solo_la_propria(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        self.assertIn("Svuota per un nuovo test", self.c.get("/admin/").get_data(as_text=True))
        self.assertIn("<b>1</b> auto", self.c.get("/admin/svuota").get_data(as_text=True))
        r = self.c.post("/admin/svuota", data={"conferma": "no"}, follow_redirects=True)
        self.assertIn("Niente cancellato", r.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(Veicolo.query.count(), 1)
        self.entra("ufficio")
        self.assertEqual(self.c.post("/admin/svuota", data={"conferma": "SVUOTA"}).status_code, 403)
        self.entra("admin")
        r = self.c.post("/admin/svuota", data={"conferma": "svuota"}, follow_redirects=True)
        self.assertIn("Portale svuotato: tolte 1 auto, 1 DDT", r.get_data(as_text=True))
        tutte = {"tutte_le_organizzazioni": True}
        with self.app.app_context():
            self.assertEqual((Veicolo.query.filter_by(org_id=1).execution_options(**tutte).count(),
                              Ddt.query.filter_by(org_id=1).execution_options(**tutte).count(),
                              Tag.query.filter_by(org_id=1).execution_options(**tutte).count()), (0, 0, 0))
            self.assertEqual(Tag.query.filter_by(codice="ZZZZ9999").execution_options(**tutte).count(), 1)  # l'altra resta
            self.assertTrue(Sede.query.filter_by(nome="Sede A").count())


class TestFirmeColDito(Base):
    """22/11/2026: firma col dito obbligatoria del conducente alla partenza e del destinatario all'arrivo, sopra il
    timbro della società; timbro e sigla del vettore copiati in automatico (senza, il DDT non parte)."""
    def test_senza_firma_non_parte_e_non_si_chiude(self):
        vid = self.abbina()
        dati = self.dati("Carrozzeria B")
        del dati["firma"]
        r = self.c.post(f"/veicolo/{vid}/partenza", data=dati, senza_firma=True, follow_redirects=True)
        with self.app.app_context():
            self.assertEqual(Ddt.query.count(), 0)
        self.parti(vid, "Carrozzeria B")
        d = self.ddt()
        with self.app.app_context():
            dest = db.session.get(Ddt, d).movimento.a_sede
            pos = {"lat": str(dest.lat), "lon": str(dest.lon)}
        r = self.c.post(f"/ddt/{d}/arrivo", data=pos, senza_firma=True, follow_redirects=True)
        self.assertIn("Serve la firma del destinatario", r.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(db.session.get(Ddt, d).movimento.stato, "aperto")
        self.c.post(f"/ddt/{d}/arrivo", data={**pos, "firma": _png_firma(7)})
        with self.app.app_context():
            m = db.session.get(Ddt, d).movimento
            self.assertEqual((m.stato, m.firma_destinatario), ("chiuso", _png_firma(7)))

    def test_vettore_senza_timbro_e_sigla(self):
        # 12/12/2026, richiesta dell'utente: timbro e sigla del vettore non servono più e non vanno sul DDT
        vid = self.abbina()
        with self.app.app_context():
            Vettore.query.filter_by(nome="Vettore X").one().firma = None
            db.session.commit()
        self.parti(vid, "Carrozzeria B")
        with self.app.app_context():
            self.assertEqual(Ddt.query.count(), 1)
        self.assertNotIn("Manca timbro e sigla", self.c.get("/admin/vettori").get_data(as_text=True))
        self.assertNotIn("timbro e sigla", self.c.get(f"/ddt/{self.ddt()}").get_data(as_text=True))

    def test_pagine_con_firma_dal_vivo_e_timbro(self):
        with self.app.app_context():
            Azienda.query.first().timbro = FIRMA
            db.session.commit()
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        html = self.c.get(f"/ddt/{self.ddt()}").get_data(as_text=True)
        self.assertIn("data-firma-vivo", html)
        self.assertIn('data-titolo="Firma del destinatario"', html)
        # timbro della società: si carica in Dati aziendali
        self.assertIn("Timbro della società", self.c.get("/admin/azienda").get_data(as_text=True))
        self.assertIsNone(servizi.timbro_valido("data:image/gif;base64,R0lGOD"))
        self.assertEqual(servizi.timbro_valido(FIRMA), FIRMA)


class TestPagineStato(Base):
    """22/11/2026: pagine dedicate della barra laterale (In viaggio, Da ritirare, Consegnate con calendario) e
    conteggi uguali a quelli delle pagine che si aprono."""
    def test_pagine_e_conteggi(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        html = self.c.get("/vetture/in-viaggio").get_data(as_text=True)
        self.assertIn("Viaggi in corso", html)
        self.assertIn("Volkswagen Golf", html)
        # 14/12/2026 (rifacimento fase 2): i veicoli per stato stanno in cima a Veicoli in stock, non più nella barra
        self.assertIn('href="/vetture/in-viaggio"', self.c.get("/stock").get_data(as_text=True))
        self.arrivo(self.ddt())
        self.entra("carr")  # la fine dei lavori la conferma il fornitore
        self.fine_lavori(self.ddt())
        self.entra("admin")
        da = self.c.get("/vetture/da-ritirare").get_data(as_text=True)
        self.assertIn("Volkswagen Golf", da)
        cons = self.c.get("/vetture/consegnate").get_data(as_text=True)
        self.assertIn("Calendario delle consegne", cons)
        self.assertEqual(self.c.get("/vetture/altro").status_code, 404)
        home = self.c.get("/").get_data(as_text=True)
        self.assertIn('href="/lavorazioni"', home)        # Dai fornitori → Lavorazioni
        self.assertIn("Calendario della settimana", home)
        self.assertNotIn("<h2>Pronte oggi</h2>", home)     # era una ripetizione del calendario


class TestVetturePova(Base):
    """22/11/2026: Gestione → Carica vetture di prova (la simulazione della demo nella concessionaria, senza
    cancellare niente) e Svuota che le toglie con partner, vettore e luoghi "(prova)"."""
    def test_carica_e_svuota(self):
        vid = self.abbina()  # un'auto vera già presente: resta
        r = self.c.post("/admin/prova", follow_redirects=True)
        self.assertIn("Veicoli di prova caricati", r.get_data(as_text=True))
        with self.app.app_context():
            self.assertGreater(Veicolo.query.count(), 30)
            self.assertEqual(Veicolo.query.filter(Veicolo.stato == "consegnato").count(), 4)
            self.assertTrue(Sede.query.filter(Sede.nome == "Carrozzeria Rossi (prova)").count())
            self.assertTrue(Tag.query.filter(Tag.codice.like("%-P001")).count())
        for url in ("/", "/vetture/in-viaggio", "/vetture/da-ritirare", "/vetture/consegnate", "/lavorazioni",
                    "/preparazione", "/stock", "/ddt", "/danni"):
            self.assertEqual(self.c.get(url).status_code, 200, url)
        # una seconda volta no
        self.assertIn("ci sono già", self.c.post("/admin/prova", follow_redirects=True).get_data(as_text=True))
        self.c.post("/admin/svuota", data={"conferma": "SVUOTA"})
        with self.app.app_context():
            self.assertEqual(Veicolo.query.count(), 0)
            self.assertEqual(Sede.query.filter(Sede.nome.like("%(prova)")).count(), 0)
            self.assertEqual(Utente.query.filter(Utente.email.like("%prova.getvingo.invalid")).count(), 0)
            self.assertTrue(Sede.query.filter_by(nome="Sede A").count())  # i luoghi veri restano


class TestFirmeFacoltative(Base):
    """22/11/2026: Gestione → Firme facoltative per i test: si parte e si chiude senza firma né timbro del vettore."""
    def test_senza_firma_con_interruttore(self):
        vid = self.abbina()
        with self.app.app_context():
            Vettore.query.filter_by(nome="Vettore X").one().firma = None
            db.session.commit()
        self.assertIn("Firme facoltative per i test", self.c.get("/admin/").get_data(as_text=True))
        self.c.post("/admin/firme-facoltative", data={"attive": "1"})
        dati = self.dati("Carrozzeria B")
        del dati["firma"]
        self.c.post(f"/veicolo/{vid}/partenza", data=dati, senza_firma=True)
        d = self.ddt()
        self.assertIn("data-facoltativa", self.c.get(f"/ddt/{d}").get_data(as_text=True))
        with self.app.app_context():
            dest = db.session.get(Ddt, d).movimento.a_sede
            pos = {"lat": str(dest.lat), "lon": str(dest.lon)}
        self.c.post(f"/ddt/{d}/arrivo", data=pos, senza_firma=True)
        with self.app.app_context():
            m = db.session.get(Ddt, d).movimento
            self.assertEqual((m.stato, m.firma_conducente, m.firma_destinatario), ("chiuso", None, None))
        # spente: di nuovo obbligatorie
        self.c.post("/admin/firme-facoltative", data={"attive": "0"})
        self.assertNotIn("Firme facoltative ACCESE", self.c.get("/admin/").get_data(as_text=True))
        self.entra("ufficio")
        self.assertEqual(self.c.post("/admin/firme-facoltative", data={"attive": "1"}).status_code, 403)


class TestStatisticheEVediCome(Base):
    """22/11/2026: Statistiche al posto di Report; Vedi il portale come una mansione; il ritiro non scade più."""
    def test_statistiche(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        html = self.c.get("/analisi?periodo=30").get_data(as_text=True)
        for t in ("Statistiche", "Movimentazioni", "Stock · adesso", "Preparazioni", "Lavorazioni e partner",
                  "Persone", "Danni", "Tempi delle fasi", "Partner lavorazioni · ultimi 30 giorni"):
            self.assertIn(t, html)
        home = self.c.get("/").get_data(as_text=True)
        self.assertNotIn("Stock per marca", home)       # spostato in Vetture
        self.assertNotIn("Partner lavorazioni · ultimi", home)     # spostato in Statistiche
        self.assertNotIn("v-marche", self.c.get("/stock").get_data(as_text=True))  # 13/12/2026 sera: tolto

    def test_vedi_come_e_torna(self):
        r = self.c.post("/admin/vedi-come/venditore", follow_redirects=True)
        html = r.get_data(as_text=True)
        self.assertIn("Stai vedendo il portale come", html)
        self.assertIn("Venditore (prova)", html)
        self.assertEqual(self.c.get("/admin/").status_code, 403)   # da venditore niente Gestione
        self.c.post("/vedi-come/torna")
        self.assertEqual(self.c.get("/admin/").status_code, 200)
        r = self.c.post("/admin/vedi-come/fornitore", follow_redirects=True)
        self.assertIn("Partner lavorazioni (prova)", r.get_data(as_text=True))
        self.c.post("/vedi-come/torna")
        self.entra("ufficio")
        self.assertEqual(self.c.post("/admin/vedi-come/venditore").status_code, 403)

    def test_ritiro_non_scade(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B", azione="predisponi", conducente="", firma="", ore_ritiro="8")
        with self.app.app_context():
            m = self.mov(self.ddt())
            m.ritiro_entro_at = adesso() - timedelta(hours=5)
            db.session.commit()
        home = self.c.get("/?mie=0").get_data(as_text=True)
        self.assertIn("Ritiro in ritardo", home)
        self.assertNotIn("Rinnova il ritiro", home)
        self.assertNotIn("Ritiro scaduto", self.c.get(f"/ddt/{self.ddt()}").get_data(as_text=True))


class TestUtenzeEOrari(Base):
    """22/11/2026 notte: permessi per mansione, un viaggio guidato alla volta, ritiro in orario d'ufficio,
    calendario del partner, "Solo le mie" per persona."""
    def test_un_viaggio_guidato_alla_volta(self):
        from getvingo import servizi
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        with self.app.app_context():
            io = Utente.query.filter_by(email="admin@t.it").one()
            with self.assertRaises(servizi.Vietato):
                servizi.controlla_un_viaggio_alla_volta(io, servizi.GUIDATA)
            servizi.controlla_un_viaggio_alla_volta(io, "Bisarca")  # la bisarca porta più auto: si può

    def test_ritiro_in_orario_d_ufficio(self):
        from datetime import datetime
        from getvingo import servizi
        with self.app.app_context():
            sera = datetime(2026, 11, 20, 22, 55)          # venerdì sera, entro 4 ore
            self.assertEqual(servizi.scadenza_ritiro(sera, 4), datetime(2026, 11, 23, 12, 30))  # lunedì
            mattina = datetime(2026, 11, 23, 9, 10)
            self.assertEqual(servizi.scadenza_ritiro(mattina, 4), datetime(2026, 11, 23, 15, 30))  # 9:10–12:30 + 40 min dalle 14:30, alla mezz’ora

    def test_calendario_del_partner(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        self.entra("carr")
        html = self.c.get("/").get_data(as_text=True)
        self.assertIn("Calendario della settimana", html)
        self.assertIn("p-arrivo", html)

    def test_permessi_del_venditore(self):
        vid = self.abbina()
        self.c.post("/admin/aziende/concessionaria", data={"azione": "utente", "nome": "Giulia Vendite",
                                                          "email": "giulia@t.it", "ruolo": "venditore",
                                                          "password": "Xchiave-V12!"})
        self.c.post("/logout")
        self.c.post("/login", data={"email": "giulia@t.it", "password": "Xchiave-V12!"})
        self.assertEqual(self.c.get(f"/veicolo/{vid}").status_code, 200)              # vede
        self.assertEqual(self.c.get(f"/veicolo/{vid}/modifica").status_code, 403)     # non cambia i dati
        self.assertEqual(self.c.get("/ddt/multiplo").status_code, 403)
        self.assertEqual(self.c.get("/analisi").status_code, 403)
        # 23/11/2026: le note le scrive solo sulle sue auto; prima la prende con "È mia"
        self.assertEqual(self.c.post(f"/veicolo/{vid}/note", data={"cliente_nome": "Mario Bianchi"}).status_code, 403)
        self.c.post(f"/veicolo/{vid}/venditore")
        r = self.c.post(f"/veicolo/{vid}/note", data={"cliente_nome": "Mario Bianchi"})
        self.assertEqual(r.status_code, 302)
        # la sua pagina: niente riquadri di movimentazioni, chi ha fatto cosa solo sulle sue vetture
        home = self.c.get("/").get_data(as_text=True)
        self.assertNotIn("Movimentazioni di oggi", home)
        self.assertIn("Oggi, sui tuoi veicoli", home)


class TestRichieste23Novembre(Base):
    """23/11/2026: Importata e km, trasferimento interno, firme nel DDT, orari senza doppioni, venditore."""

    def _abbina(self, **extra):
        dati = {"vin": "wvwzzz1kzaw000123", "marca": "Volkswagen", "modello": "Golf", "colore": "Bianco",
                "versione": "1.5 eTSI Life", "anno": "2024", "alimentazione": "Benzina",
                "sede_id": self._id(Sede, nome="Sede A"), "lat": "45.0", "lon": "12.0"}
        dati.update(extra)
        return self.c.post("/abbina/ABCD2345", data=dati)

    def test_usata_e_importata_vogliono_i_km(self):
        r = self._abbina(condizione="usato")
        self.assertIn("km", r.get_data(as_text=True))
        with self.app.app_context():
            self.assertIsNone(Veicolo.query.filter_by(vin=VIN).first())
        r = self._abbina(condizione="importato", km="45.300")
        self.assertEqual(r.status_code, 302)
        with self.app.app_context():
            v = Veicolo.query.filter_by(vin=VIN).one()
            self.assertEqual((v.condizione, v.km, v.km_testo), ("importato", 45300, "45.300 km"))

    def test_nuova_senza_km(self):
        self._abbina(condizione="nuovo", km="1200")
        with self.app.app_context():
            v = Veicolo.query.filter_by(vin=VIN).one()
            self.assertEqual((v.condizione, v.km), ("nuovo", None))

    def test_trasferimento_interno_senza_lavorazione(self):
        vid = self.abbina()
        with self.app.app_context():
            db.session.add(Sede(nome="Piazzale P", tipo="propria", lat=45.01, lon=12.01))
            db.session.commit()
        self.parti(vid, "Piazzale P", causale="Invio lavorazione", lavorazione="Carrozzeria")
        with self.app.app_context():
            m = self.mov(self.ddt())
            self.assertEqual((m.causale, m.lavorazione, m.lavorazione_note),
                             ("Trasferimento interno", Movimento.NESSUNA, ""))
            self.assertEqual(servizi.dati_ddt(m.ddt)[0][0], "Test S.r.l.")  # il mittente resta la concessionaria

    def test_pdf_indica_chi_ha_firmato(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        d = self.ddt()
        self.entra("carr")
        self.arrivo(d)
        from getvingo import ddt as ddt_mod
        with self.app.app_context():
            dati = ddt_mod.pdf(db.session.get(Ddt, d))
        self.assertTrue(dati.startswith(b"%PDF"))
        r = self.c.get(f"/ddt/{d}")
        self.assertIn("Firmato da Carr", r.get_data(as_text=True))

    def test_fine_lavori_mai_alla_stessa_ora_nello_stesso_posto(self):
        with self.app.app_context():
            sede = Sede.query.filter_by(nome="Carrozzeria B").one()
            arrivo = datetime(2026, 11, 23, 9, 0)
            movs = []
            for k in range(3):
                v = Veicolo(vin=f"WVWZZZ1KZAW00012{k}", marca="VW", modello="Golf", sede=sede, stato="in_sede")
                m = Movimento(veicolo=v, da_sede=sede, a_sede=sede, causale="Invio lavorazione", stato="chiuso",
                              lavorazione="Carrozzeria", lavorazione_note="x", arrivo_at=arrivo, vettore_id=1)
                db.session.add_all([v, m])
                movs.append(m)
            db.session.commit()
            fini = [m.lavorazione_prevista_at for m in movs]
            self.assertEqual(len(set(fini)), 3)
            self.assertEqual(fini[0], servizi.fine_lavori_prevista(arrivo, movs[0].stima_giorni))

    def test_venditore_vede_solo_i_ddt_delle_sue_auto(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        d = self.ddt()
        with self.app.app_context():
            u = Utente(nome="Vendi", email="vendi@t.it", ruolo="venditore")
            u.imposta_password("pw")
            db.session.add(u)
            db.session.commit()
        self.entra("vendi")
        self.assertEqual(self.c.get(f"/ddt/{d}").status_code, 403)
        with self.app.app_context():
            db.session.get(Veicolo, vid).venditore_id = Utente.query.filter_by(email="vendi@t.it").one().id
            db.session.commit()
        self.assertEqual(self.c.get(f"/ddt/{d}").status_code, 200)
        self.assertEqual(self.c.get("/ddt").status_code, 200)


class TestFunzioniPerConcessionaria(Base):
    """02/12/2026: dal Pannello Getvingo il gestore accende e spegne ogni funzione per ogni concessionaria."""
    def setUp(self):
        super().setUp()
        self.app.config.update(POSTA_ATTIVA=False, GESTORI="admin@t.it")
        self.c.post("/piattaforma/1/entra")  # il gestore apre la vista della sua concessionaria
        with self.app.app_context():
            org2 = servizi.crea_organizzazione("Altra Auto S.r.l.", "admin@altra.it", "Xpassword2!")
            db.session.commit()
            self.org2 = org2.id

    def test_di_base_tutte_accese(self):
        self.assertEqual(self.c.get("/danni").status_code, 200)
        self.assertEqual(self.c.get("/piattaforma/funzioni").status_code, 302)  # ora è una scheda del cliente
        pagina = self.c.get("/piattaforma/cliente/1?scheda=funzioni").get_data(as_text=True)
        self.assertIn('data-funzione="danni"', pagina)
        self.assertIn("di 15 funzioni accese", pagina)  # 03/12/2026: + Generazione file

    def test_spenta_sparisce_e_si_blocca_solo_per_quella_concessionaria(self):
        r = self.c.post("/piattaforma/1/funzioni", data={"chiave": "danni", "attiva": "0"},
                        headers={"X-Richiesta": "fetch"})
        self.assertEqual(r.get_json()["attive"], 14)
        home = self.c.get("/").get_data(as_text=True)
        self.assertNotIn('<span>Danni</span>', home)
        r = self.c.get("/danni")
        self.assertEqual(r.status_code, 403)
        self.assertIn("Danni non è attiva", r.get_data(as_text=True))
        # le azioni (POST) tornano indietro con l'avviso, le API rispondono 403
        self.c.post("/piattaforma/1/funzioni", data={"chiave": "assistente_ia", "attiva": "0"})
        self.assertEqual(self.c.post("/api/assistente/chat", json={"testo": "ciao"}).status_code, 403)
        # la storia ricorda chi e cosa
        self.assertIn("Danni · spenta", self.c.get("/piattaforma/cliente/1?scheda=funzioni").get_data(as_text=True))
        # l'altra concessionaria non cambia
        with self.app.app_context():
            from getvingo import funzioni
            self.assertTrue(funzioni.stato(db.session.get(Organizzazione, self.org2))["danni"])
        # riaccesa: torna tutto
        self.c.post("/piattaforma/1/funzioni", data={"chiave": "danni", "attiva": "1"})
        self.assertEqual(self.c.get("/danni").status_code, 200)

    def test_spegni_e_accendi_tutte(self):
        self.c.post(f"/piattaforma/{self.org2}/funzioni", data={"tutte": "spegni"})
        with self.app.app_context():
            from getvingo import funzioni
            self.assertEqual(funzioni.attive(db.session.get(Organizzazione, self.org2)), 0)
        self.c.post(f"/piattaforma/{self.org2}/funzioni", data={"tutte": "accendi"})
        with self.app.app_context():
            from getvingo import funzioni
            self.assertEqual(funzioni.attive(db.session.get(Organizzazione, self.org2)), len(funzioni.CHIAVI))

    def test_solo_il_gestore(self):
        self.entra("ufficio")
        self.assertEqual(self.c.get("/piattaforma/funzioni").status_code, 404)
        self.assertEqual(self.c.post("/piattaforma/1/funzioni", data={"tutte": "spegni"}).status_code, 404)


class TestConsoleGetvingo(Base):
    """02/12/2026: console del gestore (account dedicato, una pagina per cliente, prezzo e pagamenti, mansioni,
    richiesta di accesso approvata dal cliente, verifica in due passaggi)."""
    def setUp(self):
        super().setUp()
        self.app.config.update(POSTA_ATTIVA=False, GESTORI="console@getvingo.com,admin@t.it")
        with self.app.app_context():
            from getvingo import console
            org2 = servizi.crea_organizzazione("Altra Auto S.r.l.", "admin@altra.it", "Xpassword2!")
            self.org2 = org2.id
            piatt = console.piattaforma_org()
            g.org_id = piatt.id
            u = Utente(org_id=piatt.id, nome="Getvingo", email="console@getvingo.com", ruolo="admin")
            u.imposta_password("pw")
            db.session.add(u)
            db.session.commit()
        self.entra("console")

    def entra(self, chi):
        email = "console@getvingo.com" if chi == "console" else (chi if "@" in chi else f"{chi}@t.it")
        self.c.post("/logout")
        self.c.post("/login", data={"email": email, "password": "Xpassword2!" if chi == "admin@altra.it" else "pw"})
        if chi == "admin":
            self.c.post("/piattaforma/1/entra")  # gestore con una concessionaria: apre la sua vista

    def test_account_console_vede_solo_la_console(self):
        r = self.c.get("/stock")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/piattaforma/", r.headers["Location"])
        pag = self.c.get("/piattaforma/").get_data(as_text=True)
        self.assertIn("Panoramica", pag)
        self.assertNotIn("<b>Getvingo (console)</b>", self.c.get("/piattaforma/clienti").get_data(as_text=True))
        for url in ("/piattaforma/clienti", f"/piattaforma/cliente/{self.org2}", "/piattaforma/analisi", "/piattaforma/incassi",
                    "/piattaforma/nuovi-clienti", "/piattaforma/piani", "/piattaforma/comunicazioni", "/piattaforma/sistema",
                    "/piattaforma/registro", "/piattaforma/sicurezza", "/piattaforma/nuova", "/piattaforma/incassi.csv"):
            self.assertEqual(self.c.get(url).status_code, 200, url)
        for scheda in ("riepilogo", "account", "funzioni", "prezzo", "utilizzo", "assistenza", "note"):
            self.assertEqual(self.c.get(f"/piattaforma/cliente/1?scheda={scheda}").status_code, 200, scheda)

    def test_chi_non_e_gestore_non_vede_la_console(self):
        self.entra("ufficio")
        self.assertEqual(self.c.get("/piattaforma/").status_code, 404)
        self.assertEqual(self.c.get(f"/piattaforma/cliente/{self.org2}").status_code, 404)

    def test_piano_prezzo_sconto_e_rate(self):
        import json as _json
        from getvingo.models import Pagamento, Piano
        self.c.post("/piattaforma/piani", data={"nome": "Base", "canone": "149", "limite_auto": "40", "f_danni": "1"})
        with self.app.app_context():
            pid = Piano.query.filter_by(nome="Base").one().id
        self.c.post("/piattaforma/1/prezzo", data={"azione": "piano", "piano_id": pid})
        with self.app.app_context():
            o = db.session.get(Organizzazione, 1)
            self.assertEqual((o.piano, o.canone_cent, o.limite_auto), ("Base", 14900, 40))
            from getvingo import funzioni
            self.assertFalse(funzioni.stato(o)["statistiche"])  # non spuntata nel piano
            self.assertTrue(funzioni.stato(o)["danni"])
        self.c.post(f"/piattaforma/{self.org2}/prezzo", data={"canone": "199,00", "sconto": "10"})
        with self.app.app_context():  # 15/12/2026: si fattura solo dal mese in cui il dealer è stato attivato
            for oid in (1, self.org2):
                db.session.get(Organizzazione, oid).attivato_at = datetime(2029, 12, 1)
            db.session.commit()
        self.c.post("/piattaforma/incassi", data={"mese": "2030-01"})
        self.c.post("/piattaforma/incassi", data={"mese": "2030-01"})  # niente doppioni
        with self.app.app_context():
            rate = {p.cliente_id: p.importo_cent for p in Pagamento.query.filter_by(periodo="2030-01")}
            self.assertEqual(rate, {1: 14900, self.org2: 17910})
            pid = Pagamento.query.filter_by(cliente_id=1).one().id
        self.c.post(f"/piattaforma/pagamento/{pid}", data={"azione": "pagato", "metodo": "Bonifico"})
        with self.app.app_context():
            self.assertIsNotNone(db.session.get(Pagamento, pid).pagato_il)
        self.assertIn("gen 2030: ", self.c.get("/piattaforma/incassi.csv").get_data(as_text=True))

    def test_mansioni_nome_limite_e_funzione_spenta(self):
        self.c.post("/piattaforma/1/mansioni", data={"nome_consegne": "Piazzalista", "max_backoffice": "1",
                                                     "spenta_backoffice_danni": "1"})
        self.entra("admin")
        self.assertIn("Piazzalista", self.c.get("/admin/aziende/concessionaria").get_data(as_text=True))
        # backoffice ha già 1 account: il secondo non si crea
        self.c.post("/admin/aziende/concessionaria", data={"azione": "utente", "nome": "Nuovo", "email": "nuovo@t.it",
                                                          "ruolo": "backoffice", "password": "Xpassword9!"})
        with self.app.app_context():
            self.assertIsNone(Utente.query.filter_by(email="nuovo@t.it").first())
        # danni spenti solo per il backoffice
        self.assertEqual(self.c.get("/danni").status_code, 200)
        self.entra("ufficio")
        self.assertEqual(self.c.get("/danni").status_code, 403)

    def test_richiesta_di_accesso_approvata_dal_cliente(self):
        self.assertEqual(self.c.post(f"/piattaforma/{self.org2}/entra").status_code, 302)
        self.assertIn("/piattaforma/cliente/", self.c.post(f"/piattaforma/{self.org2}/entra").headers["Location"])
        self.c.post(f"/piattaforma/{self.org2}/richiesta", data={"motivo": "Controllo DDT", "ore": "2"})
        self.entra("admin@altra.it")
        home = self.c.get("/").get_data(as_text=True)
        self.assertIn("Getvingo chiede di entrare per assistenza", home)
        from getvingo.models import RichiestaAccesso
        with self.app.app_context():
            rid = RichiestaAccesso.query.one().id
        self.c.post("/admin/assistenza", data={"richiesta": rid, "risposta": "approva"})
        self.entra("console")
        r = self.c.post(f"/piattaforma/{self.org2}/entra")
        self.assertEqual(r.headers["Location"], "/")
        self.assertIn("Sei dentro <b>Altra Auto S.r.l.</b>", self.c.get("/").get_data(as_text=True))
        r = self.c.post("/piattaforma/torna")
        self.assertIn(f"/piattaforma/cliente/{self.org2}", r.headers["Location"])

    def test_comunicazione_ai_clienti(self):
        self.c.post("/piattaforma/comunicazioni", data={"titolo": "Manutenzione stasera", "tipo": "manutenzione"})
        self.entra("ufficio")
        self.assertIn("Manutenzione stasera", self.c.get("/").get_data(as_text=True))

    def test_verifica_in_due_passaggi(self):
        from getvingo import totp
        self.c.post("/piattaforma/sicurezza", data={"azione": "prepara"})
        with self.app.app_context():
            segreto = Utente.query.filter_by(email="console@getvingo.com").execution_options(
                tutte_le_organizzazioni=True).one().totp_segreto
        codice = totp._codice(segreto, int(time.time() // 30))
        self.c.post("/piattaforma/sicurezza", data={"azione": "conferma", "codice": codice})
        self.c.post("/logout")
        r = self.c.post("/login", data={"email": "console@getvingo.com", "password": "pw"})
        self.assertIn("/login/codice", r.headers["Location"])
        self.assertEqual(self.c.get("/piattaforma/").status_code, 302)  # senza codice non si entra
        self.c.post("/login/codice", data={"codice": "000000" if codice != "000000" else "111111"})
        self.assertEqual(self.c.get("/piattaforma/").status_code, 302)
        self.c.post("/login/codice", data={"codice": totp._codice(segreto, int(time.time() // 30))})
        self.assertEqual(self.c.get("/piattaforma/").status_code, 200)


class TestConsoleVendite(TestConsoleGetvingo):
    """02/12/2026 sera: pacchetti proposti, mansioni comprese, limite adesivi, fatture, rete e mappa, glossario,
    vendite con demo e passaggio a cliente."""

    def test_pacchetti_proposti_e_mansioni_comprese(self):
        from getvingo.models import Piano
        self.assertEqual(self.c.get("/piattaforma/piani").status_code, 200)  # la prima volta nascono i pacchetti
        with self.app.app_context():
            nomi = [p.nome for p in Piano.query.order_by(Piano.ordine)]
            self.assertEqual(nomi, ["Start", "Pro", "Max"])  # 08/12/2026, scelta dell'utente (ex Piazzale, Dealer, Gruppo)
            piazzale = Piano.query.filter_by(nome="Start").one()
            # 1,80 € per veicolo in stock con almeno 40 veicoli; 0,50 € per ingresso in stock (fa il fisso)
            self.assertEqual(piazzale.prezzo_per(10, 5), 40 * 180 + 5 * 50)
            self.assertEqual(piazzale.prezzo_per(60, 5), 60 * 180 + 5 * 50)
            self.assertEqual((piazzale.canone_cent, piazzale.attivazione_cent, piazzale.auto_minime), (0, 49900, 40))
            prezzi = {p.nome: (p.per_auto_cent, p.auto_minime, p.attivazione_cent, p.per_nfc_cent) for p in Piano.query}
            self.assertEqual(prezzi, {"Start": (180, 40, 49900, 50), "Pro": (150, 100, 99900, 50),
                                      "Max": (100, 500, 199900, 50)})
            pid = piazzale.id
        self.c.post("/piattaforma/1/prezzo", data={"azione": "piano", "piano_id": pid})
        with self.app.app_context():
            o = db.session.get(Organizzazione, 1)
            self.assertEqual((o.piano, o.limite_adesivi, o.per_auto_cent, o.per_nfc_cent, o.auto_minime, o.attivazione_cent),
                             ("Start", 300, 180, 50, 40, 49900))
            self.assertTrue(o.ingressi_compresi)  # applicando il pacchetto: la stima degli ingressi al mese
            from getvingo import funzioni
            # 03/12/2026: il base è senza preparazioni e calendari, con 10 account per le lavorazioni esterne
            self.assertEqual(funzioni.ruoli_attivi(o), {"admin", "consegne", "fornitore"})
            self.assertEqual(funzioni.mansioni(o)["fornitore"]["max"], 10)
            st = funzioni.stato(o)
            self.assertTrue(all(st[k] for k in ("lavorazioni", "danni", "trova_auto")))
            self.assertFalse(any(st[k] for k in ("preparazione", "consegne", "calendario", "assistente_ia", "statistiche")))
        # il dealer non può creare un account di una mansione non compresa
        self.entra("admin")
        self.c.post("/admin/aziende/concessionaria", data={"azione": "utente", "nome": "Uff", "email": "uff2@t.it",
                                                          "ruolo": "backoffice", "password": "Xpassword9!"})
        with self.app.app_context():
            self.assertIsNone(Utente.query.filter_by(email="uff2@t.it").first())

    def test_limite_adesivi(self):
        with self.app.app_context():
            o = db.session.get(Organizzazione, 1)
            o.limite_adesivi = 2
            db.session.commit()
        self.entra("admin")
        self.c.post("/admin/adesivi/registra", data={"uid": "04A23B1C5D6E80"})
        r = self.c.post("/admin/adesivi/registra", data={"uid": "04A23B1C5D6E81"})
        self.assertEqual(r.status_code, 409)
        with self.app.app_context():
            from getvingo.models import Tag
            self.assertEqual(Tag.query.filter_by(org_id=1).count(), 2)  # c'era già ABCD2345: uno solo nuovo, poi il limite

    def test_fatture(self):
        import io as _io
        from getvingo.models import Fattura
        r = self.c.post("/piattaforma/1/fattura", data={"numero": "7/2026", "importo": "149", "csrf": "x",
                                                        "file": (_io.BytesIO(b"%PDF-1.4 prova"), "fattura.pdf")},
                        content_type="multipart/form-data")
        self.assertEqual(r.status_code, 302)
        with self.app.app_context():
            fid = Fattura.query.one().id
        self.assertEqual(self.c.get(f"/piattaforma/fattura/{fid}").data, b"%PDF-1.4 prova")
        self.c.post(f"/piattaforma/fattura/{fid}/elimina")
        with self.app.app_context():
            self.assertEqual(Fattura.query.count(), 0)

    def test_rete_mappa_analisi_glossario(self):
        for url in ("/piattaforma/cliente/1?scheda=rete", "/piattaforma/cliente/1?scheda=analisi", "/piattaforma/mappa",
                    "/piattaforma/glossario", "/piattaforma/analisi"):
            self.assertEqual(self.c.get(url).status_code, 200, url)
        self.assertIn("Statistiche complete", self.c.get("/piattaforma/cliente/1?scheda=analisi").get_data(as_text=True))
        self.c.post("/piattaforma/glossario", data={"azione": "proposta"})
        self.entra("admin")
        self.assertIn("Consegnatore", self.c.get("/admin/aziende/concessionaria").get_data(as_text=True))

    def test_vendita_demo_e_cliente(self):
        from getvingo.models import Prospect
        self.c.get("/piattaforma/piani")
        r = self.c.post("/piattaforma/nuovi-clienti", data={"nome": "Autosalone Verdi", "provincia": "PD"})
        pid = int(r.headers["Location"].rsplit("/", 1)[1])
        self.c.post(f"/piattaforma/vendite/{pid}", data={"azione": "qualifica", "tipo_cliente": "rivenditore", "marchi": "Fiat, Toyota",
                                                         "sedi_nomi": "Salone\nPiazzale", "movimentazioni_mese": "30", "ricerche_giorno": "8"})
        self.c.post(f"/piattaforma/vendite/{pid}", data={"azione": "demo"})
        with self.app.app_context():
            p = db.session.get(Prospect, pid)
            demo = db.session.get(Organizzazione, p.demo_id)
            self.assertTrue(demo.prova)
            self.assertEqual(demo.tipo_cliente, "rivenditore")
        for fase in ("qualifica", "demo", "valore", "proposta", "onboarding"):
            self.assertEqual(self.c.get(f"/piattaforma/vendite/{pid}?fase={fase}").status_code, 200, fase)
        self.c.post(f"/piattaforma/vendite/{pid}/cliente", data={"nome": "Mario Verdi", "email": "mario@verdi.it"})
        with self.app.app_context():
            p = db.session.get(Prospect, pid)
            self.assertEqual(p.fase, "vinta")
            cli = db.session.get(Organizzazione, p.cliente_id)
            self.assertEqual((cli.nome, cli.tipo_cliente, cli.prova), ("Autosalone Verdi", "rivenditore", False))


class TestPacchettiEDealerGetvingo(TestConsoleGetvingo):
    """03/12/2026 sera: pacchetti a scalini con stima e sedi, generazione file, dealer Getvingo in Prova e demo."""

    def test_pacchetti_a_scalini(self):
        import json
        from getvingo import vendite
        from getvingo.models import Piano
        pagina = self.c.get("/piattaforma/piani").get_data(as_text=True)
        for testo in ("Stima ≈", "1 sede", "3 sedi", "10 sedi", "fino a 10 account", "Auto in stock dal telefono"):
            self.assertIn(testo, pagina)
        self.assertNotIn("Assistente IA</li>", pagina)  # tolto da tutti: non compare nell'elenco
        # prima le funzioni comprese in tutti (Danni), poi le altre (Preparazione)
        self.assertLess(pagina.index("Danni</li>"), pagina.index("Preparazione per la consegna</li>"))
        with self.app.app_context():
            p = {x.nome: x for x in Piano.query}
            f = {n: json.loads(x.funzioni) for n, x in p.items()}
            self.assertFalse(any(f[n]["assistente_ia"] for n in f))
            self.assertTrue(all(f["Pro"][k] for k in ("preparazione", "ddt_multiplo", "calendario", "trasferimento")))
            self.assertFalse(f["Pro"]["statistiche"])
            self.assertTrue(f["Max"]["statistiche"] and f["Max"]["file"])
            self.assertIn("backoffice", vendite.ruoli_piano(p["Pro"]))
            self.assertNotIn("resp_commerciale", vendite.ruoli_piano(p["Pro"]))
            self.assertIsNone(vendite.ruoli_piano(p["Max"]))
            # 100 veicoli per sede, ingressi al mese = stock / 2,5 = 40 × 0,50 €
            self.assertEqual(vendite.stima_mensile(p["Start"])["cent"], 100 * 180 + 40 * 50)

    def test_file_e_dealer_getvingo(self):
        with self.app.app_context():
            org = servizi.crea_organizzazione("Dealer Getvingo", "prove@getvingo.com", "Xpassword9!")
            oid = org.id
            db.session.commit()
        carte = lambda: self.c.get("/piattaforma/clienti?fase=tutti").get_data(as_text=True).split('class="cs-carte"')[1]  # noqa: E731
        self.assertNotIn("Dealer Getvingo", carte())
        # 08/12/2026: i dealer di test stanno in Demo → Dealer di test, non in Stato del sistema né nella barra
        prova = self.c.get("/piattaforma/prova?scheda=test").get_data(as_text=True)
        self.assertIn("Dealer di test", prova)
        self.assertIn(f"/piattaforma/{oid}/entra", prova)
        self.assertNotIn(f"/piattaforma/{oid}/entra", self.c.get("/piattaforma/sistema").get_data(as_text=True))
        self.assertNotIn("/piattaforma/" + str(oid) + "/entra", self.c.get("/piattaforma/").get_data(as_text=True))
        self.c.post(f"/piattaforma/{oid}/entra")  # entra senza chiedere il consenso
        self.assertIn("Dealer Getvingo", self.c.get("/").get_data(as_text=True))
        # riportata tra i clienti, resta lì
        self.c.post("/piattaforma/torna")
        self.c.post(f"/piattaforma/{oid}/segna-prova")
        self.assertIn("Dealer Getvingo", carte())
        # generazione file: lo scarica l'amministratore del dealer
        self.entra("admin")
        r = self.c.get("/esporta/veicoli")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Telaio;Targa;Marca", r.get_data(as_text=True))
        self.assertEqual(self.c.get("/esporta/ddt?periodo=12m").status_code, 200)
        self.assertEqual(self.c.get("/esporta/altro").status_code, 404)
        self.assertIn("/esporta/veicoli", self.c.get("/analisi").get_data(as_text=True))


class TestConsoleNotte3Dicembre(TestConsoleGetvingo):
    """03/12/2026 notte: vendite separate, statistiche della proposta, filtri dei dealer, mappa dello stock."""

    def test_filtri_e_dealer_medio(self):
        with self.app.app_context():
            Azienda.query.execution_options(tutte_le_organizzazioni=True).filter_by(org_id=1).one().provincia = "TV"
            db.session.commit()
        an = self.c.get("/piattaforma/analisi").get_data(as_text=True)
        for testo in ("Il dealer medio", "Per zona", "Nord-Est", "cs-filtri-stat"):
            self.assertIn(testo, an)
        self.assertNotIn("In trattativa", an)  # le trattative stanno in Vendite
        solo_ne = self.c.get("/piattaforma/analisi?zona=Nord-Est").get_data(as_text=True)
        self.assertIn("<b>1</b> dealer su 2", solo_ne)
        self.assertIn("Test S.r.l.", solo_ne)
        self.assertNotIn("Altra Auto S.r.l.", solo_ne.split("Dealer a confronto")[1])
        for url in ("/piattaforma/?dim=piccolo", "/piattaforma/incassi?luoghi=1&periodo=12m", "/piattaforma/?zona=Isole"):
            self.assertEqual(self.c.get(url).status_code, 200, url)
        pan = self.c.get("/piattaforma/").get_data(as_text=True)
        self.assertNotIn("Trattative aperte", pan)
        # 14/12/2026 (rifacimento fase 2, menu approvato): voci senza titoli di gruppo, Demo e Impostazioni in fondo
        barra = pan.split('class="bl-menu"')[1].split("</nav>")[0]
        for voce in ("Nuovi clienti", "Dealer", "Ricavi", "Analisi", "Demo Getvingo", "Demo per i clienti", "Impostazioni"):
            self.assertIn(f"<span>{voce}</span>", barra)
        self.assertNotIn('<span class="bl-titolo">Clienti</span>', pan)
        # 16/12/2026: "Analisi per proposta" c'è come azione del "+ Nuovo", non come voce della barra
        # 23/12/2026, richiesta di Enrico: "Demo per i clienti" torna voce della barra, divisa da Demo Getvingo
        for tolta in ("Mappa della rete", "<span>Analisi per proposta</span>", "<span>Sicurezza</span>"):
            self.assertNotIn(tolta, barra)
        self.assertIn("/piattaforma/mappa", self.c.get("/piattaforma/analisi").get_data(as_text=True))
        self.assertNotIn("Partner ·", self.c.get("/piattaforma/mappa").get_data(as_text=True))

    def test_statistiche_della_proposta(self):
        self.c.get("/piattaforma/piani")
        r = self.c.post("/piattaforma/nuovi-clienti", data={"nome": "Autosalone Verdi", "provincia": "PD"})
        pid = int(r.headers["Location"].rsplit("/", 1)[1])
        self.c.post(f"/piattaforma/vendite/{pid}", data={"azione": "qualifica", "sedi_nomi": "Salone\nPiazzale\nUsato\nOfficina",
                                                         "auto_stimate": "120", "movimentazioni_mese": "60",
                                                         "ricerche_giorno": "10", "persone_n": "4", "partner_n": "12"})
        st = self.c.get(f"/piattaforma/vendite/{pid}?fase=statistiche").get_data(as_text=True)
        for testo in ("Tempo risparmiato, attività per attività", "I pacchetti con i suoi numeri", "Primi 12 mesi",
                      "Dealer clienti simili", "ha 4 sedi, il pacchetto ne comprende 1", "lavora con 12 partner"):
            self.assertIn(testo, st)
        # 60 DDT × (12 − 1) min = 11 h al mese risparmiate
        self.assertIn("<b>11,0 h</b> al mese", st)
        vend = self.c.get("/piattaforma/nuovi-clienti").get_data(as_text=True)
        self.assertIn("Per zona", vend)

    def test_ricerca_in_piazzale_stimata_anche_senza_dato(self):
        # 04/12/2026: senza "volte al giorno che cercano un'auto" la stima delle ore perse a cercare spariva
        self.c.get("/piattaforma/piani")
        self.c.post("/piattaforma/vendite/analisi", data={"nome": "Autosalone Neri", "provincia": "VE",
                                                          "auto_stimate": "150", "movimentazioni_mese": "30"})
        from getvingo.models import Prospect
        with self.app.app_context():
            pid = Prospect.query.filter_by(nome="Autosalone Neri").one().id
        report = self.c.get(f"/piattaforma/vendite/{pid}/report").get_data(as_text=True)
        self.assertIn("Trovare le vetture in piazzale", report)
        self.assertIn("valori prudenti", report)
        # proposta: 150 veicoli / 10 = 15 ricerche al giorno × 21 = 315 volte al mese
        self.assertIn(">315<", report)
        # 04/12/2026: 250 ricerche al giorno (5.250 al mese) su 150 veicoli = probabile errore, avviso prima di stampare
        self.c.post("/piattaforma/vendite/analisi", data={"pid": pid, "auto_stimate": "150", "movimentazioni_mese": "30",
                                                          "ricerche_giorno": "250"})
        report = self.c.get(f"/piattaforma/vendite/{pid}/report").get_data(as_text=True)
        self.assertIn("Prima di stampare, controlla questi dati", report)
        self.assertIn("250 ricerche al giorno su 150 veicoli", report)
        pagina = self.c.get(f"/piattaforma/vendite/analisi?pid={pid}").get_data(as_text=True)
        self.assertIn("Prima di usare questi numeri, controlla i dati", pagina)
        self.assertLess(pagina.index("controlla i dati"), pagina.index("Il tempo che Getvingo restituisce"))  # avvisi in cima
        self.assertIn("Non è il numero di auto in piazzale", pagina)  # la domanda dice cosa non contare
        self.assertIn("data-giorno", pagina)  # mostra "= N al mese" mentre si scrive
        scheda = self.c.get(f"/piattaforma/vendite/{pid}").get_data(as_text=True)
        self.assertIn("Volte in un giorno che qualcuno va a cercare un veicolo in piazzale", scheda)
        valore = self.c.get(f"/piattaforma/vendite/{pid}?fase=valore").get_data(as_text=True)
        self.assertIn('data-v="ric"', valore)

    def test_analisi_per_proposta(self):
        import json
        from getvingo.models import Prospect
        self.c.get("/piattaforma/piani")
        vuota = self.c.get("/piattaforma/vendite/analisi").get_data(as_text=True)
        self.assertIn("Le statistiche compaiono qui", vuota)
        self.assertNotIn("Analisi per proposta</span>", vuota)  # 05/12/2026: non più nella barra
        self.assertIn("/piattaforma/vendite/analisi", self.c.get("/piattaforma/nuovi-clienti").get_data(as_text=True))
        r = self.c.post("/piattaforma/vendite/analisi", data={"nome": "Autosalone Rossi", "provincia": "tv", "sedi": "2",
                                                              "auto_stimate": "80", "movimentazioni_mese": "40",
                                                              "ricerche_giorno": "6", "persone_n": "3", "partner_n": "5"})
        with self.app.app_context():
            p = Prospect.query.filter_by(nome="Autosalone Rossi").one()
            self.assertEqual((p.provincia, p.sedi, p.auto_stimate, p.fase), ("TV", 2, 80, "contattata"))
            pid = p.id
        self.assertIn(f"pid={pid}", r.headers["Location"])
        pagina = self.c.get(f"/piattaforma/vendite/analisi?pid={pid}").get_data(as_text=True)
        for testo in ("Il tempo che Getvingo restituisce a Autosalone Rossi", "Tempo risparmiato, attività per attività",
                      "Trovare le vetture in piazzale", "Telefonate tra colleghi", "Compilare i DDT",
                      "Telefonate ai partner per lo stato dei lavori", "Cosa dire al dealer", "Genera il report",
                      "I pacchetti con i suoi numeri", "Primi 12 mesi", "Ricalcola"):
            self.assertIn(testo, pagina)
        self.assertNotIn("Ogni danno ha un responsabile", pagina)  # solo tempo → denaro
        # i dati del dealer per il report si salvano (vuoti = valore proposto)
        self.c.post("/piattaforma/vendite/analisi", data={"pid": pid, "auto_stimate": "80", "movimentazioni_mese": "40",
                                                          "ricerche_giorno": "6", "a_costo_ora": "25", "a_telefonate_interne": "10"})
        with self.app.app_context():
            self.assertEqual(json.loads(db.session.get(Prospect, pid).analisi), {"costo_ora": 25.0, "telefonate_interne": 10.0})
        report = self.c.get(f"/piattaforma/vendite/{pid}/report").get_data(as_text=True)
        for testo in ("Report del tempo risparmiato", "Autosalone Rossi", "Tempo risparmiato, attività per attività",
                      "Cosa cambia per voi", "Stampa o salva in PDF", "a 25 € l'ora"):
            self.assertIn(testo, report)
        # 40 DDT × (12 − 1) min = 7,3 h; 10 telefonate × 21 × (3 − 0,5) min = 8,8 h
        self.assertIn("<b>7,3 h</b>", report)
        self.assertIn("<b>8,8 h</b>", report)
        self.assertNotIn("barra-laterale", report)  # pagina pulita, senza menu
        self.c.post("/piattaforma/vendite/analisi", data={"pid": pid, "auto_stimate": "90"})
        with self.app.app_context():
            self.assertEqual(db.session.get(Prospect, pid).auto_stimate, 90)
        self.assertIn("Il tempo che Getvingo restituisce", self.c.get(f"/piattaforma/vendite/{pid}?fase=statistiche").get_data(as_text=True))

    def test_analisi_per_proposta_precisa(self):
        # 05/12/2026: minuti del dealer, righe stimate segnate, primo anno con avvio e adesivi iniziali
        from getvingo import vendite
        from getvingo.models import Piano, Prospect
        self.c.get("/piattaforma/piani")
        self.c.post("/piattaforma/vendite/analisi", data={"nome": "Autosalone Blu", "auto_stimate": "100",
                                                          "movimentazioni_mese": "40", "a_minuti_ddt": "20"})
        with self.app.app_context():
            p = Prospect.query.filter_by(nome="Autosalone Blu").one()
            pid = p.id
            st = vendite.statistiche_proposta(p, Piano.query.all())
            ddt = next(a for a in st["argomenti"] if a["chiave"] == "ddt")
            self.assertEqual((ddt["min_oggi"], ddt["proposto"]), (20, False))  # 20 min del dealer, non le ipotesi
            self.assertTrue(next(a for a in st["argomenti"] if a["chiave"] == "ricerca")["proposto"])
            self.assertEqual(st["dal_dealer"], 1)  # solo i minuti del DDT tra le domande dell'analisi
            pr = st["proiezione"]
            self.assertEqual(pr[0]["risparmio"], round(st["euro_mese"] * 0.5))  # primo mese a metà
            piano = st["scelto"]
            # 08/12/2026: fisso degli ingressi stimati (nuove + usate acquistate + permute) e, il primo mese, lo stock
            # iniziale come ingressi in più
            self.assertEqual(st["lavoro"]["nfc"], 40)  # 40 consegne al mese: 20 nuove + 8 usate + 30% di permute
            primo = (piano.attivazione_cent + piano.prezzo_per(100, 40) + 100 * piano.per_nfc_cent) / 100
            self.assertEqual(pr[0]["costo"], round(primo))
            self.assertEqual(st["leve"]["netto_anno"], pr[-1]["netto"])
        pagina = self.c.get(f"/piattaforma/vendite/analisi?pid={pid}").get_data(as_text=True)
        for testo in ("Quanto è sicura la stima: 1 dato su", ">stima</span>", "Primo mese", "In pari dal",
                      "Minuti per compilare a mano un DDT, oggi", "Stock e sedi", "Piazzale e colleghi"):
            self.assertIn(testo, pagina)
        self.assertLess(pagina.index("I pacchetti con i suoi numeri"), pagina.index("Cosa dire al dealer"))

    def test_mappa_stock_luoghi_allo_stesso_indirizzo(self):
        self.entra("admin")
        with self.app.app_context():
            legale = Sede(nome="Sede legale", tipo="propria", sede_legale=True, indirizzo="Via Roma 1", comune="Treviso",
                          lat=45.0, lon=12.0)
            db.session.add(legale)
            db.session.flush()
            pz = Sede(nome="Sede legale", tipo="propria", luogo="piazzale", sede_rif_id=legale.id, indirizzo="Via Roma 1",
                      comune="Treviso", lat=45.0001, lon=12.0001)
            db.session.add(pz)
            db.session.flush()
            db.session.add(Veicolo(vin="WF0XXXTTGXKA12345", marca="Ford", modello="Transit", tipologia="commerciale",
                                   stato="in_sede", sede_id=pz.id))
            db.session.commit()
            from flask import g as gg
            with self.app.test_request_context():
                gg.org_id = 1
                from getvingo.routes import _dati_mappa
                auto, punti = _dati_mappa(Veicolo.query.all())
        transit = [a for a in auto if a["titolo"] == "Ford Transit"]
        self.assertEqual(len(transit), 1)  # senza posizione sua: sta sul punto del piazzale
        self.assertIn("posizione del luogo", transit[0]["sotto"])
        roma = [p for p in punti if abs(p["lat"] - 45.0) < 0.001]
        self.assertEqual(len(roma), 1)  # un solo punto per sede legale e piazzale allo stesso indirizzo
        self.assertEqual(roma[0]["n"], 1)


class TestConsoleRichieste3Dicembre(TestConsoleGetvingo):
    """03/12/2026: mappa della rete con sole sedi, periodo in tutte le analisi, Demo GETVINGO unica e fuori dalle
    statistiche, prezzo fisso + variabile personalizzato, dati per la fatturazione, piazzali delle sedi."""

    def test_periodo_in_tutte_le_analisi(self):
        for url in ("/piattaforma/", "/piattaforma/analisi", "/piattaforma/incassi", "/piattaforma/cliente/1?scheda=analisi"):
            for per in ("oggi", "settimana", "mese", "3m", "6m", "12m"):
                r = self.c.get(f"{url}{'&' if '?' in url else '?'}periodo={per}")
                self.assertEqual(r.status_code, 200, (url, per))
            r = self.c.get(f"{url}{'&' if '?' in url else '?'}periodo=pers&dal=2026-01-01&al=2026-02-15")
            self.assertIn("dal 01/01/2026 al 15/02/2026", r.get_data(as_text=True), url)
        pag = self.c.get("/piattaforma/").get_data(as_text=True)
        self.assertIn("Risparmiato dai dealer", pag)
        self.assertIn("In arrivo", pag)
        # 05/12/2026, la console serve a controllare i dealer: Da fare, i dealer oggi, l'uso nel periodo, i soldi in fondo
        for testo in ("Da fare", "I tuoi dealer", "Quanto entra", "Come usano Getvingo", "Filtra i dealer", "Veicoli in stock"):
            self.assertIn(testo, pag)
        self.assertLess(pag.index("Da fare"), pag.index("I tuoi dealer"))
        self.assertLess(pag.index("I tuoi dealer"), pag.index("Come usano Getvingo"))
        self.assertLess(pag.index("Come usano Getvingo"), pag.index("Quanto entra"))

    def test_una_sola_demo_ripristinabile_e_demo_dei_clienti_in_acquisizione(self):
        self.c.post("/piattaforma/prova/nuova")
        with self.app.app_context():
            from getvingo import console
            demo = console.demo_getvingo()
            demo_id, prima = demo.id, Veicolo.query.filter_by(org_id=demo.id).execution_options(tutte_le_organizzazioni=True).count()
            temp = servizi.crea_organizzazione("Demo Rossi Auto", "demo@rossi.it", "Xpassword9!")
            temp.prova, temp.demo_scade = True, adesso().date() + timedelta(days=5)
            temp_id = temp.id
            db.session.commit()
        pag = self.c.get("/piattaforma/prova").get_data(as_text=True)
        self.assertIn("Ripristina la demo", pag)
        self.assertNotIn("Demo Rossi Auto", pag)  # in Demo c'è solo la Demo GETVINGO
        self.assertIn("Demo Rossi Auto", self.c.get("/piattaforma/vendite/demo").get_data(as_text=True))
        barra = self.c.get("/piattaforma/").get_data(as_text=True)
        self.assertIn(f"/piattaforma/{demo_id}/entra", barra)
        self.assertNotIn(f"/piattaforma/{temp_id}/entra", barra)
        self.assertEqual(self.c.post("/piattaforma/prova/ripristina").status_code, 302)
        with self.app.app_context():
            dopo = Veicolo.query.filter_by(org_id=demo_id).execution_options(tutte_le_organizzazioni=True).count()
        self.assertEqual(dopo, prima)

    def test_panoramica_da_fare_con_pagamento_scaduto(self):
        from getvingo.models import Pagamento
        with self.app.app_context():
            db.session.add(Pagamento(cliente_id=self.org2, periodo="2026-10", descrizione="Canone", importo_cent=12300,
                                     scadenza=datetime(2026, 10, 15).date()))
            db.session.commit()
        pag = self.c.get("/piattaforma/").get_data(as_text=True)
        self.assertIn("Sollecita: Altra Auto S.r.l. · € 123", pag)

    def test_panoramica_da_fare_rate_e_dati_per_fatturare(self):
        # 05/12/2026: in "Da fare" anche le rate del mese scorso da creare e i dealer senza dati per fatturare
        self.c.post(f"/piattaforma/{self.org2}/prezzo", data={"per_auto": "2"})
        pag = self.c.get("/piattaforma/").get_data(as_text=True)
        self.assertIn("Crea le rate di", pag)
        self.assertIn("senza i dati per fatturare", pag)
        self.assertIn("Come va</b>: parte da 100", pag)  # legenda della salute

    def test_demo_getvingo_unica_e_fuori_dalle_statistiche(self):
        from getvingo import console
        r = self.c.post("/piattaforma/prova/nuova")
        self.assertEqual(r.status_code, 302)
        self.c.post("/piattaforma/prova/nuova")  # la seconda non nasce
        with self.app.app_context():
            demo = Organizzazione.query.filter_by(demo_getvingo=True).execution_options(tutte_le_organizzazioni=True).all()
            self.assertEqual(len(demo), 1)
            self.assertTrue(demo[0].prova)
            self.assertNotIn(demo[0].id, [o.id for o in console.clienti()])
            demo_id = demo[0].id
        self.assertIn("Concessionaria Demo GETVINGO", self.c.get("/piattaforma/prova").get_data(as_text=True))
        # un dealer vero non si segna più di prova
        self.c.post(f"/piattaforma/{self.org2}/segna-prova")
        with self.app.app_context():
            self.assertFalse(db.session.get(Organizzazione, self.org2).prova)
        # nella demo si entra senza consenso
        self.assertEqual(self.c.post(f"/piattaforma/{demo_id}/entra").headers["Location"], "/")

    def test_prezzo_personalizzato_fisso_e_variabile(self):
        from getvingo import console
        self.c.post(f"/piattaforma/{self.org2}/prezzo", data={"canone": "100", "per_auto": "2", "per_nfc": "1,50", "sconto": "10"})
        with self.app.app_context():
            o = db.session.get(Organizzazione, self.org2)
            self.assertEqual((o.canone_cent, o.per_auto_cent, o.per_nfc_cent), (10000, 200, 150))
            self.assertEqual(console.costo(o, 10, 4), 9000 + round((2000 + 600) * 0.9))
        self.assertEqual(self.c.get(f"/piattaforma/cliente/{self.org2}?scheda=prezzo").status_code, 200)

    def test_prezzo_per_stock_medio_con_minimo(self):
        """03/12/2026: ogni veicolo conta dall'ingresso in stock finché non è segnato consegnato (media giornaliera
        del mese); sotto il minimo si fattura il minimo."""
        from getvingo import console
        from getvingo.models import Pagamento, Veicolo
        self.c.post(f"/piattaforma/{self.org2}/prezzo", data={"per_auto": "1,50", "auto_minime": "3", "per_nfc": "0,50"})
        with self.app.app_context():
            d = datetime
            for vin, dentro, fuori, stato in (("A1", d(2029, 12, 1), None, "in_sede"),            # tutto il mese: 1
                                              ("B2", d(2030, 1, 16), None, "in_sede"),            # 16 giorni su 31
                                              ("C3", d(2029, 12, 1), d(2030, 1, 11), "consegnato"),  # 10 giorni su 31
                                              ("D4", d(2029, 11, 1), d(2029, 12, 20), "consegnato"),  # già consegnata
                                              ("E5", d(2029, 11, 1), None, "consegnato")):          # senza data: fuori
                db.session.add(Veicolo(org_id=self.org2, vin=vin, stato=stato, creato_at=dentro, consegnato_at=fuori))
            db.session.commit()
            media = console.stock_medio(d(2030, 1, 1), d(2030, 2, 1), {self.org2})
            self.assertEqual(media, {self.org2: 1.8})
            o = db.session.get(Organizzazione, self.org2)
            self.assertEqual((o.per_auto_cent, o.auto_minime, o.per_nfc_cent), (150, 3, 50))
            self.assertEqual(console.costo(o, 1.8, 2), 3 * 150 + 2 * 50)   # sotto il minimo: 3 veicoli
            self.assertEqual(console.costo(o, 12.4, 0), 1860)                # sopra: la media
            # 08/12/2026, scelta dell'utente: fisso = ingressi compresi × 0,50; quelli in più allo stesso prezzo, in meno
            # non si scalano
            o.ingressi_compresi = 2
            self.assertEqual(console.costo(o, 12.4, 0), 1860 + 2 * 50)
            self.assertEqual(console.costo(o, 12.4, 2), 1860 + 2 * 50)
            self.assertEqual(console.costo(o, 12.4, 5), 1860 + 2 * 50 + 3 * 50)
            o.ingressi_compresi = None
            o.attivato_at = d(2029, 12, 1)  # 15/12/2026: si fattura dal mese dell'attivazione
            db.session.commit()
        self.c.post("/piattaforma/incassi", data={"mese": "2030-01"})
        with self.app.app_context():
            rata = Pagamento.query.filter_by(cliente_id=self.org2, periodo="2030-01").one()
            self.assertEqual(rata.importo_cent, 450 + 50)  # B2 è entrata a gennaio: un ingresso
            self.assertIn("1,8 veicoli in stock in media (minimo 3)", rata.descrizione)
            self.assertIn("1 ingressi in stock", rata.descrizione)
        pagina = self.c.get(f"/piattaforma/cliente/{self.org2}?scheda=prezzo").get_data(as_text=True)
        self.assertIn("veicoli in stock in media", pagina)
        self.assertIn("Veicoli minimi fatturati", pagina)

    def test_elimina_trattativa_con_la_x(self):
        from getvingo.models import Prospect
        with self.app.app_context():
            p = Prospect(nome="Autosalone Prova", fase="contattata")
            db.session.add(p)
            db.session.commit()
            pid = p.id
        elenco = self.c.get("/piattaforma/nuovi-clienti").get_data(as_text=True)
        self.assertIn(f"/piattaforma/vendite/{pid}/elimina", elenco)
        self.assertIn("Eliminare la trattativa con Autosalone Prova?", elenco)
        self.assertIn(f"/piattaforma/vendite/{pid}/elimina", self.c.get(f"/piattaforma/vendite/{pid}").get_data(as_text=True))
        r = self.c.post(f"/piattaforma/vendite/{pid}/elimina")
        self.assertEqual(r.status_code, 302)
        with self.app.app_context():
            self.assertIsNone(db.session.get(Prospect, pid))
        self.assertEqual(self.c.post(f"/piattaforma/vendite/{pid}/elimina").status_code, 404)
        # un dealer cliente non la elimina
        self.entra("admin@altra.it")
        self.assertNotEqual(self.c.post(f"/piattaforma/vendite/{pid}/elimina").status_code, 302)

    def test_dati_per_la_fatturazione(self):
        r = self.c.post("/piattaforma/cliente/1/fatturazione", data={"fatt_sdi": "M5UXCR1", "fatt_iban": "IT60 X054 2811 1010 0000 0123 456",
                                                                     "fatt_email": "amm@test.it", "fatt_metodo": "RID/SEPA", "fatt_giorni": "60"})
        self.assertEqual(r.status_code, 302)
        with self.app.app_context():
            o = db.session.get(Organizzazione, 1)
            self.assertEqual((o.fatt_sdi, o.fatt_iban, o.fatt_metodo, o.fatt_giorni), ("M5UXCR1", "IT60X0542811101000000123456", "RID/SEPA", 60))
        self.c.post("/piattaforma/cliente/1/fatturazione", data={"fatt_iban": "IT00X0542811101000000123456"})
        with self.app.app_context():
            self.assertEqual(db.session.get(Organizzazione, 1).fatt_iban, "IT60X0542811101000000123456")  # IBAN sbagliato: niente salvato
        self.assertIn("Azienda e fatturazione", self.c.get("/piattaforma/cliente/1?scheda=account").get_data(as_text=True))

    def test_piazzale_della_sede_e_mappa_con_sole_sedi(self):
        from getvingo import console
        from getvingo.models import Sede
        with self.app.app_context():
            g.org_id = 1
            legale = Sede(nome="Sede legale", tipo="propria", sede_legale=True, indirizzo="Via Roma 1", comune="Treviso", lat=45.0, lon=12.0)
            seconda = Sede(nome="Filiale Padova", tipo="propria", luogo="sede", indirizzo="Via Po 3", comune="Padova", lat=45.4, lon=11.9)
            db.session.add_all([legale, seconda])
            db.session.flush()
            pz1 = Sede(nome="Piazzale retro", tipo="propria", luogo="piazzale", sede_rif_id=legale.id, indirizzo="Via Roma 1", comune="Treviso", lat=45.0001, lon=12.0001)
            pz2 = Sede(nome="Piazzale Villorba", tipo="propria", luogo="piazzale", sede_rif_id=seconda.id, comune="Villorba", lat=45.7, lon=12.2)
            db.session.add_all([pz1, pz2])
            db.session.commit()
            dati = console.mappa_generale()
            nomi = sorted(p["nome"] for p in dati["punti"] if p["dealer"] == "Test S.r.l.")
            self.assertNotIn("Piazzale Villorba", nomi)
            self.assertNotIn("Piazzale retro", nomi)
            self.assertIn("Sede legale", nomi)
            self.assertIn("Filiale Padova", nomi)
            self.assertFalse(any(p["tipo"] == "partner" for p in dati["punti"]))
        # piazzale allo stesso indirizzo della sede legale: prende il suo nome
        self.entra("admin")
        with self.app.app_context():
            pid = Sede.query.filter_by(nome="Piazzale retro").execution_options(tutte_le_organizzazioni=True).one().id
            lid = Sede.query.filter_by(nome="Sede legale", org_id=1).execution_options(tutte_le_organizzazioni=True).first().id
        self.assertEqual(self.c.get(f"/admin/sedi/{pid}").status_code, 200)


class TestTeamGetvingo(TestConsoleGetvingo):
    """03/12/2026 sera: profilo e team Getvingo, utenze secondarie dei collaboratori con mansione nella console."""
    def collaboratore(self, email, mansione, pw="pw"):
        with self.app.app_context():
            from getvingo import console
            piatt = console.piattaforma_org()
            g.org_id = piatt.id
            u = Utente(org_id=piatt.id, nome=email.split("@")[0].title(), email=email, ruolo="admin",
                       mansione_console=mansione)
            u.imposta_password(pw)
            db.session.add(u)
            db.session.commit()
            return u.id

    def utente(self, uid):
        return Utente.query.filter_by(id=uid).execution_options(tutte_le_organizzazioni=True).one()

    def test_titolare_crea_un_collaboratore_con_invito(self):
        r = self.c.post("/piattaforma/team/nuovo", data={"nome": "Marta Rossi", "email": "Marta@Getvingo.com",
                                                         "mansione": "commerciale"})
        self.assertEqual(r.status_code, 200)
        with self.app.app_context():
            u = Utente.query.filter_by(email="marta@getvingo.com").execution_options(tutte_le_organizzazioni=True).one()
            self.assertEqual(u.mansione_console, "commerciale")
            self.assertTrue(u.organizzazione.piattaforma)
            self.assertTrue(u.invito_in_attesa)
        pag = self.c.get("/piattaforma/team").get_data(as_text=True)
        self.assertIn("Marta Rossi", pag)
        # stessa email due volte: rifiutata
        self.c.post("/piattaforma/team/nuovo", data={"nome": "Doppia", "email": "marta@getvingo.com", "mansione": "lettura"})
        with self.app.app_context():
            self.assertEqual(Utente.query.filter_by(email="marta@getvingo.com")
                             .execution_options(tutte_le_organizzazioni=True).count(), 1)

    def test_commerciale_fa_solo_il_suo_lavoro(self):
        self.collaboratore("marta@getvingo.com", "commerciale")
        self.entra("marta@getvingo.com")
        for url in ("/piattaforma/", "/piattaforma/nuovi-clienti", "/piattaforma/clienti", "/piattaforma/analisi",
                    "/piattaforma/piani", "/piattaforma/vendite/demo", "/piattaforma/profilo"):
            self.assertEqual(self.c.get(url).status_code, 200, url)
        for url in ("/piattaforma/incassi", "/piattaforma/incassi.csv", "/piattaforma/team", "/piattaforma/sistema",
                    "/piattaforma/comunicazioni"):
            r = self.c.get(url)
            self.assertEqual(r.status_code, 302, url)
            self.assertTrue(r.headers["Location"].rstrip("/").endswith("/piattaforma"), url)
        pano = self.c.get("/piattaforma/").get_data(as_text=True)
        self.assertNotIn("Quanto entra", pano)
        self.assertNotIn('href="/piattaforma/incassi"', pano)
        self.assertNotIn("Team Getvingo", pano)
        self.assertIn("Commerciale", pano)
        # non può aggiungere collaboratori
        self.c.post("/piattaforma/team/nuovo", data={"nome": "X", "email": "x@getvingo.com", "mansione": "titolare"})
        with self.app.app_context():
            self.assertIsNone(Utente.query.filter_by(email="x@getvingo.com")
                              .execution_options(tutte_le_organizzazioni=True).first())

    def test_amministrazione_vede_gli_incassi_ma_non_le_trattative(self):
        self.collaboratore("conti@getvingo.com", "amministrazione")
        self.entra("conti@getvingo.com")
        self.assertEqual(self.c.get("/piattaforma/incassi").status_code, 200)
        self.assertIn("Quanto entra", self.c.get("/piattaforma/").get_data(as_text=True))
        self.assertEqual(self.c.get("/piattaforma/nuovi-clienti").status_code, 302)

    def test_sola_lettura_non_modifica(self):
        self.collaboratore("guarda@getvingo.com", "lettura")
        self.entra("guarda@getvingo.com")
        self.assertEqual(self.c.get("/piattaforma/incassi").status_code, 200)
        self.assertEqual(self.c.get(f"/piattaforma/cliente/{self.org2}").status_code, 200)
        r = self.c.post(f"/piattaforma/{self.org2}/nota", data={"testo": "prova"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.c.get("/piattaforma/team").status_code, 302)
        # il proprio profilo invece sì
        self.c.post("/piattaforma/profilo", data={"nome": "Guido Bianchi"})
        with self.app.app_context():
            u = Utente.query.filter_by(email="guarda@getvingo.com").execution_options(tutte_le_organizzazioni=True).one()
            self.assertEqual(u.nome, "Guido Bianchi")

    def test_titolare_cambia_mansione_disattiva_e_toglie(self):
        uid = self.collaboratore("luca@getvingo.com", "assistenza")
        self.c.post(f"/piattaforma/team/{uid}", data={"azione": "mansione", "mansione": "amministrazione"})
        with self.app.app_context():
            self.assertEqual(self.utente(uid).mansione_console, "amministrazione")
        self.c.post(f"/piattaforma/team/{uid}", data={"azione": "attivo"})
        with self.app.app_context():
            self.assertFalse(self.utente(uid).attivo)
        self.entra("luca@getvingo.com")
        self.assertNotEqual(self.c.get("/piattaforma/incassi").status_code, 200)
        self.entra("console")
        self.c.post(f"/piattaforma/team/{uid}", data={"azione": "elimina"})
        with self.app.app_context():
            self.assertTrue(self.utente(uid).eliminato)
        self.assertNotIn("luca@getvingo.com", self.c.get("/piattaforma/team").get_data(as_text=True))

    def test_non_si_tocca_se_stessi_ne_i_titolari_di_render(self):
        with self.app.app_context():
            me = Utente.query.filter_by(email="console@getvingo.com").execution_options(tutte_le_organizzazioni=True).one().id
        self.c.post(f"/piattaforma/team/{me}", data={"azione": "attivo"})
        with self.app.app_context():
            self.assertTrue(self.utente(me).attivo)
        # un titolare non-Render (account senza mansione) può però togliere un altro collaboratore
        uid = self.collaboratore("capo2@getvingo.com", "titolare")
        self.entra("capo2@getvingo.com")
        self.assertEqual(self.c.get("/piattaforma/team").status_code, 200)
        self.c.post(f"/piattaforma/team/{me}", data={"azione": "attivo"})
        with self.app.app_context():
            self.assertTrue(self.utente(me).attivo, "console@ è in GESTORI: non si disattiva dalla console")

    def test_profilo(self):
        pag = self.c.get("/piattaforma/profilo").get_data(as_text=True)
        self.assertIn("Titolare", pag)
        self.assertIn("console@getvingo.com", pag)
        self.c.post("/piattaforma/profilo", data={"nome": "Enrico"})
        self.assertIn("Enrico", self.c.get("/piattaforma/profilo").get_data(as_text=True))


class TestControlloDealer6Dicembre(TestConsoleGetvingo):
    """06/12/2026, richiesta dell'utente: in Panoramica per ogni dealer veicoli in stock oggi e media del mese (base
    della fee, anche in Excel), veicoli con l'adesivo, funzioni usate, quanto rende; occasioni, scadenze, dealer nuovi."""
    def _veicoli(self, n, con_tag=0, giorni_fa=40):
        from getvingo.models import Tag, Veicolo
        with self.app.app_context():
            g.org_id = self.org2
            dentro = adesso() - timedelta(days=giorni_fa)
            for k in range(n):
                v = Veicolo(org_id=self.org2, vin=f"ZZZ{k:014d}", stato="in_sede", creato_at=dentro)
                db.session.add(v)
                db.session.flush()
                if k < con_tag:
                    db.session.add(Tag(org_id=self.org2, codice=f"ALT-{k + 1:04d}", veicolo_id=v.id, primo_abbinamento_at=dentro))
            o = db.session.get(Organizzazione, self.org2)
            o.creata_at = adesso() - timedelta(days=90)
            db.session.commit()

    def test_stock_per_la_fee_in_pagina_e_in_excel(self):
        from getvingo import console
        self.c.post(f"/piattaforma/{self.org2}/prezzo", data={"per_auto": "1,50", "auto_minime": "3"})
        self._veicoli(4, giorni_fa=70)  # 70 giorni: sempre prima dell'inizio del mese scorso (con 40, a dicembre no)
        with self.app.app_context():
            o = db.session.get(Organizzazione, self.org2)
            fee, dal, prima = console.stock_per_fee([o])
            f = fee[self.org2]
            self.assertEqual((f["oggi"], f["minimo"]), (4, 3))
            self.assertEqual(f["media_scorso"], 4.0)   # entrati 70 giorni fa: in stock per tutto il mese scorso
            self.assertEqual(f["importo_scorso"], console.costo(o, f["media_scorso"], f["ingressi_scorso"]))
        pan = self.c.get("/piattaforma/").get_data(as_text=True)
        self.assertIn("Stock per la fee", pan)
        self.assertIn("Scarica in Excel", pan)
        csv = self.c.get("/piattaforma/stock-fee.csv")
        self.assertEqual(csv.status_code, 200)
        testo = csv.get_data(as_text=True)
        self.assertIn("Veicoli in stock oggi;Minimo del contratto;Ingressi compresi al mese;Media", testo)
        riga = next(r for r in testo.splitlines() if r.startswith("Altra Auto"))
        self.assertEqual(riga.split(";")[2:4], ["4", "3"])

    def test_adesivi_funzioni_e_rende_nella_salute(self):
        from getvingo import console
        self.c.post(f"/piattaforma/{self.org2}/prezzo", data={"per_auto": "1,50"})
        self._veicoli(10, con_tag=2)
        with self.app.app_context():
            o = db.session.get(Organizzazione, self.org2)
            n = console.numeri()[self.org2]
            self.assertEqual((n["auto"], n["auto_tag"]), (10, 2))
            motivi = console.salute(o, n, {}, None)[3]
            self.assertIn("Solo 20% dei veicoli con l'adesivo", motivi)
            self.assertTrue(any(m.startswith("Risparmia 0 volte il canone") or m.startswith("Risparmia 0,") for m in motivi))
            usate, comprese, mancano = console.funzioni_usate([o], adesso() - timedelta(days=30))[self.org2]
            self.assertEqual((usate, comprese), (0, 5))
            self.assertIn("DDT", mancano)
        pan = self.c.get("/piattaforma/").get_data(as_text=True)
        self.assertIn("Con adesivo", pan)
        self.assertIn("20%", pan)
        self.assertIn("0 di 5", pan)

    def test_occasioni_scadenze_e_dealer_nuovi(self):
        from datetime import date
        from getvingo import console
        self._veicoli(9)
        with self.app.app_context():
            o = db.session.get(Organizzazione, self.org2)
            o.limite_auto = 10
            o.prova_fino = adesso().date() + timedelta(days=5)
            o.contratto_dal = (adesso() + timedelta(days=10)).date().replace(year=adesso().year - 1)
            o.creata_at = adesso() - timedelta(days=12)
            db.session.commit()
            n = console.numeri()
            occ = console.occasioni([o], n, {})
            self.assertEqual(occ[0]["vicini"], [("veicoli in stock", 9, 10)])
            cose = [x["cosa"] for x in console.scadenze([o])]
            self.assertEqual(cose, ["Fine della prova", "Rinnovo del contratto"])
            nuovi = console.dealer_nuovi([o], console.avvio())
            self.assertEqual(nuovi[0]["giorni"], 12)
        pan = self.c.get("/piattaforma/").get_data(as_text=True)
        for testo in ("Occasioni", "9 veicoli in stock su 10", "Fine della prova · Altra Auto", "Dealer nuovi", "da 12 giorni"):
            self.assertIn(testo, pan)


class TestVinDaFotoConAssistente(TestAssistenteIA):
    """03/12/2026 sera: il lettore del telaio chiede aiuto a Claude (account Getvingo) quando il codice a barre non c'è."""
    FOTO = b"\xff\xd8\xff\xe0finta-foto-jpeg"

    def setUp(self):
        super().setUp()
        import os
        self.chiave = os.environ.get("ANTHROPIC_API_KEY")
        os.environ["ANTHROPIC_API_KEY"] = "chiave-di-prova"

    def tearDown(self):
        import os
        if self.chiave is None:
            os.environ.pop("ANTHROPIC_API_KEY", None)
        else:
            os.environ["ANTHROPIC_API_KEY"] = self.chiave
        super().tearDown()

    def leggi(self, **campi):
        import io, json
        base = {"vin": "", "sicuro": True, "dove": "etichetta", "caratteri_incerti": "", "marca": "", "modello": "",
                "colore": "", "targa": "", "anno": 0, "nota": ""}
        base.update(campi)
        cliente = self.finto(_risposta(_Blocco(type="text", text=json.dumps(base))))
        r = self.c.post("/api/vin/leggi-foto", data={"foto": (io.BytesIO(self.FOTO), "vin.jpg", "image/jpeg")},
                        content_type="multipart/form-data")
        return r, cliente

    def test_legge_il_vin_e_i_dati_scritti(self):
        r, cliente = self.leggi(vin="wvw zzz1kzaw 000123", dove="libretto", marca="Volkswagen", modello="Golf",
                                colore="Grigio", targa="GA123BC", anno=2021)
        self.assertEqual(r.status_code, 200, r.json)
        self.assertEqual(r.json["vin"], "WVWZZZ1KZAW000123")
        self.assertEqual(r.json["dati"], {"marca": "Volkswagen", "modello": "Golf", "colore": "Grigio",
                                          "targa": "GA123BC", "anno": 2021})
        richiesta = cliente.richieste[0]
        self.assertEqual(richiesta["model"], "claude-opus-5-5")
        self.assertEqual(richiesta["output_config"]["format"]["type"], "json_schema")
        foto = richiesta["messages"][0]["content"][0]
        self.assertEqual((foto["type"], foto["source"]["media_type"]), ("image", "image/jpeg"))
        import base64
        self.assertEqual(base64.b64decode(foto["source"]["data"]), self.FOTO)

    def test_lettere_impossibili_e_cifra_di_controllo(self):
        r, _ = self.leggi(vin="1HGCM82633AOO4352")  # O al posto di 0: corretto da normalizza
        self.assertEqual(r.json["vin"], "1HGCM82633A004352")
        self.assertTrue(r.json["controllo"])
        r, _ = self.leggi(vin="1HGCM8Z633A004352")  # Z letto al posto di 2: la cifra di controllo lo trova
        self.assertEqual(r.json["vin"], "1HGCM82633A004352")
        self.assertTrue(r.json["corretto"])

    def test_niente_vin_niente_invenzioni(self):
        r, _ = self.leggi(vin="WVWZZZ1KZ", sicuro=False, dove="non trovato", nota="Foto mossa: rifalla più vicino")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json["vin"], "")
        self.assertIn("Foto mossa", r.json["nota"])
        r, _ = self.leggi(vin="", anno=1800, marca="")
        self.assertNotIn("anno", r.json["dati"])

    def test_senza_chiave_il_telefono_usa_l_ocr(self):
        import io, os
        os.environ.pop("ANTHROPIC_API_KEY", None)
        r = self.c.post("/api/vin/leggi-foto", data={"foto": (io.BytesIO(self.FOTO), "vin.jpg", "image/jpeg")},
                        content_type="multipart/form-data")
        self.assertEqual(r.status_code, 503)
        self.assertNotIn('data-ia="1"', self.c.get("/piazzale/nuova").get_data(as_text=True))

    def test_pagina_con_assistente_e_formati(self):
        import io
        self.assertIn('data-ia="1"', self.c.get("/piazzale/nuova").get_data(as_text=True))
        r = self.c.post("/api/vin/leggi-foto", data={"foto": (io.BytesIO(b"x"), "a.pdf", "application/pdf")},
                        content_type="multipart/form-data")
        self.assertEqual(r.status_code, 503)
        self.assertIn("Formato", r.json["errore"])
        self.assertEqual(self.c.post("/api/vin/leggi-foto").status_code, 400)
        self.entra("carr")
        self.assertNotEqual(self.c.post("/api/vin/leggi-foto").status_code, 200)  # solo personale interno

    def test_rifiuto_dell_assistente(self):
        import io
        self.finto(_risposta(stop="refusal"))
        r = self.c.post("/api/vin/leggi-foto", data={"foto": (io.BytesIO(self.FOTO), "vin.jpg", "image/jpeg")},
                        content_type="multipart/form-data")
        self.assertEqual(r.status_code, 503)


class TestConsole8Dicembre(TestConsoleGetvingo):
    """08/12/2026: archivio dei DDT delle demo caricate dalla console; console riordinata per ciclo del dealer."""

    def _ddt_senza_copia(self, org_id):
        with self.app.app_context():
            tutte = {"tutte_le_organizzazioni": True}
            ddt = Ddt.query.filter_by(org_id=org_id).execution_options(**tutte).all()
            archiviati = {a.ddt_id for a in DdtArchivio.query.filter_by(org_id=org_id).execution_options(**tutte)}
            return len(ddt), [d.id for d in ddt if d.id not in archiviati]

    def test_ddt_della_demo_ricaricata_dalla_console_vanno_in_archivio(self):
        self.c.post("/piattaforma/prova/nuova")
        with self.app.app_context():
            from getvingo import console
            demo_id = console.demo_getvingo().id
        self.assertEqual(self.c.post("/piattaforma/prova/ripristina").status_code, 302)
        quanti, senza = self._ddt_senza_copia(demo_id)
        self.assertGreater(quanti, 5)
        self.assertEqual(senza, [])
        self.assertNotIn("senza copia in archivio", self.c.get("/piattaforma/sistema").get_data(as_text=True))

    def test_archivia_ora_dalla_console_recupera_le_copie(self):
        self.app.config["ARCHIVIO_ATTIVO"] = False  # come un invio non riuscito: i DDT restano senza copia
        self.c.post("/piattaforma/prova/nuova")
        with self.app.app_context():
            from getvingo import console
            demo_id = console.demo_getvingo().id
        self.assertTrue(self._ddt_senza_copia(demo_id)[1])
        self.app.config["ARCHIVIO_ATTIVO"] = True
        r = self.c.post("/piattaforma/sistema/archivia-ddt", follow_redirects=True)
        self.assertIn("Copie dei DDT archiviate", r.get_data(as_text=True))
        self.assertEqual(self._ddt_senza_copia(demo_id)[1], [])

    def test_fase_del_dealer(self):
        from getvingo import console
        from datetime import date
        o = Organizzazione(nome="X", attiva=True)
        oggi = date(2026, 12, 8)
        self.assertEqual(console.fase_dealer(o, 50, oggi), "onboarding")
        o.prova_fino = date(2026, 12, 20)
        self.assertEqual(console.fase_dealer(o, 50, oggi), "onboarding")  # scelta dell'utente: prima l'onboarding
        self.assertEqual(console.fase_dealer(o, 100, oggi), "prova")
        o.prova_fino = date(2026, 12, 1)
        # 15/12/2026: a prova finita resta in prova ("da attivare") finché non si preme Attiva il dealer
        self.assertEqual(console.fase_dealer(o, 100, oggi), "prova")
        self.assertTrue(console.da_attivare(o, oggi))
        o.attivato_at = datetime(2026, 12, 2)
        self.assertEqual(console.fase_dealer(o, 100, oggi), "attivi")
        o.attiva = False
        self.assertEqual(console.fase_dealer(o, 100, oggi), "sospesi")

    def test_dealer_per_fase_con_numeri_nella_barra(self):
        from getvingo.models import Prospect
        with self.app.app_context():
            db.session.add(Prospect(nome="Autosalone Vinto", fase="vinta"))
            db.session.add(Prospect(nome="Autosalone Aperto", fase="contattata"))
            db.session.commit()
        # 16/12/2026: avvio e prova non stanno più in Dealer ma nella bacheca di Nuovi clienti
        onb = self.c.get("/piattaforma/clienti?fase=onboarding", follow_redirects=True).get_data(as_text=True)
        self.assertIn("Altra Auto S.r.l.", onb)          # appena creato: colonna Avvio
        self.assertIn("Autosalone Vinto", onb)           # trattativa vinta, dealer da creare
        self.assertIn("Crea il dealer", onb)
        self.assertNotIn("Altra Auto S.r.l.", self.c.get("/piattaforma/clienti?fase=attivi").get_data(as_text=True)
                         .split('class="cs-carte"')[1])
        # 14/12/2026 (rifacimento fase 2, menu approvato): una voce Dealer col numero, le fasi nel segmentato in cima
        barra = onb.split('class="bl-menu"')[1].split("</nav>")[0]
        for voce in ("Nuovi clienti", "Dealer", "Ricavi", "Demo Getvingo", "Demo per i clienti", "Impostazioni"):
            self.assertIn(f"<span>{voce}</span>", barra)
        self.assertIn('class="bl-conta"', barra)
        self.assertIn("aria-current=page", barra.split("<span>Nuovi clienti</span>")[0].rsplit("<a ", 1)[1])
        sotto = self.c.get("/piattaforma/clienti?fase=attivi").get_data(as_text=True).split('aria-label="Sottomenu"')[1].split("</nav>")[0]
        for voce in ("Attivi e a rischio", "Sospesi"):
            self.assertIn(voce, sotto)
        self.assertNotIn("Onboarding", sotto)
        self.c.post(f"/piattaforma/{self.org2}/stato", data={"azione": "sospendi"})
        with self.app.app_context():
            o = db.session.get(Organizzazione, self.org2)
            o.attiva = False
            db.session.commit()
        self.assertIn("Altra Auto S.r.l.", self.c.get("/piattaforma/clienti?fase=sospesi").get_data(as_text=True))
        for url in ("/piattaforma/clienti", "/piattaforma/clienti?filtro=rischio", "/piattaforma/clienti?fase=sospesi",
                    "/piattaforma/clienti?fase=tutti&tipo=rivenditore", "/piattaforma/clienti?fase=attivi&rischio=1"):
            self.assertEqual(self.c.get(url).status_code, 200, url)
        scheda = self.c.get(f"/piattaforma/cliente/{self.org2}").get_data(as_text=True)
        self.assertIn("fase=sospesi", scheda)             # la fase accende la sua voce e il ritorno

    def test_stock_per_la_fee_in_incassi_e_nel_dealer(self):
        self.c.post(f"/piattaforma/{self.org2}/prezzo", data={"per_auto": "1,50", "auto_minime": "3"})
        fee = self.c.get("/piattaforma/incassi?scheda=fee").get_data(as_text=True)
        self.assertIn("Stock per la fee", fee)
        self.assertIn("Altra Auto S.r.l.", fee)
        self.assertIn("Scarica in Excel", fee)
        self.assertIn("Rate e pagamenti", fee)           # sottomenu
        for scheda in ("riepilogo", "prezzo"):
            pag = self.c.get(f"/piattaforma/cliente/{self.org2}?scheda={scheda}").get_data(as_text=True)
            self.assertIn("Stock per la fee", pag, scheda)
            self.assertIn("minimo del contratto 3", pag, scheda)

    def test_sottomenu_di_demo_analisi_proposte_impostazioni(self):
        with self.app.app_context():
            servizi.crea_organizzazione("Dealer Getvingo", "prove@getvingo.com", "Xpassword9!")
            db.session.commit()
        demo = self.c.get("/piattaforma/prova").get_data(as_text=True)
        self.assertIn("Demo per i clienti", demo)
        self.assertNotIn("Riporta tra i clienti", demo)  # i dealer di test hanno la loro scheda
        self.assertIn("Riporta tra i clienti", self.c.get("/piattaforma/prova?scheda=test").get_data(as_text=True))
        self.assertIn("Mappa della rete", self.c.get("/piattaforma/analisi").get_data(as_text=True))
        self.assertIn("Analisi per proposta", self.c.get("/piattaforma/nuovi-clienti").get_data(as_text=True))
        sistema = self.c.get("/piattaforma/sistema").get_data(as_text=True)
        for scheda in ("Il mio profilo", "Team Getvingo", "Glossario", "Registro"):
            self.assertIn(scheda, sistema.split('class="cs-schede cs-sottomenu"')[1].split("</nav>")[0])

    def test_ogni_mansione_apre_tutte_le_voci_che_vede(self):
        import re as _re2
        from getvingo import console
        self.c.post("/piattaforma/prova/nuova")
        for mansione in console.MANSIONI_CONSOLE:
            email = f"{mansione}@getvingo.com"
            with self.app.app_context():
                piatt = console.piattaforma_org()
                g.org_id = piatt.id
                u = Utente(org_id=piatt.id, nome=mansione, email=email, ruolo="admin", mansione_console=mansione)
                u.imposta_password("pw")
                db.session.add(u)
                db.session.commit()
            self.app.config["GESTORI"] = "console@getvingo.com,admin@t.it"
            self.c.post("/logout")
            self.c.post("/login", data={"email": email, "password": "pw"})
            visti, da_vedere = set(), ["/piattaforma/"]
            while da_vedere:
                url = da_vedere.pop()
                if url in visti:
                    continue
                visti.add(url)
                r = self.c.get(url)
                self.assertEqual(r.status_code, 200, (mansione, url))
                pag = r.get_data(as_text=True)
                pezzi = pag.split('class="bl-menu"')[1].split("</nav>")[0]
                if 'cs-sottomenu' in pag:
                    pezzi += pag.split('class="cs-schede cs-sottomenu')[1].split("</nav>")[0]
                for link in _re2.findall(r'href="(/piattaforma/[^"#]*)"', pezzi):
                    da_vedere.append(link.replace("&amp;", "&"))
            self.assertGreater(len(visti), 3, mansione)

    def test_fisso_degli_ingressi_in_rata_e_stima(self):
        """08/12/2026, scelta dell'utente: fisso = ingressi compresi × 0,50 €; se ne entrano di più si paga la
        differenza allo stesso prezzo, se ne entrano meno il fisso resta. Stima dagli ultimi 3 mesi."""
        from getvingo import console
        from getvingo.models import Pagamento, Veicolo
        self.c.post(f"/piattaforma/{self.org2}/prezzo", data={"per_auto": "1", "per_nfc": "0,50", "ingressi_compresi": "3"})
        with self.app.app_context():
            o = db.session.get(Organizzazione, self.org2)
            self.assertEqual(o.ingressi_compresi, 3)
            self.assertEqual(o.piano, "Su misura")
            o.creata_at = datetime(2029, 1, 1)
            o.attivato_at = datetime(2029, 1, 1)  # 15/12/2026: si fattura dal mese dell'attivazione
            for k in range(5):  # 5 ingressi a febbraio 2030, nessuno a marzo
                db.session.add(Veicolo(org_id=self.org2, vin=f"FEB{k:014d}", stato="in_sede", creato_at=datetime(2030, 2, 3)))
            db.session.commit()
        self.c.post("/piattaforma/incassi", data={"mese": "2030-02"})
        self.c.post("/piattaforma/incassi", data={"mese": "2030-03"})
        with self.app.app_context():
            feb = Pagamento.query.filter_by(cliente_id=self.org2, periodo="2030-02").one()
            mar = Pagamento.query.filter_by(cliente_id=self.org2, periodo="2030-03").one()
            media_feb = console.stock_medio(datetime(2030, 2, 1), datetime(2030, 3, 1), {self.org2})[self.org2]
            self.assertEqual(feb.importo_cent, round(media_feb * 100) + 3 * 50 + 2 * 50)  # 2 ingressi in più
            self.assertIn("3 ingressi compresi nel fisso, entrati 5 (2 in più)", feb.descrizione)
            self.assertEqual(mar.importo_cent, 5 * 100 + 3 * 50)  # nessun ingresso: il fisso resta
            o = db.session.get(Organizzazione, self.org2)
            # stima ad aprile 2030: febbraio 5, marzo 0, gennaio 0 → media 1,67 → 2
            self.assertEqual(console.ingressi_suggeriti([o], datetime(2030, 4, 10))[self.org2], 2)
        # cambiare solo gli ingressi compresi non rende il pacchetto "su misura"
        with self.app.app_context():
            o = db.session.get(Organizzazione, self.org2)
            o.piano = "Start"
            db.session.commit()
        self.c.post(f"/piattaforma/{self.org2}/prezzo", data={"per_auto": "1,00", "per_nfc": "0,50", "ingressi_compresi": "4"})
        with self.app.app_context():
            o = db.session.get(Organizzazione, self.org2)
            self.assertEqual((o.piano, o.ingressi_compresi), ("Start", 4))

    def test_pacchetti_rinominati_start_pro_max(self):
        from getvingo import vendite
        from getvingo.models import Piano
        with self.app.app_context():
            for i, nome in enumerate(("Piazzale", "Dealer", "Gruppo")):
                db.session.add(Piano(nome=nome, ordine=i, per_auto_cent=999, per_nfc_cent=50))
            o = db.session.get(Organizzazione, self.org2)
            o.piano, o.per_nfc_cent = "Dealer (su misura)", 50
            from getvingo import console
            org, dati = console.impostazioni()
            dati["versione_pacchetti"] = 3
            import json as _j
            org.impostazioni = _j.dumps(dati)
            db.session.commit()
            vendite.aggiorna_pacchetti()
            db.session.commit()
            self.assertEqual(sorted(p.nome for p in Piano.query), ["Max", "Pro", "Start"])
            self.assertEqual(Piano.query.filter_by(nome="Pro").one().per_auto_cent, 999)  # i prezzi ritoccati restano
            o = db.session.get(Organizzazione, self.org2)
            self.assertEqual(o.piano, "Pro (su misura)")
            self.assertTrue(o.ingressi_compresi)


class TestConsole9Dicembre(TestConsoleGetvingo):
    """09/12/2026: stato e chiusura delle trattative, Archivia ora dalla Panoramica, pacchetti in riga con la pagina del
    singolo pacchetto, spiegazioni dietro il "?", cosa manca all'avvio nella scheda del dealer."""

    def _trattativa(self, fase="contattata"):
        from getvingo.models import Prospect
        with self.app.app_context():
            p = Prospect(nome="Autosile Prova", fase=fase, provincia="TV")
            db.session.add(p)
            db.session.commit()
            return p.id

    def test_stato_e_chiusura_della_trattativa(self):
        from getvingo.models import Prospect
        pid = self._trattativa()
        r = self.c.get("/piattaforma/nuovi-clienti").get_data(as_text=True)
        self.assertIn("Autosile Prova", r)
        self.assertIn(f'action="/piattaforma/vendite/{pid}/stato"', r)
        self.c.post(f"/piattaforma/vendite/{pid}/stato", data={"fase": "offerta", "torna": "/piattaforma/nuovi-clienti"})
        with self.app.app_context():
            self.assertEqual(db.session.get(Prospect, pid).fase, "offerta")
        # senza motivo non si chiude
        r = self.c.post(f"/piattaforma/vendite/{pid}/stato", data={"azione": "chiudi"}, follow_redirects=True)
        self.assertIn("Scegli perché la chiudi", r.get_data(as_text=True))
        self.c.post(f"/piattaforma/vendite/{pid}/stato", data={"azione": "chiudi", "motivo": "concorrente", "nota": "Ha preso X"})
        with self.app.app_context():
            p = db.session.get(Prospect, pid)
            self.assertEqual((p.fase, p.chiusa_motivo, p.chiusa_nota), ("persa", "concorrente", "Ha preso X"))
            self.assertIsNotNone(p.chiusa_at)
        self.assertNotIn("<b>Autosile Prova</b>", self.c.get("/piattaforma/nuovi-clienti").get_data(as_text=True))  # di base le aperte
        chiuse = self.c.get("/piattaforma/nuovi-clienti?fase=persa").get_data(as_text=True)
        self.assertIn("Autosile Prova", chiuse)
        self.assertIn("ha scelto un altro sistema", chiuse)
        self.c.post(f"/piattaforma/vendite/{pid}/stato", data={"azione": "riapri"})
        with self.app.app_context():
            p = db.session.get(Prospect, pid)
            self.assertEqual((p.fase, p.chiusa_motivo), ("contattata", None))
        self.assertIn("Chiudi la trattativa", self.c.get(f"/piattaforma/vendite/{pid}").get_data(as_text=True))

    def test_archivia_ora_dalla_riga_di_da_fare(self):
        self.app.config["ARCHIVIO_ATTIVO"] = False
        self.c.post("/piattaforma/prova/nuova")
        with self.app.app_context():
            Ddt.query.execution_options(tutte_le_organizzazioni=True).update(
                {Ddt.emesso_at: datetime.now() - timedelta(days=1)}, synchronize_session=False)
            db.session.commit()
        self.app.config["ARCHIVIO_ATTIVO"] = True
        r = self.c.get("/piattaforma/").get_data(as_text=True)
        self.assertIn("Archivio dei DDT da controllare", r)
        self.assertIn('action="/piattaforma/sistema/archivia-ddt"', r)
        r = self.c.post("/piattaforma/sistema/archivia-ddt", data={"torna": "/piattaforma/"}, follow_redirects=True)
        testo = r.get_data(as_text=True)
        self.assertIn("Copie dei DDT archiviate", testo)
        self.assertNotIn("Archivio dei DDT da controllare", testo)

    def test_un_ddt_che_non_si_archivia_non_ferma_gli_altri(self):
        self.app.config["ARCHIVIO_ATTIVO"] = False
        self.c.post("/piattaforma/prova/nuova")
        self.app.config["ARCHIVIO_ATTIVO"] = True
        vero, chiamate = archivio.archivia, []

        def a_volte(ddt, dest=None):
            chiamate.append(ddt.id)
            if len(chiamate) == 1:
                raise RuntimeError("PDF non riuscito")
            return vero(ddt, dest)
        archivio.archivia = a_volte
        try:
            r = self.c.post("/piattaforma/sistema/archivia-ddt", follow_redirects=True).get_data(as_text=True)
        finally:
            archivio.archivia = vero
        self.assertIn("Non riuscite: 1", r)
        self.assertGreater(len(chiamate), 5)

    def test_pacchetti_in_riga_e_pagina_del_pacchetto(self):
        from getvingo.models import Piano
        r = self.c.get("/piattaforma/piani").get_data(as_text=True)
        self.assertIn("cs-piani-riga", r)
        self.assertNotIn("Modifica il pacchetto", r)  # la modifica sta nella pagina del pacchetto
        with self.app.app_context():
            pid = Piano.query.filter_by(nome="Pro").one().id
        self.assertIn(f'href="/piattaforma/piani/{pid}"', r)
        pagina = self.c.get(f"/piattaforma/piani/{pid}").get_data(as_text=True)
        self.assertIn("Modifica il pacchetto", pagina)
        self.assertIn('value="Pro"', pagina)
        self.assertEqual(self.c.get(f"/piattaforma/piani?modifica={pid}").status_code, 302)
        self.assertIn("Nuovo pacchetto", self.c.get("/piattaforma/piani/nuovo").get_data(as_text=True))
        dati = {"id": pid, "nome": "Pro", "per_auto": "1,40", "per_nfc": "0,50", "destinato": "tutti"}
        r = self.c.post("/piattaforma/piani", data=dati)
        self.assertEqual(r.headers["Location"].split("?")[0][-len(f"/piattaforma/piani/{pid}"):], f"/piattaforma/piani/{pid}")
        with self.app.app_context():
            self.assertEqual(db.session.get(Piano, pid).per_auto_cent, 140)

    def test_spiegazioni_dietro_il_punto_di_domanda(self):
        r = self.c.get("/piattaforma/").get_data(as_text=True)
        self.assertIn("classList.add('con-info')", r)
        self.assertIn("cs-legenda-salute spiega", r)
        self.assertIn('class="descrizione-pagina"', r)
        css = open(self.app.static_folder + "/ios.css").read()
        self.assertIn("html.con-info .descrizione-pagina", css)

    def test_scheda_del_dealer_dice_cosa_manca_all_avvio(self):
        r = self.c.get(f"/piattaforma/cliente/{self.org2}").get_data(as_text=True)
        self.assertIn("prossimo: ", r)  # 16/12/2026: il passo da fare sta nella riga del percorso
        self.assertIn('id="percorso"', r)  # 15/12/2026: l'avvio sta nel percorso del dealer


class TestCopieInArchivioDalPortale(Base):
    """09/12/2026, richiesta dell'utente: dalla pagina del DDT si aprono e si verificano le copie salvate in archivio."""

    def test_apri_e_verifica_le_copie(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        d = self.ddt()
        with self.app.app_context():
            riga = DdtArchivio.query.filter_by(ddt_id=d).one()
            rid, chiave = riga.id, riga.chiave
        pagina = self.c.get(f"/ddt/{d}").get_data(as_text=True)
        self.assertIn("Copie in archivio", pagina)
        self.assertIn(f"/ddt/{d}/archivio/{rid}", pagina)
        r = self.c.get(f"/ddt/{d}/archivio/{rid}")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.data.startswith(b"%PDF"))
        self.assertIn("Integra", self.c.get(f"/ddt/{d}?verifica=1").get_data(as_text=True))
        # una copia cambiata o sparita si vede
        percorso = f"{self.app.config['ARCHIVIO_DIR']}/{chiave}"
        with open(percorso, "ab") as f:
            f.write(b"x")
        self.assertIn("Diversa da quella salvata", self.c.get(f"/ddt/{d}?verifica=1").get_data(as_text=True))
        import os
        os.remove(percorso)
        self.assertIn("Non trovata", self.c.get(f"/ddt/{d}?verifica=1").get_data(as_text=True))
        self.assertEqual(self.c.get(f"/ddt/{d}/archivio/{rid}").status_code, 404)
        # il partner lavorazioni non vede l'archivio della concessionaria
        self.entra("carr")
        self.assertNotIn("Copie in archivio", self.c.get(f"/ddt/{d}").get_data(as_text=True))
        self.assertIn(self.c.get(f"/ddt/{d}/archivio/{rid}").status_code, (403, 404))


class TestPredisponiDalTelefono(Base):
    """11/12/2026, richiesta dell'utente: l'amministratore predispone il DDT da ritirare verso un fornitore
    anche dal telefono (pagina /veicolo/<id>/predisponi, pulsante nella scheda e nel tocco)."""
    def test_admin_predispone_verso_il_fornitore_dal_telefono(self):
        vid = self.abbina()
        self.entra("admin")
        url = f"/veicolo/{vid}/predisponi"
        self.assertIn(url, self.c.get(f"/veicolo/{vid}").get_data(as_text=True))  # scheda da telefono
        self.assertIn(url, self.c.get(f"/veicolo/{vid}/tocco").get_data(as_text=True))  # schermata del tocco
        pagina = self.c.get(url).get_data(as_text=True)
        self.assertIn("Assegna il ritiro a", pagina)
        self.assertNotIn("Questa pagina si usa dal computer", pagina)
        # un errore torna alla stessa pagina, non alla scheda da computer
        r = self.c.post(f"/veicolo/{vid}/partenza", data=self.dati("Carrozzeria B", azione="predisponi", conducente="",
                        firma="", ore_ritiro="8", assegnato_id="", torna=url))
        self.assertTrue(r.headers["Location"].endswith(url))
        self.c.post(f"/veicolo/{vid}/partenza", data=self.dati("Carrozzeria B", azione="predisponi", conducente="",
                    firma="", ore_ritiro="8", torna=url))
        with self.app.app_context():
            m = self.mov(self.ddt())
            self.assertEqual((m.stato, m.a_sede.nome, m.assegnato_a.email), ("predisposto", "Carrozzeria B", "autista@t.it"))
        # c'è già il DDT da ritirare: niente più pulsante, la pagina rimanda alla scheda
        self.assertNotIn(url, self.c.get(f"/veicolo/{vid}").get_data(as_text=True))
        self.assertEqual(self.c.get(url).status_code, 302)

    def test_chi_non_puo_predisporre_non_lo_vede(self):
        vid = self.abbina()
        self.entra("carr")
        self.assertNotEqual(self.c.get(f"/veicolo/{vid}/predisponi").status_code, 200)


class TestFornitoreVieneAPrendere(Base):
    """11/12/2026, richiesta dell'utente: il DDT da ritirare si assegna anche a una persona del fornitore di
    destinazione, che viene a prendersi l'auto in concessionaria."""
    def test_carrozzeria_viene_a_prendere_l_auto(self):
        vid = self.abbina()
        self.entra("admin")
        carr = str(self._id(Utente, email="carr@t.it"))
        pagina = self.c.get(f"/veicolo/{vid}/predisponi").get_data(as_text=True)
        self.assertIn(f'<option value="{carr}" ', pagina)
        # verso l'officina la persona della carrozzeria non si può incaricare
        self.c.post(f"/veicolo/{vid}/partenza", data=self.dati("Officina D", azione="predisponi", conducente="",
                    firma="", ore_ritiro="8", assegnato_id=carr))
        with self.app.app_context():
            self.assertIsNone(Ddt.query.first())
        self.c.post(f"/veicolo/{vid}/partenza", data=self.dati("Carrozzeria B", azione="predisponi", conducente="",
                    firma="", ore_ritiro="8", assegnato_id=carr))
        d = self.ddt()
        with self.app.app_context():
            m = self.mov(d)
            self.assertEqual((m.stato, m.assegnato_a.email, m.conducente), ("predisposto", "carr@t.it", "Carr"))
            self.assertEqual(m.vettore.sede_id, self._id(Sede, nome="Carrozzeria B"))  # il vettore è il suo
        # la carrozzeria lo trova in home, tocca l'adesivo in concessionaria, firma e parte
        self.entra("carr")
        home = self.c.get("/").get_data(as_text=True)
        self.assertIn("Da venire a prendere", home)
        self.assertEqual(self.c.get(f"/veicolo/{vid}/tocco").status_code, 200)
        self.presa(d, data={"conducente": "Carr", "firma": FIRMA})
        with self.app.app_context():
            m = self.mov(d)
            self.assertEqual((m.stato, m.veicolo.stato, m.partenza_utente.email), ("aperto", "in_viaggio", "carr@t.it"))

    def test_modifica_del_ddt_assegna_il_ritiro_al_fornitore(self):
        # 11/12/2026: nel DDT da ritirare già creato si cambia chi lo ritira, anche con il fornitore di destinazione
        vid = self.abbina()
        self.entra("admin")
        self.c.post(f"/veicolo/{vid}/partenza", data=self.dati("Carrozzeria B", azione="predisponi", conducente="",
                    firma="", ore_ritiro="8"))
        d = self.ddt()
        carr = str(self._id(Utente, email="carr@t.it"))
        pagina = self.c.get(f"/ddt/{d}/modifica").get_data(as_text=True)
        self.assertIn("Assegna il ritiro a", pagina)
        self.assertIn(f'<option value="{carr}" ', pagina)
        self.c.post(f"/ddt/{d}/modifica", data=self.dati("Carrozzeria B", conducente="", assegnato_id=carr))
        with self.app.app_context():
            m = self.mov(d)
            self.assertEqual((m.assegnato_a.email, m.conducente), ("carr@t.it", "Carr"))
            self.assertEqual(m.vettore.sede_id, self._id(Sede, nome="Carrozzeria B"))
        # cambiando la destinazione la persona della carrozzeria non va più bene
        self.c.post(f"/ddt/{d}/modifica", data=self.dati("Officina D", conducente="", assegnato_id=carr))
        with self.app.app_context():
            self.assertEqual(self.mov(d).a_sede.nome, "Carrozzeria B")
        self.entra("carr")
        self.presa(d, data={"conducente": "Carr", "firma": FIRMA})
        with self.app.app_context():
            self.assertEqual(self.mov(d).stato, "aperto")


    def test_cambio_del_ritiro_aggiorna_pagina_anteprima_e_pdf(self):
        # 12/12/2026, segnalazione dell'utente: cambiando chi ritira, l'anteprima restava alla prima persona
        import re, zlib
        vid = self.abbina()
        self.entra("admin")
        carr = str(self._id(Utente, email="carr@t.it"))
        self.c.post(f"/veicolo/{vid}/partenza", data=self.dati("Carrozzeria B", azione="predisponi", conducente="",
                    firma="", ore_ritiro="8", assegnato_id=carr))
        d = self.ddt()
        autista = self._id(Utente, email="autista@t.it")
        with self.app.app_context():
            nome = db.session.get(Utente, autista).nome
        self.entra("ufficio")  # con la revisione (non amministratore)
        with self.app.app_context():
            vt_carr = self.mov(d).vettore_id  # il modulo ripropone il vettore della carrozzeria
        self.c.post(f"/ddt/{d}/modifica", data=self.dati("Carrozzeria B", conducente="", assegnato_id=str(autista),
                                                         vettore_id=str(vt_carr)))
        with self.app.app_context():
            m = self.mov(d)
            self.assertEqual((m.assegnato_a_id, m.conducente), (autista, nome))
            self.assertIsNone(m.vettore.sede_id)  # torna il vettore della concessionaria
        pdf = self.c.get(f"/ddt/{d}.pdf").data
        import base64
        testo = b"".join(zlib.decompress(base64.a85decode(x.strip(), adobe=False))
                         for x in re.findall(rb"/Length \d+\s*>>\s*stream\r?\n(.*?)~>endstream", pdf, re.S))
        self.assertIn(nome.encode(), testo)
        self.assertNotIn(b"Carr", testo.replace(b"Carrozzeria", b""))
        self.assertEqual(self.c.get(f"/ddt/{d}.pdf").headers.get("Cache-Control"), "no-store")
        self.assertIn(f"/ddt/{d}.pdf?v=", self.c.get(f"/ddt/{d}/anteprima").get_data(as_text=True))
        html = self.c.get(f"/ddt/{d}/anteprima").get_data(as_text=True)
        self.assertNotRegex(html.replace("Carrozzeria", ""), r"\bCarr\b")


class TestDealerSenzaPreparazione(Base):
    arriva_in_carrozzeria = TestLavorazioniEPreparazione.arriva_in_carrozzeria

    """12/12/2026, segnalazione dell'utente (Autosile): con preparazione, calendari e consegne fuori pacchetto il
    portale non li mostra, il rientro dal partner non mette l'auto in preparazione e l'auto in sede si consegna da lì."""
    def setUp(self):
        super().setUp()
        from getvingo import funzioni
        with self.app.app_context():
            funzioni.imposta(db.session.get(Organizzazione, 1),
                             {"preparazione": False, "calendario": False, "consegne": False}, "test")
            db.session.commit()

    def test_niente_preparazione_calendari_e_consegne_a_video(self):
        vid = self.abbina()
        home = self.c.get("/").get_data(as_text=True)
        for testo in ("Calendario della settimana", "Preparazioni di oggi", "Movimentazioni e preparazioni",
                      'href="/preparazione"', 'href="/consegne"', "In preparazione</b>", "Calendario completo"):
            self.assertNotIn(testo, home)
        self.assertEqual(self.c.get("/preparazione").status_code, 403)
        self.assertNotIn("modo=calendario", self.c.get("/lavorazioni").get_data(as_text=True))
        pagina = self.c.get(f"/veicolo/{vid}").get_data(as_text=True)
        self.assertNotIn("Metti in preparazione", pagina)
        self.assertIn("Consegna al cliente", pagina)
        # si consegna dalla sede in cui si trova, con la targa
        self.c.post(f"/veicolo/{vid}/consegna", data={"lat": "45.0", "lon": "12.0"})  # senza targa no
        with self.app.app_context():
            self.assertEqual(db.session.get(Veicolo, vid).fase, "in_sede")
        self.c.post(f"/veicolo/{vid}/dati", data={"targa": "GH123AB"})
        self.c.post(f"/veicolo/{vid}/consegna", data={"lat": "45.0", "lon": "12.0"})
        with self.app.app_context():
            v = db.session.get(Veicolo, vid)
            self.assertEqual((v.fase, v.consegna_sede.nome), ("consegnato", "Sede A"))

    def test_rientro_dal_partner_resta_in_sede(self):
        vid, andata = self.arriva_in_carrozzeria()
        self.fine_lavori(andata, data={"note": "fatto", "rientro": "1"})
        with self.app.app_context():
            rientro_id = db.session.get(Veicolo, vid).movimento_predisposto.ddt.id
        self.entra("autista")
        self.presa(rientro_id, data={"conducente": "Mario", "firma": FIRMA, "mezzo": "Carro attrezzi"})
        self.c.post("/t/ABCD2345", data=POS)
        self.arrivo(rientro_id)
        with self.app.app_context():
            self.assertEqual(Preparazione.query.count(), 0)
            self.assertEqual(db.session.get(Veicolo, vid).fase, "in_sede")
        # le preparazioni partite prima (pacchetto cambiato) non contano più
        from getvingo import funzioni
        with self.app.app_context():
            funzioni.imposta(db.session.get(Organizzazione, 1), {"preparazione": True}, "test")
            db.session.commit()
        self.entra("admin")
        self.c.post(f"/veicolo/{vid}/preparazione", data={"modo_orario": "auto"})
        with self.app.app_context():
            self.assertEqual(db.session.get(Veicolo, vid).fase, "preparazione")
            funzioni.imposta(db.session.get(Organizzazione, 1), {"preparazione": False}, "test")
            db.session.commit()
        with self.app.app_context():
            self.assertEqual(db.session.get(Veicolo, vid).fase, "in_sede")


class TestRiepilogoAutorizzazioniEBarraDalTelefono(TestConsoleGetvingo):
    """12/12/2026: file con cosa può e non può fare ogni account del dealer; barra laterale anche dal telefono."""
    def test_riepilogo_in_pdf_e_per_excel(self):
        self.assertIn("Riepilogo autorizzazioni", self.c.get("/piattaforma/cliente/1?scheda=utenze").get_data(as_text=True))
        r = self.c.get("/piattaforma/1/autorizzazioni.pdf")
        self.assertEqual((r.status_code, r.mimetype), (200, "application/pdf"))
        self.assertTrue(r.data.startswith(b"%PDF"))
        testo = self.c.get("/piattaforma/1/autorizzazioni.csv").get_data(as_text=True)
        righe = [x.split(";") for x in testo.strip().splitlines()[1:]]
        self.assertTrue(any(r[1] == "admin@t.it" and r[7].startswith("Gestione del portale") and r[8] == "Sì" for r in righe))
        self.assertTrue(any(r[1] == "autista@t.it" and r[7].startswith("Gestione del portale") and r[8] == "No" for r in righe))
        self.assertTrue(any(r[1] == "carr@t.it" and r[7] == "Segnare la fine dei lavori" for r in righe))
        self.assertEqual(self.c.get("/piattaforma/1/autorizzazioni.doc").status_code, 404)

    def test_barra_laterale_dal_telefono(self):
        pagina = self.c.get("/piattaforma/").get_data(as_text=True)
        self.assertIn("data-apri-barra", pagina)
        self.assertIn('id="barra-laterale"', pagina)
        self.assertIn('class="velo-barra"', pagina)


class TestAccountEMansioniDallaConsole(TestConsoleGetvingo):
    """12/12/2026: dalla dashboard amministratore si aggiungono e modificano gli account del dealer; funzioni e
    autorizzazioni si decidono mansione per mansione, divise per pacchetto."""
    def test_aggiungi_e_modifica_account(self):
        r = self.c.post("/piattaforma/1/utente/nuovo", data={"nome": "Luca Nuovo", "email": "Luca@T.it", "ruolo": "venditore"})
        self.assertEqual(r.status_code, 200)
        with self.app.app_context():
            u = Utente.query.filter_by(email="luca@t.it").execution_options(tutte_le_organizzazioni=True).one()
            self.assertEqual((u.org_id, u.ruolo, u.invito_in_attesa), (1, "venditore", True))
            uid = u.id
        # email già usata: non si crea
        self.c.post("/piattaforma/1/utente/nuovo", data={"nome": "Doppio", "email": "ufficio@t.it", "ruolo": "backoffice"})
        with self.app.app_context():
            self.assertEqual(Utente.query.filter_by(email="ufficio@t.it").execution_options(tutte_le_organizzazioni=True).count(), 1)
        self.assertIn("Luca Nuovo", self.c.get(f"/piattaforma/1/utente/{uid}").get_data(as_text=True))
        self.c.post(f"/piattaforma/1/utente/{uid}", data={"nome": "Luca Rossi", "email": "luca@t.it", "ruolo": "preparatore",
                                                          "attivo": "1"})
        with self.app.app_context():
            u = db.session.get(Utente, uid)
            self.assertEqual((u.nome, u.ruolo, u.attivo), ("Luca Rossi", "preparatore", True))
        # l'unico amministratore non perde la mansione
        with self.app.app_context():
            aid = Utente.query.filter_by(email="admin@t.it").execution_options(tutte_le_organizzazioni=True).one().id
        self.c.post(f"/piattaforma/1/utente/{aid}", data={"nome": "Admin", "email": "admin@t.it", "ruolo": "backoffice", "attivo": "1"})
        with self.app.app_context():
            self.assertEqual(db.session.get(Utente, aid).ruolo, "admin")
        # mansione non compresa nel pacchetto: non si sceglie
        self.c.post("/piattaforma/1/mansione/venditore", data={"nome": "", "max": ""})
        self.c.post("/piattaforma/1/utente/nuovo", data={"nome": "Altro", "email": "altro@t.it", "ruolo": "venditore"})
        with self.app.app_context():
            self.assertIsNone(Utente.query.filter_by(email="altro@t.it").execution_options(tutte_le_organizzazioni=True).first())
        pag = self.c.get("/piattaforma/cliente/1?scheda=utenze").get_data(as_text=True)
        self.assertIn("Aggiungi account", pag)
        self.assertNotIn('name="ruolo" value="venditore"', pag)

    def test_autorizzazioni_per_mansione(self):
        self.entra("autista")
        self.assertEqual(self.c.get("/veicolo/999/modifica").status_code, 403)  # consegne: di base no
        self.entra("console")
        pag = self.c.get("/piattaforma/cliente/1?scheda=funzioni&mansione=consegne").get_data(as_text=True)
        self.assertIn("Modificare i dati dell&#39;auto", pag)
        self.assertIn("In tutti i pacchetti", pag)
        r = self.c.post("/piattaforma/1/mansione/consegne/voce", data={"tipo": "autorizzazione", "chiave": "modificare_auto",
                                                                       "attiva": "1"}, headers={"X-Richiesta": "fetch"})
        self.assertTrue(r.get_json()["cambiato"])
        self.entra("autista")
        self.assertEqual(self.c.get("/veicolo/999/modifica").status_code, 404)  # ora può: l'auto non c'è
        # tolta al backoffice
        self.entra("console")
        self.c.post("/piattaforma/1/mansione/backoffice/voce", data={"tipo": "autorizzazione", "chiave": "modificare_auto", "attiva": "0"})
        # una funzione spenta solo per una mansione, e nome e massimo non cancellano le autorizzazioni
        self.c.post("/piattaforma/1/mansione/consegne/voce", data={"tipo": "funzione", "chiave": "danni", "attiva": "0"})
        self.c.post("/piattaforma/1/mansione/consegne", data={"nome": "Piazzalista", "max": "5", "compresa": "1"})
        with self.app.app_context():
            from getvingo import funzioni
            o = db.session.get(Organizzazione, 1)
            self.assertTrue(funzioni.permessi(o, "consegne")["modificare_auto"])
            self.assertFalse(funzioni.permessi(o, "backoffice")["modificare_auto"])
            m = funzioni.mansioni(o)["consegne"]
            self.assertEqual((m["nome"], m["max"], m["spente"]), ("Piazzalista", 5, ["danni"]))
        self.entra("ufficio")
        self.assertEqual(self.c.get("/veicolo/999/modifica").status_code, 403)
        self.assertEqual(self.c.get("/danni").status_code, 200)
        self.entra("autista")
        self.assertEqual(self.c.get("/danni").status_code, 403)
        # le altre concessionarie non cambiano
        with self.app.app_context():
            o2 = db.session.get(Organizzazione, self.org2)
            self.assertFalse(funzioni.permessi(o2, "consegne")["modificare_auto"])
        self.entra("console")
        for ruolo in ("", "admin", "backoffice", "venditore", "fornitore"):
            self.assertEqual(self.c.get(f"/piattaforma/cliente/1?scheda=funzioni&mansione={ruolo}").status_code, 200, ruolo)

    def test_tipologie_rinomina_togli_aggiungi(self):
        # 12/12/2026: rinominare cambia solo il nome per il dealer; per Getvingo resta la stessa mansione
        self.c.post("/piattaforma/1/tipologia/consegne", data={"azione": "rinomina", "nome": "Piazzalista"})
        pag = self.c.get("/piattaforma/cliente/1?scheda=utenze").get_data(as_text=True)
        self.assertIn("Piazzalista", pag)
        self.assertNotIn("Per Getvingo", pag)  # 13/12/2026 sera: i ruoli non sono più "sottocategorie"
        with self.app.app_context():
            self.assertEqual(Utente.query.filter_by(email="autista@t.it").execution_options(
                tutte_le_organizzazioni=True).one().ruolo, "consegne")
        # con account attivi non si toglie
        self.c.post("/piattaforma/1/tipologia/consegne", data={"azione": "togli"})
        with self.app.app_context():
            from getvingo import funzioni
            self.assertIsNone(funzioni.ruoli_attivi(db.session.get(Organizzazione, 1)))
        # senza account sì, e si rimette
        self.c.post("/piattaforma/1/tipologia/venditore", data={"azione": "togli"})
        with self.app.app_context():
            self.assertNotIn("venditore", funzioni.ruoli_attivi(db.session.get(Organizzazione, 1)))
        self.assertIn("Rimetti un ruolo", self.c.get("/piattaforma/cliente/1?scheda=utenze").get_data(as_text=True))
        self.c.post("/piattaforma/1/tipologia/venditore", data={"azione": "aggiungi"})
        with self.app.app_context():
            self.assertIsNone(funzioni.ruoli_attivi(db.session.get(Organizzazione, 1)))
        # pagina unica dell'account: dati, accesso e cosa può fare la sua tipologia
        with self.app.app_context():
            uid = Utente.query.filter_by(email="autista@t.it").execution_options(tutte_le_organizzazioni=True).one().id
        pag = self.c.get(f"/piattaforma/1/utente/{uid}").get_data(as_text=True)
        # 16/12/2026: gli interruttori della pagina valgono solo per questo account
        for testo in ("Dati dell'account", "Accesso", "Cosa può fare Autista", "tipologia Piazzalista", "In tutti i pacchetti"):
            self.assertIn(testo, pag)

    def test_nuovo_account_con_piu_campi_rete_e_schede(self):
        # 12/12/2026 sera: un solo "Aggiungi account" con nome, cognome, trasporto, messaggio e solo link
        # (12/12/2026 notte: niente più telefono, al suo posto la mansione)
        r = self.c.post("/piattaforma/1/utente/nuovo", data={"nome": "Marco", "cognome": "Bianchi", "email": "marco@t.it",
                                                             "qualifica": "Autista", "ruolo": "consegne",
                                                             "mezzo": "Bisarca", "invio": "link", "messaggio": "Ciao"})
        self.assertIn("/imposta-password/", r.get_data(as_text=True))  # il link da copiare
        with self.app.app_context():
            u = Utente.query.filter_by(email="marco@t.it").execution_options(tutte_le_organizzazioni=True).one()
            self.assertEqual((u.nome, u.qualifica, u.mezzo, u.ruolo), ("Marco Bianchi", "Autista", "Bisarca", "consegne"))
        self.c.post("/piattaforma/1/utente/nuovo", data={"nome": "X", "email": "x@t.it", "ruolo": "nessuna"})
        with self.app.app_context():
            self.assertIsNone(Utente.query.filter_by(email="x@t.it").execution_options(tutte_le_organizzazioni=True).first())
        pag = self.c.get("/piattaforma/cliente/1?scheda=utenze").get_data(as_text=True)
        self.assertEqual(pag.count("Aggiungi account</button>"), 1)
        # schede in ordine di uso e nomi corti
        self.assertLess(pag.index(">Account</a>"), pag.index(">Funzioni</a>"))
        self.assertNotIn("Prezzo e fatture</a>", pag)
        # rete: partner sulla mappa, niente altri luoghi
        rete = self.c.get("/piattaforma/cliente/1?scheda=rete").get_data(as_text=True)
        self.assertNotIn("Altri luoghi", rete)
        self.assertIn("Partner lavorazioni · ", rete)
        with self.app.app_context():
            from getvingo import console
            punti = console.rete(db.session.get(Organizzazione, 1))["punti"]
            self.assertTrue(any(p["tipo"] == "partner" for p in punti))


class TestTipologieInPiuEAccount(Base):
    """12/12/2026 notte: tipologie di account in più per ogni dealer (con le loro autorizzazioni, per Getvingo come la
    base), dipendenti e partner creati per strade distinte, mansione e sede di lavoro al posto del telefono, barra
    laterale da computer riducibile."""
    def setUp(self):
        super().setUp()
        self.app.config.update(POSTA_ATTIVA=False, GESTORI="console@getvingo.com,admin@t.it")
        with self.app.app_context():
            from getvingo import console
            piatt = console.piattaforma_org()
            g.org_id = piatt.id
            u = Utente(org_id=piatt.id, nome="Getvingo", email="console@getvingo.com", ruolo="admin")
            u.imposta_password("pw")
            db.session.add(u)
            db.session.commit()
        self.c.post("/logout")
        self.c.post("/login", data={"email": "console@getvingo.com", "password": "pw"})

    def _utente(self, email):
        return Utente.query.filter_by(email=email).execution_options(tutte_le_organizzazioni=True).one()

    def test_tipologia_in_piu_con_autorizzazioni_sue(self):
        from getvingo import funzioni
        r = self.c.post("/piattaforma/1/tipologia-nuova", data={"nome": "Lavaggio", "base": "preparatore"})
        self.assertEqual(r.status_code, 302)
        with self.app.app_context():
            o = db.session.get(Organizzazione, 1)
            m = funzioni.mansioni(o)["t1"]
            self.assertEqual((m["nome"], m["base"], m["extra"]), ("Lavaggio", "preparatore", True))
            sede_a = Sede.query.filter_by(nome="Sede A").execution_options(tutte_le_organizzazioni=True).one().id
        # stesso nome: rifiutata
        self.c.post("/piattaforma/1/tipologia-nuova", data={"nome": "lavaggio", "base": "consegne"})
        with self.app.app_context():
            self.assertNotIn("t2", funzioni.mansioni(db.session.get(Organizzazione, 1)))
        # account dipendente con la tipologia in più, mansione e sede di lavoro
        self.c.post("/piattaforma/1/utente/nuovo", data={"tipo_account": "dipendente", "nome": "Gino", "cognome": "Lava",
                                                         "email": "gino@t.it", "ruolo": "t1", "qualifica": "Addetto al lavaggio",
                                                         "sede_lavoro_id": str(sede_a)})
        with self.app.app_context():
            u = self._utente("gino@t.it")
            self.assertEqual((u.ruolo, u.tipologia, u.tipo, u.qualifica, u.sede_lavoro_id),
                             ("preparatore", "t1", "t1", "Addetto al lavaggio", sede_a))
        # autorizzazioni e funzioni della tipologia in più, separate da quelle del Preparatore
        self.c.post("/piattaforma/1/mansione/t1/voce", data={"tipo": "autorizzazione", "chiave": "orario_preparazione", "attiva": "0"})
        self.c.post("/piattaforma/1/mansione/t1/voce", data={"tipo": "funzione", "chiave": "danni", "attiva": "0"})
        with self.app.app_context():
            o = db.session.get(Organizzazione, 1)
            self.assertFalse(funzioni.permessi(o, "t1")["orario_preparazione"])
            self.assertTrue(funzioni.permessi(o, "preparatore")["orario_preparazione"])
            self.assertEqual(funzioni.mansioni(o)["t1"]["spente"], ["danni"])
            self.assertEqual(funzioni.mansioni(o)["preparatore"]["spente"], [])
            u = self._utente("gino@t.it")
            self.assertFalse(u.puo("orario_preparazione"))
            self.assertEqual(funzioni.posti_mansione(o, "t1")[0], 1)
            self.assertEqual(funzioni.posti_mansione(o, "preparatore")[0], 0)
            uid = u.id
        pag = self.c.get("/piattaforma/cliente/1?scheda=utenze").get_data(as_text=True)
        for testo in ("Dipendenti di", "cs-account-gruppo\">Partner lavorazioni", "Lavaggio", "Addetto al lavaggio",
                      "Nuovo ruolo solo per", 'name="tipo_account"', 'name="qualifica"', 'name="sede_lavoro_id"'):
            self.assertIn(testo, pag)
        self.assertNotIn('name="telefono"', pag)
        self.assertIn("Lavaggio", self.c.get("/piattaforma/cliente/1?scheda=funzioni&mansione=t1").get_data(as_text=True))
        self.assertIn("Lavaggio", self.c.get("/piattaforma/1/autorizzazioni.csv").get_data(as_text=True))
        # con un account attivo non si toglie; passato al Preparatore sì
        self.c.post("/piattaforma/1/tipologia/t1", data={"azione": "togli"})
        with self.app.app_context():
            self.assertIn("t1", funzioni.mansioni(db.session.get(Organizzazione, 1)))
        self.c.post(f"/piattaforma/1/utente/{uid}", data={"nome": "Gino Lava", "email": "gino@t.it", "ruolo": "preparatore",
                                                          "attivo": "1", "qualifica": "Addetto al lavaggio"})
        with self.app.app_context():
            u = self._utente("gino@t.it")
            self.assertEqual((u.ruolo, u.tipologia), ("preparatore", ""))
        self.c.post("/piattaforma/1/tipologia/t1", data={"azione": "togli"})
        with self.app.app_context():
            self.assertNotIn("t1", funzioni.mansioni(db.session.get(Organizzazione, 1)))

    def test_partner_per_strada_sua(self):
        with self.app.app_context():
            carr = Sede.query.filter_by(nome="Carrozzeria B").execution_options(tutte_le_organizzazioni=True).one().id
        self.c.post("/piattaforma/1/utente/nuovo", data={"tipo_account": "partner", "sede_id": str(carr), "nome": "Pia",
                                                         "email": "pia@t.it", "qualifica": "Carrozziere", "ruolo_partner": "fornitore"})
        with self.app.app_context():
            u = self._utente("pia@t.it")
            self.assertEqual((u.ruolo, u.sede_id, u.qualifica, u.sede_lavoro_id), ("fornitore", carr, "Carrozziere", None))
        # senza partner scelto non nasce
        self.c.post("/piattaforma/1/utente/nuovo", data={"tipo_account": "partner", "nome": "Nessuno", "email": "no@t.it"})
        with self.app.app_context():
            self.assertIsNone(Utente.query.filter_by(email="no@t.it").execution_options(tutte_le_organizzazioni=True).first())

    def test_tipologia_in_piu_nella_gestione_del_dealer(self):
        from getvingo import funzioni
        self.c.post("/piattaforma/1/tipologia-nuova", data={"nome": "Elettronica", "base": "preparatore"})
        self.c.post("/logout")
        self.c.post("/login", data={"email": "admin@t.it", "password": "pw"})
        self.c.post("/piattaforma/1/entra")
        pag = self.c.get("/admin/aziende").get_data(as_text=True)
        with self.app.app_context():
            uid = self._utente("ufficio@t.it").id
        self.assertIn("Elettronica", self.c.get(f"/admin/utenti/{uid}").get_data(as_text=True))
        with self.app.app_context():
            chiave = next(k for k, v in funzioni.mansioni(db.session.get(Organizzazione, 1)).items() if v["nome"] == "Elettronica")
        self.c.post(f"/admin/utenti/{uid}", data={"nome": "Ufficio", "email": "ufficio@t.it", "ruolo": chiave, "attivo": "1"})
        with self.app.app_context():
            u = self._utente("ufficio@t.it")
            self.assertEqual((u.ruolo, u.tipologia), ("preparatore", chiave))
        self.assertIn("Elettronica", self.c.get("/admin/aziende/concessionaria").get_data(as_text=True))

    def test_barra_laterale_riducibile_da_computer(self):
        pag = self.c.get("/piattaforma/").get_data(as_text=True)
        self.assertIn("data-riduci-barra", pag)
        self.assertIn("getvingo-barra", pag)


class TestTipologieDiGetvingoESpostaAccount(TestTipologieInPiuEAccount):
    """12/12/2026: tipologie di account create dalla console per tutti i dealer (accese dealer per dealer) e account
    spostati da un gruppo all'altro (dipendente ↔ partner lavorazioni)."""
    def test_tipologia_di_getvingo_si_accende_per_il_dealer(self):
        from getvingo import funzioni
        self.assertEqual(self.c.get("/piattaforma/tipologie").status_code, 200)
        self.c.post("/piattaforma/tipologie", data={"nome": "Lavaggio esterno", "base": "preparatore"})
        with self.app.app_context():
            self.assertEqual(list(funzioni.tipologie_globali()), ["g1"])
            self.assertNotIn("g1", funzioni.mansioni(db.session.get(Organizzazione, 1)))
        self.assertIn("Lavaggio esterno", self.c.get("/piattaforma/cliente/1?scheda=utenze").get_data(as_text=True))
        self.c.post("/piattaforma/1/tipologia-globale", data={"chiave": "g1"})
        with self.app.app_context():
            m = funzioni.mansioni(db.session.get(Organizzazione, 1))
            self.assertEqual((m["g1"]["nome"], m["g1"]["base"]), ("Lavaggio esterno", "preparatore"))
        # tolta dall'elenco, il dealer che l'ha accesa la tiene
        self.c.post("/piattaforma/tipologie", data={"azione": "togli", "chiave": "g1"})
        with self.app.app_context():
            self.assertEqual(funzioni.tipologie_globali(), {})
            self.assertIn("g1", funzioni.mansioni(db.session.get(Organizzazione, 1)))

    def test_sposta_account_tra_dipendenti_e_partner(self):
        with self.app.app_context():
            uid, carr = self._utente("ufficio@t.it").id, Sede.query.filter_by(nome="Carrozzeria B").execution_options(
                tutte_le_organizzazioni=True).one().id
            aid = self._utente("admin@t.it").id
        self.assertIn("Sposta in un altro gruppo", self.c.get(f"/piattaforma/1/utente/{uid}").get_data(as_text=True))
        self.c.post(f"/piattaforma/1/utente/{uid}", data={"azione": "sposta", "gruppo": f"p{carr}", "tipologia": "fornitore"})
        with self.app.app_context():
            u = self._utente("ufficio@t.it")
            self.assertEqual((u.ruolo, u.sede_id), ("fornitore", carr))
        self.c.post(f"/piattaforma/1/utente/{uid}", data={"azione": "sposta", "gruppo": "dealer", "tipologia": "backoffice"})
        with self.app.app_context():
            u = self._utente("ufficio@t.it")
            self.assertEqual((u.ruolo, u.sede_id), ("backoffice", None))
        # l'unico amministratore non si sposta
        self.c.post(f"/piattaforma/1/utente/{aid}", data={"azione": "sposta", "gruppo": f"p{carr}", "tipologia": "fornitore"})
        with self.app.app_context():
            self.assertEqual(self._utente("admin@t.it").ruolo, "admin")


class TestRitiroPartnerSedeSecondaria(Base):
    """15/12/2026, segnalazione dell'utente: i partner non riuscivano a prendere in carico i DDT predisposti per loro.
    Causa: con una sede secondaria del partner, "Assegna il ritiro a" guardava solo la sede principale dell'account
    (servizi.assegnabili e il filtro della pagina), quindi il ritiro non si poteva affidare a loro."""
    def setUp(self):
        super().setUp()
        with self.app.app_context():
            carr = Sede.query.filter_by(nome="Carrozzeria B").one()
            db.session.add(Sede(nome="Carrozzeria B - Treviso", tipo="carrozzeria", lat=45.2, lon=12.2, sede_rif_id=carr.id))
            db.session.commit()

    def test_ritiro_verso_la_sede_secondaria_assegnato_al_partner(self):
        vid = self.abbina()
        carr = self._id(Utente, email="carr@t.it")
        pagina = self.c.get(f"/veicolo/{vid}/predisponi").get_data(as_text=True)
        secondaria = self._id(Sede, nome="Carrozzeria B - Treviso")
        self.assertRegex(pagina, rf'data-sedi="[^"]*\b{secondaria}\b')
        self.c.post(f"/veicolo/{vid}/partenza", data=self.dati("Carrozzeria B - Treviso", azione="predisponi",
                                                               assegnato_id=str(carr)))
        d = self.ddt()
        with self.app.app_context():
            self.assertEqual((self.mov(d).stato, self.mov(d).assegnato_a_id), ("predisposto", carr))
        self.entra("carr")
        self.assertIn("Golf", self.c.get("/").get_data(as_text=True))
        self.assertIn("Il ritiro è tuo", self.c.post("/t/ABCD2345", data=POS, follow_redirects=True).get_data(as_text=True))
        self.presa(d, {"conducente": "Carr", "firma": FIRMA, "mezzo": "Su strada (guidata)"})
        with self.app.app_context():
            self.assertEqual(self.mov(d).stato, "aperto")

    def test_rientro_dalla_sede_secondaria_preparato_dal_partner_per_se(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B - Treviso")
        d1 = self.ddt()
        self.entra("carr")
        self.arrivo(d1)
        with self.app.app_context():
            self.assertEqual(db.session.get(Veicolo, vid).sede.nome, "Carrozzeria B - Treviso")
        carr = self._id(Utente, email="carr@t.it")
        with self.app.app_context():
            mid = self.mov(d1).id
            sec = Sede.query.filter_by(nome="Carrozzeria B - Treviso").one()
            dove = {"lat": str(sec.lat), "lon": str(sec.lon)}
        self.c.post(f"/movimento/{mid}/lavorazione-completata", data=dove)
        self.c.post(f"/movimento/{mid}/rientro", data={"chi_riporta": str(carr)})
        with self.app.app_context():
            r = db.session.get(Veicolo, vid).movimento_predisposto
            self.assertIsNotNone(r)
            self.assertEqual(r.assegnato_a_id, carr)
            rid = r.ddt_id
        self.presa(rid, {"conducente": "Carr", "firma": FIRMA, "mezzo": "Su strada (guidata)"})
        with self.app.app_context():
            self.assertEqual(db.session.get(Ddt, rid).movimento.stato, "aperto")


class TestPercorsoDelDealer(TestConsoleGetvingo):
    """15/12/2026, richiesta dell'utente: percorso lineare Conosci → Mostra → Proponi → Firma → Avvio → Prova → Attivo,
    una sola lista d'avvio, prova che parte a avvio finito, "Attiva il dealer" che avvia la fatturazione."""

    def test_dalla_trattativa_al_dealer_attivo(self):
        from getvingo import console, vendite
        from getvingo.models import Pagamento, Piano, Prospect
        with self.app.app_context():
            vendite.crea_pacchetti()
            p = Prospect(nome="Autosalone Percorso", fase="da_contattare", provincia="TV")
            db.session.add(p)
            db.session.commit()
            pid, start = p.id, Piano.query.filter_by(nome="Start").one().id
        # 4 passi nella trattativa, coi nomi vecchi che portano ai nuovi
        # 16/12/2026: i 4 passi stanno su una pagina sola, aperto quello scelto
        for fase, testo in (("qualifica", "Salva e passa alla demo"), ("demo", "Crea la demo"), ("proposta", "Il pacchetto da proporre"),
                            ("valore", "Il pacchetto da proporre"), ("statistiche", "Analisi completa"), ("onboarding", "Crea il dealer e invita")):
            pag = self.c.get(f"/piattaforma/vendite/{pid}?fase={fase}").get_data(as_text=True)
            self.assertIn(testo, pag, fase)
            self.assertIn("cs-passo", pag)
        self.c.post(f"/piattaforma/vendite/{pid}", data={"azione": "proposta", "piano_id": start})
        r = self.c.post(f"/piattaforma/vendite/{pid}/cliente", data={"nome": "Mario Percorso", "email": "mario@percorso.it",
                                                                     "piano_id": start, "prova_giorni": "30"})
        self.assertEqual(r.status_code, 200)
        with self.app.app_context():
            p = db.session.get(Prospect, pid)
            org = db.session.get(Organizzazione, p.cliente_id)
            oid = org.id
            self.assertEqual((p.fase, org.piano, org.prova_giorni, org.prova_fino, org.attivato_at), ("vinta", "Start", 30, None, None))
        pag = self.c.get(f"/piattaforma/cliente/{oid}").get_data(as_text=True)
        for testo in ("Avvio al ", "Formazione fatta", "Rimanda l'invito", "lo fa Getvingo", "Segna fatta"):
            self.assertIn(testo, pag)
        # tutti i passi fatti: la prova parte da sola (l'avvio è simulato completo)
        originale = console.avvio
        console.avvio = lambda ids=None: {o: {k: True for k, *_ in console.PASSI_AVVIO} for o in (ids or [oid])}
        self.addCleanup(setattr, console, "avvio", originale)
        pag = self.c.get(f"/piattaforma/cliente/{oid}").get_data(as_text=True)
        self.assertIn("In prova fino al", pag)
        with self.app.app_context():
            org = db.session.get(Organizzazione, oid)
            self.assertEqual(org.prova_fino, adesso().date() + timedelta(days=30))
        # attivazione: servono i dati per fatturare
        r = self.c.post(f"/piattaforma/cliente/{oid}/attiva", follow_redirects=True)
        self.assertIn("Per attivarlo mancano", r.get_data(as_text=True))
        with self.app.app_context():
            org = db.session.get(Organizzazione, oid)
            org.fatt_sdi, org.fatt_email, org.fatt_metodo = "ABC1234", "amm@percorso.it", "Bonifico"
            az = console._tutte(Azienda.query.filter_by(org_id=oid)).first()
            az.piva, az.codice_fiscale, az.indirizzo, az.comune, az.cap = "01234567890", "01234567890", "Via Roma 1", "Treviso", "31100"
            db.session.commit()
        r = self.c.post(f"/piattaforma/cliente/{oid}/attiva", follow_redirects=True)
        self.assertIn("è attivo", r.get_data(as_text=True))
        with self.app.app_context():
            org = db.session.get(Organizzazione, oid)
            self.assertIsNotNone(org.attivato_at)
            self.assertEqual(console.fase_dealer(org, 0), "attivi")
            rata = Pagamento.query.filter_by(cliente_id=oid, descrizione="Attivazione").one()
            self.assertEqual(rata.importo_cent, 49900)
        self.assertIn("Attivo dal", self.c.get(f"/piattaforma/cliente/{oid}").get_data(as_text=True))

    def test_formazione_e_nuovo_dealer_diretto(self):
        from getvingo.models import Prospect
        r = self.c.post("/piattaforma/nuova", data={"ragione_sociale": "Diretto S.r.l.", "nome": "Ugo", "email": "ugo@diretto.it",
                                                    "prova_giorni": "15", **INDIRIZZO, **FISCALI})
        self.assertIn("Invito per Ugo", r.get_data(as_text=True))
        with self.app.app_context():
            org = Organizzazione.query.filter_by(nome="Diretto S.r.l.").one()
            oid = org.id
            self.assertEqual((org.prova_giorni, org.prova_fino), (15, None))
            self.assertEqual(Prospect.query.filter_by(cliente_id=oid).one().fase, "vinta")
        self.c.post(f"/piattaforma/cliente/{oid}/formazione")
        pag = self.c.get(f"/piattaforma/cliente/{oid}").get_data(as_text=True)
        self.assertIn("Segna da fare", pag)

    def test_dealer_gia_attivi_restano_attivi(self):
        """Migrazione: chi col vecchio avvio era già Attivo non torna indietro."""
        from getvingo import console
        with self.app.app_context():
            org = db.session.get(Organizzazione, self.org2)
            vecchi = ("azienda", "sedi", "utenti", "vettore", "adesivi", "auto", "ddt", "arrivo")
            originale = console.avvio
            console.avvio = lambda ids=None: {self.org2: {k: True for k in vecchi}}
            try:
                g.org_id = None
                import json as _json
                og, dati = console.impostazioni()
                dati.pop("percorso_v1", None)  # già fatta all'avvio del test, coi dealer ancora da avviare
                og.impostazioni = _json.dumps(dati)
                console.migra_percorso()
            finally:
                console.avvio = originale
            self.assertIsNotNone(org.attivato_at)
            self.assertTrue(console.dati_dealer(org).get("formazione_il"))


class TestConsoleRipensata(TestConsoleGetvingo):
    """16/12/2026, richieste dell'utente: funzioni per singolo account, prezzo che si modifica e si cancella, salute
    spiegata, riepilogo con più dati, bacheca dei nuovi clienti, trattativa su una pagina, + Nuovo legato alla pagina."""

    def test_funzioni_per_singolo_account(self):
        from getvingo import funzioni
        with self.app.app_context():
            uid = Utente.query.filter_by(email="autista@t.it").execution_options(tutte_le_organizzazioni=True).one().id
            altro = Utente(org_id=1, nome="Secondo Autista", email="autista2@t.it", ruolo="consegne")
            altro.imposta_password("pw")
            db.session.add(altro)
            db.session.commit()
            aid = altro.id
        r = self.c.post(f"/piattaforma/1/utente/{uid}/voce", data={"tipo": "funzione", "chiave": "danni", "attiva": "0"},
                        headers={"X-Richiesta": "fetch"})
        self.assertEqual(r.get_json(), {"ok": True, "cambiato": True})
        self.c.post(f"/piattaforma/1/utente/{uid}/voce", data={"tipo": "autorizzazione", "chiave": "note_interne", "attiva": "1"})
        with self.app.app_context():
            org = db.session.get(Organizzazione, 1)
            g.org_id = 1
            u, a = db.session.get(Utente, uid), db.session.get(Utente, aid)
            self.assertEqual(funzioni.su_misura(org, uid), {"funzioni": {"danni": False}, "permessi": {"note_interne": True}})
            self.assertTrue(funzioni.puo(u, "note_interne"))
            self.assertFalse(funzioni.puo(a, "note_interne"))  # il collega con la stessa tipologia non cambia
            g.utente = u
            g.pop("_funzioni", None)
            self.assertFalse(funzioni.accesa("danni"))
            g.utente = a
            g.pop("_funzioni", None)
            self.assertTrue(funzioni.accesa("danni"))
        pag = self.c.get(f"/piattaforma/1/utente/{uid}").get_data(as_text=True)
        self.assertIn("su-misura", pag)
        self.assertIn("Come tutti i", pag)
        self.c.post(f"/piattaforma/1/utente/{uid}/voce", data={"azione": "ripristina"})
        with self.app.app_context():
            self.assertEqual(funzioni.su_misura(db.session.get(Organizzazione, 1), uid), {})

    def test_prezzo_si_cancella_e_pacchetto_solo_in_prezzo(self):
        from getvingo import vendite
        from getvingo.models import Piano
        with self.app.app_context():
            vendite.crea_pacchetti()
            db.session.commit()
            pro = Piano.query.filter_by(nome="Pro").one().id
        self.c.post("/piattaforma/1/prezzo", data={"azione": "piano", "piano_id": pro})
        pag = self.c.get("/piattaforma/cliente/1?scheda=prezzo").get_data(as_text=True)
        for testo in ("Prezzo di Test S.r.l.", "Cancella il prezzo", "Modifica il prezzo", "Cambia pacchetto"):
            self.assertIn(testo, pag)
        self.assertNotIn('id="pacchetto"', self.c.get("/piattaforma/cliente/1?scheda=account").get_data(as_text=True))
        self.c.post("/piattaforma/1/prezzo", data={"azione": "cancella"})
        with self.app.app_context():
            o = db.session.get(Organizzazione, 1)
            self.assertEqual((o.piano, o.per_auto_cent, o.per_nfc_cent, o.attivazione_cent, o.auto_minime), (None, None, None, None, None))
        self.assertIn("Nessun prezzo", self.c.get("/piattaforma/cliente/1?scheda=prezzo").get_data(as_text=True))

    def test_riepilogo_con_salute_spiegata(self):
        pag = self.c.get("/piattaforma/cliente/1").get_data(as_text=True)
        for testo in ("Parte da 100", "Accessi ·", "Pagamenti ·", "−40 se nessuno entra", "Funzioni usate", "Prossima rata",
                      "Canone al mese", "Contratto", "Sedi e piazzali"):
            self.assertIn(testo, pag)

    def test_bacheca_e_trattativa_su_una_pagina(self):
        from getvingo.models import Prospect
        with self.app.app_context():
            for nome, fase in (("Auto Uno", "da_contattare"), ("Auto Due", "contattata"), ("Auto Tre", "offerta")):
                db.session.add(Prospect(nome=nome, fase=fase, marchi="Fiat" if fase == "contattata" else ""))
            db.session.commit()
            due = Prospect.query.filter_by(nome="Auto Due").one().id
        pag = self.c.get("/piattaforma/nuovi-clienti").get_data(as_text=True)
        for testo in ("cs-bacheca", "Segna sentito", "Prepara la demo", "Ha firmato", "Segui l", "Nuovo contatto"):
            self.assertIn(testo, pag)
        self.assertIn('data-apri-subito', self.c.get("/piattaforma/nuovi-clienti?nuovo=1").get_data(as_text=True))
        # la trattativa apre da sola il passo da fare (qui la demo) e mostra tutti e 4
        pag = self.c.get(f"/piattaforma/vendite/{due}").get_data(as_text=True)
        self.assertIn('id="passo-demo" open', pag)
        for k in ("qualifica", "proposta", "firma"):
            self.assertIn(f'id="passo-{k}"', pag)
        # + Nuovo nella pagina di un dealer: le azioni per quel dealer
        pag = self.c.get("/piattaforma/cliente/1").get_data(as_text=True)
        self.assertIn("Per Test S.r.l.", pag)
        self.assertIn("#nuovo-pagamento", pag)


class TestRichieste16DicembreSera(TestConsoleGetvingo):
    """16/12/2026: autorizzazioni dei partner (presa in carico e partenza…) anche per singolo account, Accendi/Spegni
    tutto, Dealer solo attivi (avvio e prova in Nuovi clienti)."""
    def _carr(self):
        from getvingo.models import Utente
        with self.app.app_context():
            return Utente.query.execution_options(tutte_le_organizzazioni=True).filter_by(email="carr@t.it").one().id

    def _puo(self, uid, azione):
        from getvingo.models import Utente
        with self.app.test_request_context():
            g.org_id = 1
            return db.session.get(Utente, uid).puo(azione)

    def test_partner_con_le_sue_autorizzazioni(self):
        uid = self._carr()
        pag = self.c.get(f"/piattaforma/1/utente/{uid}").get_data(as_text=True)
        for testo in ("Prendere in carico i DDT assegnati e partire", "Far partire un veicolo con un DDT nuovo",
                      "Confermare l&#39;arrivo dei veicoli", "Segnare i lavori finiti", "Accendi tutto", "Spegni tutto"):
            self.assertIn(testo, pag)
        self.assertTrue(self._puo(uid, "prendere_in_carico"))
        self.c.post(f"/piattaforma/1/utente/{uid}/voce", data={"tipo": "autorizzazione", "chiave": "prendere_in_carico", "attiva": "0"})
        self.assertFalse(self._puo(uid, "prendere_in_carico"))
        self.assertTrue(self._puo(uid, "ricevere"))
        self.c.post(f"/piattaforma/1/utente/{uid}/voce", data={"azione": "tutte_no"})
        self.assertFalse(self._puo(uid, "ricevere"))
        self.c.post(f"/piattaforma/1/utente/{uid}/voce", data={"azione": "tutte_si"})
        self.assertTrue(self._puo(uid, "prendere_in_carico"))
        self.assertFalse(self._puo(self._id(Utente, email="autista@t.it"), "prendere_in_carico"))  # solo per i partner

    def test_dealer_solo_attivi(self):
        r = self.c.get("/piattaforma/clienti?fase=onboarding")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/piattaforma/nuovi-clienti", r.headers["Location"])
        pag = self.c.get("/piattaforma/clienti?fase=attivi").get_data(as_text=True)
        self.assertNotIn(">Onboarding<", pag)


class TestNuovoDdtPartner(Base):
    """16/12/2026, richiesta dell'utente: anche il partner crea un DDT nuovo (pagina Nuovo DDT), senza toccare l'adesivo."""

    def _da_carrozzeria(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        d = self.ddt()
        self.entra("carr")
        self.arrivo(d)
        return vid

    def test_il_partner_sceglie_il_veicolo_e_crea_il_ddt(self):
        vid = self._da_carrozzeria()
        self.assertIn("Nuovo DDT", self.c.get("/ddt").get_data(as_text=True))
        pagina = self.c.get("/ddt/nuovo").get_data(as_text=True)
        self.assertIn(f"/veicolo/{vid}/sposta?da=nuovo", pagina)
        self.c.post("/profilo-guida", data={"mezzo": "Su strada (guidata)", "firma": FIRMA})
        self.assertIn("Dove la porti?", self.c.get(f"/veicolo/{vid}/sposta?da=nuovo").get_data(as_text=True))
        prima = self.ddt()
        r = self.c.post(f"/veicolo/{vid}/sposta", data={"a_sede_id": self._id(Sede, nome="Sede A"), "firma": FIRMA})
        self.assertIn("/ddt/", r.headers["Location"])
        d = self.ddt()
        self.assertNotEqual(d, prima)
        with self.app.app_context():
            self.assertEqual((self.mov(d).da_sede.nome, self.mov(d).a_sede.nome), ("Carrozzeria B", "Sede A"))

    def test_senza_autorizzazione_niente_nuovo_ddt(self):
        self._da_carrozzeria()
        with self.app.app_context():
            from getvingo import funzioni
            from getvingo.models import Organizzazione
            u = Utente.query.filter_by(email="carr@t.it").one()
            org = db.session.get(Organizzazione, u.org_id)
            g.utente = u
            funzioni.imposta_su_misura(org, u, "permesso", "emettere_ddt", False, "test")
            db.session.commit()
        self.assertNotIn("/ddt/nuovo", self.c.get("/ddt").get_data(as_text=True))
        self.assertEqual(self.c.get("/ddt/nuovo").status_code, 403)

    def test_il_personale_va_al_ddt_multiplo(self):
        self.entra("admin")
        self.assertIn("/ddt/multiplo", self.c.get("/ddt/nuovo").headers["Location"])

    def _verso_partner(self, acceso):
        with self.app.app_context():
            from getvingo import funzioni
            from getvingo.models import Organizzazione
            u = Utente.query.filter_by(email="carr@t.it").one()
            g.utente = u
            funzioni.imposta_su_misura(db.session.get(Organizzazione, u.org_id), u, "permesso",
                                       "ddt_verso_partner", acceso, "test")
            db.session.commit()

    def test_verso_un_altro_partner_solo_con_l_interruttore(self):
        """17/12/2026, richiesta dell'utente: DDT da un partner a un altro partner della rete, con un interruttore."""
        vid = self._da_carrozzeria()
        self.c.post("/profilo-guida", data={"mezzo": "Su strada (guidata)", "firma": FIRMA})
        officina = self._id(Sede, nome="Officina D")
        invio = {"a_sede_id": officina, "firma": FIRMA, "lavorazione": "Meccanica / tagliando",
                 "lavorazione_note": "Tagliando"}
        # spento di base: solo le sedi del dealer, niente altri partner, clienti o destinazioni nuove
        pagina = self.c.get(f"/veicolo/{vid}/sposta?da=nuovo").get_data(as_text=True)
        self.assertIn("Sede A", pagina)
        for altro in ("Officina D", "Cliente C", "nuova_destinazione"):
            self.assertNotIn(altro, pagina)
        self.assertIn("serve l'autorizzazione del dealer", pagina)
        prima = self.ddt()
        self.c.post(f"/veicolo/{vid}/sposta", data=invio)
        self.assertEqual(self.ddt(), prima)
        r = self.c.post(f"/veicolo/{vid}/sposta", data={"nuova_destinazione": "Carrozzeria Nuova", "tipo": "carrozzeria",
                                                         "firma": FIRMA})
        self.assertEqual(self.ddt(), prima)
        # acceso: l'altro partner c'è e il DDT parte; il cliente resta fuori
        self._verso_partner(True)
        pagina = self.c.get(f"/veicolo/{vid}/sposta?da=nuovo").get_data(as_text=True)
        self.assertIn("Officina D", pagina)
        self.assertNotIn("Cliente C", pagina)
        r = self.c.post(f"/veicolo/{vid}/sposta", data=invio)
        self.assertIn("/ddt/", r.headers["Location"])
        d = self.ddt()
        with self.app.app_context():
            self.assertEqual((self.mov(d).da_sede.nome, self.mov(d).a_sede.nome), ("Carrozzeria B", "Officina D"))

    def test_l_interruttore_c_e_nella_console_e_vale_per_i_dipendenti_no(self):
        with self.app.app_context():
            from getvingo import funzioni
            self.assertIn("ddt_verso_partner", [a[0] for a in funzioni.autorizzazioni_di("fornitore")])
            self.assertFalse(funzioni.permessi_di_base("fornitore")["ddt_verso_partner"])
            self.assertTrue(funzioni.permessi_di_base("fornitore")["emettere_ddt"])

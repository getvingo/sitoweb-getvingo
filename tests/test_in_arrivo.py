"""27/12/2026: veicoli assegnati e non ancora arrivati (in_arrivo.py, solo Beta) e usati senza "Consegna al cliente"."""
import io
from datetime import timedelta

from getvingo.models import Evento, Organizzazione, Sede, Utente, Veicolo, adesso, db

from tests.test_fatturati import xlsx
from tests.test_flusso import Base

VIN = "WVWZZZ1KZAW000123"


def _file(*righe):
    return xlsx([["Telaio", "Marca", "Modello", "Allestimento", "Colore esterno", "Carburante", "Status", "Sede",
                  "Data prevista arrivo"], *righe])


def riga(vin=VIN, stato="Assegnato", sede="Sede A", giorno="12/01/2027"):
    return [vin, "Volkswagen", "Golf", "Life", "Bianco", "Benzina", stato, sede, giorno]


class ConBeta(Base):
    def setUp(self):
        super().setUp()
        self.entra("ufficio")

    def beta(self, accesa=True):
        with self.app.app_context():
            o = db.session.get(Organizzazione, 1)
            o.demo_getvingo = o.prova = accesa
            db.session.commit()

    def importa(self, *righe):
        r = self.c.post("/stock/fatturati", data={"file_nuovi": (io.BytesIO(_file(*righe)), "nuovi.xlsx")},
                        content_type="multipart/form-data")
        testo = r.get_data(as_text=True)
        self.assertIn('name="codice" value="', testo)
        codice = testo.split('name="codice" value="')[1].split('"')[0]
        r = self.c.post("/stock/fatturati", data={"azione": "conferma", "codice": codice})
        self.assertEqual(r.status_code, 200)

    def leggi(self, vin=VIN):
        with self.app.app_context():
            v = Veicolo.query.filter_by(vin=vin).execution_options(tutte_le_organizzazioni=True).one()
            return v.id, v.attesa, v.sede_id, v.arrivo_previsto_il, bool(v.arrivo_da_verificare)


class TestInArrivo(ConBeta):
    def test_solo_nella_beta(self):
        self.assertEqual(self.c.get("/in-arrivo").status_code, 404)
        self.assertNotIn("In arrivo", self.c.get("/stock").get_data(as_text=True))
        self.importa(riga())
        self.assertEqual(self.leggi()[1], "")  # un dealer normale: come prima, entra in stock

    def test_assegnato_in_lista_con_sede_e_giorno(self):
        self.beta()
        self.importa(riga())
        vid, attesa, sede, giorno, _ = self.leggi()
        self.assertEqual((attesa, sede, str(giorno)), ("arrivo", self._id(Sede, nome="Sede A"), "2027-01-12"))
        self.assertIn("12/01/2027", self.c.get("/in-arrivo").get_data(as_text=True))
        stock = self.c.get("/stock").get_data(as_text=True)
        self.assertIn('href="/in-arrivo"', stock)
        self.assertNotIn(f"/veicolo/{vid}", stock)
        scheda = self.c.get(f"/veicolo/{vid}").get_data(as_text=True)
        self.assertIn("Non ancora arrivato", scheda)
        for assente in ("Metti in preparazione", "Predisponi DDT", "Segnala danno", "Consegna al cliente"):
            self.assertNotIn(assente, scheda)

    def test_il_venditore_vede_la_lista_ma_non_la_modifica(self):
        self.beta()
        self.importa(riga())
        vid = self.leggi()[0]
        with self.app.app_context():
            u = Utente.query.filter_by(email="ufficio@t.it").first() or Utente.query.filter_by(ruolo="admin").first()
            u.ruolo = "venditore"
            db.session.commit()
        self.assertIn("Golf", self.c.get("/in-arrivo").get_data(as_text=True))
        self.assertNotIn("Segnala un danno", self.c.get(f"/veicolo/{vid}").get_data(as_text=True))
        self.assertEqual(self.c.post("/in-arrivo", data={"veicolo": [vid], "giorno": "2027-02-01"}).status_code, 403)

    def test_prima_dell_arrivo_niente_ddt_preparazione_danni(self):
        from getvingo import servizi
        self.beta()
        self.importa(riga())
        vid = self.leggi()[0]
        with self.app.test_request_context():
            from flask import g
            g.org_id = 1
            v, u = db.session.get(Veicolo, vid), Utente.query.filter_by(ruolo="admin").first()
            self.assertFalse(servizi.puo_emettere(v, u))
            self.assertFalse(servizi.puo_consegnare(v, u))
            self.assertIn("non è ancora arrivato", servizi.motivo_no_preparazione(v, u))
            with self.assertRaises(servizi.Vietato):
                servizi.segnala_danno(v, u, "Paraurti anteriore", "graffio", ["x.jpg"])

    def test_arriva_quando_qualcuno_lo_inquadra_ma_non_il_venditore(self):
        from getvingo import servizi
        self.beta()
        self.importa(riga())
        vid = self.leggi()[0]
        with self.app.test_request_context():
            from flask import g
            g.org_id = 1
            v = db.session.get(Veicolo, vid)
            sede = db.session.get(Sede, v.sede_id)
            u = Utente.query.filter_by(ruolo="admin").first()
            vero, u.ruolo = u.ruolo, "venditore"
            servizi.registra_evento(v, "tocco", u, sede.lat, sede.lon)
            self.assertEqual(v.attesa, "arrivo")
            u.ruolo = vero
            servizi.registra_evento(v, "tocco", u, sede.lat, sede.lon)
            self.assertEqual((v.attesa, v.sede_id), ("", sede.id))
            self.assertTrue(Evento.query.filter_by(veicolo_id=vid, tipo="tocco").count())

    def test_file_nuovo_aggiorna_e_segna_chi_manca(self):
        self.beta()
        self.importa(riga())
        self.importa(riga(giorno="20/01/2027"))
        self.assertEqual(str(self.leggi()[3]), "2027-01-20")
        self.importa(riga(vin="WVWZZZ1KZAW000999"))
        vid, attesa, _, _, manca = self.leggi()
        self.assertEqual((attesa, manca), ("arrivo", True))
        self.assertIn("Non più nel file", self.c.get("/in-arrivo").get_data(as_text=True))
        self.c.post("/in-arrivo", data={"resta": vid})
        self.assertFalse(self.leggi()[4])

    def test_backoffice_scrive_sede_e_giorno_e_il_ritardo_va_in_da_fare(self):
        self.beta()
        self.importa(riga(sede="", giorno=""))
        vid = self.leggi()[0]
        ieri = (adesso().date() - timedelta(days=1)).isoformat()
        self.c.post("/in-arrivo", data={"veicolo": [vid], "sede_id": self._id(Sede, nome="Sede A"), "giorno": ieri})
        self.assertEqual(str(self.leggi()[3]), ieri)
        self.assertIn("Doveva arrivare il", self.c.get("/?mie=0").get_data(as_text=True))
        self.assertEqual(self.c.get(f"/da-fare/{vid}").status_code, 200)

    def test_un_altro_dealer_non_si_tocca(self):
        self.beta()
        with self.app.app_context():
            o = Organizzazione(nome="Altro dealer")
            db.session.add(o)
            db.session.flush()
            v = Veicolo(vin="WVWZZZ1KZAW000777", marca="Seat", modello="Arona", attesa="arrivo", org_id=o.id)
            db.session.add(v)
            db.session.commit()
            altro = v.id
        self.assertNotIn("Arona", self.c.get("/in-arrivo").get_data(as_text=True))
        self.c.post("/in-arrivo", data={"veicolo": [altro], "giorno": "2027-01-05"})
        self.assertIsNone(self.leggi("WVWZZZ1KZAW000777")[3])


class TestUsatoSenzaConsegna(ConBeta):
    def crea(self, condizione):
        with self.app.app_context():
            v = Veicolo(vin=VIN, marca="Fiat", modello="Panda", versione="Easy", condizione=condizione, km=10, targa="GH123AB",
                        sede_id=Sede.query.filter_by(nome="Sede A").first().id, org_id=1)
            db.session.add(v)
            db.session.flush()
            from getvingo.models import Preparazione
            db.session.add(Preparazione(veicolo_id=v.id, org_id=1, creata_at=adesso(), completata_at=adesso()))
            db.session.commit()
            return v.id

    def test_usato_preparato_resta_disponibile(self):
        vid = self.crea("usato")
        scheda = self.c.get(f"/veicolo/{vid}").get_data(as_text=True)
        self.assertNotIn('id="consegna"', scheda)
        self.assertIn("Segna consegnato", scheda)
        with self.app.app_context():  # la sola sede indicata non basta; il giorno fissato con il cliente sì
            v = db.session.get(Veicolo, vid)
            v.consegna_sede_id = v.sede_id
            self.assertTrue(v.senza_consegna)
            v.consegna_prevista_at = adesso()
            self.assertFalse(v.senza_consegna)
            db.session.rollback()
        with self.app.app_context():
            v = db.session.get(Veicolo, vid)
            self.assertEqual((v.fase, v.da_consegnare), ("in_sede", False))
        with self.app.app_context():
            s = Sede.query.filter_by(nome="Sede A").first()
            posizione = {"lat": s.lat, "lon": s.lon}
        self.c.post(f"/veicolo/{vid}/consegna", data=posizione)
        with self.app.app_context():
            self.assertEqual(db.session.get(Veicolo, vid).stato, "consegnato")

    def test_nuovo_ha_ancora_la_consegna(self):
        scheda = self.c.get(f"/veicolo/{self.crea('nuovo')}").get_data(as_text=True)
        self.assertIn('id="consegna"', scheda)
        self.assertNotIn("Segna consegnato", scheda)

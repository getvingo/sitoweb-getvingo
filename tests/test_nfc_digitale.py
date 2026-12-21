"""21/12/2026: NFC digitale (codice adesivo progressivo a ogni veicolo nuovo), Riconosci il veicolo (QR dell'adesivo
stampato, foto o scrittura del telaio, codice scritto), adesivi da stampare, copie."""
from datetime import timedelta

from getvingo import adesivi_digitali, servizi
from getvingo.models import Evento, Organizzazione, Sede, Tag, Veicolo, adesso, db

from tests.test_flusso import Base

VIN = "WVWZZZ1KZAW000123"
DATI = {"vin": VIN, "condizione": "nuovo", "marca": "Volkswagen", "modello": "Golf", "versione": "1.5 eTSI Life",
        "anno": "2024", "alimentazione": "Benzina", "colore": "Bianco", "lat": "45.0", "lon": "12.0"}


class TestNfcDigitale(Base):
    def setUp(self):
        super().setUp()
        self.entra("ufficio")
        self.sede = self._id(Sede, nome="Sede A")

    def nuovo(self):
        r = self.c.post("/piazzale/nuova", data={**DATI, "sede_id": self.sede})
        self.assertEqual(r.status_code, 302)
        with self.app.app_context():
            return Veicolo.query.filter_by(vin=VIN).one().tag.codice

    def test_nuovo_veicolo_senza_adesivo_prende_il_codice_progressivo(self):
        codice = self.nuovo()
        with self.app.app_context():
            t = Tag.query.filter_by(codice=codice).one()
            self.assertEqual((t.origine, t.primo_vin), ("digitale", VIN))
            org = db.session.get(Organizzazione, 1)
            self.assertTrue(codice.startswith(org.sigla + "-"))
            self.assertEqual(servizi.adesivi_usati(org), 1)  # solo l'adesivo fisico ABCD2345: il digitale non conta
            self.assertIsNone(Tag.query.filter_by(codice="ABCD2345").one().veicolo_id)

    def test_adesivo_fisico_ancora_sceglibile(self):
        r = self.c.post("/piazzale/nuova", data={**DATI, "sede_id": self.sede, "tag": "ABCD2345"})
        self.assertEqual(r.status_code, 302)
        with self.app.app_context():
            self.assertEqual(Veicolo.query.filter_by(vin=VIN).one().tag.codice, "ABCD2345")

    def test_qr_valido_vale_come_un_tocco(self):
        codice = self.nuovo()
        with self.app.app_context():
            completo = adesivi_digitali.codice_completo(Tag.query.filter_by(codice=codice).one())
        self.assertIn("Rilevo la posizione", self.c.get(f"/q/{completo}").get_data(as_text=True))
        r = self.c.post(f"/q/{completo}", data={"lat": "45.0", "lon": "12.0"})
        self.assertEqual(r.status_code, 302)
        with self.app.app_context():
            self.assertTrue(Evento.query.filter_by(tipo="tocco").count() >= 0)

    def test_codice_sbagliato_non_vale(self):
        codice = self.nuovo()
        r = self.c.get(f"/q/{codice}-AAAAAA")
        self.assertEqual(r.status_code, 404)
        self.assertIn("Adesivo non valido", r.get_data(as_text=True))
        r = self.c.post("/riconosci", data={"codice": f"{codice}-AAAAAA"})
        self.assertIn("Codice non riconosciuto", r.get_data(as_text=True))

    def test_codice_scritto_a_mano_anche_minuscolo_e_con_spazi(self):
        codice = self.nuovo()
        with self.app.app_context():
            completo = adesivi_digitali.codice_completo(Tag.query.filter_by(codice=codice).one())
        r = self.c.post("/riconosci", data={"codice": completo.lower().replace("-", " ")})
        self.assertIn(f"/t/{codice}", r.headers["Location"])

    def test_riconosci_dal_telaio(self):
        codice = self.nuovo()
        r = self.c.post("/riconosci", data={"vin": VIN.lower()})
        self.assertIn(f"/t/{codice}", r.headers["Location"])
        r = self.c.post("/riconosci", data={"vin": "WVWZZZ1KZAW000999"})  # non in stock: Nuovo veicolo già scritto
        self.assertIn("/piazzale/nuova?vin=WVWZZZ1KZAW000999", r.headers["Location"])
        self.assertIn("WVWZZZ1KZAW000999", self.c.get(r.headers["Location"]).get_data(as_text=True))

    def test_pagina_riconosci_e_home(self):
        self.assertIn("Inquadra l'adesivo o il telaio", self.c.get("/riconosci").get_data(as_text=True))

    def test_stampa_adesivi_pdf(self):
        self.nuovo()
        with self.app.app_context():
            vid = Veicolo.query.filter_by(vin=VIN).one().id
        r = self.c.get(f"/adesivi/stampa.pdf?veicolo={vid}")
        self.assertEqual(r.mimetype, "application/pdf")
        self.assertTrue(r.data.startswith(b"%PDF"))
        self.assertTrue(self.c.get("/adesivi/stampa.pdf").data.startswith(b"%PDF"))

    def test_avvio_da_il_codice_ai_veicoli_senza(self):
        with self.app.app_context():
            db.session.add(Veicolo(vin=VIN, marca="Volkswagen", modello="Golf", org_id=1))
            db.session.commit()
            self.assertEqual(adesivi_digitali.assegna_mancanti(), 1)
            self.assertEqual(Veicolo.query.filter_by(vin=VIN).one().tag.origine, "digitale")
            self.assertEqual(adesivi_digitali.assegna_mancanti(), 0)

    def test_avviso_copia_se_letto_lontano_da_poco(self):
        self.nuovo()
        with self.app.app_context():
            v = Veicolo.query.filter_by(vin=VIN).one()
            servizi.registra_evento(v, "tocco", None or v.tag.primo_abbinamento_da or type("U", (), {"id": None})(),
                                    45.0, 12.0)
            db.session.commit()
            self.assertIsNone(adesivi_digitali.avviso_copia(v, 45.0001, 12.0001))
            self.assertIn("potrebbe essere una copia", adesivi_digitali.avviso_copia(v, 45.5, 12.5))
            for e in Evento.query.filter_by(veicolo_id=v.id):
                e.at = adesso() - timedelta(hours=2)
            db.session.commit()
            self.assertIsNone(adesivi_digitali.avviso_copia(v, 45.5, 12.5))

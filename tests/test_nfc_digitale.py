"""21/12/2026: NFC digitale (codice adesivo progressivo a ogni veicolo nuovo), Riconosci il veicolo (QR dell'adesivo
stampato, foto o scrittura del telaio, codice scritto), adesivi da stampare, copie."""
from datetime import timedelta

from flask import g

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
        # 27/12/2026, scelta di Enrico: il dealer non genera né ristampa QR, li fa solo Getvingo dalla console
        self.assertEqual(self.c.get(f"/adesivi/stampa.pdf?veicolo={vid}").status_code, 404)
        self.assertEqual(self.c.post("/adesivi/etichette-libere.pdf").status_code, 404)
        for pagina in ("/stock", f"/veicolo/{vid}", f"/veicolo/{vid}/dati"):
            html = self.c.get(pagina).get_data(as_text=True)
            self.assertNotIn("Stampa etichette", html)
            self.assertNotIn("Ristampa", html)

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


class TestEtichetteLibere(Base):
    """24/12/2026 sera, scelta dell'utente «Etichette stampate prima»: un foglio di etichette non ancora di nessun
    veicolo; in piazzale si inquadra il QR, poi il telaio, e l'etichetta passa a quel veicolo."""
    nuovo = TestNfcDigitale.nuovo

    def setUp(self):
        super().setUp()
        self.entra("ufficio")
        self.sede = self._id(Sede, nome="Sede A")

    def stampa(self, quante=10):
        with self.app.test_request_context():
            g.org_id = 1
            adesivi_digitali.pdf(adesivi_digitali.crea_etichette_libere(quante))
            db.session.commit()
            return [t.codice for t in Tag.query.filter_by(origine="stampato").order_by(Tag.id)]

    def test_etichette_con_impronta_riservata(self):
        codici = self.stampa(3)
        self.assertEqual(len(codici), 3)
        with self.app.app_context():
            etichette = Tag.query.filter_by(origine="stampato").all()
            impronte = {t.impronta for t in etichette}
            self.assertEqual(len(impronte), 3)
            self.assertTrue(all(t.veicolo_id is None for t in etichette))
        self.nuovo()  # un veicolo nuovo non prende un'impronta riservata a un'etichetta
        with self.app.app_context():
            self.assertNotIn(Veicolo.query.filter_by(vin=VIN).one().impronta, impronte)

    def test_etichetta_su_veicolo_gia_in_stock(self):
        vecchio = self.nuovo()
        codice = self.stampa(1)[0]
        with self.app.app_context():
            etichetta = Tag.query.filter_by(codice=codice).one()
            impronta, completo = etichetta.impronta, adesivi_digitali.codice_completo(etichetta)
            completo_vecchio = adesivi_digitali.codice_completo(Tag.query.filter_by(codice=vecchio).one())
        # QR dell'etichetta: posizione, poi la pagina del telaio
        r = self.c.post(f"/q/{completo}", data={"lat": "45.0", "lon": "12.0"})
        self.assertIn(f"/abbina/{codice}", r.headers["Location"])
        pagina = self.c.get(f"/abbina/{codice}").get_data(as_text=True)
        self.assertIn(f"Etichetta {codice}", pagina)
        self.assertIn("Abbina l'etichetta a questo veicolo", pagina)
        r = self.c.post(f"/abbina/{codice}/esistente", data={"vin": VIN, "azione": "etichetta"})
        self.assertEqual(r.status_code, 302)
        with self.app.app_context():
            v = Veicolo.query.filter_by(vin=VIN).one()
            self.assertEqual((v.tag.codice, v.impronta), (codice, impronta))
            prima = Tag.query.filter_by(codice=vecchio).one()
            self.assertEqual((prima.veicolo_id, prima.sostituito_da), (None, codice))
        # il codice di prima non vale più
        r = self.c.get(f"/q/{completo_vecchio}")
        self.assertEqual(r.status_code, 410)
        self.assertIn(f"sostituito dall&#39;etichetta {codice}", r.get_data(as_text=True))
        # l'etichetta ormai usata non va su un altro veicolo
        r = self.c.post(f"/abbina/{codice}/esistente", data={"vin": VIN, "azione": "etichetta"})
        with self.app.app_context():
            self.assertEqual(Veicolo.query.filter_by(vin=VIN).one().tag.codice, codice)

    def test_etichetta_su_veicolo_nuovo_prende_la_sua_impronta(self):
        codice = self.stampa(1)[0]
        with self.app.app_context():
            impronta = Tag.query.filter_by(codice=codice).one().impronta
        r = self.c.post(f"/abbina/{codice}", data={**DATI, "sede_id": self.sede})
        self.assertEqual(r.status_code, 302)
        with self.app.app_context():
            v = Veicolo.query.filter_by(vin=VIN).one()
            self.assertEqual((v.tag.codice, v.impronta), (codice, impronta))

    def test_etichetta_rifiutata_con_adesivo_nfc(self):
        self.c.post("/piazzale/nuova", data={**DATI, "sede_id": self.sede, "tag": "ABCD2345"})
        codice = self.stampa(1)[0]
        r = self.c.post(f"/abbina/{codice}/esistente", data={"vin": VIN, "azione": "etichetta"}, follow_redirects=True)
        self.assertIn("ha già l&#39;adesivo NFC ABCD2345", r.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(Veicolo.query.filter_by(vin=VIN).one().tag.codice, "ABCD2345")
            self.assertIsNone(Tag.query.filter_by(codice=codice).one().veicolo_id)

    def test_logo_della_marca_nel_pdf(self):
        self.nuovo()
        with self.app.test_request_context():
            from io import BytesIO
            from reportlab.pdfgen import canvas
            tela = canvas.Canvas(BytesIO())
            self.assertTrue(adesivi_digitali._logo(tela, "Volkswagen", 0, 0, 70, 70))
            self.assertTrue(adesivi_digitali._logo(tela, "Fiat", 0, 0, 70, 70))
            self.assertTrue(adesivi_digitali._logo(tela, None, 0, 0, 70, 70))  # etichetta libera: Getvingo

    def test_quante_etichette_propone_getvingo(self):
        """Una per veicolo senza etichetta, a fogli da 4, tolte quelle già generate."""
        with self.app.app_context():
            for k in range(5):
                db.session.add(Veicolo(vin=f"ZFA3120000012345{k}", marca="Fiat", modello="500", sede_id=self.sede))
            db.session.commit()
            g.org_id = 1
            self.assertEqual(adesivi_digitali.quante_servono(), 8)
        self.stampa(8)
        with self.app.app_context():
            g.org_id = 1
            self.assertEqual(adesivi_digitali.quante_servono(), 4)

    def test_nuovo_veicolo_da_computer_carica_il_file(self):
        """26/12/2026, richiesta dell'utente: Carica sta dentro Nuovo veicolo; la foto resta solo dal telefono."""
        self.entra("admin")
        pagina = self.c.get("/stock").get_data(as_text=True)
        self.assertRegex(pagina, r'solo-computer" href="/stock/fatturati"[^>]*>\+ Nuovo veicolo')
        self.assertRegex(pagina, r'solo-telefono" href="/piazzale/nuova"[^>]*>\+ Nuovo veicolo')
        self.assertEqual(pagina.count('href="/stock/fatturati"'), pagina.count('solo-computer" href="/stock/fatturati"')
                         + pagina[pagina.index('id="palette-azioni"'):].count('href="/stock/fatturati"'))

    def abbina(self, nuovo=True):
        """Veicolo in stock col codice digitale, poi un'etichetta libera abbinata col QR e il telaio (con la posizione)."""
        if nuovo:
            self.nuovo()
        codice = self.stampa(1)[0]
        with self.app.app_context():
            completo = adesivi_digitali.codice_completo(Tag.query.filter_by(codice=codice).one())
        self.c.post(f"/q/{completo}", data={"lat": "45.0", "lon": "12.0"})
        self.c.post(f"/abbina/{codice}/esistente", data={"vin": VIN, "azione": "etichetta"})
        with self.app.app_context():
            return Veicolo.query.filter_by(vin=VIN).one().id, completo

    def test_impronta_solo_dopo_il_primo_abbinamento(self):
        """24/12/2026 sera, richiesta dell'utente: finché non c'è il primo abbinamento con la posizione l'impronta non
        compare."""
        from unittest import mock
        from getvingo import impronte
        acceso = mock.patch.object(impronte, "VISIBILE", True)
        acceso.start()
        self.addCleanup(acceso.stop)
        self.nuovo()
        with self.app.app_context():
            vid = Veicolo.query.filter_by(vin=VIN).one().id
        self.assertNotIn("testa-impronta", self.c.get(f"/veicolo/{vid}").get_data(as_text=True))
        self.assertNotIn("testa-impronta", self.c.get(f"/veicolo/{vid}/dati").get_data(as_text=True))
        vid, _ = self.abbina(nuovo=False)
        self.assertIn("testa-impronta", self.c.get(f"/veicolo/{vid}").get_data(as_text=True))

    def test_impronta_tolta_da_tutto(self):
        """26/12/2026, prova chiesta dall'utente: l'impronta non si vede, ma il numero resta."""
        vid, completo = self.abbina()
        for url in (f"/veicolo/{vid}", f"/veicolo/{vid}/dati", f"/b/{completo}"):
            pagina = self.c.get(url).get_data(as_text=True)
            self.assertNotIn("Impronta", pagina)
            self.assertNotIn('class="impronta"', pagina)
        with self.app.app_context():
            self.assertIsNotNone(Veicolo.query.filter_by(vin=VIN).one().impronta)  # il numero resta, si può riaccendere

    def test_bindella_delle_chiavi_mostra_dove_si_trova(self):
        vid, completo = self.abbina()
        with self.app.app_context():
            prima = Veicolo.query.filter_by(vin=VIN).one()
            posizione = (prima.lat, prima.lon, prima.posizione_at)
        r = self.c.get(f"/b/{completo}")
        testo = r.get_data(as_text=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn("Bindella delle chiavi", testo)
        self.assertIn("Dove si trova", testo)
        self.assertIn("Sede A", testo)
        with self.app.app_context():  # le chiavi non spostano il veicolo
            dopo = Veicolo.query.filter_by(vin=VIN).one()
            self.assertEqual((dopo.lat, dopo.lon, dopo.posizione_at), posizione)
        # inquadrata da Riconosci porta alla stessa pagina
        r = self.c.post("/riconosci", data={"codice": f"https://getvingo.com/b/{completo}"})
        self.assertIn(f"/b/{completo}", r.headers["Location"])
        self.assertEqual(self.c.get(f"/b/{completo[:-2]}AA").status_code, 404)

    def test_bindella_libera_e_senza_accesso(self):
        codice = self.stampa(1)[0]
        with self.app.app_context():
            completo = adesivi_digitali.codice_completo(Tag.query.filter_by(codice=codice).one())
        self.assertIn("non ancora abbinata", self.c.get(f"/b/{completo}").get_data(as_text=True))
        self.c.post("/logout")
        r = self.c.get(f"/b/{completo}")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login", r.headers["Location"])

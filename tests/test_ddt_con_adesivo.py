"""28/12/2026, richiesta di Enrico, come con l'NFC: prima si inquadra il QR (o si scrive il codice dell'adesivo), poi
si agisce; il telaio serve al primo abbinamento e a cercare. Più la scheda del veicolo sotto la mappa del telefono."""
from flask import g

from getvingo import adesivi_digitali
from getvingo.models import Ddt, Movimento, Sede, Utente, Veicolo, db

from tests.test_in_arrivo import ConBeta

POS = {"lat": "45.0", "lon": "12.0"}
VINS = ("WVWZZZCDZTW900001", "WVWZZZCDZTW900002")


class TestDdtConAdesivo(ConBeta):
    def setUp(self):
        super().setUp()
        with self.app.test_request_context():
            g.org_id = 1
            sede = Sede.query.filter_by(nome="Sede A").first()
            self.ids = []
            for vin in VINS:
                v = Veicolo(vin=vin, marca="Volkswagen", modello="Golf", sede=sede, stato="in_sede", lat=45.0, lon=12.0, org_id=1)
                db.session.add(v)
                db.session.flush()
                adesivi_digitali.assegna(v)
                self.ids.append(v.id)
            libere = adesivi_digitali.crea_etichette_libere(3)
            for u in Utente.query.filter_by(email="ufficio@t.it"):
                u.mezzo = Movimento.MEZZI[0]
            db.session.commit()
            self.codici = [adesivi_digitali.codice_completo(t) for t in libere]
        self.vid = self.ids[0]
        self.acceso(True)

    def acceso(self, si):
        self.app.config["ADESIVO_OBBLIGATORIO"] = si

    def etichetta(self, n=0):
        """Primo abbinamento come dal telefono: QR, posizione, telaio; poi la lettura si dimentica."""
        r = self.leggi_qr(n)
        self.assertIn("/abbina/", r.headers["Location"])
        r = self.c.post(r.headers["Location"] + "/esistente", data={"vin": VINS[n], "azione": "etichetta", **POS})
        self.assertTrue(r.headers["Location"].endswith(f"/veicolo/{self.ids[n]}/tocco"))
        with self.c.session_transaction() as s:
            s.pop("adesivi_letti", None)

    def leggi_qr(self, n=0):
        return self.c.post(f"/q/{self.codici[n]}", data=POS)

    def sposta(self):
        return self.c.post(f"/veicolo/{self.vid}/sposta", data={
            "a_sede_id": self._id(Sede, nome="Carrozzeria B"), "lavorazione": "Carrozzeria", "lavorazione_note": "paraurti", **POS})

    def quanti(self):
        with self.app.app_context():
            return Ddt.query.count()

    def test_spento_da_render_resta_come_prima(self):
        self.acceso(False)
        self.assertEqual(self.c.get(f"/veicolo/{self.vid}/inquadra").status_code, 404)
        self.sposta()
        self.assertEqual(self.quanti(), 1)

    def test_il_telaio_non_basta_per_agire(self):
        pagina = self.c.get("/riconosci").get_data(as_text=True)
        self.assertIn("data-solo-adesivo", pagina)
        self.assertNotIn('name="vin"', pagina)
        r = self.c.post("/riconosci", data={"vin": VINS[0]})
        self.assertEqual(r.status_code, 200)
        pagina = self.c.get(f"/veicolo/{self.vid}/tocco").get_data(as_text=True)
        self.assertIn(f"/veicolo/{self.vid}/inquadra", pagina)
        for azione in ("foglio-partenza\" aria", f"/{self.vid}/preparazione", f"/{self.vid}/danno"):
            self.assertNotIn(azione, pagina)
        self.assertTrue(self.sposta().headers["Location"].endswith(f"/veicolo/{self.vid}/inquadra"))
        self.assertEqual(self.quanti(), 0)

    def test_con_la_foto_del_telaio_si_cerca_soltanto(self):
        self.assertIn("modo=cerca", self.c.get("/cerca").get_data(as_text=True))
        r = self.c.post("/riconosci", data={"vin": VINS[0], "modo": "cerca"})
        self.assertTrue(r.headers["Location"].endswith(f"/veicolo/{self.vid}"))
        r = self.c.post("/riconosci", data={"vin": "WVWZZZCDZTW987654", "modo": "cerca"}).get_data(as_text=True)
        self.assertIn("non è tra i veicoli in stock", r)

    def test_primo_abbinamento_veicolo_gia_caricato(self):
        url = f"/veicolo/{self.vid}/inquadra"
        self.assertIn("Attacca un", self.c.get(url).get_data(as_text=True))
        r = self.c.post(url, data={"codice": f"/q/{self.codici[0]}"})
        self.assertIn("/q/", r.headers["Location"])  # posizione, poi foto del telaio
        r = self.c.post(r.headers["Location"], data=POS)
        self.assertIn("/abbina/", r.headers["Location"])
        self.assertIn('id="foto-vin"', self.c.get(r.headers["Location"]).get_data(as_text=True))
        self.sposta()
        self.assertEqual(self.quanti(), 0)
        self.c.post(r.headers["Location"] + "/esistente", data={"vin": VINS[0], "azione": "etichetta", **POS})
        self.assertIn("foglio-partenza", self.c.get(f"/veicolo/{self.vid}/tocco").get_data(as_text=True))
        self.sposta()  # appena abbinata: non serve inquadrarla due volte
        self.assertEqual(self.quanti(), 1)

    def test_primo_abbinamento_veicolo_nuovo(self):
        r = self.leggi_qr(2)
        r = self.c.post(r.headers["Location"], data={
            "vin": "WVWZZZCDZTW900003", "marca": "Volkswagen", "modello": "Golf", "colore": "Bianco", "condizione": "nuovo",
            "versione": "1.5 eTSI Life", "anno": "2024", "alimentazione": "Benzina", "sede_id": self._id(Sede, nome="Sede A"), **POS})
        with self.app.app_context():
            v = Veicolo.query.filter_by(vin="WVWZZZCDZTW900003").one()
            self.assertTrue(v.codice_adesivo)
            self.vid = v.id
        self.assertTrue(r.headers["Location"].endswith(f"/veicolo/{self.vid}/tocco"))
        self.assertIn("foglio-partenza", self.c.get(r.headers["Location"]).get_data(as_text=True))

    def test_consegna_solo_con_l_adesivo(self):
        self.etichetta()
        self.assertIn("/inquadra", self.c.post(f"/veicolo/{self.vid}/consegna", data=POS).headers["Location"])
        self.leggi_qr()
        self.assertNotIn("/inquadra", self.c.post(f"/veicolo/{self.vid}/consegna", data=POS).headers["Location"])

    def test_arrivo_solo_con_l_adesivo(self):
        self.etichetta()
        self.leggi_qr()
        self.sposta()
        with self.app.app_context():
            did = Ddt.query.one().id
        self.entra("carr")
        self.assertIn("/inquadra", self.c.get(f"/arrivo/{did}").get_data(as_text=True))
        self.assertEqual(self.c.get(f"/veicolo/{self.vid}/inquadra").status_code, 200)
        self.assertIn("/inquadra", self.arrivo(did).headers["Location"])
        r = self.c.post(f"/q/{self.codici[0]}", data={"lat": "45.1", "lon": "12.1"})
        self.assertIn("/arrivo/", r.headers["Location"])
        self.arrivo(did)
        with self.app.app_context():
            self.assertEqual(Movimento.query.one().stato, "chiuso")

    def test_arrivo_dal_partner_di_un_veicolo_partito_senza_etichetta(self):
        self.acceso(False)
        self.sposta()
        self.acceso(True)
        with self.app.app_context():
            did = Ddt.query.one().id
        self.entra("carr")
        self.arrivo(did)
        with self.app.app_context():
            self.assertEqual(Movimento.query.one().stato, "chiuso")

    def test_codice_scritto_e_adesivo_di_un_altro_veicolo(self):
        self.etichetta(0)
        self.etichetta(1)
        url = f"/veicolo/{self.vid}/inquadra"
        self.assertIn("di un altro veicolo", self.c.post(url, data={"codice": self.codici[1]}).get_data(as_text=True))
        self.assertIn("non riconosciuto", self.c.post(url, data={"codice": self.codici[0][:-1] + "?"}).get_data(as_text=True))
        r = self.c.post(url, data={"codice": self.codici[0].lower().replace("-", " ")})
        self.c.post(r.headers["Location"], data=POS)
        self.sposta()
        self.assertEqual(self.quanti(), 1)

    def test_link_interno_e_lettura_usata_non_valgono(self):
        self.etichetta()
        with self.app.app_context():
            codice = db.session.get(Veicolo, self.vid).tag.codice
        self.c.post(f"/t/{codice}", data=POS)
        self.sposta()
        self.assertEqual(self.quanti(), 0)
        with self.c.session_transaction() as s:
            s["adesivi_letti"] = {str(self.vid): 1}  # letto troppo tempo fa
        self.sposta()
        self.assertEqual(self.quanti(), 0)
        self.leggi_qr()
        self.sposta()
        with self.c.session_transaction() as s:
            self.assertNotIn(str(self.vid), s["adesivi_letti"])

    def test_ufficio_predispone_e_chi_ritira_inquadra(self):
        self.etichetta()
        self.c.get("/logout")
        self.entra("ufficio")
        dati = {**self.dati("Carrozzeria B"), "azione": "predisponi", "ore_ritiro": "24"}
        self.c.post(f"/veicolo/{self.vid}/partenza", data=dati)
        self.assertEqual(self.quanti(), 1)
        with self.app.app_context():
            did = Ddt.query.one().id
        self.entra("autista")
        self.assertIn("/inquadra", self.c.get(f"/ddt/{did}").get_data(as_text=True))
        self.assertIn("/inquadra", self.presa(did).headers["Location"])
        self.leggi_qr()
        self.presa(did, {"mezzo": Movimento.MEZZI[0]})
        with self.app.app_context():
            self.assertEqual(Movimento.query.one().stato, "aperto")

    def test_partenza_immediata_dall_ufficio(self):
        self.assertIn("/inquadra", self.c.post(f"/veicolo/{self.vid}/partenza", data=self.dati("Carrozzeria B")).headers["Location"])
        self.assertEqual(self.quanti(), 0)

    def test_multiplo_un_adesivo_per_veicolo(self):
        self.etichetta(0)
        self.etichetta(1)
        self.assertNotIn("Cerca per telaio</b>", self.c.get("/ddt/multiplo").get_data(as_text=True))
        dati = {**self.dati("Carrozzeria B"), "da_sede_id": self._id(Sede, nome="Sede A"), "veicolo": self.ids}
        self.leggi_qr(0)
        r = self.c.post("/ddt/multiplo", data=dati).get_data(as_text=True)
        self.assertIn("Inquadra prima l", r)
        self.assertEqual(self.quanti(), 0)
        self.c.post("/ddt/multiplo/raccolta", data={"azione": "avvia"})
        self.assertTrue(self.leggi_qr(1).headers["Location"].endswith("/ddt/multiplo"))
        self.c.post("/ddt/multiplo", data=dati)
        self.assertEqual(self.quanti(), 1)

    def test_partner_inquadra_per_il_rientro(self):
        self.etichetta()
        self.leggi_qr()
        self.sposta()
        with self.app.app_context():
            did = Ddt.query.one().id
        self.entra("carr")
        self.c.post(f"/q/{self.codici[0]}", data={"lat": "45.1", "lon": "12.1"})
        self.arrivo(did)
        with self.c.session_transaction() as s:
            s.pop("adesivi_letti", None)
        self.assertIn("/inquadra", self.c.get("/").get_data(as_text=True))
        self.assertIn("/inquadra", self.fine_lavori(did, {"rientro": "1"}).headers["Location"])
        self.assertEqual(self.quanti(), 1)
        self.c.post(f"/q/{self.codici[0]}", data={"lat": "45.1", "lon": "12.1"})
        self.fine_lavori(did, {"rientro": "1"})
        self.assertEqual(self.quanti(), 2)

    def test_partner_non_abbina_etichette(self):
        with self.app.app_context():
            v = db.session.get(Veicolo, self.vid)
            v.sede_id = Sede.query.filter_by(nome="Carrozzeria B").first().id
            db.session.commit()
        self.entra("carr")
        r = self.c.post(f"/veicolo/{self.vid}/inquadra", data={"codice": self.codici[2]})
        self.assertEqual(r.status_code, 200)
        self.assertIn("la abbina la concessionaria", r.get_data(as_text=True))


    def test_acceso_per_tutti_e_simulazione_solo_nelle_demo(self):
        from getvingo import create_app
        self.assertTrue(create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://", "SECRET_KEY": "t"})
                        .config["ADESIVO_OBBLIGATORIO"])
        url = f"/veicolo/{self.vid}/inquadra"
        self.assertNotIn("simula il QR", self.c.get(url).get_data(as_text=True))
        self.beta()
        self.assertIn("simula il QR", self.c.get(url).get_data(as_text=True))

    def test_codici_dei_veicoli_di_prova(self):
        self.assertEqual(adesivi_digitali.separa("CDGET-P001-DKS5ZX"), ("CDGET-P001", "DKS5ZX"))
        self.assertEqual(adesivi_digitali.separa("https://getvingo.com/q/ABCP-0012-K7Q4M2"), ("ABCP-0012", "K7Q4M2"))


class TestLettoreQr(ConBeta):
    def test_qr_letto_a_piu_grandezze_con_il_lettore_di_getvingo(self):
        """28/12/2026: su iPhone le foto del QR da vicino non si leggevano (una sola prova, a piena grandezza)."""
        vin = self.c.get("/static/vin.js").get_data(as_text=True)
        self.assertIn("PROVE_QR", vin)
        self.assertLess(vin.index("await qrAdesivo(img)"), vin.index("await carica('ZXing')"))
        self.assertEqual(self.c.get("/static/jsqr.js").status_code, 200)
        self.assertIn("vin.js", self.c.get("/riconosci").get_data(as_text=True))

    def test_qr_dal_vivo_solo_dove_serve_l_adesivo(self):
        """28/12/2026: il QR si legge dal vivo; dove si fotografa il telaio resta la foto."""
        self.app.config["ADESIVO_OBBLIGATORIO"] = True
        self.assertIn("getUserMedia", self.c.get("/static/vin.js").get_data(as_text=True))
        pagina = self.c.get("/riconosci")
        self.assertIn('data-solo-adesivo="1"', pagina.get_data(as_text=True))
        self.assertIn("camera=(self)", pagina.headers["Permissions-Policy"])
        self.assertNotIn('data-solo-adesivo="1"', self.c.get("/riconosci?modo=cerca").get_data(as_text=True))


class TestSchedaSullaMappa(ConBeta):
    def test_scheda_sotto_la_mappa(self):
        with self.app.app_context():
            s = Sede.query.filter_by(nome="Sede A").first()
            db.session.add(Veicolo(vin=VINS[0], marca="Cupra", modello="Leon", sede=s, stato="in_sede", lat=45.0, lon=12.0, org_id=1))
            db.session.commit()
        pagina = self.c.get("/cerca").get_data(as_text=True)
        self.assertIn("data-mappa-scheda", pagina)
        self.assertNotIn("bindPopup", pagina)

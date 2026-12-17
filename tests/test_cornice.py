"""17/12/2026, demo nuove idee: Cornice VIN accanto all'NFC, scansione del DDT d'ingresso, etichetta per le chiavi."""
from unittest import mock

from tests.test_flusso import Base

FOTO = b"\xff\xd8\xff\xe0" + b"0" * 64  # basta che sembri un JPEG


class TestCorniceVin(Base):
    def setUp(self):
        super().setUp()
        self.app.config.update(POSTA_ATTIVA=False, GESTORI="console@getvingo.com,admin@t.it", DEMO=False)
        with self.app.app_context():
            from flask import g
            from getvingo import console
            from getvingo.models import Utente, db
            piatt = console.piattaforma_org()
            g.org_id = piatt.id
            u = Utente(org_id=piatt.id, nome="Getvingo", email="console@getvingo.com", ruolo="admin")
            u.imposta_password("pw")
            db.session.add(u)
            db.session.commit()
        self.c.post("/logout")
        self.c.post("/login", data={"email": "console@getvingo.com", "password": "pw"})
        self.c.post("/piattaforma/prova/nuova")
        with self.app.app_context():
            self.prove = console.demo_getvingo().id
        self.c.post(f"/piattaforma/{self.prove}/entra")

    def tearDown(self):
        self.c.post("/piattaforma/torna")
        super().tearDown()

    def _q(self, modello):
        return modello.query.execution_options(tutte_le_organizzazioni=True).filter_by(org_id=self.prove)

    def _sede(self):
        from getvingo.models import Sede
        with self.app.app_context():
            return self._q(Sede).filter_by(tipo="propria").first().id

    def test_ingresso_ddt_cornice_e_bindella(self):
        from getvingo.models import CorniceVin, Evento, IngressoDdt, LetturaCornice, Veicolo
        for url in ("/nuove-idee/ingresso", "/nuove-idee/cornici", "/nuove-idee/leggi"):
            self.assertEqual(self.c.get(url).status_code, 200, url)
        sede = self._sede()
        # DDT di esempio → tabella da controllare → conferma: veicoli in stock e cornici da stampare
        r = self.c.post("/nuove-idee/ingresso/esempio", data={"sede_id": sede}, follow_redirects=True)
        self.assertIn("Controlla i veicoli letti", r.get_data(as_text=True))
        with self.app.app_context():
            x = self._q(IngressoDdt).one()
            righe = x.righe
        dati = {"n": len(righe), "sede_id": sede}
        for k, rr in enumerate(righe):
            dati.update({f"{c}_{k}": rr[c] for c in ("vin", "marca", "modello", "versione", "colore", "alimentazione")})
            dati.update({f"condizione_{k}": "nuovo", f"km_{k}": "", f"includi_{k}": "1"})
        dati["condizione_0"] = "usato"  # usato senza km: non si conferma
        r = self.c.post(f"/nuove-idee/ingresso/{x.id}/conferma", data=dati, follow_redirects=True)
        self.assertIn("servono i km", r.get_data(as_text=True))
        dati["km_0"] = "12.300"
        r = self.c.post(f"/nuove-idee/ingresso/{x.id}/conferma", data=dati, follow_redirects=True)
        testo = r.get_data(as_text=True)
        self.assertIn("5 veicoli entrati in stock", testo)
        self.assertIn("Stampa le etichette", testo)
        with self.app.app_context():
            vin0 = righe[0]["vin"]
            v = self._q(Veicolo).filter_by(vin=vin0).one()
            self.assertEqual((v.condizione, v.km, v.sede_id, v.stato), ("usato", 12300, sede, "in_sede"))
            self.assertEqual(self._q(CorniceVin).filter_by(stato="stampata").count(), 5)
            ids = ",".join(str(i) for i in self._q(IngressoDdt).one().veicoli)
            vid = v.id
        # PDF: a misura e su A4, cornici e bindelle
        for formato in ("misura", "a4"):
            pdf = self.c.get(f"/nuove-idee/etichette.pdf?v={ids}&cosa=entrambe&formato={formato}")
            self.assertEqual(pdf.mimetype, "application/pdf")
            self.assertTrue(pdf.data.startswith(b"%PDF"))
        with self.app.app_context():
            from getvingo import idee_cornice
            c = self._q(CorniceVin).filter_by(veicolo_id=vid).one()
            self.assertIsNotNone(c.stampata_at)
            seriale = c.seriale
            with self.app.test_request_context("/"):
                from flask import g
                g.org_id = self.prove
                firma = idee_cornice.firma_cornice(c)
                token = idee_cornice.token_bindella(v)
        link = f"https://getvingo.com/nuove-idee/cv/{seriale}?f={firma}"
        self.assertIn("QR firmato da Getvingo", self.c.get(f"/nuove-idee/cv/{seriale}?f={firma}").get_data(as_text=True))
        self.assertIn("possibile copia", self.c.get(f"/nuove-idee/cv/{seriale}?f=AAAAAAAAAA").get_data(as_text=True))
        pos = {"lat": "45.66", "lon": "12.24", "acc": "6"}
        # primo abbinamento senza foto e senza targhetta: non si chiude
        j = self.c.post("/nuove-idee/leggi", data={"qr": link, **pos}).get_json()
        self.assertFalse(j["ok"])
        # con la foto e le ultime 8 sbagliate: non si chiude
        j = self.c.post("/nuove-idee/leggi", data={"qr": link, "ultime8": "ZZZZZZZZ", "foto": (__import__("io").BytesIO(FOTO), "f.jpg"), **pos},
                        content_type="multipart/form-data").get_json()
        self.assertFalse(j["ok"])
        # giuste: certificata, tocco registrato
        j = self.c.post("/nuove-idee/leggi", data={"qr": link, "ultime8": vin0[-8:], "foto": (__import__("io").BytesIO(FOTO), "f.jpg"), **pos},
                        content_type="multipart/form-data").get_json()
        self.assertTrue(j["ok"], j)
        self.assertIn("Abbinamento certificato", self.c.get(j["url"]).get_data(as_text=True))
        with self.app.app_context():
            c = self._q(CorniceVin).filter_by(seriale=seriale).one()
            self.assertEqual((c.stato, c.certificata_come), ("certificata", "a_mano"))
            self.assertEqual(self._q(Evento).filter_by(veicolo_id=vid, tipo="tocco").count(), 1)
            lid = self._q(LetturaCornice).filter_by(ok=True).one().id
        # dopo: si prosegue come un tocco NFC
        r = self.c.get(f"/nuove-idee/lettura/{lid}/continua")
        self.assertEqual(r.status_code, 302)
        # lettura veloce dal QR, senza foto
        j = self.c.post("/nuove-idee/leggi", data={"qr": link, **pos}).get_json()
        self.assertTrue(j["ok"], j)
        # QR copiato con una firma inventata: rifiutato e avviso
        j = self.c.post("/nuove-idee/leggi", data={"qr": f"https://x.it/nuove-idee/cv/{seriale}?f=AAAAAAAAAA", **pos}).get_json()
        self.assertFalse(j["ok"])
        # stesso seriale a 50 km pochi minuti dopo: avviso, ma la lettura vale
        j = self.c.post("/nuove-idee/leggi", data={"qr": link, "lat": "45.2", "lon": "12.6", "acc": "5"}).get_json()
        self.assertTrue(j["ok"])
        self.assertIn("Seriale visto in due posti", self.c.get(j["url"]).get_data(as_text=True))
        with self.app.app_context():
            self.assertGreaterEqual(self._q(CorniceVin).filter_by(seriale=seriale).one().avvisi, 2)
        # bindella: scheda corta con dov'è; token sbagliato = 404
        pagina = self.c.get(f"/nuove-idee/k/{token}").get_data(as_text=True)
        self.assertIn("Dove si trova", pagina)
        self.assertIn(vin0[-8:], pagina)
        self.assertEqual(self.c.get(f"/nuove-idee/k/{vid}-AAAAAAAA").status_code, 404)
        # dal telefono con l'account della console (fuori dalla demo): si entra da soli nella demo e si apre la scheda
        self.c.post("/piattaforma/torna")
        pagina = self.c.get(f"/nuove-idee/k/{token}", follow_redirects=True).get_data(as_text=True)
        self.assertIn("Dove si trova", pagina)
        self.c.post("/piattaforma/torna")
        self.c.post("/logout")
        r = self.c.get(f"/nuove-idee/k/{token}")
        self.assertIn("/login", r.headers["Location"])
        r = self.c.post(r.headers["Location"], data={"email": "console@getvingo.com", "password": "pw"})
        self.assertIn(f"/nuove-idee/k/{token}", r.headers["Location"])
        r = self.c.get(r.headers["Location"])  # entra nella demo come Supporto e riapre la stessa etichetta
        self.assertIn(f"/nuove-idee/k/{token}", r.headers["Location"])
        self.assertIn("Dove si trova", self.c.get(r.headers["Location"]).get_data(as_text=True))
        # dal telefono già dentro un'altra concessionaria come Supporto: si passa da soli alla demo nuove idee
        self.c.post("/piattaforma/torna")
        self.c.post("/piattaforma/prova/dealer/nuova")
        from getvingo import console
        with self.app.app_context():
            altra = console.id_demo_dealer()
        self.assertTrue(altra)
        self.c.post(f"/piattaforma/{altra}/entra")
        r = self.c.get(f"/nuove-idee/k/{token}")
        self.assertEqual(r.status_code, 302)
        self.assertIn("Dove si trova", self.c.get(r.headers["Location"]).get_data(as_text=True))
        self.c.post("/piattaforma/torna")
        self.c.post(f"/piattaforma/{self.prove}/entra")
        # annulla e rifai: il vecchio seriale viene rifiutato
        r = self.c.post(f"/nuove-idee/cornici/{c.id}/annulla", data={"nuova": "1"}, follow_redirects=True)
        self.assertIn("annullato", r.get_data(as_text=True))
        j = self.c.post("/nuove-idee/leggi", data={"qr": link, **pos}).get_json()
        self.assertFalse(j["ok"])
        with self.app.app_context():
            self.assertEqual(self._q(CorniceVin).filter_by(veicolo_id=vid, stato="stampata").count(), 1)
        for vista in ("da_applicare", "certificate", "avvisi", "annullate"):
            self.assertEqual(self.c.get(f"/nuove-idee/cornici?vista={vista}").status_code, 200)

    def test_veicoli_di_prova_si_tolgono_e_si_aggiungono(self):
        # 18/12/2026: demo nuove idee vuota o con i veicoli di prova, anche con Cornici e DDT d'ingresso già creati
        from getvingo.models import CorniceVin, Veicolo
        self.c.post("/nuove-idee/ingresso/esempio", data={"sede_id": self._sede()})
        self.c.post("/piattaforma/torna")
        pagina = self.c.get("/piattaforma/prova").get_data(as_text=True)
        self.assertIn("Veicoli di prova", pagina)
        r = self.c.post("/piattaforma/prova/veicoli", data={"azione": "togli"}, follow_redirects=True)
        self.assertIn("Demo nuove idee vuota", r.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(self._q(Veicolo).count(), 0)
            self.assertEqual(self._q(CorniceVin).count(), 0)
        r = self.c.post("/piattaforma/prova/veicoli", data={"azione": "aggiungi"}, follow_redirects=True)
        self.assertIn("veicoli di prova in ogni stato", r.get_data(as_text=True))
        with self.app.app_context():
            self.assertGreater(self._q(Veicolo).count(), 20)
        r = self.c.post("/piattaforma/prova/veicoli", data={"azione": "aggiungi"}, follow_redirects=True)
        self.assertIn("ci sono già", r.get_data(as_text=True))
        self.assertIn("Già aggiunti", r.get_data(as_text=True))
        self.c.post(f"/piattaforma/{self.prove}/entra")
        self.assertEqual(self.c.get("/").status_code, 200)

    def test_ingresso_con_assistente_e_a_mano(self):
        from getvingo import ia
        from getvingo.models import IngressoDdt
        sede = self._sede()
        letto = {"mittente": "Bisarche Nord", "numero": "123", "data": "17/12/2026", "nota": "",
                 "veicoli": [{"vin": "zfa31200000a12345", "sicuro": True, "marca": "Fiat", "modello": "500", "versione": "",
                              "colore": "Bianco", "alimentazione": "Benzina"}]}
        with mock.patch.object(ia, "disponibile", return_value=True), mock.patch.object(ia, "leggi_ddt_ingresso", return_value=letto):
            j = self.c.post("/nuove-idee/ingresso/leggi", data={"sede_id": sede, "file": (__import__("io").BytesIO(FOTO), "p.jpg")},
                            content_type="multipart/form-data").get_json()
        self.assertTrue(j["ok"], j)
        pagina = self.c.get(j["url"]).get_data(as_text=True)
        self.assertIn("ZFA31200000A12345", pagina)
        self.assertIn("Bisarche Nord", pagina)
        r = self.c.post("/nuove-idee/ingresso/a-mano", data={"sede_id": sede, "telai": "VF1RJA00968123456\nnon-valido"},
                        follow_redirects=True)
        self.assertIn("Servono 17 caratteri", r.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(self._q(IngressoDdt).count(), 2)

    def test_ingresso_senza_assistente_da_pdf_e_foto(self):
        # 18/12/2026: DDT d'ingresso senza IA: testo del PDF letto dal server, testo delle foto letto dal telefono
        import io
        from reportlab.pdfgen import canvas
        from getvingo import ia
        from getvingo.models import IngressoDdt
        sede = self._sede()
        self.assertIn("Senza assistente", self.c.get("/nuove-idee/ingresso").get_data(as_text=True))
        b = io.BytesIO()
        cv = canvas.Canvas(b)
        for k, riga in enumerate(("DDT N. 77/A del 18/12/2026", "1 ZFA31200000A12345 FIAT 500", "2 VF1RJA00 968123456 CLIO",
                                  "Cod. articolo 12345678901234567")):
            cv.drawString(40, 800 - 20 * k, riga)
        cv.save()
        with mock.patch.object(ia, "disponibile", return_value=False):
            j = self.c.post("/nuove-idee/ingresso/leggi", data={"sede_id": sede, "file": (io.BytesIO(b.getvalue()), "ddt.pdf")},
                            content_type="multipart/form-data").get_json()
            self.assertTrue(j["ok"], j)
            pagina = self.c.get(j["url"]).get_data(as_text=True)
            self.assertIn("ZFA31200000A12345", pagina)
            self.assertIn("VF1RJA00968123456", pagina)
            self.assertNotIn("12345678901234567", pagina)
            with self.app.app_context():
                x = self._q(IngressoDdt).order_by(IngressoDdt.id.desc()).first()
                self.assertEqual((x.origine, x.numero, len(x.righe)), ("pdf", "77/A", 2))
                self.assertEqual(x.righe[0]["marca"], "Fiat")
            # foto: arriva solo il testo letto dal telefono
            j = self.c.post("/nuove-idee/ingresso/leggi", data={"sede_id": sede, "senza_ia": "1",
                                                                  "testo": "TELAIO WVWZZZ AW ZRU 123456\nnient'altro"}).get_json()
            self.assertTrue(j["ok"], j)
            self.assertIn("WVWZZZAWZRU123456", self.c.get(j["url"]).get_data(as_text=True))
            # PDF scansionato (senza testo) e foto illeggibile: errore che dice cosa fare
            vuoto = io.BytesIO()
            canvas.Canvas(vuoto).save()
            j = self.c.post("/nuove-idee/ingresso/leggi", data={"sede_id": sede, "file": (io.BytesIO(vuoto.getvalue()), "s.pdf")},
                            content_type="multipart/form-data").get_json()
            self.assertIn("scansione senza testo", j["errore"])
            j = self.c.post("/nuove-idee/ingresso/leggi", data={"sede_id": sede, "senza_ia": "1", "testo": "illeggibile"}).get_json()
            self.assertIn("Non trovo telai validi", j["errore"])

    def test_idee_spente_e_fuori_dalla_demo(self):
        self.c.post("/piattaforma/torna")
        for k in ("cornice", "ingresso_ddt", "bindella"):
            self.assertTrue(self.c.post("/piattaforma/prova/idea", data={"chiave": k, "attiva": "0"}).get_json()["ok"])
        self.c.post(f"/piattaforma/{self.prove}/entra")
        for url in ("/nuove-idee/cornici", "/nuove-idee/leggi", "/nuove-idee/ingresso"):
            self.assertEqual(self.c.get(url).status_code, 404, url)
        home = self.c.get("/").get_data(as_text=True)
        self.assertNotIn("Inquadra il QR", home)
        self.assertNotIn("/nuove-idee/leggi", home)


class TestCorniceAlPostoDellNfc(TestCorniceVin):
    """17/12/2026, richiesta dell'utente: nella demo nuove idee la Cornice VIN prende il posto dell'adesivo NFC."""

    def test_nuovo_veicolo_lettura_dal_vivo_e_conta_lo_stock(self):
        import io
        from getvingo.models import CorniceVin, Evento, Inventario, Veicolo
        home = self.c.get("/").get_data(as_text=True)
        self.assertIn("Inquadra il QR", home)
        self.assertIn("data-cv-scan", self.c.get("/nuove-idee/leggi?scan=1").get_data(as_text=True))
        sede = self._sede()
        vin = "ZFA31200000777777"
        pagina = self.c.get("/piazzale/nuova").get_data(as_text=True)
        self.assertNotIn('name="tag"', pagina)
        self.assertIn("Cornice VIN", pagina)
        r = self.c.post("/piazzale/nuova", data={"vin": vin, "sede_id": sede, "condizione": "nuovo", "tipologia": "vettura",
                                                 "marca": "Fiat", "modello": "500", "versione": "1.0 Hybrid", "colore": "Bianco",
                                                 "anno": "2026", "alimentazione": "Ibrida benzina"})
        self.assertIn("/nuove-idee/etichette", r.headers.get("Location", ""), r.get_data(as_text=True)[:3000])
        with self.app.app_context():
            v = self._q(Veicolo).filter_by(vin=vin).one()
            self.assertIsNone(v.tag)
            c = self._q(CorniceVin).filter_by(veicolo_id=v.id).one()
            vid, seriale = v.id, c.seriale
            from getvingo import idee_cornice
            with self.app.test_request_context("/"):
                from flask import g
                g.org_id = self.prove
                firma = idee_cornice.firma_cornice(c)
        self.assertIn(seriale, self.c.get(f"/veicolo/{vid}").get_data(as_text=True))
        link = f"https://getvingo.com/nuove-idee/cv/{seriale}?f={firma}"
        pos = {"lat": "45.66", "lon": "12.24", "acc": "6"}
        j = self.c.post("/nuove-idee/leggi", data={"qr": link, "ultime8": vin[-8:], "foto": (io.BytesIO(FOTO), "f.jpg"), **pos},
                        content_type="multipart/form-data").get_json()
        self.assertTrue(j["ok"], j)
        # dal lettore dal vivo: si va diritti a cosa fare col veicolo, come dopo il tocco
        self.assertIn("data-cv-subito", self.c.get(f"/nuove-idee/cv/{seriale}?f={firma}&subito=1").get_data(as_text=True))
        j = self.c.post("/nuove-idee/leggi", data={"qr": link, "subito": "1", **pos}).get_json()
        self.assertTrue(j["url"].endswith("/continua"), j)
        # Conta lo stock coi QR
        self.c.post("/nuove-idee/inventario/avvia", data={"sede_id": sede})
        self.assertIn("Inquadra i QR", self.c.get("/nuove-idee/inventario").get_data(as_text=True))
        j = self.c.post("/nuove-idee/inventario/tocco", data={"link": link, **pos}).get_json()
        self.assertTrue(j["ok"], j)
        j = self.c.post("/nuove-idee/inventario/tocco", data={"link": f"https://x.it/nuove-idee/cv/{seriale}?f=AAAAAAAAAA"}).get_json()
        self.assertFalse(j["ok"])
        with self.app.app_context():
            self.assertGreaterEqual(self._q(Evento).filter_by(veicolo_id=vid, tipo="tocco").count(), 3)
            self.assertEqual(self._q(Inventario).count(), 1)

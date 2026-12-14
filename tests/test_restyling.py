"""14/12/2026: rifacimento Liquid Glass fase 1 (accesso, Richiedi una demo, catalogo dei componenti, Veicoli in stock)."""
from getvingo import auth
from getvingo.models import Prospect

from tests.test_flusso import Base

DEMO = {"concessionaria": "Autosalone Rossi", "nome": "Mario Rossi", "email": "mario@rossi.it", "telefono": "333 1234567",
        "comune": "Treviso", "veicoli": "80", "messaggio": "Abbiamo due sedi", "consenso": "1"}


class TestAccesso(Base):
    def test_accesso_con_link_alla_demo(self):
        self.c.post("/logout")
        for url in ("/", "/login"):
            pagina = self.c.get(url).get_data(as_text=True)
            self.assertIn("Richiedi una demo", pagina)
            self.assertIn('href="/richiedi-demo"', pagina)
            self.assertIn("Password dimenticata?", pagina)

    def test_torna_all_accesso_porta_alla_pagina_principale(self):
        self.c.post("/logout")
        pagina = self.c.get("/password-dimenticata").get_data(as_text=True)
        self.assertIn('href="/"', pagina)
        self.assertNotIn('href="/login"', pagina)


class TestRichiediDemo(Base):
    def setUp(self):
        super().setUp()
        self.c.post("/logout")

    def test_pagina_pubblica(self):
        r = self.c.get("/richiedi-demo")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Invia la richiesta", r.get_data(as_text=True))

    def test_richiesta_diventa_trattativa_da_contattare(self):
        self.app.config.update(POSTA_ATTIVA=True, GESTORI="gestore@getvingo.it")
        r = self.c.post("/richiedi-demo", data=DEMO)
        self.assertEqual(r.status_code, 200)
        self.assertIn("Richiesta inviata", r.get_data(as_text=True))
        with self.app.app_context():
            p = Prospect.query.one()
            self.assertEqual((p.nome, p.fase, p.comune, p.auto_stimate), ("Autosalone Rossi", "da_contattare", "Treviso", 80))
            self.assertIn("mario@rossi.it", p.contatto)
            self.assertIn("Abbiamo due sedi", p.note)
            self.assertIsNotNone(p.prossimo_il)
        inviate = self.app.extensions.get("posta_inviata", [])
        self.assertEqual([m["a"] for m in inviate], ["gestore@getvingo.it"])
        self.assertIn("Autosalone Rossi", inviate[0]["oggetto"])

    def test_senza_consenso_o_email_non_parte(self):
        for manca in ("consenso", "email", "concessionaria"):
            dati = {k: v for k, v in DEMO.items() if k != manca}
            self.assertEqual(self.c.post("/richiedi-demo", data=dati).status_code, 400, manca)
        with self.app.app_context():
            self.assertEqual(Prospect.query.count(), 0)

    def test_trappola_per_i_programmi(self):
        r = self.c.post("/richiedi-demo", data={**DEMO, "sito": "http://spam.example"})
        self.assertIn("Richiesta inviata", r.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(Prospect.query.count(), 0)

    def test_limite_di_richieste(self):
        for _ in range(auth.MAX_RICHIESTE_DEMO):
            self.assertEqual(self.c.post("/richiedi-demo", data=DEMO).status_code, 200)
        self.assertEqual(self.c.post("/richiedi-demo", data=DEMO).status_code, 429)
        with self.app.app_context():
            self.assertEqual(Prospect.query.count(), auth.MAX_RICHIESTE_DEMO)


class TestCatalogoComponenti(Base):
    def test_solo_amministratore(self):
        r = self.c.get("/admin/componenti")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Catalogo dei componenti", r.get_data(as_text=True))
        self.assertIn("/admin/componenti", self.c.get("/admin/").get_data(as_text=True))
        self.entra("ufficio")
        self.assertEqual(self.c.get("/admin/componenti").status_code, 403)
        self.c.post("/logout")
        self.assertEqual(self.c.get("/admin/componenti").status_code, 302)


class TestStockTelaioSottoIlNome(Base):
    def test_telaio_anche_sotto_il_nome(self):
        self.abbina()
        pagina = self.c.get("/stock").get_data(as_text=True)
        self.assertIn('class="vin vin-in-auto"', pagina)
        self.assertIn("…AW000123", pagina)

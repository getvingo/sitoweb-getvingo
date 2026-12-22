"""22/12/2026, richiesta di Enrico: link d'invito con il ruolo già scelto dall'amministratore."""
from datetime import timedelta

from getvingo import accessi
from getvingo.models import InvitoLink, Utente, adesso, db

from tests.test_flusso import Base


class TestInvitoLink(Base):
    def _crea(self, ruolo="venditore"):
        r = self.c.post("/admin/aziende/concessionaria", data={"azione": "invito_link", "ruolo": ruolo, "nota": "Marco"})
        self.assertEqual(r.status_code, 200)
        pagina = r.get_data(as_text=True)
        self.assertIn("/invito/", pagina)
        with self.app.app_context():
            inv = InvitoLink.query.execution_options(tutte_le_organizzazioni=True).order_by(InvitoLink.id.desc()).first()
            return inv.codice, inv.org_id

    def _registra(self, codice, **altro):
        dati = {"nome": "Marco", "cognome": "Bianchi", "email": "marco.bianchi@esempio.it",
                "nuova": "Frase-segreta-1", "conferma": "Frase-segreta-1", **altro}
        return self.c.post(f"/invito/{codice}", data=dati)

    def test_flusso_completo(self):
        codice, org_id = self._crea("venditore")
        self.c.post("/logout")
        # dalla pagina di accesso si incolla il link intero
        r = self.c.post("/invito", data={"link": f" https://getvingo.com/invito/{codice} "})
        self.assertIn(f"/invito/{codice}", r.headers["Location"])
        pagina = self.c.get(f"/invito/{codice}").get_data(as_text=True)
        self.assertIn("Crea il tuo account", pagina)
        r = self._registra(codice)
        self.assertEqual(r.status_code, 302)
        with self.app.app_context():
            u = Utente.query.execution_options(tutte_le_organizzazioni=True).filter_by(email="marco.bianchi@esempio.it").one()
            self.assertEqual((u.ruolo, u.org_id, u.nome, u.cognome), ("venditore", org_id, "Marco Bianchi", "Bianchi"))
            inv = InvitoLink.query.execution_options(tutte_le_organizzazioni=True).filter_by(codice=codice).one()
            self.assertEqual(inv.utente_id, u.id)
        # una volta sola
        self.c.post("/logout")
        self.assertEqual(self.c.get(f"/invito/{codice}").status_code, 410)
        # poi entra con le sue credenziali
        r = self.c.post("/login", data={"email": "marco.bianchi@esempio.it", "password": "Frase-segreta-1"})
        self.assertEqual(r.status_code, 302)

    def test_controlli(self):
        codice, _ = self._crea()
        admin_email = None
        with self.app.app_context():
            admin_email = Utente.query.execution_options(tutte_le_organizzazioni=True).filter_by(ruolo="admin").first().email
        self.c.post("/logout")
        self.assertIn("già un account", self._registra(codice, email=admin_email).get_data(as_text=True))
        self.assertIn("non coincidono", self._registra(codice, conferma="altra-cosa-2").get_data(as_text=True))
        self.assertIn("non è abbastanza sicura", self._registra(codice, nuova="corta", conferma="corta").get_data(as_text=True))
        self.assertEqual(self.c.get("/invito/" + "x" * 30).status_code, 410)
        r = self.c.post("/invito", data={"link": "ciao"})
        self.assertIn("invito=1", r.headers["Location"])

    def test_annullato_e_scaduto(self):
        codice, _ = self._crea()
        with self.app.app_context():
            inv = InvitoLink.query.execution_options(tutte_le_organizzazioni=True).filter_by(codice=codice).one()
            iid = inv.id
        self.c.post("/admin/aziende/concessionaria", data={"azione": "annulla_link", "invito_id": iid})
        self.c.post("/logout")
        self.assertIn("annullato", self.c.get(f"/invito/{codice}").get_data(as_text=True))
        with self.app.app_context():
            inv = db.session.get(InvitoLink, iid)
            inv.annullato_at, inv.scade_at = None, adesso() - timedelta(minutes=1)
            db.session.commit()
        self.assertIn("scaduto", self.c.get(f"/invito/{codice}").get_data(as_text=True))

    def test_codice_da_testo(self):
        c = "A" * 32
        self.assertEqual(accessi.codice_da_testo(f"Ecco: https://getvingo.com/invito/{c}"), c)
        self.assertEqual(accessi.codice_da_testo(c), c)
        self.assertEqual(accessi.codice_da_testo("https://altro.it/x"), "")

    def test_accesso_mostra_il_campo(self):
        self.c.post("/logout")
        pagina = self.c.get("/").get_data(as_text=True)
        self.assertIn("Ho un link d'invito", pagina)
        self.assertIn("Inserisci le credenziali per accedere.", pagina)
        self.assertNotIn("Ogni auto, sempre al suo posto.", pagina)


class TestInvitoLinkPartner(Base):
    def test_partner_legato_alla_sua_sede(self):
        from getvingo.models import Sede
        with self.app.app_context():
            sede = next(s for s in Sede.query.execution_options(tutte_le_organizzazioni=True).all()
                        if s.esterna and not s.eliminata and s.org_id == 1)
            sid = sede.id
        r = self.c.post(f"/admin/aziende/fornitore/{sid}", data={"azione": "invito_link"})
        self.assertEqual(r.status_code, 200)
        with self.app.app_context():
            inv = InvitoLink.query.execution_options(tutte_le_organizzazioni=True).order_by(InvitoLink.id.desc()).first()
            codice = inv.codice
            self.assertEqual((inv.ruolo, inv.sede_id), ("fornitore", sid))
        self.assertIn("da usare", self.c.get(f"/admin/aziende/fornitore/{sid}").get_data(as_text=True))
        self.c.post("/logout")
        r = self.c.post(f"/invito/{codice}", data={"nome": "Luca", "cognome": "Verdi", "email": "luca@carrozzeria.it",
                                                   "nuova": "Frase-segreta-1", "conferma": "Frase-segreta-1"})
        self.assertEqual(r.status_code, 302)
        with self.app.app_context():
            u = Utente.query.execution_options(tutte_le_organizzazioni=True).filter_by(email="luca@carrozzeria.it").one()
            self.assertEqual((u.ruolo, u.sede_id), ("fornitore", sid))


class TestRegolePassword(Base):
    def test_regole(self):
        from getvingo.accessi import controlla_password, password_generata, regole_mancanti
        self.assertEqual(regole_mancanti("Corta1!"), ["lunga"])
        self.assertEqual(regole_mancanti("tuttominuscolo1!"), ["maiuscola"])
        self.assertEqual(regole_mancanti("TUTTOMAIUSCOLO1!"), ["minuscola"])
        self.assertEqual(regole_mancanti("SenzaNumeri!!"), ["numero"])
        self.assertEqual(regole_mancanti("SenzaSpeciale12"), ["speciale"])
        self.assertEqual(regole_mancanti("Mario-Treviso1", email="mario@x.it"), ["personale"])
        self.assertIsNone(controlla_password("Buona-Chiave-26", "Buona-Chiave-26", "luca@x.it", "Luca Bianchi"))
        self.assertIn("non coincidono", controlla_password("Buona-Chiave-26", "Altra-Chiave-26"))
        for _ in range(50):
            self.assertEqual(regole_mancanti(password_generata()), [])

    def test_invito_rifiuta_password_debole(self):
        r = self.c.post("/admin/aziende/concessionaria", data={"azione": "invito_link", "ruolo": "venditore"})
        with self.app.app_context():
            codice = InvitoLink.query.execution_options(tutte_le_organizzazioni=True).order_by(InvitoLink.id.desc()).first().codice
        self.c.post("/logout")
        dati = {"nome": "Anna", "cognome": "Neri", "email": "anna.neri@esempio.it"}
        r = self.c.post(f"/invito/{codice}", data={**dati, "nuova": "annaneri2026!", "conferma": "annaneri2026!"})
        self.assertIn("non è abbastanza sicura", r.get_data(as_text=True))
        r = self.c.post(f"/invito/{codice}", data={**dati, "nuova": "Anna-Neri-2026", "conferma": "Anna-Neri-2026"})
        self.assertIn("nome o la tua email", r.get_data(as_text=True))
        r = self.c.post(f"/invito/{codice}", data={**dati, "nuova": "Piazzale-Verde-26", "conferma": "Piazzale-Verde-26"})
        self.assertEqual(r.status_code, 302)

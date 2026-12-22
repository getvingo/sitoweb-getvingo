"""13/12/2026: tipologie di Getvingo con i loro permessi, numero progressivo dei dealer, Nuovo dealer nella barra,
Utenze divise tra dipendenti e partner, pulsante per ridurre la barra fuori dall'<aside>."""
import unittest

from getvingo import funzioni, migrazioni, servizi
from getvingo.models import Organizzazione, Utente, db

from tests.test_flusso import TestConsoleGetvingo


class TestConsoleUtenze(TestConsoleGetvingo):
    def test_tipologia_di_getvingo_con_permessi_propri(self):
        # Ufficio logistica come Backoffice ma senza modificare i dati dell'auto e con le statistiche
        perm = {f"perm_{k}": "1" for k, v in funzioni.permessi_di_base("backoffice").items() if v and k != "modificare_auto"}
        self.c.post("/piattaforma/tipologie", data={"nome": "Ufficio logistica", "base": "backoffice", "con_permessi": "1",
                                                    "perm_statistiche": "1", **perm})
        with self.app.app_context():
            p = funzioni.permessi_globale("g1")
            self.assertFalse(p["modificare_auto"])
            self.assertTrue(p["statistiche"])
            self.assertTrue(p["predisporre"])
        pag = self.c.get("/piattaforma/tipologie").get_data(as_text=True)
        self.assertIn("Ufficio logistica", pag); self.assertIn("Cambia nome e permessi", pag)
        # accesa per il dealer: i permessi arrivano con lei
        self.c.post("/piattaforma/1/tipologia-globale", data={"chiave": "g1"})
        with self.app.app_context():
            org = db.session.get(Organizzazione, 1)
            self.assertFalse(funzioni.permessi(org, "g1")["modificare_auto"])
            self.assertTrue(funzioni.permessi(org, "g1")["statistiche"])
        # cambiati dopo e applicati ai dealer che l'hanno accesa
        self.c.post("/piattaforma/tipologie", data={"azione": "modifica", "chiave": "g1", "nome": "Logistica",
                                                    "con_permessi": "1", "perm_modificare_auto": "1", "applica": "1"})
        with self.app.app_context():
            org = db.session.get(Organizzazione, 1)
            self.assertTrue(funzioni.permessi(org, "g1")["modificare_auto"])
            self.assertFalse(funzioni.permessi(org, "g1")["statistiche"])
            self.assertEqual(funzioni.tipologie_globali()["g1"]["nome"], "Logistica")

    def test_tipologia_senza_scelta_dei_permessi_resta_come_la_base(self):
        self.c.post("/piattaforma/tipologie", data={"nome": "Lavaggio", "base": "preparatore"})
        with self.app.app_context():
            self.assertEqual(funzioni.permessi_globale("g1"), funzioni.permessi_di_base("preparatore"))

    def test_numero_progressivo_dei_dealer(self):
        with self.app.app_context():
            migrazioni.numera_dealer()
            db.session.commit()
            demo = servizi.crea_organizzazione("Demo X", "demo@x.it", "Xpassword9!")
            demo.demo_getvingo = True
            terza = servizi.crea_organizzazione("Terza Auto", "admin@terza.it", "Xpassword9!")
            migrazioni.numera_dealer()
            db.session.commit()
            orgs = Organizzazione.query.execution_options(tutte_le_organizzazioni=True).all()
            numeri = sorted(o.numero for o in orgs if o.numero)
            self.assertEqual(numeri, list(range(1, len(numeri) + 1)))  # senza buchi
            self.assertIsNone(db.session.get(Organizzazione, demo.id).numero)
            self.assertIsNone(next(o for o in orgs if o.piattaforma).numero)
            n_terza = db.session.get(Organizzazione, terza.id).numero
        self.assertIn(f"Dealer n. {n_terza}", self.c.get(f"/piattaforma/cliente/{terza.id}").get_data(as_text=True))

    def test_nuovo_dealer_nella_barra(self):
        pag = self.c.get("/piattaforma/clienti").get_data(as_text=True)
        # 14/12/2026, rifacimento fase 2: "Nuovo dealer" sta nel menu "+ Nuovo" in cima alla barra
        self.assertIn('class="bl-nuovo', pag)
        self.assertIn("<b>Dealer</b><small>ha già firmato", pag)  # 16/12/2026: + Nuovo a gruppi

    def test_utenze_dipendenti_e_partner_distinti(self):
        pag = self.c.get("/piattaforma/cliente/1?scheda=utenze").get_data(as_text=True)
        self.assertIn('id="dipendenti"', pag)
        self.assertIn('cs-blocco-par', pag)
        self.assertLess(pag.index('id="dipendenti"'), pag.index('id="ecosistema"'))

    def test_pulsante_riduci_sopra_il_profilo(self):
        # 14/12/2026: dentro la barra, appena sopra il profilo
        pag = self.c.get("/piattaforma/").get_data(as_text=True)
        self.assertLess(pag.index("data-riduci-barra"), pag.index('<details class="bl-utente">'))
        self.assertLess(pag.index('<details class="bl-utente">'), pag.index("</aside>"))


    def test_nuovo_ruolo_con_le_sezioni_che_vede(self):
        # 13/12/2026 sera: ruolo nuovo a piacere, con le sezioni del portale che vede e non vede
        self.c.post("/piattaforma/tipologie", data={"nome": "Piazzalista", "base": "consegne", "con_sezioni": "1",
                                                    "sez_trova_auto": "1", "sez_danni": "1"})
        with self.app.app_context():
            voce = funzioni.tipologie_globali()["g1"]
            self.assertEqual(voce["nome"], "Piazzalista")
            self.assertIn("statistiche", voce["spente"]); self.assertNotIn("trova_auto", voce["spente"])
        pag = self.c.get("/piattaforma/tipologie").get_data(as_text=True)
        self.assertIn("Piazzalista", pag); self.assertIn("Nuovo ruolo", pag)

    def test_nuovo_ruolo_per_i_partner(self):
        self.c.post("/piattaforma/tipologie", data={"nome": "Lavaggista esterno", "chi": "partner", "base": "consegne"})
        with self.app.app_context():
            self.assertEqual(funzioni.tipologie_globali()["g1"]["base"], "fornitore")


if __name__ == "__main__":
    unittest.main()

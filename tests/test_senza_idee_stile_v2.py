"""18/12/2026 sera: nuove idee tolte dal codice e stile "tracciamento" (design-definitivo-v2.txt) su tutto il portale.

- Le rotte delle idee (/nuove-idee/..., Cornice VIN, bindelle, proposta Nuovo aspetto) non esistono più: 404.
- Ogni mansione (admin, backoffice, consegne, preparatore, venditore, responsabile, partner) e il gestore della console
  aprono le loro pagine principali: 200, niente "None", niente traccia delle nuove idee.
- Dal computer il contenuto sta nel pannello bianco (classe "pannello-app", accordo con interfaccia) accanto alla
  barra laterale.
- Demo Getvingo dalla console, Ripristina, Veicoli di prova, Svuota, tocco dell'adesivo e Nuovo veicolo funzionano
  ancora senza i modelli tolti.
- Un dealer non vede mai i dati di un altro.

L'app con i dati demo si crea UNA volta per classe (setUpClass): le pagine si leggono soltanto.
"""
import re
import tempfile
import unittest

from flask import g

from getvingo import auth, create_app, demo, servizi
from getvingo.models import Ddt, Organizzazione, Sede, Tag, Utente, Veicolo, db

from tests.test_flusso import POS, VIN, Base, ClientConFirma, TestPiuClienti

COOKIE = "getvingo-schermo"
GESTORE = "console@getvingo.com"
URL_IDEE = ("/nuove-idee/comando", "/nuove-idee/leggi", "/nuove-idee/cv/X", "/nuove-idee/k/1-x",
            "/piattaforma/prova/aspetto")
# pagine principali di ogni mansione (dal menu di base, funzioni.MENU_DI_BASE, più le comuni)
PAGINE = {
    "admin": ["/", "/stock", "/lavorazioni", "/preparazione", "/ddt", "/danni", "/consegne", "/analisi", "/profilo",
              "/calendario", "/admin/", "/admin/sedi", "/admin/utenti", "/admin/aziende", "/admin/tag"],
    "ufficio": ["/", "/ddt", "/lavorazioni", "/stock", "/danni", "/preparazione", "/profilo"],
    "autista": ["/", "/ddt", "/preparazione", "/stock", "/profilo", "/miei-ddt"],
    "preparatore": ["/", "/preparazione", "/danni", "/stock", "/profilo"],
    "venditore": ["/", "/stock", "/ddt", "/consegne", "/profilo"],
    "responsabile": ["/", "/analisi", "/stock", "/preparazione", "/profilo"],
    "carrozzeria": ["/", "/ddt", "/profilo"],
}
PAGINE_CONSOLE = ["/piattaforma/", "/piattaforma/clienti", "/piattaforma/nuovi-clienti", "/piattaforma/incassi",
                  "/piattaforma/analisi", "/piattaforma/prova", "/piattaforma/sistema", "/piattaforma/registro",
                  "/piattaforma/vendite/demo", "/piattaforma/cliente/1"]
_NONE = re.compile(r"\bNone\b")


def _crea_app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://", "SECRET_KEY": "t", "CSRF_ATTIVO": False,
                      "FOTO_DIR": tempfile.mkdtemp(), "ARCHIVIO_DIR": tempfile.mkdtemp(), "POSTA_ATTIVA": False,
                      "GESTORI": GESTORE})
    app.test_client_class = ClientConFirma
    return app


def _crea_gestore(app):
    """Account della console Getvingo (come tests.test_flusso.TestConsoleGetvingo)."""
    from getvingo import console
    with app.app_context():
        piatt = console.piattaforma_org()
        g.org_id = piatt.id
        u = Utente(org_id=piatt.id, nome="Getvingo", email=GESTORE, ruolo="admin")
        u.imposta_password("pw")
        db.session.add(u)
        db.session.commit()


def _testo(html):
    return re.sub(r"<[^>]+>", " ", html)


class _ConDemo(unittest.TestCase):
    """Dati della demo (demo.carica) + gestore della console + Demo Getvingo creata dalla console. Una volta sola."""
    @classmethod
    def setUpClass(cls):
        cls.app = _crea_app()
        with cls.app.app_context():
            demo.carica()
        _crea_gestore(cls.app)
        auth._falliti.clear()
        c = cls.app.test_client()
        c.post("/login", data={"email": GESTORE, "password": "pw"})
        cls.esito_demo = c.post("/piattaforma/prova/nuova")
        from getvingo import console
        with cls.app.app_context():
            d = console.demo_getvingo()
            cls.demo_id = d.id if d else None

    def setUp(self):
        auth._falliti.clear()

    def come(self, chi, pc=True):
        c = self.app.test_client()
        email = GESTORE if chi == "gestore" else (chi if "@" in chi else f"{chi}@demo.it")
        r = c.post("/login", data={"email": email, "password": "pw" if chi == "gestore" else "demo"})
        self.assertEqual(r.status_code, 302, f"accesso di {email} non riuscito")
        if pc:
            c.set_cookie(COOKIE, "pc")
        return c

    def controlla(self, c, url, chi):
        r = c.get(url, follow_redirects=True)
        self.assertEqual(r.status_code, 200, f"{chi} {url}")
        html = r.get_data(as_text=True)
        self.assertNotRegex(_testo(html), _NONE, f"{chi} {url}: 'None' a video")
        self.assertNotIn('="None"', html, f"{chi} {url}: 'None' in un attributo")
        for traccia in ("nuove-idee", "Nuove idee", "nuove_idee"):
            self.assertNotIn(traccia, html, f"{chi} {url}: resta '{traccia}'")
        return html


class TestRotteDelleIdeeTolte(_ConDemo):
    def _sparita(self, r, url):
        """Dalla console un indirizzo che non esiste porta alla Panoramica (piattaforma.solo_console: ogni pagina
        che non è della console rimanda lì): vale come sparita. Mai 200 né 500."""
        if r.status_code == 302:
            self.assertTrue(r.headers["Location"].rstrip("/").endswith("/piattaforma"), (url, r.headers["Location"]))
        else:
            self.assertEqual(r.status_code, 404, url)

    def test_404_dal_gestore(self):
        c = self.come("gestore")
        for url in URL_IDEE:
            self._sparita(c.get(url), url)

    def test_404_dal_gestore_dentro_la_demo_getvingo(self):
        """Prima le idee giravano solo nella Demo Getvingo: lì soprattutto non devono più esserci."""
        self.assertIsNotNone(self.demo_id, "Demo Getvingo non creata")
        c = self.come("gestore")
        c.post(f"/piattaforma/{self.demo_id}/entra")
        try:
            for url in URL_IDEE:
                self.assertEqual(c.get(url).status_code, 404, url)
        finally:
            c.post("/piattaforma/torna")

    def test_404_dall_amministratore_del_dealer(self):
        c = self.come("admin")
        for url in URL_IDEE:
            self.assertEqual(c.get(url).status_code, 404, url)

    def test_niente_interruttori_delle_idee(self):
        c = self.come("gestore")
        self._sparita(c.post("/piattaforma/prova/idea", data={"chiave": "partner", "attiva": "0"}), "/piattaforma/prova/idea")
        self.assertNotIn("Le idee in prova", c.get("/piattaforma/prova").get_data(as_text=True))


class TestPagineDiOgniMansione(_ConDemo):
    def test_pagine_principali_per_ruolo(self):
        for chi, urls in PAGINE.items():
            c = self.come(chi)
            for url in urls:
                with self.subTest(chi=chi, url=url):
                    self.controlla(c, url, chi)

    def test_schede_dei_veicoli_e_dei_ddt(self):
        for chi in ("admin", "ufficio", "venditore", "carrozzeria"):
            c = self.come(chi)
            home = c.get("/", follow_redirects=True).get_data(as_text=True)
            lista = c.get("/ddt").get_data(as_text=True)
            schede = sorted(set(re.findall(r'href="(/veicolo/\d+)"', home)))[:4]
            schede += sorted(set(re.findall(r'href="(/ddt/\d+)"', lista)))[:4]
            for url in schede:
                with self.subTest(chi=chi, url=url):
                    self.controlla(c, url, chi)

    def test_pagine_della_console(self):
        c = self.come("gestore")
        for url in PAGINE_CONSOLE:
            with self.subTest(url=url):
                self.controlla(c, url, "gestore")

    def test_demo_si_apre_dalla_console(self):
        self.assertEqual(self.esito_demo.status_code, 302)
        self.assertIsNotNone(self.demo_id)
        c = self.come("gestore")
        pag = self.controlla(c, "/piattaforma/prova", "gestore")
        self.assertIn("Ripristina la demo", pag)
        self.assertIn(f"/piattaforma/{self.demo_id}/entra", c.get("/piattaforma/").get_data(as_text=True))
        r = c.post(f"/piattaforma/{self.demo_id}/entra")
        self.assertEqual(r.status_code, 302)
        try:
            for url in ("/", "/stock", "/ddt", "/lavorazioni", "/preparazione", "/danni"):
                with self.subTest(url=url):
                    self.controlla(c, url, "gestore nella demo")
        finally:
            c.post("/piattaforma/torna")


class TestStileTracciamento(_ConDemo):
    """design-definitivo-v2.txt §6: da computer barra laterale chiara + contenuto nel pannello bianco "pannello-app"."""
    def test_pannello_e_barra_laterale_per_ogni_mansione(self):
        for chi, urls in PAGINE.items():
            c = self.come(chi)
            for url in urls:
                with self.subTest(chi=chi, url=url):
                    html = c.get(url, follow_redirects=True).get_data(as_text=True)
                    self.assertIn('class="barra-laterale', html)
                    self.assertRegex(html, r'class="[^"]*\bpannello-app\b', "manca il pannello bianco")

    def test_pannello_anche_nella_console(self):
        c = self.come("gestore")
        for url in ("/piattaforma/", "/piattaforma/clienti", "/piattaforma/prova"):
            with self.subTest(url=url):
                html = c.get(url).get_data(as_text=True)
                self.assertIn('class="barra-laterale', html)
                self.assertRegex(html, r'class="[^"]*\bpannello-app\b', "manca il pannello bianco")

    def test_dal_telefono_le_pagine_si_aprono(self):
        for chi in ("autista", "preparatore", "carrozzeria"):
            c = self.come(chi, pc=False)
            with self.subTest(chi=chi):
                self.controlla(c, "/", chi + " (telefono)")


class TestDealerSeparati(_ConDemo):
    """Un dealer non vede mai i dati di un altro, nemmeno con lo stile nuovo."""
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with cls.app.app_context():
            g.org_id = 1
            v = Veicolo.query.first()
            cls.vid, cls.modello = v.id, v.modello
            cls.ddt_id = Ddt.query.first().id
            cls.org2 = servizi.crea_organizzazione("Altra Auto S.r.l.", "admin@altra.it", "Xpassword2!").id
            db.session.commit()

    def test_l_altro_dealer_non_vede_niente(self):
        c = self.app.test_client()
        c.post("/login", data={"email": "admin@altra.it", "password": "Xpassword2!"})
        c.set_cookie(COOKIE, "pc")
        self.assertEqual(c.get(f"/veicolo/{self.vid}").status_code, 404)
        self.assertEqual(c.get(f"/ddt/{self.ddt_id}").status_code, 404)
        for url in ("/", "/stock", "/ddt", "/lavorazioni", "/preparazione", "/danni"):
            with self.subTest(url=url):
                html = self.controlla(c, url, "admin altro dealer")
                self.assertNotIn(f'href="/veicolo/{self.vid}"', html)
                self.assertNotIn("Concessionaria Demo", html)
        r = c.get("/api/trova?q=" + self.modello)
        if r.status_code == 200:
            d = r.get_json()
            self.assertEqual((d.get("auto"), d.get("ddt")), ([], []))

    def test_l_amministratore_demo_non_entra_nella_demo_getvingo(self):
        c = self.come("admin")
        self.assertNotEqual(c.post(f"/piattaforma/{self.demo_id}/entra").status_code, 302)
        self.assertEqual(c.get("/piattaforma/prova").status_code, 404)


class TestDemoDallaConsole(unittest.TestCase):
    """Ripristina e Veicoli di prova (aggiungi/togli) della Demo Getvingo senza i modelli tolti."""
    @classmethod
    def setUpClass(cls):
        cls.app = _crea_app()
        with cls.app.app_context():
            db.create_all()
            db.session.add(Organizzazione(id=1, nome="Test S.r.l."))
            db.session.commit()
        _crea_gestore(cls.app)

    def setUp(self):
        auth._falliti.clear()
        self.c = self.app.test_client()
        self.c.post("/login", data={"email": GESTORE, "password": "pw"})

    def _veicoli(self, demo_id):
        with self.app.app_context():
            return Veicolo.query.filter_by(org_id=demo_id).execution_options(tutte_le_organizzazioni=True).count()

    def test_crea_ripristina_togli_e_aggiungi_veicoli(self):
        from getvingo import console
        self.assertEqual(self.c.post("/piattaforma/prova/nuova").status_code, 302)
        with self.app.app_context():
            demo_id = console.demo_getvingo().id
        prima = self._veicoli(demo_id)
        self.assertGreater(prima, 5)
        r = self.c.post("/piattaforma/prova/ripristina", follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("non caricati", r.get_data(as_text=True))
        self.assertIn("ripristinata", r.get_data(as_text=True))
        self.assertEqual(self._veicoli(demo_id), prima)
        # Veicoli di prova: togli (demo vuota) e aggiungi di nuovo
        r = self.c.post("/piattaforma/prova/veicoli", data={"azione": "togli"}, follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self._veicoli(demo_id), 0)
        r = self.c.post("/piattaforma/prova/veicoli", data={"azione": "aggiungi"}, follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("non caricati", r.get_data(as_text=True))
        self.assertGreater(self._veicoli(demo_id), 5)
        # e si entra ancora nella demo
        self.assertEqual(self.c.post(f"/piattaforma/{demo_id}/entra").status_code, 302)
        self.assertEqual(self.c.get("/stock").status_code, 200)
        self.c.post("/piattaforma/torna")


class TestSvuotaSenzaModelliTolti(TestPiuClienti):
    """Gestione → Svuota per un nuovo test, come tests.test_flusso.TestSvuota (solo la propria concessionaria)."""
    test_dati_separati_e_numerazione_ddt_propria = None
    test_email_unica_su_tutto_il_portale = None

    def test_svuota_e_veicoli_di_prova(self):
        self.dealer_di_test()
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        self.assertEqual(self.c.get("/admin/svuota").status_code, 200)
        r = self.c.post("/admin/svuota", data={"conferma": "SVUOTA"}, follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn("Portale svuotato", r.get_data(as_text=True))
        tutte = {"tutte_le_organizzazioni": True}
        with self.app.app_context():
            self.assertEqual(Veicolo.query.filter_by(org_id=1).execution_options(**tutte).count(), 0)
            self.assertEqual(Tag.query.filter_by(codice="ZZZZ9999").execution_options(**tutte).count(), 1)
        # Carica veicoli di prova e svuota di nuovo
        r = self.c.post("/admin/prova", follow_redirects=True)
        self.assertIn("Veicoli di prova caricati", r.get_data(as_text=True))
        r = self.c.post("/admin/svuota", data={"conferma": "SVUOTA"}, follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        with self.app.app_context():
            self.assertEqual(Veicolo.query.count(), 0)
            self.assertTrue(Sede.query.filter_by(nome="Sede A").count())


    def test_svuota_con_le_tabelle_rimaste_delle_idee(self):
        """Online (Postgres) le tabelle delle idee restano senza modello e rimandano ai veicoli: lo svuotamento deve
        toglierne prima le righe, altrimenti si ferma sulle chiavi esterne (qui con le chiavi esterne accese)."""
        from sqlalchemy import text
        self.dealer_di_test()
        vid = self.abbina()
        with self.app.app_context():
            db.session.execute(text("CREATE TABLE cornice_vin (id INTEGER PRIMARY KEY, org_id INTEGER NOT NULL "
                                    "REFERENCES organizzazione(id), veicolo_id INTEGER REFERENCES veicolo(id), seriale TEXT)"))
            db.session.execute(text("CREATE TABLE riepilogo_giornata (id INTEGER PRIMARY KEY, org_id INTEGER NOT NULL, "
                                    "utente_id INTEGER REFERENCES utente(id))"))
            db.session.execute(text("INSERT INTO cornice_vin (org_id, veicolo_id, seriale) VALUES (1, :v, 'GV-AAAA-01'), "
                                    "(:o2, NULL, 'GV-BBBB-02')"), {"v": vid, "o2": self.org2})
            db.session.execute(text("INSERT INTO riepilogo_giornata (org_id, utente_id) VALUES (1, 1)"))
            db.session.commit()
            db.session.execute(text("PRAGMA foreign_keys=ON"))  # fuori da una transazione, se no non vale
            db.session.commit()
            self.assertEqual(db.session.execute(text("PRAGMA foreign_keys")).scalar(), 1)
        r = self.c.post("/admin/svuota", data={"conferma": "SVUOTA"}, follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn("Portale svuotato", r.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(db.session.execute(text("SELECT org_id FROM cornice_vin")).scalars().all(), [self.org2])
            self.assertEqual(Veicolo.query.filter_by(org_id=1).execution_options(tutte_le_organizzazioni=True).count(), 0)


class TestEliminaConTabelleRimaste(Base):
    """Elimina un veicolo (o un account) che ha ancora righe nelle tabelle rimaste delle idee (Cornice VIN della Demo
    nuove idee, online su Postgres): non deve finire in errore sulle chiavi esterne."""
    def _tabelle(self, vid):
        from sqlalchemy import text
        with self.app.app_context():
            db.session.execute(text("CREATE TABLE cornice_vin (id INTEGER PRIMARY KEY, org_id INTEGER NOT NULL, "
                                    "veicolo_id INTEGER REFERENCES veicolo(id), seriale TEXT)"))
            db.session.execute(text("INSERT INTO cornice_vin (org_id, veicolo_id, seriale) VALUES (1, :v, 'GV-AAAA-01')"),
                               {"v": vid})
            db.session.commit()
            db.session.execute(text("PRAGMA foreign_keys=ON"))
            db.session.commit()
            self.assertEqual(db.session.execute(text("PRAGMA foreign_keys")).scalar(), 1)

    def test_elimina_veicolo_con_cornice_rimasta(self):
        vid = self.abbina()
        self._tabelle(vid)
        r = self.c.post(f"/veicolo/{vid}/elimina")
        self.assertEqual(r.status_code, 302)
        with self.app.app_context():
            self.assertIsNone(db.session.get(Veicolo, vid))


class TestToccoENuovoVeicolo(Base):
    """Il tocco dell'adesivo NFC e Nuovo veicolo funzionano ancora (come in tests.test_flusso)."""
    def test_nuovo_veicolo_dal_primo_tocco(self):
        self.entra("autista")
        r = self.c.post("/t/ABCD2345", data=POS)
        self.assertEqual(r.status_code, 302)
        self.assertIn("/abbina/ABCD2345", r.headers["Location"])
        self.entra("admin")
        pag = self.c.get("/abbina/ABCD2345")
        self.assertEqual(pag.status_code, 200)
        self.assertIn("Leggi il VIN", pag.get_data(as_text=True))
        vid = self.abbina()
        with self.app.app_context():
            v = db.session.get(Veicolo, vid)
            self.assertEqual((v.vin, v.modello), (VIN, "Golf"))
        self.assertEqual(self.c.get(f"/veicolo/{vid}").status_code, 200)

    def test_tocco_apre_il_veicolo(self):
        vid = self.abbina()
        self.entra("autista")
        r = self.c.post("/t/ABCD2345", data=POS)
        self.assertIn(f"/veicolo/{vid}/tocco", r.headers["Location"])
        pagina = self.c.get(f"/veicolo/{vid}/tocco")
        self.assertEqual(pagina.status_code, 200)
        html = pagina.get_data(as_text=True)
        self.assertIn("Dove la porti?", html)
        self.assertNotIn("nuove-idee", html)
        self.assertNotIn("Cornice", html)

    def test_primo_tocco_col_numero_di_serie(self):
        uid = "04A23B1C5D6E80"
        r = self.c.get(f"/t?uid={uid}")
        self.assertEqual(r.status_code, 302)
        with self.app.app_context():
            codice = Tag.query.filter_by(uid=uid).one().codice
        self.assertIn(f"/abbina/{codice}", self.c.post(f"/t/{codice}", data=POS).headers["Location"])


if __name__ == "__main__":
    unittest.main()

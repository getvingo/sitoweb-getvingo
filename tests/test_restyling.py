"""14/12/2026: rifacimento Liquid Glass fase 1 (accesso, Richiedi una demo, catalogo dei componenti, Veicoli in stock)."""
from getvingo import auth
from getvingo import db
from getvingo.models import Prospect, Veicolo

from tests.test_flusso import Base

DEMO = {"concessionaria": "Autosalone Rossi", "nome": "Mario Rossi", "email": "mario@rossi.it", "telefono": "333 1234567",
        "comune": "Treviso", "veicoli": "80", "messaggio": "Abbiamo due sedi", "consenso": "1"}


class TestAccesso(Base):
    def test_accesso_senza_link_alla_demo(self):
        # 22/12/2026, richiesta di Enrico: tolto "Non hai un account? Richiedi una demo" dall'accesso (la pagina resta)
        self.c.post("/logout")
        for url in ("/", "/login"):
            pagina = self.c.get(url).get_data(as_text=True)
            self.assertNotIn('href="/richiedi-demo"', pagina)
            self.assertIn("Password dimenticata?", pagina)
            self.assertIn("Accedi con link d'invito", pagina)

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
            self.assertTrue(p.dal_sito)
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

    def test_targa_e_telaio_staccati(self):
        """27/12/2026: nella carta la targa è un riquadro suo, non più attaccata al telaio con un punto."""
        self.abbina()
        with self.app.app_context():
            v = Veicolo.query.first()
            v.targa, v.posizione_da_aggiornare = "GH482KL", True
            db.session.commit()
            vid = v.id
        pagina = self.c.get("/stock").get_data(as_text=True)
        self.assertIn('<small class="identita-auto"><span class="targa-chip">GH482KL</span><span class="vin vin-in-auto">', pagina)
        self.assertNotIn("GH482KL ·", pagina)
        scheda = self.c.get(f"/veicolo/{vid}").get_data(as_text=True)
        self.assertIn('class="auto-identita"', scheda)
        self.assertIn('<span class="da-fare-ora">Da aggiornare</span>', scheda)


class TestNavigazioneFase2(Base):
    """14/12/2026, fase 2: menu del dealer approvato, veicoli per stato in cima allo stock, ricerca ⌘K."""
    def test_barra_senza_veicoli_per_stato_e_stati_nello_stock(self):
        home = self.c.get("/").get_data(as_text=True)
        self.assertNotIn('class="bl-stati"', home)
        self.assertNotIn("data-apri-palette", home)  # 26/12/2026: via il pulsante Cerca, resta ⌘K
        self.assertIn('id="palette"', home)
        self.assertIn('id="scorciatoie"', home)
        stock = self.c.get("/stock").get_data(as_text=True)
        self.assertIn('class="stati-stock"', stock)
        self.assertIn("In viaggio", stock)

    def test_ordine_delle_voci(self):
        home = self.c.get("/").get_data(as_text=True)
        barra = home[home.index('class="bl-menu"'):home.index('</nav>', home.index('class="bl-menu"'))]
        posti = [barra.index(">" + n + "<") for n in ("Home", "Veicoli in stock", "Lavorazioni", "Preparazioni", "DDT", "Danni")]
        self.assertEqual(posti, sorted(posti))
        self.assertLess(barra.index("bl-linea"), barra.index(">Danni<"))

    def test_azioni_della_ricerca_per_l_amministratore(self):
        home = self.c.get("/").get_data(as_text=True)
        self.assertIn("Nuovo veicolo", home)
        self.assertIn("/admin/sedi", home[home.index('id="palette-azioni"'):])
        self.entra("ufficio")
        home = self.c.get("/").get_data(as_text=True)
        self.assertNotIn("/admin/sedi", home[home.index('id="palette-azioni"'):])

    def test_partner_ha_la_ricerca_senza_oggetti(self):
        self.entra("carr")
        pagina = self.c.get("/").get_data(as_text=True)
        self.assertIn('data-api=""', pagina)


class TestConsoleFase2(Base):
    def setUp(self):  # come tests.test_flusso.TestConsoleGetvingo, senza rieseguirne i test
        super().setUp()
        self.app.config.update(POSTA_ATTIVA=False, GESTORI="console@getvingo.com,admin@t.it")
        with self.app.app_context():
            from flask import g
            from getvingo import console, servizi
            from getvingo.models import Utente, db
            servizi.crea_organizzazione("Altra Auto S.r.l.", "admin@altra.it", "Xpassword2!")
            piatt = console.piattaforma_org()
            g.org_id = piatt.id
            u = Utente(org_id=piatt.id, nome="Getvingo", email="console@getvingo.com", ruolo="admin")
            u.imposta_password("pw")
            db.session.add(u)
            db.session.commit()
        self.c.post("/logout")
        self.c.post("/login", data={"email": "console@getvingo.com", "password": "pw"})

    def test_barra_della_console_corta_con_nuovo(self):
        pagina = self.c.get("/piattaforma/").get_data(as_text=True)
        barra = pagina[pagina.index('class="bl-menu"'):pagina.index('</nav>', pagina.index('class="bl-menu"'))]
        for voce in ("Panoramica", "Nuovi clienti", "Dealer", "Ricavi", "Analisi", "Demo Getvingo", "Demo per i clienti", "Impostazioni"):
            self.assertIn("<span>" + voce + "</span>", barra)
        for vecchia in ("<span>In prova</span>", "<span>Sospesi</span>", "<span>Pacchetti e prezzi</span>", "<span>Nuovo ruolo</span>"):
            self.assertNotIn(vecchia, barra)
        self.assertIn('class="bl-nuovo', barra)
        self.assertIn("<b>Dealer</b>", barra)  # 16/12/2026: + Nuovo a gruppi (Clienti · Dealer)

    def test_fasi_come_segmentato_in_dealer(self):
        pagina = self.c.get("/piattaforma/clienti?fase=attivi").get_data(as_text=True)
        self.assertIn("cs-sottomenu", pagina)
        for fase in ("Attivi e a rischio", "Sospesi"):  # 16/12/2026: avvio e prova stanno in Nuovi clienti
            self.assertIn(fase, pagina)
        self.assertEqual(self.c.get("/piattaforma/clienti?fase=prova").status_code, 302)
        self.assertIn("Pacchetti e prezzi", self.c.get("/piattaforma/incassi").get_data(as_text=True))

    def test_due_demo_prove_e_come_i_dealer(self):
        """15/12/2026: accanto alla Demo GETVINGO (prove) la demo come i dealer, col pacchetto scelto e senza strumenti."""
        from getvingo import console, funzioni, vendite
        from getvingo.models import Organizzazione, Piano, db
        with self.app.app_context():
            vendite.crea_pacchetti()
            db.session.commit()
            start = Piano.query.filter_by(nome="Start").one().id
            maxi = Piano.query.filter_by(nome="Max").one().id
        self.c.post("/piattaforma/prova/nuova")
        r = self.c.post("/piattaforma/prova/dealer/nuova", data={"piano_id": maxi}, follow_redirects=True)
        self.assertIn("Demo come i dealer creata col pacchetto Max", r.get_data(as_text=True))
        with self.app.app_context():
            prove, dealer = console.demo_getvingo(), console.demo_dealer()
            self.assertIsNotNone(prove)
            self.assertNotEqual(prove.id, dealer.id)
            self.assertTrue(dealer.prova and dealer.demo_getvingo and dealer.demo_valida and not dealer.di_test)
            self.assertFalse(dealer.firme_facoltative)
            self.assertEqual(dealer.piano, "Max")
            self.assertFalse(funzioni.stato(dealer)["strumenti_test"])
            dealer_id = dealer.id
            self.assertNotIn(dealer_id, [o.id for o in console.concessionarie_test()])
        pagina = self.c.get("/piattaforma/prova?scheda=dealer").get_data(as_text=True)
        self.assertIn(">Start</button>", pagina)  # 23/12/2026: segmentato del pacchetto con i soli nomi
        self.assertIn("Apri la versione attuale", pagina)
        self.c.post("/piattaforma/prova/dealer/pacchetto", data={"piano_id": start})
        with self.app.app_context():
            self.assertEqual(db.session.get(Organizzazione, dealer_id).piano, "Start")
        # una sola demo come i dealer
        self.assertIn("esiste già", self.c.post("/piattaforma/prova/dealer/nuova", data={"piano_id": start},
                                                follow_redirects=True).get_data(as_text=True))
        # il ripristino della demo come i dealer non tocca la Demo GETVINGO e tiene il pacchetto
        r = self.c.post("/piattaforma/prova/ripristina", data={"quale": "dealer"}, follow_redirects=True)
        self.assertIn("Demo come i dealer ripristinata", r.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(db.session.get(Organizzazione, dealer_id).piano, "Start")
        self.assertEqual(self.c.post(f"/piattaforma/entra/{dealer_id}").status_code, 302)

    def test_ricerca_della_console(self):
        r = self.c.get("/piattaforma/api/cerca?q=altra").get_json()
        self.assertEqual([d["titolo"] for d in r["dealer"]], ["Altra Auto S.r.l."])
        self.assertEqual(self.c.get("/piattaforma/api/cerca?q=a").get_json(), {"dealer": [], "schede": [], "account": [], "partner": [], "proposte": [], "pacchetti": []})
        # 16/12/2026: con un dealer trovato anche le sue schede; account cercati per nome o email
        r = self.c.get("/piattaforma/api/cerca?q=altra").get_json()
        self.assertIn("Altra Auto S.r.l. · Prezzo", [d["titolo"] for d in r["schede"]])
        self.assertTrue(any("admin@altra.it" in d["sotto"] for d in r["account"]))
        self.c.post("/logout")
        self.c.post("/login", data={"email": "ufficio@t.it", "password": "pw"})
        self.assertNotEqual(self.c.get("/piattaforma/api/cerca?q=altra").status_code, 200)


from tests.test_flusso import TestPiuClienti as _PiuClienti, VIN  # noqa: E402


class TestDemoGetvingoBeta(TestConsoleFase2):
    """23/12/2026, richiesta di Enrico: demo per i clienti divise da quelle di Getvingo; Versione attuale e Beta con una
    utenza di prova per mansione e i pacchetti; le tre funzioni nuove della ricerca solo nella Beta."""
    test_due_demo_prove_e_come_i_dealer = test_fasi_come_segmentato_in_dealer = test_ricerca_della_console = None

    def _prepara(self):
        from getvingo import console, vendite
        from getvingo.models import Piano, db
        with self.app.app_context():
            vendite.crea_pacchetti()
            db.session.commit()
            self.piani = {p.nome: p.id for p in Piano.query}
        self.c.post("/piattaforma/prova/nuova")
        self.c.post("/piattaforma/prova/dealer/nuova", data={"piano_id": self.piani["Pro"]})
        with self.app.app_context():
            return console.demo_getvingo().id, console.demo_dealer().id

    def test_menu_separati(self):
        barra = self.c.get("/piattaforma/prova").get_data(as_text=True)
        self.assertIn("<span>Demo Getvingo</span>", barra)
        self.assertIn("<span>Demo per i clienti</span>", barra)
        self.assertNotIn("Onboarding clienti", barra)
        self.assertNotIn("cs-sottomenu", self.c.get("/piattaforma/vendite/demo").get_data(as_text=True))

    def test_vedi_come_ogni_mansione_nelle_due_demo(self):
        beta_id, attuale_id = self._prepara()
        for quale, scheda in (("beta", ""), ("dealer", "?scheda=dealer")):
            pagina = self.c.get("/piattaforma/prova" + scheda).get_data(as_text=True)
            self.assertIn("Vedi come", pagina)
            # con Pro la versione attuale non ha il Responsabile commerciale (solo Max)
            for ruolo in ("admin", "backoffice", "consegne", "fornitore") + (("resp_commerciale",) if quale == "beta" else ()):
                r = self.c.post("/piattaforma/prova/come", data={"quale": quale, "ruolo": ruolo})
                self.assertEqual(r.status_code, 302, (quale, ruolo))
                home = self.c.get("/", follow_redirects=True).get_data(as_text=True)
                self.assertIn("vedi come", home, (quale, ruolo))
                self.assertIn("Torna alla console Getvingo", home)
                self.assertIn(("Beta" if quale == "beta" else "Versione attuale") + " · <b>", home)
                self.assertEqual(self.c.post("/piattaforma/torna").status_code, 302)
        # da dentro si passa a un'altra utenza senza tornare alla console
        self.c.post("/piattaforma/prova/come", data={"quale": "beta", "ruolo": "consegne"})
        self.c.post("/piattaforma/prova/come", data={"ruolo": "preparatore"})
        with self.app.app_context():
            from getvingo.models import Utente
            u = Utente.query.filter(Utente.email == f"vedi-preparatore-{beta_id}@prova.getvingo.invalid") \
                .execution_options(tutte_le_organizzazioni=True).one()
            self.assertEqual(u.org_id, beta_id)
        r = self.c.post("/piattaforma/torna")
        self.assertIn("/piattaforma/prova", r.headers["Location"])
        # la versione attuale con Start non ha il preparatore
        self.c.post("/piattaforma/prova/dealer/pacchetto", data={"piano_id": self.piani["Start"]})
        r = self.c.post("/piattaforma/prova/come", data={"quale": "dealer", "ruolo": "preparatore"}, follow_redirects=True)
        self.assertIn("non è compresa nel pacchetto", r.get_data(as_text=True))
        # un dealer vero non si apre con un'utenza di prova
        with self.app.app_context():
            from getvingo.models import Organizzazione, db
            o = Organizzazione.query.filter_by(nome="Altra Auto S.r.l.").one()
            o.assistenza_consentita = True
            db.session.commit()
            altra = o.id
        self.c.post(f"/piattaforma/{altra}/entra")
        self.assertIn("Supporto Getvingo", self.c.get("/stock").get_data(as_text=True))
        self.assertEqual(self.c.post("/piattaforma/prova/come", data={"ruolo": "backoffice"}).status_code, 404)

    def test_funzioni_nuove_solo_nella_beta(self):
        beta_id, attuale_id = self._prepara()
        # Beta, tutto acceso: niente barra nella Home, Chiedi a Getvingo in fondo alla barra
        self.c.post("/piattaforma/prova/dealer/pacchetto", data={"quale": "beta", "piano_id": "tutto"})
        self.c.post("/piattaforma/prova/come", data={"quale": "beta", "ruolo": "admin"})
        home = self.c.get("/?panoramica=1").get_data(as_text=True)
        self.assertNotIn('id="chiedi-pc"', home.split('id="foglio-chiedi"')[0])
        self.assertIn('bl-chiedi-alto', home)
        self.assertIn("Chiedi a Getvingo</span><kbd data-tasto-g>", home)  # il Cerca in cima è l'assistente, ⌘G
        self.assertNotIn("data-apri-palette aria-keyshortcuts", home)
        self.c.post("/piattaforma/torna")
        # Beta con Start: niente assistente
        self.c.post("/piattaforma/prova/dealer/pacchetto", data={"quale": "beta", "piano_id": self.piani["Start"]})
        self.c.post("/piattaforma/prova/come", data={"quale": "beta", "ruolo": "admin"})
        self.assertNotIn('bl-chiedi-alto', self.c.get("/?panoramica=1").get_data(as_text=True))
        self.c.post("/piattaforma/torna")
        # Beta con Max: di nuovo
        self.c.post("/piattaforma/prova/dealer/pacchetto", data={"quale": "beta", "piano_id": self.piani["Max"]})
        self.c.post("/piattaforma/prova/come", data={"quale": "beta", "ruolo": "admin"})
        self.assertIn('bl-chiedi-alto', self.c.get("/?panoramica=1").get_data(as_text=True))
        self.c.post("/piattaforma/torna")
        # Versione attuale (anche Max): come oggi
        self.c.post("/piattaforma/prova/dealer/pacchetto", data={"piano_id": self.piani["Max"]})
        self.c.post("/piattaforma/prova/come", data={"quale": "dealer", "ruolo": "admin"})
        home = self.c.get("/?panoramica=1").get_data(as_text=True)
        self.assertIn('id="chiedi-pc"', home)
        self.assertNotIn('bl-chiedi-alto', home)


class TestSicurezzaFase8(_PiuClienti):
    """Fase 8: ricerca ⌘K isolata tra dealer e intestazioni di sicurezza."""
    # i test ereditati girano già in test_flusso: qui solo i nuovi
    test_dati_separati_e_numerazione_ddt_propria = None
    test_email_unica_su_tutto_il_portale = None

    def test_ricerca_non_trova_i_dati_di_un_altro_dealer(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        mio = self.c.get("/api/trova?q=golf").get_json()
        self.assertTrue(mio["auto"])
        self.c.post("/logout")
        self.c.post("/login", data={"email": "admin@altra.it", "password": "Xpassword2!"})
        for q in ("golf", VIN[-6:], "abcd23", "1/"):
            r = self.c.get("/api/trova?q=" + q).get_json()
            self.assertEqual((r["auto"], r["ddt"], r["adesivi"]), ([], [], []), q)

    def test_intestazioni_di_sicurezza(self):
        r = self.c.get("/")
        csp = r.headers.get("Content-Security-Policy", "")
        for parte in ("object-src 'none'", "base-uri 'self'", "frame-ancestors 'none'", "form-action 'self'"):
            self.assertIn(parte, csp)
        self.assertIn("geolocation=(self)", r.headers.get("Permissions-Policy", ""))
        self.assertNotIn("Strict-Transport-Security", r.headers)
        r = self.c.get("/", headers={"X-Forwarded-Proto": "https"})
        self.assertIn("max-age=", r.headers.get("Strict-Transport-Security", ""))

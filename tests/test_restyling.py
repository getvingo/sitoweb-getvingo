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


class TestNavigazioneFase2(Base):
    """14/12/2026, fase 2: menu del dealer approvato, veicoli per stato in cima allo stock, ricerca ⌘K."""
    def test_barra_senza_veicoli_per_stato_e_stati_nello_stock(self):
        home = self.c.get("/").get_data(as_text=True)
        self.assertNotIn('class="bl-stati"', home)
        self.assertIn("data-apri-palette", home)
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
            servizi.crea_organizzazione("Altra Auto S.r.l.", "admin@altra.it", "password2")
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
        for voce in ("Panoramica", "Nuovi clienti", "Dealer", "Ricavi", "Analisi", "Demo", "Impostazioni"):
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

    def test_proposta_nuovo_aspetto_nella_demo(self):
        """15/12/2026: proposta di aspetto in Demo, solo per la console, con le quattro viste e i dati segnati Demo."""
        r = self.c.get("/piattaforma/prova/aspetto")
        self.assertEqual(r.status_code, 200)
        pagina = r.get_data(as_text=True)
        for vista in ('data-pz="tel"', 'data-pz="comando"', 'data-pz="veicolo"', 'data-pz="numeri"'):
            self.assertIn(vista, pagina)
        self.assertIn("Demo · dati di esempio", pagina)
        self.assertNotIn("None", pagina[pagina.index('class="pz"'):])
        self.assertIn("Nuovo aspetto (proposta)", self.c.get("/piattaforma/prova").get_data(as_text=True))
        self.c.post("/logout")
        self.c.post("/login", data={"email": "ufficio@t.it", "password": "pw"})
        self.assertNotEqual(self.c.get("/piattaforma/prova/aspetto").status_code, 200)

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
        self.assertIn("Come un dealer Start", pagina)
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

    def test_demo_nuove_idee_solo_nella_demo_getvingo(self):
        """15/12/2026: la proposta Nuovo aspetto gira coi dati veri solo nella Demo nuove idee (Demo Getvingo)."""
        from getvingo import console, vendite
        from getvingo.models import Piano, RiepilogoGiornata, db
        with self.app.app_context():
            vendite.crea_pacchetti()
            db.session.commit()
            maxi = Piano.query.filter_by(nome="Max").one().id
        self.c.post("/piattaforma/prova/nuova")
        self.c.post("/piattaforma/prova/dealer/nuova", data={"piano_id": maxi})
        with self.app.app_context():
            prove, attuale = console.demo_getvingo().id, console.demo_dealer().id
        menu = self.c.get("/piattaforma/prova").get_data(as_text=True)
        for nome in ("Versione attuale", "Nuove idee", "Onboarding clienti"):
            self.assertIn(nome, menu)
        self.c.post(f"/piattaforma/{prove}/entra")
        for url in ("/nuove-idee/comando", "/nuove-idee/numeri", "/nuove-idee/numeri?giorni=30", "/nuove-idee/veicolo",
                    "/nuove-idee/veicolo?q=golf", "/nuove-idee/riepilogo", "/nuove-idee/flusso", "/nuove-idee/stock-fermo",
                    "/nuove-idee/stock-fermo?oltre=0"):
            r = self.c.get(url)
            self.assertEqual(r.status_code, 200, (url, r.headers.get("Location")))
        home = self.c.get("/").get_data(as_text=True)
        self.assertIn("pz-app", home)
        self.assertIn("Centro di comando", home)
        r = self.c.post("/nuove-idee/riepilogo/nota", data={"testo": "Bisarca arrivata alle 11"}).get_json()
        self.assertTrue(r["ok"])
        r = self.c.post("/nuove-idee/riepilogo", data={"azione": "invia", "c_ddt": "7", "note": "Tutto ok", "ritardi": "1"},
                        follow_redirects=True)
        self.assertIn("Riepilogo inviato", r.get_data(as_text=True))
        self.assertIn("Tutto ok", r.get_data(as_text=True))  # nel testo da condividere
        with self.app.app_context():
            rep = RiepilogoGiornata.query.execution_options(tutte_le_organizzazioni=True).one()
            self.assertEqual(rep.org_id, prove)
            self.assertIsNotNone(rep.inviato_at)
            self.assertEqual(rep.note, "Tutto ok")
        # la versione attuale resta com'è
        self.c.post("/piattaforma/torna")
        self.c.post(f"/piattaforma/{attuale}/entra")
        for url in ("/nuove-idee/comando", "/nuove-idee/flusso", "/nuove-idee/stock-fermo", "/nuove-idee/inventario",
                    "/nuove-idee/consegne", "/nuove-idee/partner"):
            self.assertEqual(self.c.get(url).status_code, 404, url)
        home = self.c.get("/").get_data(as_text=True)
        self.assertNotIn("pz-app", home)
        self.assertNotIn("Centro di comando", home)

    def test_nuove_idee_inventario_consegne_partner(self):
        """15/12/2026, terza tornata: Conta lo stock, Giro delle consegne con verbale firmato, Pagella dei partner."""
        from getvingo import console
        from getvingo.models import Inventario, Sede, Tag, Veicolo, VerbaleConsegna, adesso, db
        self.c.post("/piattaforma/prova/nuova")
        with self.app.app_context():
            prove = console.demo_getvingo().id
        self.c.post(f"/piattaforma/{prove}/entra")
        for url in ("/nuove-idee/inventario", "/nuove-idee/consegne", "/nuove-idee/partner"):
            self.assertEqual(self.c.get(url).status_code, 200, url)
        # inventario: avvio, un tocco letto dal telefono, chiusura
        self.c.post("/nuove-idee/inventario/avvia", data={"sede_id": ""})
        with self.app.app_context():
            tag = (Tag.query.execution_options(tutte_le_organizzazioni=True).join(Veicolo, Tag.veicolo_id == Veicolo.id)
                   .filter(Tag.org_id == prove, Veicolo.stato == "in_sede").first())
            codice, vid = tag.codice, tag.veicolo_id
            partner = Sede.query.execution_options(tutte_le_organizzazioni=True).filter(
                Sede.org_id == prove, Sede.tipo.in_(Sede.FORNITORI), Sede.sede_rif_id.is_(None)).first().id
        r = self.c.post("/nuove-idee/inventario/tocco", data={"link": f"https://getvingo.com/t/{codice}", "serie": ""}).get_json()
        self.assertTrue(r["ok"], r)
        self.assertGreaterEqual(r["trovati"], 1)
        self.assertEqual(self.c.post("/nuove-idee/inventario/tocco", data={"link": "https://x.it/t/NOPE-9", "serie": ""}).status_code, 404)
        self.assertIn("Da cercare", self.c.get("/nuove-idee/inventario?parziale=1").get_data(as_text=True))
        with self.app.app_context():
            inv = Inventario.query.execution_options(tutte_le_organizzazioni=True).one()
        r = self.c.post(f"/nuove-idee/inventario/{inv.id}/chiudi", follow_redirects=True)
        self.assertIn("Giro chiuso", r.get_data(as_text=True))
        with self.app.app_context():
            inv = Inventario.query.execution_options(tutte_le_organizzazioni=True).one()
            self.assertIn(vid, inv.esito["trovati"])
        # consegna: verbale firmato e PDF
        with self.app.app_context():
            v = Veicolo.query.execution_options(tutte_le_organizzazioni=True).filter_by(id=vid).one()
            v.consegna_prevista_at = adesso().replace(hour=23, minute=0)
            db.session.commit()
        self.assertIn("Verbale da firmare", self.c.get("/nuove-idee/consegne").get_data(as_text=True))
        firma = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
        r = self.c.post(f"/nuove-idee/consegne/{vid}", data={"cliente": "Mario Rossi", "km": "12", "controlli": ["targa", "chiavi"],
                                                              "firma": ""}, follow_redirects=True)
        self.assertIn("Manca la firma", r.get_data(as_text=True))
        r = self.c.post(f"/nuove-idee/consegne/{vid}", data={"cliente": "Mario Rossi", "km": "12", "controlli": ["targa", "chiavi", "x"],
                                                              "firma": firma}, follow_redirects=True)
        self.assertIn("Verbale firmato", r.get_data(as_text=True))
        with self.app.app_context():
            vb = VerbaleConsegna.query.execution_options(tutte_le_organizzazioni=True).one()
            self.assertEqual(vb.controlli, ["targa", "chiavi"])
        pdf = self.c.get(f"/nuove-idee/consegne/verbale/{vb.id}.pdf")
        self.assertEqual(pdf.mimetype, "application/pdf")
        self.assertTrue(pdf.data.startswith(b"%PDF"))
        # pagella del partner
        self.assertEqual(self.c.get(f"/nuove-idee/partner/{partner}").status_code, 200)
        self.c.post("/piattaforma/torna")

    def test_interruttori_delle_idee(self):
        """15/12/2026 sera: ogni idea della demo nuove idee si spegne dalla console e sparisce dalla demo."""
        from getvingo import console
        self.c.post("/piattaforma/prova/nuova")
        with self.app.app_context():
            prove = console.demo_getvingo().id
        pagina = self.c.get("/piattaforma/prova").get_data(as_text=True)
        self.assertIn("Le idee in prova", pagina)
        self.assertIn("Pagella dei partner", pagina)
        self.assertEqual(self.c.post("/piattaforma/prova/idea", data={"chiave": "nessuna", "attiva": "0"}).status_code, 400)
        for k in ("partner", "home_tel"):
            self.assertTrue(self.c.post("/piattaforma/prova/idea", data={"chiave": k, "attiva": "0"}).get_json()["ok"])
        self.c.post(f"/piattaforma/{prove}/entra")
        self.assertEqual(self.c.get("/nuove-idee/partner").status_code, 404)
        self.assertEqual(self.c.get("/nuove-idee/comando").status_code, 200)
        home = self.c.get("/").get_data(as_text=True)
        self.assertNotIn("Pagella dei partner", home)
        self.assertNotIn("pz-app", home)
        self.c.post("/piattaforma/torna")
        self.c.post("/piattaforma/prova/idea", data={"chiave": "partner", "attiva": "1"})
        self.c.post(f"/piattaforma/{prove}/entra")
        self.assertEqual(self.c.get("/nuove-idee/partner").status_code, 200)
        self.c.post("/piattaforma/torna")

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
        self.c.post("/login", data={"email": "admin@altra.it", "password": "password2"})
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

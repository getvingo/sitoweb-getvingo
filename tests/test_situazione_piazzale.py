"""26/12/2026: Home senza scelta della sede e pagina con la situazione di ogni piazzale."""
from datetime import timedelta

from getvingo import piazzale
from getvingo.models import Ddt, Movimento, Organizzazione, Sede, Utente, Veicolo, Vettore, adesso, db

from tests.test_flusso import Base


class TestSituazionePiazzale(Base):
    def setUp(self):
        super().setUp()
        self.entra("ufficio")
        self.a = self._id(Sede, nome="Sede A")
        with self.app.app_context():
            db.session.get(Sede, self.a).posti = 4
            b = Sede(nome="Piazzale Nord", tipo="propria", lat=45.5, lon=12.5)
            db.session.add(b); db.session.flush()
            vecchio = adesso() - timedelta(days=100)
            db.session.add_all([
                Veicolo(vin="ZFA31200000123450", marca="Fiat", modello="Panda", sede_id=self.a, creato_at=vecchio),
                Veicolo(vin="ZFA31200000123451", marca="Fiat", modello="Tipo", sede_id=self.a, cliente_nome="Rossi"),
                Veicolo(vin="WVWZZZ1KZAW000999", marca="Volkswagen", modello="Golf", sede_id=b.id)])
            db.session.commit()
            self.b = b.id

    def test_home_senza_scelta_e_righe_cliccabili(self):
        home = self.c.get("/?panoramica=1").get_data(as_text=True)
        self.assertNotIn('name="sede"', home)
        self.assertNotIn("Tutte le sedi", home)
        for sid in (self.a, self.b):
            self.assertIn(f'href="/piazzali/{sid}"', home)

    def test_numeri_solo_di_quel_piazzale(self):
        with self.app.test_request_context():
            from flask import g
            sede = db.session.get(Sede, self.a, execution_options={"tutte_le_organizzazioni": True})
            g.org_id = sede.org_id
            s = piazzale.situazione(sede)
            self.assertEqual((s["n"], s["liberi"], s["disponibili"], s["vecchi"]), (2, 2, 1, 1))
        pagina = self.c.get(f"/piazzali/{self.a}").get_data(as_text=True)
        self.assertIn("Fiat Panda", pagina)
        self.assertIn("su 4 posti", pagina)
        self.assertNotIn("Volkswagen Golf", pagina)
        vendere = self.c.get(f"/piazzali/{self.a}?mostra=disponibili").get_data(as_text=True)
        self.assertIn("Fiat Panda", vendere)
        self.assertNotIn("Fiat Tipo", vendere.split('id="veicoli"')[1])  # sopra c'è tra gli ingressi

    def test_niente_passaggio_a_un_altro_piazzale(self):
        """26/12/2026, scelta dell'utente: da un piazzale all'altro si passa solo tornando alla Home."""
        self.assertNotIn(f'"/piazzali/{self.b}', self.c.get(f"/piazzali/{self.a}").get_data(as_text=True))

    def test_importati_sempre_indicati(self):
        self.assertIn("Importati", self.c.get(f"/piazzali/{self.a}").get_data(as_text=True))
        self._flusso(self.a)
        with self.app.app_context():
            db.session.query(Veicolo).filter_by(vin="ZFA31200000123451").update({"condizione": "importato"})
            db.session.commit()
        with self.app.test_request_context():
            s = piazzale.situazione(self._sede(self.a))
            self.assertEqual({r["nome"]: r["n"] for r in s["condizione"]}["Importati"], 1)

    def _sede(self, sid):
        from flask import g
        sede = db.session.get(Sede, sid, execution_options={"tutte_le_organizzazioni": True})
        g.org_id = sede.org_id
        return sede

    def _flusso(self, sid, giorni=30):
        with self.app.test_request_context():
            f = piazzale.ingressi_uscite(self._sede(sid), giorni)
            return f["ingressi"], f["uscite"], [(x["verso"], x["v"].modello, bool(x["ddt"])) for d in f["giorni"] for x in d["voci"]]

    def test_ingressi_e_uscite_con_i_ddt(self):
        with self.app.app_context():
            u = Utente.query.filter_by(ruolo="admin").first()
            tipo = Veicolo.query.filter_by(vin="ZFA31200000123451").one()
            m = Movimento(veicolo_id=tipo.id, da_sede_id=self.a, a_sede_id=self.b, causale="Trasferimento interno", stato="chiuso",
                          vettore_id=Vettore.query.first().id, partenza_at=adesso() - timedelta(minutes=2), arrivo_at=adesso())
            db.session.add(m); db.session.flush()
            d = Ddt(anno=2026, numero=901, movimento_id=m.id, creato_da_id=u.id)
            db.session.add(d); db.session.flush()
            m.ddt_id, tipo.sede_id = d.id, self.b
            db.session.commit(); did = d.id
        # Tipo: entrato in stock in A (primo DDT da lì), uscito da A e arrivato in B con lo stesso DDT
        i, u, voci = self._flusso(self.a)
        self.assertEqual((i, u), (1, 1))
        self.assertIn(("uscita", "Tipo", True), voci)
        self.assertIn(("ingresso", "Tipo", False), voci)
        i, u, voci = self._flusso(self.b)
        self.assertEqual((i, u), (2, 0))  # la Golf entrata in stock e la Tipo col DDT
        self.assertIn(("ingresso", "Tipo", True), voci)
        self.assertIn("901/2026", self.c.get(f"/piazzali/{self.b}").get_data(as_text=True))
        with self.app.app_context():  # un DDT annullato non conta
            db.session.get(Ddt, did).annullato_at = adesso(); db.session.commit()
        self.assertEqual(self._flusso(self.a)[1], 0)

    def test_mappa_solo_con_la_posizione_propria(self):
        with self.app.app_context():
            v = Veicolo.query.filter_by(vin="ZFA31200000123450").one()
            v.lat, v.lon = 45.0001, 12.0001; db.session.commit()
        with self.app.test_request_context():
            s = piazzale.situazione(self._sede(self.a))
            self.assertEqual((len(s["mappa"]), s["senza_posizione"]), (1, 1))
        self.assertIn('id="mappa-piazzale"', self.c.get(f"/piazzali/{self.a}?giorni=7").get_data(as_text=True))

    def test_piazzale_vuoto_o_sconosciuto(self):
        with self.app.app_context():
            c = Sede(nome="Piazzale Vuoto", tipo="propria"); db.session.add(c); db.session.commit(); cid = c.id
        r = self.c.get(f"/piazzali/{cid}")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Nessun veicolo", r.get_data(as_text=True))
        self.assertEqual(self.c.get("/piazzali/99999").status_code, 404)

    def test_non_si_vede_il_piazzale_di_un_altra_concessionaria(self):
        with self.app.app_context():
            o = Organizzazione(nome="Altra"); db.session.add(o); db.session.flush()
            s = Sede(nome="Segreto", tipo="propria", org_id=o.id); db.session.add(s); db.session.commit(); sid = s.id
        self.assertEqual(self.c.get(f"/piazzali/{sid}").status_code, 404)

    def test_solo_con_l_accesso(self):
        self.c.post("/logout")
        self.assertEqual(self.c.get(f"/piazzali/{self.a}").status_code, 302)


class TestAttivitaECalendario(Base):
    def test_attivita_svolte_senza_nomi(self):
        from getvingo.models import Azione
        with self.app.app_context():
            u = Utente.query.filter_by(ruolo="admin").first()
            u.nome = "Zeno Provanome"
            v = Veicolo.query.first()
            vid = v.id if v else None
        vid = vid or self.abbina()
        with self.app.app_context():
            u = Utente.query.filter_by(ruolo="admin").first()
            db.session.add(Azione(tipo="danno", utente_id=u.id, veicolo_id=vid, dati={})); db.session.commit()
            nome = u.nome
        home = self.c.get("/").get_data(as_text=True)
        self.assertNotIn("Chi ha fatto cosa", home)
        elenco = home.split("<h2>Attività svolte</h2>")[1].split("</ol>")[0]
        self.assertIn("<b>Danno segnalato</b>", elenco)
        self.assertNotIn(nome, elenco)

    def test_start_piu_preparazione_e_calendario(self):
        """Un dealer Start con le due funzioni accese dalla console vede il calendario delle preparazioni."""
        from getvingo import funzioni, vendite
        chiavi = [c[0] for c in funzioni.CATALOGO]
        self.assertEqual(chiavi.index("calendario"), chiavi.index("preparazione") + 1)
        base = {k: k in vendite.BASE for k in chiavi}
        def accendi(**piu):
            with self.app.app_context():
                funzioni.imposta(db.session.get(Organizzazione, 1), {**base, **piu}, "test"); db.session.commit()
        accendi()
        self.assertEqual(self.c.get("/preparazione").status_code, 403)
        accendi(preparazione=True)
        self.assertNotIn("modo=calendario", self.c.get("/preparazione").get_data(as_text=True))
        accendi(preparazione=True, calendario=True)
        self.assertIn("modo=calendario", self.c.get("/preparazione").get_data(as_text=True))
        self.assertIn('class="calendario"', self.c.get("/preparazione?modo=calendario").get_data(as_text=True))

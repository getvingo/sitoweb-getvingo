"""13/12/2026: posizione esatta, auto spostata senza DDT (attività, blocco, DDT a posteriori), Stock, sedi
secondarie dei partner lavorazioni."""
import unittest
from datetime import timedelta

from getvingo import servizi
from getvingo.models import Ddt, Evento, Movimento, Sede, Utente, Veicolo, adesso, db

from tests.test_flusso import FISCALI, Base

SEDE_A = {"lat": "45.0", "lon": "12.0"}         # dove l'auto è stata messa in stock
LONTANO = {"lat": "45.4001", "lon": "12.4001"}   # vicino all'Officina D, a decine di km dalla Sede A


class TestPosizioneEsatta(Base):
    def setUp(self):
        super().setUp()
        self.entra("ufficio")

    def test_tocco_con_posizione_approssimativa_non_prosegue(self):
        r = self.c.post("/t/ABCD2345", data={**SEDE_A, "acc": "900"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("Posizione approssimativa (±900 m)", r.get_data(as_text=True))
        r = self.c.post("/t/ABCD2345", data=SEDE_A, )  # il client dei test aggiunge una precisione di 8 m
        self.assertEqual(r.status_code, 302)

    def test_senza_precisione_non_vale(self):
        # un modulo che manda lat/lon senza dire la precisione (es. app vecchia) non vale come posizione
        r = self.c.post("/t/ABCD2345", data={**SEDE_A, "acc": ""})
        self.assertEqual(r.status_code, 200)

    def test_oltre_20_metri_non_vale(self):
        # 13/12/2026 sera: la posizione più precisa possibile, al massimo 20 m
        r = self.c.post("/t/ABCD2345", data={**SEDE_A, "acc": "30"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("entro 20 m", r.get_data(as_text=True))
        self.assertEqual(self.c.post("/t/ABCD2345", data={**SEDE_A, "acc": "20"}).status_code, 302)

    def test_precisione_salvata_sull_evento(self):
        vid = self.abbina()
        self.c.post("/t/ABCD2345", data={**SEDE_A, "acc": "12"})
        with self.app.app_context():
            e = Evento.query.filter_by(veicolo_id=vid, tipo="tocco").order_by(Evento.id.desc()).first()
            self.assertEqual(e.precisione, 12)


class TestSpostataSenzaDdt(Base):
    def setUp(self):
        super().setUp()
        self.entra("ufficio")
        r = self.c.post("/abbina/ABCD2345", data={
            "vin": "wvwzzz1kzaw000123", "marca": "Volkswagen", "modello": "Golf", "colore": "Bianco", "condizione": "nuovo",
            "versione": "1.5 eTSI Life", "anno": "2024", "alimentazione": "Benzina",
            "sede_id": self._id(Sede, nome="Sede A"), **SEDE_A})
        self.assertEqual(r.status_code, 302)
        self.vid = self._id(Veicolo, vin="WVWZZZ1KZAW000123")
        with self.app.app_context():  # in stock da due ore
            for e in Evento.query.filter_by(veicolo_id=self.vid):
                e.at -= timedelta(hours=2)
            db.session.get(Veicolo, self.vid).creato_at -= timedelta(hours=2)
            db.session.commit()
        self.entra("autista")
        self.c.post("/t/ABCD2345", data=LONTANO)  # l'autista la trova lontano dalla Sede A

    def test_fuori_posto_blocca_i_ddt(self):
        with self.app.app_context():
            v = db.session.get(Veicolo, self.vid)
            self.assertTrue(v.fuori_posto)
            self.assertEqual(v.chi_lha_trovata.email, "autista@t.it")
            self.assertFalse(servizi.puo_emettere(v, Utente.query.filter_by(email="ufficio@t.it").one()))
        self.entra("ufficio")
        self.c.post(f"/veicolo/{self.vid}/partenza", data=self.dati("Carrozzeria B"))
        with self.app.app_context():
            self.assertEqual(Ddt.query.count(), 0)
            self.assertIsNotNone(db.session.get(Veicolo, self.vid).fuori_posto)

    def test_attivita_in_home_di_chi_ha_toccato(self):
        r = self.c.get("/").get_data(as_text=True)
        self.assertIn("Spostata senza DDT", r)
        self.assertIn(f"/veicolo/{self.vid}/regolarizza", r)
        # il tocco porta subito alla regolarizzazione, non alle destinazioni
        r = self.c.get(f"/veicolo/{self.vid}/tocco").get_data(as_text=True)
        self.assertIn("Regolarizza lo spostamento", r)
        self.assertNotIn("Dove la porti?", r)

    def test_si_indica_solo_l_ultima_posizione_regolare(self):
        # 13/12/2026 sera: niente via letta dal GPS, il luogo regolare con "da regolarizzare"; sulla mappa sta lì
        self.entra("ufficio")
        r = self.c.get(f"/veicolo/{self.vid}").get_data(as_text=True)
        self.assertIn("da regolarizzare", r)
        self.assertNotIn("data-indirizzo-posizione", r)
        from getvingo import routes
        with self.app.test_request_context():
            with self.app.app_context():
                v = db.session.get(Veicolo, self.vid)
                auto, _ = routes._dati_mappa([v])
                self.assertEqual((auto[0]["lat"], auto[0]["lon"]), (v.sede.lat, v.sede.lon))
                self.assertIn("da regolarizzare", auto[0]["sotto"])

    def test_stock_le_segnala_in_cima(self):
        self.entra("ufficio")
        r = self.c.get("/stock").get_data(as_text=True)
        self.assertIn("DDT da regolarizzare", r)
        self.assertLess(r.index("DDT da regolarizzare"), r.index("Golf"))

    def _regolarizza(self, **extra):
        with self.app.app_context():
            officina = Sede.query.filter_by(nome="Officina D").one().id
        dati = {"a_sede_id": officina, "spostata_il": (adesso() - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M"),
                "conducente": "Luca Bianchi", "mezzo": "Su strada (guidata)", "motivo": "Portata in officina di corsa",
                "lavorazione": "Meccanica / tagliando"}
        dati.update(extra)
        return self.c.post(f"/veicolo/{self.vid}/regolarizza", data=dati)

    def test_regolarizza_con_ddt_a_posteriori(self):
        r = self.c.get(f"/veicolo/{self.vid}/regolarizza").get_data(as_text=True)
        self.assertIn("Officina D", r)  # l'unico luogo entro 200 m dalla posizione rilevata
        self.assertNotIn("Carrozzeria B", r)
        r = self._regolarizza()
        self.assertEqual(r.status_code, 302)
        with self.app.app_context():
            v = db.session.get(Veicolo, self.vid)
            d = Ddt.query.one()
            m = d.movimento
            self.assertEqual(v.sede.nome, "Officina D")
            self.assertIsNone(v.fuori_posto)
            self.assertEqual(m.stato, "chiuso")
            self.assertEqual(m.lavorazione, "Meccanica / tagliando")
            self.assertEqual(d.emesso_at.date(), adesso().date())  # emesso oggi, non retrodatato
            self.assertLess(m.partenza_at, d.emesso_at)            # lo spostamento resta quello dichiarato
            self.assertEqual(d.a_posteriori["motivo"], "Portata in officina di corsa")
            self.assertEqual(v.fase, "lavorazione")
        pdf = self.c.get(f"/ddt/{self._id(Ddt)}.pdf")
        self.assertEqual(pdf.status_code, 200)
        # la voce in Home sparisce
        self.assertNotIn(f"/veicolo/{self.vid}/regolarizza", self.c.get("/").get_data(as_text=True))

    def test_regolarizza_rifiuta_date_e_luoghi_sbagliati(self):
        self._regolarizza(spostata_il=(adesso() + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M"))
        self._regolarizza(motivo="")
        self._regolarizza(a_sede_id=self._id(Sede, nome="Carrozzeria B"))  # lontana dall'auto
        self._regolarizza(spostata_il=(adesso() - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M"))  # prima dell'ingresso
        with self.app.app_context():
            self.assertEqual(Ddt.query.count(), 0)
            self.assertTrue(db.session.get(Veicolo, self.vid).fuori_posto)

    def test_tocco_al_posto_giusto_corregge_da_solo(self):
        self.c.post("/t/ABCD2345", data=SEDE_A)
        with self.app.app_context():
            self.assertIsNone(db.session.get(Veicolo, self.vid).fuori_posto)


class TestSedeSecondariaPartner(Base):
    def setUp(self):
        super().setUp()
        self.entra("admin")
        self.carr = self._id(Sede, nome="Carrozzeria B")
        r = self.c.post("/admin/sedi", data={"gruppo": "esterne", "nome": "Carrozzeria B · Treviso", "tipo": "carrozzeria",
                                             "principale_id": str(self.carr), "indirizzo": "Via Noalese 5",
                                             "cap": "31100", "comune": "Treviso", "provincia": "TV", "stato": "Italia",
                                             "lat": "45.6667", "lon": "12.2433"})
        self.assertEqual(r.status_code, 302)
        self.sec = self._id(Sede, nome="Carrozzeria B · Treviso")

    def test_sede_secondaria_e_account_del_partner(self):
        with self.app.app_context():
            sec = db.session.get(Sede, self.sec)
            self.assertEqual(sec.sede_rif_id, self.carr)
            self.assertEqual(sec.principale.nome, "Carrozzeria B")
            carr = Utente.query.filter_by(email="carr@t.it").one()
            self.assertEqual(carr.sedi_ids, {self.carr, self.sec})
            self.assertTrue(servizi.account_del_luogo(sec, carr))
        pag = self.c.get("/admin/sedi?gruppo=esterne").get_data(as_text=True)
        # 14/12/2026: la sede secondaria sta nel riquadro del suo partner, insieme agli account
        self.assertIn("luogo-secondaria", pag); self.assertIn("valgono per tutte le 2 sedi", pag)
        self.assertIn("Carrozzeria B · Treviso", self.c.get(f"/admin/aziende/fornitore/{self.carr}").get_data(as_text=True))

    def test_il_partner_vede_le_auto_nella_sede_secondaria(self):
        self.entra("ufficio")
        vid = self.abbina()
        with self.app.app_context():
            v = db.session.get(Veicolo, vid)
            v.sede_id, v.lat, v.lon = self.sec, 45.6667, 12.2433
            db.session.add(Movimento(veicolo=v, da_sede_id=self._id(Sede, nome="Sede A"), a_sede_id=self.sec,
                                     causale="Invio lavorazione", vettore_id=1, lavorazione="Carrozzeria",
                                     stato="chiuso", arrivo_at=adesso()))
            db.session.commit()
            sec = db.session.get(Sede, self.sec)
            self.assertEqual(servizi.mittente(Movimento(da_sede=sec))[2], db.session.get(Sede, self.carr).piva)
        self.entra("carr")
        r = self.c.get("/").get_data(as_text=True)
        self.assertIn("Golf", r)

    def test_secondaria_prende_il_tipo_del_partner_e_torna_principale(self):
        r = self.c.post("/admin/sedi", data={"gruppo": "esterne", "struttura": "secondaria", "nome": "Officina D · Villorba",
                                             "tipo": "carrozzeria", "principale_id": str(self._id(Sede, nome="Officina D")),
                                             "via": "Via Roma", "civico": "3", "cap": "31020", "comune": "Villorba",
                                             "provincia": "TV", "stato": "Italia", "lat": "45.7", "lon": "12.2"})
        self.assertEqual(r.status_code, 302)  # senza dati fiscali: sono quelli del partner
        sid = self._id(Sede, nome="Officina D · Villorba")
        with self.app.app_context():
            self.assertEqual(db.session.get(Sede, sid).tipo, "officina")
        self.c.post(f"/admin/sedi/{sid}", data={"struttura": "principale", "nome": "Officina D · Villorba", "tipo": "officina",
                                                "via": "Via Roma", "civico": "3", "cap": "31020", "comune": "Villorba",
                                                "provincia": "TV", "stato": "Italia", "lat": "45.7", "lon": "12.2", **FISCALI})
        with self.app.app_context():
            self.assertIsNone(db.session.get(Sede, sid).sede_rif_id)

    def test_una_secondaria_non_ha_secondarie(self):
        r = self.c.post(f"/admin/sedi/{self.carr}", data={"nome": "Carrozzeria B", "tipo": "carrozzeria",
                                                         "principale_id": str(self._id(Sede, nome="Officina D")),
                                                         "indirizzo": "Via Roma 1", "cap": "31050", "comune": "Ponzano Veneto",
                                                         "provincia": "TV", "stato": "Italia", "lat": "45.1", "lon": "12.1",
                                                         **FISCALI})
        with self.app.app_context():
            self.assertIsNone(db.session.get(Sede, self.carr).sede_rif_id)


class TestHomePerSede(Base):
    """13/12/2026 sera: in Home, scelta una sede, solo i dati di quella sede (e dei suoi piazzali)."""
    def test_scelta_una_sede_si_vede_solo_lei(self):
        from getvingo import dashboard
        vid = self.abbina()
        with self.app.app_context():
            a = Sede.query.filter_by(nome="Sede A").first()
            e = Sede(nome="Sede E", tipo="propria", lat=45.5, lon=12.5)
            p = Sede(nome="Piazzale A2", tipo="propria", lat=45.0, lon=12.0, sede_rif_id=a.id)
            db.session.add_all([e, p]); db.session.commit()
            v = db.session.get(Veicolo, vid)
            self.assertIsNone(dashboard.sedi_filtro(None))
            self.assertEqual(dashboard.sedi_filtro(a.id), frozenset({a.id, p.id}))
            self.assertTrue(dashboard.della_sede(v, dashboard.sedi_filtro(a.id)))
            self.assertFalse(dashboard.della_sede(v, dashboard.sedi_filtro(e.id)))
            eid, aid = e.id, a.id
        self.assertEqual(self.c.get(f"/?sede={aid}").status_code, 200)
        self.assertEqual(self.c.get(f"/?sede={eid}").status_code, 200)


class TestRegistroAdesivi(Base):
    """14/12/2026 (caso AUTOS-0005): l'adesivo di un'auto eliminata non risulta più «Su un'auto consegnata»."""
    def test_auto_eliminata_nel_registro(self):
        vid = self.abbina()
        self.c.post(f"/veicolo/{vid}/elimina")
        with self.app.app_context():
            self.assertIsNone(db.session.get(Veicolo, vid))
        pag = self.c.get("/admin/tag?vista=eliminate").get_data(as_text=True)
        self.assertIn("Auto eliminata", pag)
        self.assertIn("ABCD2345", pag)
        self.assertNotIn("Su un'auto consegnata", self.c.get("/admin/tag").get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()

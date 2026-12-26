"""26/12/2026: Home senza scelta della sede e pagina con la situazione di ogni piazzale."""
from datetime import timedelta

from getvingo import piazzale
from getvingo.models import Organizzazione, Sede, Veicolo, adesso, db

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
        self.assertNotIn("Fiat Tipo", vendere)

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

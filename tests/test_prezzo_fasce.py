"""27/12/2026: attivazione fissa + fee mensile a fasce di stock. Chi ha già un prezzo non cambia mai da solo."""
import json
from datetime import datetime
from unittest import mock

from getvingo import console, prezzi, vendite
from getvingo.models import Organizzazione, Pagamento, Piano, db

from tests import test_flusso


class TestPrezzoFasce(test_flusso.TestConsoleGetvingo):
    FORM = {"fascia_1": "150", "prezzo_1": "100", "fascia_2": "500", "prezzo_2": "200,50"}

    def dealer(self):
        return db.session.get(Organizzazione, self.org2)

    def test_il_listino_nuovo_non_tocca_i_dealer(self):
        campi = ("piano", "canone_cent", "per_auto_cent", "per_nfc_cent", "auto_minime", "ingressi_compresi",
                 "attivazione_cent", "sconto_pct", "fasce")
        with self.app.app_context():
            for i, nome in enumerate(("Start", "Pro", "Max")):
                db.session.add(Piano(nome=nome, ordine=i, per_auto_cent=150, per_nfc_cent=50, limite_utenti=7))
            o = self.dealer()
            o.piano, o.per_auto_cent, o.per_nfc_cent, o.auto_minime = "Pro", 150, 50, 100
            o.ingressi_compresi, o.attivazione_cent = 40, 99900
            org, dati = console.impostazioni()
            dati["versione_pacchetti"] = 4
            org.impostazioni = json.dumps(dati)
            db.session.commit()
            prima, importo = [getattr(o, c) for c in campi], console.costo(o, 120, 45)
            self.assertEqual(vendite.aggiorna_pacchetti(), 3)
            db.session.commit()
            self.assertEqual(vendite.aggiorna_pacchetti(), 0)  # una volta sola
            o = self.dealer()
            self.assertEqual([getattr(o, c) for c in campi], prima)
            self.assertEqual(console.costo(o, 120, 45), importo)
            pro = Piano.query.filter_by(nome="Pro").one()
            self.assertEqual((pro.prezzo_per(120), pro.attivazione_cent, pro.limite_utenti), (49800, 198000, 7))

    def test_fasce_a_mano_sul_dealer(self):
        url = f"/piattaforma/{self.org2}/prezzo"
        self.c.post(url, data=dict(self.FORM, sconto="10", per_auto="1,50"))
        with self.app.app_context():
            o = self.dealer()
            self.assertEqual((o.fasce_prezzo, o.per_auto_cent), ([(150, 10000), (500, 20050)], None))
            self.assertEqual(console.costo(o, 150, 999), 9000)
            self.assertEqual(console.costo(o, 151, 0), 18045)
            self.assertEqual(console.costo(o, 9000, 0), 18045)  # oltre l'ultima: si concorda, non cresce da sola
        for scheda in ("prezzo", "account"):
            self.assertEqual(self.c.get(f"/piattaforma/cliente/{self.org2}?scheda={scheda}").status_code, 200)
        self.assertIn("Fino a 150 veicoli", self.c.get(f"/piattaforma/cliente/{self.org2}?scheda=prezzo").get_data(as_text=True))
        self.c.post(url, data={"fascia_1": "150"})  # a metà: errore, resta il prezzo di prima
        with self.app.app_context():
            self.assertEqual(len(self.dealer().fasce_prezzo), 2)
        self.c.post(url, data={"azione": "cancella"})
        with self.app.app_context():
            self.assertFalse(self.dealer().ha_prezzo)

    def test_si_sale_dopo_due_mesi_di_fila(self):
        self.assertEqual(prezzi.stock_per_fascia(200, 100), 100)
        self.assertEqual(prezzi.stock_per_fascia(200, 180), 180)
        self.assertEqual(prezzi.stock_per_fascia(200), 200)
        with self.app.app_context():
            o = self.dealer()
            o.fasce = prezzi.scrivi([(150, 10000), (500, 20000)])
            o.attivato_at = datetime(2030, 1, 1)
            db.session.commit()
            medie = {1: 100, 2: 200, 3: 210, 4: 120}

            def uso(dal, al, ids=None):
                return {self.org2: (medie.get(dal.month, 0) if dal.year == 2030 else 0, 0)}
            with mock.patch.object(console, "uso_periodo", uso):
                for m in medie:
                    console.crea_rate(2030, m)
            db.session.commit()
            rate = {p.periodo[-1]: p for p in Pagamento.query.filter_by(cliente_id=self.org2)}
            self.assertEqual({k: r.importo_cent for k, r in rate.items()}, {"1": 10000, "2": 10000, "3": 20000, "4": 10000})
            self.assertIn("fascia fino a 500 veicoli", rate["3"].descrizione)

    def test_chi_comincia_paga_la_fascia_che_ha(self):
        with self.app.app_context():
            o = self.dealer()
            o.attivato_at = datetime(2030, 1, 20)
            self.assertIsNone(console.media_mese_prima(o, {self.org2: (5, 0)}, datetime(2030, 2, 1)))
            self.assertEqual(console.media_mese_prima(o, {self.org2: (300, 0)}, datetime(2030, 3, 1)), 300)

    def test_modulo_del_pacchetto(self):
        self.c.get("/piattaforma/piani")
        with self.app.app_context():
            pid = Piano.query.filter_by(nome="Pro").one().id
        self.assertIn('name="fascia_4" inputmode="numeric" value="1500"', self.c.get(f"/piattaforma/piani/{pid}").get_data(as_text=True))
        self.c.post("/piattaforma/piani", data=dict(self.FORM, id=pid, nome="Pro", destinato="tutti"))
        with self.app.app_context():
            self.assertEqual(db.session.get(Piano, pid).fasce_prezzo, [(150, 10000), (500, 20050)])
        self.assertIn("su misura", self.c.get("/piattaforma/piani").get_data(as_text=True))
        self.assertEqual(self.c.get("/piattaforma/nuova").status_code, 200)


# si eredita solo la preparazione: i test della classe base girano già in test_flusso
for _n in dir(test_flusso.TestConsoleGetvingo):
    if _n.startswith("test_") and _n not in TestPrezzoFasce.__dict__:
        setattr(TestPrezzoFasce, _n, None)

"""26/12/2026, richiesta dell'utente: l'adesivo resta sul veicolo anche dopo la consegna."""
from getvingo import adesivi_digitali, servizi
from getvingo.models import Evento, Organizzazione, Tag, Veicolo, db

from tests.test_flusso import Base


class TestAdesivoDopoLaConsegna(Base):
    def setUp(self):
        super().setUp()
        self.vid = self.abbina()
        with self.app.test_request_context():
            from flask import g
            v = db.session.get(Veicolo, self.vid, execution_options={"tutte_le_organizzazioni": True})
            g.org_id = v.org_id
            tag = v.tag
            tag.codice = "ABCD-2345"  # il codice delle prove non ha la forma SIGLA-0001
            self.codice, self.qr = tag.codice, f"/q/{adesivi_digitali.codice_completo(tag)}"
            self.b = f"/b/{adesivi_digitali.codice_completo(tag)}"
            v.targa = "AB123CD"
            servizi._segna_consegnato(v)
            db.session.commit()

    def test_il_cliente_vede_il_suo_veicolo(self):
        pagina = self.app.test_client().get(self.qr).get_data(as_text=True)
        self.assertIn("È il tuo veicolo?", pagina)
        self.assertNotIn("Lavori con questo veicolo?", pagina)
        self.assertNotIn("AB123CD", pagina)
        with self.app.app_context():
            org = db.session.get(Organizzazione, 1).nome
        self.assertNotIn(org, pagina)  # mai la concessionaria

    def test_il_personale_non_finisce_in_nuovo_veicolo(self):
        with self.app.app_context():
            prima = Evento.query.count()
        pagina = self.c.get(self.qr).get_data(as_text=True)
        self.assertIn("Consegnato il", pagina)
        self.assertIn(f"/veicolo/{self.vid}", pagina)
        self.assertIn(f"/abbina/{self.codice}", pagina)
        self.c.post(self.qr, data={"lat": "45.0", "lon": "12.0", "precisione": "5"})
        with self.app.app_context():  # la posizione dell'auto del cliente non si salva
            self.assertEqual(Evento.query.count(), prima)
        self.assertIn("butta la bindella", self.c.get(self.b).get_data(as_text=True))

    def test_resta_legato_al_suo_telaio(self):
        with self.app.app_context():
            tag = Tag.query.filter_by(codice=self.codice).one()
            self.assertFalse(tag.mai_usato)
            self.assertTrue(servizi.blocco_telaio(tag, "WVWZZZAUZLW000001"))

    def test_stampa_senza_istruzioni_per_il_personale(self):
        import inspect
        testo = inspect.getsource(adesivi_digitali._etichetta) + inspect.getsource(adesivi_digitali.pdf)
        # 28/12/2026, richiesta dell'utente: via anche le scritte sul bordo del foglio e "Resta sul veicolo…"
        for x in ("Attacca", "Inquadra con Getvingo", "Inquadra il telaio", "Per il personale", "Resta sul veicolo",
                  "Stampa al 100%", "Ogni riga è un veicolo"):
            self.assertNotIn(x, testo)

    def _contatti(self, **campi):
        from werkzeug.datastructures import MultiDict
        from getvingo import post_vendita
        with self.app.app_context():
            org = db.session.get(Organizzazione, 1)
            post_vendita.salva(org, MultiDict({"pv_" + k: x for k, x in campi.items()}))
            db.session.commit()

    def _cliente(self):
        return self.app.test_client().get(self.qr).get_data(as_text=True)

    def test_post_vendita_solo_con_i_contatti(self):
        self.assertNotIn("Assistenza e tagliandi", self._cliente())
        self._contatti(nome="Officina Prova", telefono="0422 123456", whatsapp="333 1234567", prenota="www.prova.it/officina")
        pagina = self._cliente()
        for x in ("Officina Prova", 'href="tel:0422123456"', "https://wa.me/393331234567?text=", 'href="https://www.prova.it/officina"'):
            self.assertIn(x, pagina)  # e il QR vale ancora: la chiave degli adesivi non si è persa
        self.assertNotIn("AB123CD", pagina)

    def test_post_vendita_mai_in_stock_ne_a_un_rivenditore(self):
        self._contatti(telefono="0422123456")
        with self.app.app_context():
            v = db.session.get(Veicolo, self.vid)
            v.trasferita_a = "Altro dealer"; db.session.commit()
        self.assertNotIn("Assistenza e tagliandi", self._cliente())
        with self.app.app_context():
            v = db.session.get(Veicolo, self.vid)
            v.trasferita_a, v.stato = "", "in_sede"; db.session.commit()
        self.assertNotIn("Assistenza e tagliandi", self._cliente())

    def test_contatti_non_validi(self):
        for campi in ({"prenota": "javascript://alert.it"}, {"telefono": "chiamami"}, {"email": "a b@c"}):
            with self.assertRaises(servizi.Vietato):
                self._contatti(**campi)

    def test_modulo_in_dati_aziendali(self):
        self.assertIn('name="pv_telefono"', self.c.get("/admin/azienda").get_data(as_text=True))

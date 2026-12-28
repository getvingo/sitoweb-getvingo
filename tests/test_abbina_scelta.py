"""28/12/2026, richieste di Enrico: numero dell'adesivo solo dopo l'abbinamento, niente NFC nei testi, un veicolo caricato
non è un riconoscimento, scelta del veicolo quando si abbina un'etichetta, targa dalla foto e DDT da una frase (Beta)."""
import io
import os
import re
import time
from unittest import mock

from flask import g

from getvingo import adesivi_digitali, console, ia
from getvingo.models import Movimento, Organizzazione, Sede, Tag, Utente, Veicolo, db

from tests.test_flusso import Base
from tests.test_in_arrivo import VIN, ConBeta, riga
from tests.test_nfc_digitale import DATI


class TestSenzaNumeroNeNfc(Base):
    def setUp(self):
        super().setUp()
        self.entra("ufficio")

    def test_numero_solo_dopo_l_abbinamento_e_nessun_riconoscimento(self):
        r = self.c.post("/piazzale/nuova", data={**DATI, "sede_id": self._id(Sede, nome="Sede A")}, follow_redirects=True)
        with self.app.app_context():
            v = Veicolo.query.filter_by(vin=VIN).one()
            vid, codice = v.id, v.tag.codice
            self.assertEqual(console.numeri().get(1, {}).get("tocchi_30", 0), 0)
        self.assertNotIn(codice, r.get_data(as_text=True))
        for url in (f"/veicolo/{vid}", f"/veicolo/{vid}/dati"):
            pagina = self.c.get(url).get_data(as_text=True)
            self.assertNotIn(codice, re.sub(r'href="[^"]*"', "", pagina))
            self.assertIn("da abbinare", pagina)
        self.assertEqual(self.c.get(f"/api/veicolo?vin={VIN}").get_json()["esistente"]["adesivo"], "")
        self.assertEqual(self.c.get(f"/api/trova?q={codice}").get_json()["adesivi"], [])
        self.c.post(f"/t/{codice}", data={"lat": "45.0", "lon": "12.0"})  # inquadrarlo invece conta
        with self.app.app_context():
            self.assertEqual(console.numeri()[1]["tocchi_30"], 1)

    def test_nessuna_dicitura_nfc_nelle_pagine(self):
        self.entra("admin")
        for url in ("/", "/riconosci", "/profilo", "/admin/", "/admin/tag", "/admin/azienda", "/admin/adesivi/scrivi",
                    "/ddt/multiplo", "/piazzale/nuova", "/stock"):
            r = self.c.get(url, follow_redirects=True)
            self.assertEqual(r.status_code, 200, url)
            visibile = re.sub(r"<script.*?</script>|<style.*?</style>|<[^>]+>", " ", r.get_data(as_text=True), flags=re.S)
            self.assertNotRegex(visibile, r"\bNFC\b", url)


class TestSceltaVeicolo(ConBeta):
    def etichetta(self):
        with self.app.test_request_context():
            g.org_id = 1
            t = adesivi_digitali.crea_etichette_libere(1)[0]
            db.session.commit()
            return t.codice

    def test_solo_beta(self):
        codice = self.etichetta()
        self.assertEqual(self.c.get(f"/api/abbina/{codice}/veicoli").status_code, 404)
        self.assertNotIn("data-scegli-veicolo", self.c.get(f"/abbina/{codice}").get_data(as_text=True))

    def test_in_arrivo_e_stock_poi_abbina(self):
        self.beta()
        self.importa(riga())
        codice = self.etichetta()
        with self.app.app_context():
            sede = Sede.query.filter_by(nome="Sede A").first().id
            db.session.add(Veicolo(vin="ZFA31200000123456", marca="Fiat", modello="500", targa="GH123AB", sede_id=sede, org_id=1))
            o = Organizzazione(nome="Altro dealer")
            db.session.add(o)
            db.session.flush()
            db.session.add(Veicolo(vin="WVWZZZ1KZAW000777", marca="Seat", modello="Arona", org_id=o.id))
            db.session.commit()
        self.assertIn("data-scegli-veicolo", self.c.get(f"/abbina/{codice}").get_data(as_text=True))
        api = f"/api/abbina/{codice}/veicoli"
        d = self.c.get(api).get_json()
        self.assertEqual([x["vin"] for x in d["arrivo"]], [VIN])
        self.assertIn("previsto il 12/01", d["arrivo"][0]["dove"])
        self.assertIn("ZFA31200000123456", [x["vin"] for x in d["stock"]])
        self.assertNotIn("Arona", str(d))  # mai i veicoli di un altro dealer
        for q, atteso in ((VIN[-8:], [VIN]), ("golf bianco", [VIN]), ("gh123", []), ("arona", [])):
            self.assertEqual([x["vin"] for x in self.c.get(api, query_string={"q": q}).get_json()["arrivo"]], atteso, q)
        self.assertEqual(self.c.get(f"/api/veicolo?vin={VIN}").get_json()["esistente"]["fase"], "In arrivo")
        with self.app.app_context():
            completo = adesivi_digitali.codice_completo(Tag.query.filter_by(codice=codice).one())
            s = db.session.get(Sede, sede)
            punto = {"lat": str(s.lat), "lon": str(s.lon)}
        self.c.post(f"/q/{completo}", data=punto)
        r = self.c.post(f"/abbina/{codice}/esistente", data={"vin": VIN, "azione": "etichetta"})
        self.assertEqual(r.status_code, 302)
        with self.app.app_context():
            v = Veicolo.query.filter_by(vin=VIN).one()
            self.assertEqual((v.codice_adesivo, v.attesa), (codice, ""))  # abbinato in piazzale: entra in stock
        self.assertEqual(self.c.get(api).status_code, 404)  # etichetta già usata

    def test_il_venditore_non_abbina(self):
        self.beta()
        codice = self.etichetta()
        with self.app.app_context():
            Utente.query.filter_by(email="ufficio@t.it").one().ruolo = "venditore"
            db.session.commit()
        self.assertEqual(self.c.get(f"/api/abbina/{codice}/veicoli").status_code, 403)

    def test_targa_dalla_foto(self):
        with self.app.app_context():
            db.session.add(Veicolo(vin=VIN, marca="Fiat", modello="500", targa="GH123AB", org_id=1))
            o = Organizzazione(nome="Altro dealer")
            db.session.add(o)
            db.session.flush()
            db.session.add(Veicolo(vin="WVWZZZ1KZAW000777", marca="Seat", modello="Arona", targa="ZZ999ZZ", org_id=o.id))
            db.session.commit()

        def leggi(targa):
            esito = {"vin": "", "controllo": None, "sicuro": False, "dove": "altro", "nota": "", "dati": {"targa": targa}}
            with mock.patch.object(ia, "disponibile", lambda: True), mock.patch.object(ia, "leggi_vin", lambda *a: esito):
                return self.c.post("/api/vin/leggi-foto", data={"foto": (io.BytesIO(b"x"), "t.jpg")}).get_json()
        self.assertNotIn("vin_da_targa", leggi("GH 123 AB"))  # fuori dalla Beta come prima
        self.beta()
        self.assertEqual(leggi("GH 123 AB")["vin_da_targa"], VIN)
        self.assertNotIn("vin_da_targa", leggi("ZZ999ZZ"))  # di un altro dealer

    def test_ddt_da_una_frase_nella_schermata(self):
        with self.app.app_context():
            v = Veicolo(vin=VIN, marca="Fiat", modello="500", sede_id=Sede.query.filter_by(nome="Sede A").first().id, org_id=1)
            db.session.add(v)
            Utente.query.filter_by(email="ufficio@t.it").one().mezzo = Movimento.MEZZI[0]
            db.session.commit()
            vid = v.id
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "x"}):
            self.assertNotIn("data-ddt-voce=", self.c.get(f"/veicolo/{vid}/tocco").get_data(as_text=True))
            self.beta()
            with self.c.session_transaction() as s:  # adesivo appena inquadrato (inquadrato.py)
                s["adesivi_letti"] = {str(vid): int(time.time())}
            pagina = self.c.get(f"/veicolo/{vid}/tocco").get_data(as_text=True)
        self.assertIn(f'data-ddt-voce="{vid}"', pagina)
        self.assertIn('id="foglio-partenza"', pagina)

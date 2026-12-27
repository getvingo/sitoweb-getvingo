"""21/12/2026: Excel dei veicoli fatturati in un periodo -> Veicoli in stock con i dati compilati (fatturate.py)."""
import io
import os
import re
import unittest
import zipfile
from datetime import date
from xml.sax.saxutils import escape

from getvingo import fatturate
from getvingo.models import Evento, Sede, Tag, Veicolo, db

from tests.test_flusso import Base


def xlsx(righe):
    """Un .xlsx minimo (celle inlineStr e numeri), come quello che esce da Excel o da un gestionale."""
    def cella(r, c, v):
        ref = chr(65 + c) + str(r)
        if isinstance(v, (int, float)):
            return f'<c r="{ref}"><v>{v}</v></c>'
        return f'<c r="{ref}" t="inlineStr"><is><t>{escape(str(v))}</t></is></c>'
    foglio = "".join(f'<row r="{r}">' + "".join(cella(r, c, v) for c, v in enumerate(riga) if v != "") + "</row>"
                     for r, riga in enumerate(righe, start=1))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml",
                   '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                   f"<sheetData>{foglio}</sheetData></worksheet>")
    return buf.getvalue()


SERIALE_10_12 = (date(2026, 12, 10) - date(1899, 12, 30)).days
FILE = xlsx([
    ["Export fatture dicembre"],  # titolo sopra l'intestazione, come fanno i gestionali
    ["N. Fattura", "Data fattura", "Telaio", "Marca", "Modello", "Allestimento", "Colore esterno", "Anno modello", "Carburante", "Sede"],
    ["F12", "05/12/2026", "WVWZZZ1KZAW000123", "VW", "golf", "1.5 eTSI Life", "BIANCO", 2024, "benzina", "sede a"],
    ["F13", SERIALE_10_12, "WVWZZZCDZRW104381", "Volkswagen", "Golf", "", "blu", "", "Gasolio", "Sede A"],
    ["F14", "01/10/2026", "WVWZZZ1KZAW000999", "Volkswagen", "Golf", "Style", "Nero", 2025, "Benzina", "Magazzino Marte"],
    ["F15", "06/12/2026", "CORTO", "Volkswagen", "Golf", "", "", "", "", "Sede A"],
])
# 22/12/2026: secondo file, usati e importati insieme
USATI = xlsx([
    ["Telaio", "Marca", "Modello", "Versione", "Colore", "Anno", "Alimentazione", "Km", "Targa", "Provenienza", "Sede"],
    ["WVWZZZAUZFW000111", "Volkswagen", "Golf", "Life", "Grigio", 2019, "Diesel", "45.300", "GH123AB", "", "Sede A"],
    ["WVWZZZAUZFW000222", "Volkswagen", "Golf", "Style", "Nero", 2021, "Benzina", "12000", "", "Importato", "Sede A"],
])


class TestLetturaFile(Base):
    def test_colonne_date_e_alimentazioni(self):
        righe, colonne = fatturate.leggi("fatture.xlsx", FILE)
        self.assertEqual(len(righe), 4)
        self.assertIn("data", colonne)
        self.assertEqual(righe[0]["vin"], "WVWZZZ1KZAW000123")
        self.assertEqual(fatturate.data_di(righe[1]["data"]), date(2026, 12, 10))
        self.assertEqual(fatturate.data_di("2026-12-05"), date(2026, 12, 5))
        self.assertEqual(fatturate.alimentazione_di("Gasolio"), "Diesel")
        self.assertEqual(fatturate.alimentazione_di("PHEV"), "Ibrida plug-in")
        self.assertEqual(fatturate.alimentazione_di("Mild hybrid diesel"), "Ibrida diesel")

    def test_csv_e_file_senza_telaio(self):
        righe, _ = fatturate.leggi("f.csv", "VIN;Marca\nWVWZZZ1KZAW000123;Volkswagen\n".encode())
        self.assertEqual(righe[0]["marca"], "Volkswagen")
        with self.assertRaises(fatturate.FileNonValido):
            fatturate.leggi("f.csv", b"Marca;Modello\nFiat;Panda\n")


class TestCaricaFatturati(Base):
    def setUp(self):
        super().setUp()
        self.entra("ufficio")
        self.sede = self._id(Sede, nome="Sede A")

    def carica(self, usati=False):
        dati = {"azione": "anteprima", "file_nuovi": (io.BytesIO(FILE), "fatture.xlsx")}
        if usati:
            dati["file_usati"] = (io.BytesIO(USATI), "usati.xlsx")
        return self.c.post("/stock/fatturati", data=dati, content_type="multipart/form-data")

    def test_anteprima_non_salva_e_conferma_mette_in_stock(self):
        r = self.carica()
        self.assertEqual(r.status_code, 200)
        testo = r.get_data(as_text=True)
        # 23/12/2026: l'ubicazione che Getvingo non riconosce si sceglie nell'anteprima
        self.assertIn("«Magazzino Marte» · 1 veicolo", testo)
        self.assertIn('name="ubic__magazzinomarte"', testo)
        self.assertNotIn("CORTO", testo)  # 23/12/2026: senza telaio la riga non compare
        self.assertIn("Da completare: versione", testo)
        with self.app.app_context():
            self.assertEqual(Veicolo.query.count(), 0)  # l'anteprima non scrive niente
        codice = testo.split('name="codice" value="')[1].split('"')[0]
        r = self.c.post("/stock/fatturati", data={"azione": "conferma", "codice": codice,
                                                  "ubic__magazzinomarte": str(self.sede)})
        self.assertIn("3 veicoli importati, in stock nella loro sede con la posizione da aggiornare.", r.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(Veicolo.query.count(), 3)
            golf = Veicolo.query.filter_by(vin="WVWZZZ1KZAW000123").one()
            self.assertEqual((golf.marca, golf.modello, golf.colore, golf.anno, golf.alimentazione, golf.condizione),
                             ("Volkswagen", "Golf", "Bianco", 2024, "Benzina", "nuovo"))
            # 24/12/2026: ogni veicolo importato per la prima volta è subito in stock, con la posizione da aggiornare
            self.assertEqual((golf.sede_id, golf.stato, golf.attesa, golf.posizione_da_aggiornare),
                             (self.sede, "in_sede", "", True))
            self.assertIsNotNone(golf.impronta)
            seconda = Veicolo.query.filter_by(vin="WVWZZZCDZRW104381").one()
            self.assertEqual((seconda.alimentazione, seconda.colore), ("Diesel", "Blu"))
            self.assertEqual(Veicolo.query.filter_by(vin="WVWZZZ1KZAW000999").one().sede_id, self.sede)
            self.assertEqual(Evento.query.filter_by(tipo="fatturata").count(), 3)
        # l'anteprima vale una volta sola
        r = self.c.post("/stock/fatturati", data={"azione": "conferma", "codice": codice})
        self.assertIn("scaduta o è già stata usata", r.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(Veicolo.query.count(), 3)
        # 24/12/2026: subito nell'elenco di Veicoli in stock, con il segno "posizione da aggiornare"
        pagina = self.c.get("/stock").get_data(as_text=True)
        self.assertNotIn('id="da-localizzare"', pagina)
        self.assertIn("posizione da aggiornare", pagina)

    def test_ogni_veicolo_prende_il_codice_digitale(self):
        # 21/12/2026, NFC digitale: niente adesivo da abbinare dopo, il codice progressivo arriva subito
        testo = self.carica().get_data(as_text=True)
        codice = testo.split('name="codice" value="')[1].split('"')[0]
        r = self.c.post("/stock/fatturati", data={"azione": "conferma", "codice": codice})
        self.assertNotIn("stampa.pdf", r.get_data(as_text=True))  # 27/12/2026: le etichette le genera Getvingo
        with self.app.app_context():
            for v in Veicolo.query:
                self.assertEqual(v.tag.origine, "digitale")
            # stesso telaio da Nuovo veicolo: è già in Getvingo
        r = self.c.post("/piazzale/nuova", data={
            "vin": "WVWZZZ1KZAW000123", "sede_id": self.sede, "condizione": "nuovo", "marca": "Volkswagen",
            "modello": "Golf", "versione": "1.5 eTSI Life", "anno": "2024", "alimentazione": "Benzina", "colore": "Bianco"})
        self.assertIn("già in Getvingo", r.get_data(as_text=True))

    def test_file_degli_usati_e_importati(self):
        testo = self.carica(usati=True).get_data(as_text=True)
        codice = testo.split('name="codice" value="')[1].split('"')[0]
        self.c.post("/stock/fatturati", data={"azione": "conferma", "codice": codice})
        with self.app.app_context():
            usato = Veicolo.query.filter_by(vin="WVWZZZAUZFW000111").one()
            importato = Veicolo.query.filter_by(vin="WVWZZZAUZFW000222").one()
            nuovo = Veicolo.query.filter_by(vin="WVWZZZ1KZAW000123").one()
            self.assertEqual((usato.condizione, usato.km, usato.targa, usato.sede_id), ("usato", 45300, "GH123AB", self.sede))
            self.assertEqual((importato.condizione, importato.km), ("importato", 12000))
            self.assertEqual(nuovo.condizione, "nuovo")

    def test_sede_dal_file(self):
        with self.app.app_context():
            sedi = Sede.query.filter_by(tipo="propria", attiva=True).all()
            a = next(x for x in sedi if x.nome == "Sede A")
            self.assertIs(fatturate.sede_di("SEDE A", sedi), a)
            self.assertIsNone(fatturate.sede_di("Marte", sedi))

    def test_chi_non_modifica_le_auto_non_carica(self):
        self.entra("autista")  # le consegne di base non modificano l'anagrafica
        self.assertEqual(self.c.get("/stock/fatturati").status_code, 403)
        self.assertNotIn("/stock/fatturati", self.c.get("/stock").get_data(as_text=True))

    def test_pulsante_in_veicoli_in_stock(self):
        self.assertIn("/stock/fatturati", self.c.get("/stock").get_data(as_text=True))


if __name__ == "__main__":
    import unittest
    unittest.main()


class TestFileXls(Base):
    """23/12/2026: i file .xls (Excel vecchio, o tabelle HTML e testo salvati come .xls dai gestionali) si leggono."""

    def test_xls_html_e_testo(self):
        from getvingo import uniforma
        html = b"<html><table><tr><th>VIN</th><th>Marca</th></tr><tr><td>ABC</td><td> Fiat </td></tr></table></html>"
        self.assertEqual(uniforma.righe_foglio("f.xls", html), [["VIN", "Marca"], ["ABC", "Fiat"]])
        self.assertEqual(uniforma.righe_foglio("f.xls", b"vin\tmarca\nABC\tFiat\n"), [["vin", "marca"], ["ABC", "Fiat"]])



# 23/12/2026: l'export dello stock del gestionale (stesse intestazioni del file di Enrico)
GESTIONALE = xlsx([
    ["ID", "Targa", "Telaio", "Marca", "Modello", "Descrizione Veicolo", "Colore", "Status", "Descr. Ubicazione",
     "Tipo Ritiro", "Tipo Veicolo", "Alimentazione", "Km", "Data Immatr.", "Versione", "Descrizione Versione"],
    ["1", "", "WVWZZZ1KZAW000123", "Volkswagen", "Golf", "1.5 eTSI Life", "Bianco", "STOCK", "Sede A", "",
     "Autovettura", "Benzina", "", "", "CD13", "Golf Life"],
    ["2", "", "WVWZZZCDZRW104381", "Volkswagen", "Golf", "2.0 TDI Style", "Blu", "VIAGGIANTE", "", "",
     "Autovettura", "Gasolio", "", "", "CD14", "Golf Style"],
    ["3", "AB123CD", "WVWZZZAUZFW000111", "Volkswagen", "Golf", "1.6 TDI", "Grigio", "STOCK", "Sede A",
     "Rottamazione", "Autovettura", "Gasolio", "150000", "10/03/2012", "", ""],
])
USATI_GESTIONALE = xlsx([
    ["Targa", "Telaio", "Marca", "Modello", "Descrizione Veicolo", "Colore", "Status", "Descr. Ubicazione",
     "Tipo Ritiro", "Tipo Veicolo", "Alimentazione", "Km", "Data Immatr."],
    ["GH123AB", "WVWZZZAUZFW000222", "Volkswagen", "Golf", "1.0 TSI Style", "Nero", "STOCK", "Piazzale Luna", "Permuta",
     "Autovettura", "Benzina", "45.300", "15/06/2021"],
])


class TestFileDelGestionale(Base):
    def setUp(self):
        super().setUp()
        self.entra("ufficio")
        self.sede = self._id(Sede, nome="Sede A")

    def anteprima(self, nuovi=GESTIONALE, usati=None):
        dati = {"azione": "anteprima", "file_nuovi": (io.BytesIO(nuovi), "stock.xls")}
        if usati:
            dati["file_usati"] = (io.BytesIO(usati), "usati.xls")
        testo = self.c.post("/stock/fatturati", data=dati, content_type="multipart/form-data").get_data(as_text=True)
        codice = testo.split('name="codice" value="')[1].split('"')[0] if 'name="codice"' in testo else ""
        return testo, codice

    def test_colonne_viaggiante_rottamazione_immatricolazione(self):
        testo, codice = self.anteprima(usati=USATI_GESTIONALE)
        self.assertNotIn("FW000111", testo)  # 23/12/2026: i ritiri per rottamazione non compaiono
        self.assertIn("in arrivo dal costruttore", testo)
        self.assertIn("«Piazzale Luna» · 1 veicolo", testo)
        self.c.post("/stock/fatturati", data={"azione": "conferma", "codice": codice,
                                              "ubic__piazzaleluna": str(self.sede)})
        with self.app.app_context():
            golf = Veicolo.query.filter_by(vin="WVWZZZ1KZAW000123").one()
            self.assertEqual((golf.versione, golf.attesa, golf.sede_id), ("1.5 eTSI Life", "", self.sede))
            self.assertTrue(golf.posizione_da_aggiornare)
            arrivo = Veicolo.query.filter_by(vin="WVWZZZCDZRW104381").one()
            self.assertEqual((arrivo.attesa, arrivo.sede_id, arrivo.alimentazione), ("arrivo", None, "Diesel"))
            self.assertIsNone(Veicolo.query.filter_by(vin="WVWZZZAUZFW000111").first())  # rottamazione
            usato = Veicolo.query.filter_by(vin="WVWZZZAUZFW000222").one()
            self.assertEqual((usato.km, usato.targa, usato.immatricolata_il), (45300, "GH123AB", date(2021, 6, 15)))
            self.assertIsNotNone(arrivo.tag)

    def test_gia_in_getvingo_resta_com_e(self):
        testo, codice = self.anteprima()
        self.c.post("/stock/fatturati", data={"azione": "conferma", "codice": codice})
        with self.app.app_context():
            golf = Veicolo.query.filter_by(vin="WVWZZZ1KZAW000123").one()
            golf.colore = "Bianco perla"
            db.session.commit()
        testo, codice = self.anteprima()
        self.assertIn("Già in Getvingo", testo)
        self.assertEqual(codice, "")  # niente da importare
        with self.app.app_context():
            self.assertEqual(Veicolo.query.filter_by(vin="WVWZZZ1KZAW000123").one().colore, "Bianco perla")

    def test_non_piu_nel_file_si_segna_consegnato(self):
        testo, codice = self.anteprima()
        self.c.post("/stock/fatturati", data={"azione": "conferma", "codice": codice})
        senza_golf = xlsx([["Telaio", "Marca", "Modello", "Status", "Descr. Ubicazione"],
                           ["WVWZZZCDZRW104381", "Volkswagen", "Golf", "VIAGGIANTE", ""]])
        testo, codice = self.anteprima(nuovi=senza_golf)
        self.assertIn("In Getvingo ma non più nel file · 1", testo)
        with self.app.app_context():
            golf_id = Veicolo.query.filter_by(vin="WVWZZZ1KZAW000123").one().id
        self.assertIn(f'name="consegna_{golf_id}"', testo)
        self.c.post("/stock/fatturati", data={"azione": "conferma", "codice": codice,
                                              f"consegna_{golf_id}": "2026-12-20"})
        with self.app.app_context():
            golf = db.session.get(Veicolo, golf_id)
            self.assertEqual((golf.stato, golf.consegnato_at.date()), ("consegnato", date(2026, 12, 20)))

    def test_prima_posizione_porta_in_stock(self):
        from getvingo import console, servizi
        from getvingo.models import Utente, adesso
        testo, codice = self.anteprima()
        self.c.post("/stock/fatturati", data={"azione": "conferma", "codice": codice})
        with self.app.app_context():
            from flask import g
            sede = db.session.get(Sede, self.sede)
            g.org_id = sede.org_id
            golf = Veicolo.query.filter_by(vin="WVWZZZ1KZAW000123").one()
            arrivo = Veicolo.query.filter_by(vin="WVWZZZCDZRW104381").one()
            # 24/12/2026: il veicolo con la sede è già in stock; quello in arrivo no
            self.assertEqual(Veicolo.query.filter(Veicolo.in_stock).count(), 1)
            u = Utente.query.filter_by(email="ufficio@t.it").one()
            servizi.registra_evento(golf, "tocco", u, sede.lat, sede.lon)
            servizi.registra_evento(arrivo, "tocco", u, 0.0, 0.0)  # lontano da ogni sede: resta in arrivo
            self.assertEqual((golf.attesa, arrivo.attesa), ("", "arrivo"))
            servizi.registra_evento(arrivo, "tocco", u, sede.lat, sede.lon)  # arrivato: prende la sede
            self.assertEqual((arrivo.attesa, arrivo.sede_id), ("", self.sede))
            db.session.commit()
            self.assertEqual(Veicolo.query.filter(Veicolo.in_stock).count(), 2)


class TestModelliESpunte(TestFileDelGestionale):
    """23/12/2026, richieste dell'utente: modelli scritti un po' diversi accettati con una formula fissa, anno dalla
    data di immatricolazione, importazione solo dei veicoli spuntati."""

    def test_formula_dei_modelli(self):
        from getvingo import uniforma
        with self.app.app_context():
            self.assertEqual(uniforma.marca_base("VW"), "Volkswagen")
            self.assertEqual(uniforma.marca_base("MERCEDES BENZ VANS"), "Mercedes-Benz")
            self.assertEqual(uniforma.modello_base("Volkswagen", "GOLF 8 VARIANT"), ("Golf", ["8", "VARIANT"]))
            self.assertEqual(uniforma.modello_base("Volkswagen", "T ROC")[0], "T-Roc")
            self.assertEqual(uniforma.modello_base("Fiat", "NUOVA PANDA")[0], "Panda")
            self.assertEqual(uniforma.modello_base("Volkswagen", "8A", "GOLF 1.5 eTSI")[0], "Golf")
            self.assertEqual(uniforma.modello_base("Volkswagen", "Zorro"), (None, None))

    def test_modello_simile_entra_e_solo_gli_spuntati(self):
        file = xlsx([["Telaio", "Marca", "Modello", "Descrizione Veicolo", "Colore", "Status", "Descr. Ubicazione",
                      "Alimentazione", "Data Immatr."],
                     ["WVWZZZ1KZAW000123", "VOLKSWAGEN", "GOLF 8 VARIANT", "GOLF 1.5 ETSI LIFE", "Bianco", "STOCK",
                      "Sede A", "Benzina", "10/03/2024"],
                     ["", "Volkswagen", "Golf", "RIGAVUOTA", "Nero", "STOCK", "Sede A", "Benzina", ""],
                     ["WVWZZZCDZRW104381", "Volkswagen", "T ROC", "1.0 TSI", "Blu", "STOCK", "Sede A", "Benzina", ""]])
        testo, codice = self.anteprima(nuovi=file)
        self.assertNotIn("RIGAVUOTA", testo.upper())
        self.assertNotIn("Da completare: anno", testo)
        self.assertIn("data-spunta", testo)
        self.c.post("/stock/fatturati", data={"azione": "conferma", "codice": codice, "con_spunte": "1",
                                              "vin": "WVWZZZ1KZAW000123"})
        with self.app.app_context():
            golf = Veicolo.query.filter_by(vin="WVWZZZ1KZAW000123").one()
            self.assertEqual((golf.marca, golf.modello, golf.anno), ("Volkswagen", "Golf", 2024))
            self.assertIn("Variant", golf.versione)
            self.assertNotIn("Golf", golf.versione)
            self.assertIsNone(Veicolo.query.filter_by(vin="WVWZZZCDZRW104381").first())  # senza spunta


class TestAllestimentoEPiazzale(TestFileDelGestionale):
    """24/12/2026, richieste dell'utente: allestimento uguale per tutti (motorizzazione · versione · cavalli · resto),
    ubicazione = indirizzo di un piazzale → in stock lì con la posizione da aggiornare, anteprima dell'anagrafica."""

    def test_ordine_fisso_dell_allestimento(self):
        from getvingo import uniforma
        casi = {
            ("LA PRIMA 145CV 1.2 HYBRID EDCT", ()): "1.2 Hybrid La Prima 145cv eDCT",
            ("Life 1.5 TSI 150 CV DSG", ()): "1.5 TSI Life 150cv DSG",
            ("Allure 1.2 PureTech 110kW/150cv EAT8", ()): "1.2 PureTech Allure 150cv EAT8",
            ("1,6 TDI 115CV Style 5 porte", ()): "1.6 TDI Style 115cv 5 porte",
            ("1.5 eTSI Life", ("8", "VARIANT")): "1.5 eTSI Life 8 Variant",
        }
        for (testo, resto), atteso in casi.items():
            self.assertEqual(uniforma.allestimento_ordinato(testo, resto), atteso)
        # cilindrata e potenza in colonne a parte; i kW diventano cavalli con la conversione esatta
        self.assertEqual(uniforma.allestimento_ordinato("Business", (), "1199", "100 kW"), "1.2 Business 136cv")

    def piazzale(self):
        with self.app.app_context():
            sede = db.session.get(Sede, self.sede)
            p = Sede(nome="Piazzale Nord", tipo="propria", luogo="piazzale", indirizzo="Viale Italia 140",
                     comune="Villorba (TV)", lat=45.7, lon=12.2, org_id=sede.org_id)
            db.session.add(p)
            db.session.commit()
            return p.id

    def test_indirizzo_del_piazzale_in_stock_con_posizione_da_aggiornare(self):
        from getvingo import servizi
        from getvingo.models import Utente
        piazzale = self.piazzale()
        file = xlsx([["Telaio", "Marca", "Modello", "Descrizione Veicolo", "Colore", "Status", "Descr. Ubicazione",
                      "Alimentazione"],
                     ["WVWZZZ1KZAW000123", "Volkswagen", "Golf", "GOLF LIFE 150 CV 1.5 ETSI DSG", "Bianco", "STOCK",
                      "V.le Italia, 140 - 31020 Villorba", "Benzina"],
                     ["WVWZZZCDZRW104381", "Volkswagen", "Golf", "2.0 TDI Style", "Blu", "STOCK",
                      "Viale Italia 14", "Gasolio"]])
        testo, codice = self.anteprima(nuovi=file)
        self.assertIn("In stock · Piazzale Nord", testo)
        self.assertIn("posizione da aggiornare", testo)
        self.assertIn('data-anteprima="nuovi-2"', testo)  # anteprima della singola anagrafica
        self.assertIn('id="anag-nuovi-2"', testo)
        self.assertIn("nel file: «GOLF LIFE 150 CV 1.5 ETSI DSG»", testo)
        self.assertIn("«Viale Italia 14» · 1 veicolo", testo)  # civico diverso: non è quel piazzale
        self.c.post("/stock/fatturati", data={"azione": "conferma", "codice": codice})
        with self.app.app_context():
            golf = Veicolo.query.filter_by(vin="WVWZZZ1KZAW000123").one()
            self.assertEqual((golf.versione, golf.attesa, golf.sede_id, golf.posizione_da_aggiornare),
                             ("1.5 eTSI Life 150cv DSG", "", piazzale, True))
            self.assertEqual(Veicolo.query.filter(Veicolo.in_stock).count(), 1)  # in stock subito
            self.assertIsNone(Veicolo.query.filter_by(vin="WVWZZZCDZRW104381").first())  # sede non scelta
        self.assertIn("posizione da aggiornare", self.c.get("/stock").get_data(as_text=True))
        with self.app.app_context():
            from flask import g
            golf = Veicolo.query.filter_by(vin="WVWZZZ1KZAW000123").one()
            g.org_id = golf.org_id
            u = Utente.query.filter_by(email="ufficio@t.it").one()
            servizi.registra_evento(golf, "tocco", u, 45.7, 12.2)  # primo tocco: la posizione è sua
            self.assertFalse(golf.posizione_da_aggiornare)

    def test_pagina_di_caricamento(self):
        testo = self.c.get("/stock/fatturati").get_data(as_text=True)
        self.assertIn("data-file-zona", testo)
        self.assertIn("Motorizzazione", testo)
        self.assertIn('aria-current="step"', testo)


class TestLineaRitiroMotoModelliColori(TestCaricaFatturati):
    """24/12/2026, richieste dell'utente: Linea (Km 0), Data ritiro, moto e bici escluse, modelli mai visti configurati,
    colori con la linea comune, filtri e "Importa" del singolo veicolo nell'anteprima."""
    FILE = xlsx([
        ["Telaio", "Marca", "Modello", "Descrizione Veicolo", "Colore", "Linea", "Tipo Veicolo", "Data Ritiro",
         "Descr. Ubicazione", "Alimentazione", "Km"],
        ["WVWZZZ1KZAW000123", "Volkswagen", "Golf", "Life 1.5 TSI 150 CV DSG", "STONE GREY MATELLIC", "KM0",
         "Autovettura", "18/12/2026", "Sede A", "Benzina", "12"],
        ["WVWZZZ1KZAW000999", "Volkswagen", "Golf", "Style", "NERO MET", "NORMALE", "Autovettura", "", "Sede A",
         "Benzina", ""],
        ["ZFA31200000123456", "Fiat", "Pandina III 2024 Cross", "1.0 Hybrid 70cv", "BIANCO GELATO", "DEMO",
         "Autovettura", "10/12/2026", "Sede A", "Ibrida Benzina", "5"],
        ["ZDM1BB4V0EB000001", "Ducati", "Monster", "937", "ROSSO", "NORMALE", "Moto", "", "Sede A", "Benzina", ""],
    ])

    def anteprima(self):
        r = self.c.post("/stock/fatturati", data={"azione": "anteprima", "file_nuovi": (io.BytesIO(self.FILE), "n.xlsx")},
                        content_type="multipart/form-data")
        testo = r.get_data(as_text=True)
        return testo, testo.split('name="codice" value="')[1].split('"')[0]

    def test_km0_ritiro_moto_modello_nuovo_colori(self):
        testo, codice = self.anteprima()
        self.assertNotIn("Monster", testo)  # moto: non compare
        self.assertIn("moto o bici", testo)
        self.assertIn("modello nuovo", testo)
        self.assertIn("data-filtri", testo)
        self.assertIn('name="solo"', testo)
        self.c.post("/stock/fatturati", data={"azione": "conferma", "codice": codice})
        with self.app.app_context():
            km0 = Veicolo.query.filter_by(vin="WVWZZZ1KZAW000123").one()
            self.assertEqual((km0.condizione, km0.km0, km0.km, km0.colore), ("nuovo", True, 12, "Grigio Stone metallizzato"))
            self.assertEqual(km0.creato_at.date(), date(2026, 12, 18))  # in stock dalla data di ritiro
            normale = Veicolo.query.filter_by(vin="WVWZZZ1KZAW000999").one()
            self.assertEqual((normale.km0, normale.colore), (False, "Nero metallizzato"))
            pandina = Veicolo.query.filter_by(vin="ZFA31200000123456").one()
            self.assertEqual((pandina.modello, pandina.km0), ("Pandina", True))
            self.assertIn("Cross", pandina.versione)
            self.assertIsNone(Veicolo.query.filter_by(vin="ZDM1BB4V0EB000001").first())
        pagina = self.c.get("/stock").get_data(as_text=True)
        self.assertIn("Km 0", pagina)

    def test_scheda_e_anteprima_in_stock(self):
        """24/12/2026: alimentazione con il mese di immatricolazione, Stampa l'adesivo in testa, anteprima della mappa."""
        testo, codice = self.anteprima()
        self.c.post("/stock/fatturati", data={"azione": "conferma", "codice": codice})
        with self.app.app_context():
            v = Veicolo.query.filter_by(vin="WVWZZZ1KZAW000123").one()
            v.immatricolata_il = date(2026, 12, 3)
            db.session.commit()
            vid = v.id
        scheda = self.c.get(f"/veicolo/{vid}").get_data(as_text=True)
        self.assertIn("Alimentazione</dt>", scheda)
        self.assertIn("Immatricolazione</dt>", scheda)
        self.assertIn("12/2026", scheda)
        self.assertIn('class="carta-auto-azioni"', scheda)
        self.assertNotIn("Immatricolato il", scheda)
        pagina = self.c.get("/stock").get_data(as_text=True)
        self.assertIn('"cond": "Km 0"', pagina)
        self.assertIn('"immatricolato": "12/2026"', pagina)

    def test_importa_solo_un_veicolo_e_l_anteprima_resta(self):
        testo, codice = self.anteprima()
        r = self.c.post("/stock/fatturati", data={"azione": "conferma", "codice": codice, "con_spunte": "1",
                                                  "solo": "WVWZZZ1KZAW000999"})
        testo = r.get_data(as_text=True)
        self.assertIn("importato, in stock a Sede A", testo)
        self.assertIn("Anteprima dell", testo)  # si resta nell'anteprima per gli altri
        with self.app.app_context():
            self.assertEqual(Veicolo.query.count(), 1)
        nuovo_codice = testo.split('name="codice" value="')[1].split('"')[0]
        self.assertNotEqual(nuovo_codice, codice)
        self.c.post("/stock/fatturati", data={"azione": "conferma", "codice": nuovo_codice})
        with self.app.app_context():
            self.assertEqual(Veicolo.query.count(), 3)  # gli altri due; la moto mai


class TestColoriComuni(unittest.TestCase):
    def test_linea_comune(self):
        from getvingo import uniforma
        for scritto, atteso in [("STONE GREY MATELLIC", "Grigio Stone metallizzato"), ("NERO MET", "Nero metallizzato"),
                                ("ALPINE WHITE TETTO NERO", "Bianco Alpine con tetto nero"),
                                ("JAZZ BLUE PEARL COAT", "Blu Jazz perla"), ("Vernice Blu Lancia", "Blu Lancia"),
                                ("bianco", "Bianco"), ("ROSSO AMORE/BIANCO", "Rosso Amore / Bianco"),
                                ("Grigio Stone metallizzato", "Grigio Stone metallizzato")]:
            self.assertEqual(uniforma.colore_comune(scritto), atteso)
        self.assertEqual(uniforma.modello_nuovo("Pandina III 2024 Cross"), ("Pandina", ["Cross"]))
        self.assertEqual(uniforma.modello_nuovo("NV400 35 FWD E5 2014")[0], "NV400")


class TestArchivioImportazioni(TestLineaRitiroMotoModelliColori):
    """24/12/2026, richiesta dell'utente: archivio dei file importati con data, ora e chi l'ha fatto."""
    def test_archivio(self):
        from getvingo.models import ImportazioneGestionale
        testo, codice = self.anteprima()
        r = self.c.post("/stock/fatturati", data={"azione": "conferma", "codice": codice, "con_spunte": "1",
                                                  "solo": "WVWZZZ1KZAW000999"})
        nuovo_codice = r.get_data(as_text=True).split('name="codice" value="')[1].split('"')[0]
        self.c.post("/stock/fatturati", data={"azione": "conferma", "codice": nuovo_codice})
        with self.app.app_context():
            voci = ImportazioneGestionale.query.order_by(ImportazioneGestionale.id).all()
            self.assertEqual([(v.importati, v.solo) for v in voci], [(1, True), (2, False)])
            self.assertEqual(voci[0].elenco_file[0]["percorso"], voci[1].elenco_file[0]["percorso"])  # una copia sola
            self.assertTrue(voci[0].utente_nome)
            vid = voci[1].id
        pagina = self.c.get("/stock/fatturati").get_data(as_text=True)
        self.assertIn("Archivio delle importazioni", pagina)
        self.assertIn("n.xlsx", pagina)
        r = self.c.get(f"/stock/fatturati/archivio/{vid}/nuovi")
        self.assertEqual((r.status_code, r.data), (200, self.FILE))
        self.assertEqual(self.c.get(f"/stock/fatturati/archivio/{vid}/usati").status_code, 404)


NUOVI_DUBBI = xlsx([
    ["Telaio", "Targa", "Descrizione Marca", "Descrizione Modello", "Descrizione veicolo", "Colore", "Status",
     "Descr. Ubicazione", "Alimentazione", "Descr. Linea", "Tipo Veicolo"],
    ["ZFA31200000123456", "BT0045", "", "500", "500 1.0 HYBRID DOLCEVITA DOLCEVITA 70CV", "549 - BIANCO PASTELLO", "STOCK", "Sede A", "", "NORMALE", "Autovettura"],
    ["ZFA31200000123457", "", "FIAT", "500", "500 1.0 HYBRID DOLCEVITA 70CV", "314", "STOCK", "Sede A", "", "NORMALE", "Autovettura"],
    ["LSFAM11A0PA000111", "", "MAXUS", "VAN", "DELIVER 7 2.0 L2H1 150CV", "BIANCO", "STOCK", "Sede A", "", "NORMALE", "Autocarro"],
    ["WVWZZZ1KZAW000999", "GA 123 BC", "VOLKSWAGEN", "POLO", "POLOPOLO LIFE 1.0TSI 95CV", "NERO", "STOCK", "Sede A", "Benzina", "NORMALE", "Autovettura"],
    ["WVWZZZ1KZAW000888", "", "VOLKSWAGEN", "TIGUAN", "TIGUAN LIFE 2.0 150CV", "NERO", "STOCK", "Sede A", "", "NORMALE", "Autovettura"],
])


class TestNuoviConDubbi(TestCaricaFatturati):
    """24/12/2026 sera, richieste dell'utente: targa solo se italiana, marca dal modello, parole doppie e attaccate,
    codice colore tolto, nuovo con targa = Km 0, alimentazione dalla descrizione, furgoni diesel, e nei dubbi si
    chiede conferma nell'anteprima invece di indovinare."""

    def anteprima(self):
        r = self.c.post("/stock/fatturati", data={"azione": "anteprima", "file_nuovi": (io.BytesIO(NUOVI_DUBBI), "n.xlsx")},
                        content_type="multipart/form-data")
        testo = r.get_data(as_text=True)
        return testo, testo.split('name="codice" value="')[1].split('"')[0]

    def test_regole_e_domande(self):
        testo, codice = self.anteprima()
        self.assertIn("Da confermare", testo)
        self.assertIn("Nel file c&#39;è solo il codice colore 314", testo)
        self.assertIn("Nel file il modello è «VAN»", testo)
        self.assertIn('data-metti="Deliver 7"', testo)
        nomi = set(re.findall(r'name="(dato__[^"]+)"', testo))
        colore = next(n for n in nomi if n.startswith("dato__colore__"))
        modello = next(n for n in nomi if n.startswith("dato__modello__"))
        alim = next(n for n in nomi if n.startswith("dato__alimentazione__"))
        self.assertEqual(len([n for n in nomi if n.startswith("dato__alimentazione__")]), 1)  # solo la Tiguan
        # risposte nell'anteprima, poi importa tutto
        r = self.c.post("/stock/fatturati", data={"azione": "riprendi", "codice": codice, colore: "Rosso passione",
                                                  modello: "Deliver 7", alim: "Diesel"})
        testo = r.get_data(as_text=True)
        self.assertIn("confermato", testo)
        codice = testo.split('name="codice" value="')[1].split('"')[0]
        self.c.post("/stock/fatturati", data={"azione": "conferma", "codice": codice})
        with self.app.app_context():
            v = {x.vin: x for x in Veicolo.query.all()}
            cinquecento = v["ZFA31200000123456"]
            self.assertEqual((cinquecento.marca, cinquecento.modello, cinquecento.targa, cinquecento.km0),
                             ("Fiat", "500", "", False))  # «BT0045» non è una targa italiana
            self.assertEqual(cinquecento.colore, "Bianco pastello")
            self.assertEqual(cinquecento.alimentazione, "Ibrida benzina")
            self.assertEqual(cinquecento.versione.lower().count("dolcevita"), 1)
            self.assertEqual(v["ZFA31200000123457"].colore, "Rosso Passione")  # linea comune dei colori
            maxus = v["LSFAM11A0PA000111"]
            self.assertEqual((maxus.modello, maxus.alimentazione), ("Deliver 7", "Diesel"))
            polo = v["WVWZZZ1KZAW000999"]
            self.assertEqual((polo.targa, polo.km0), ("GA123BC", True))  # nuovo con la targa = Km 0
            self.assertNotIn("polo", polo.versione.lower())
            self.assertIn("1.0 TSI", polo.versione)
            self.assertEqual(v["WVWZZZ1KZAW000888"].alimentazione, "Diesel")

    def test_senza_risposta_resta_da_completare(self):
        _, codice = self.anteprima()
        self.c.post("/stock/fatturati", data={"azione": "conferma", "codice": codice})
        with self.app.app_context():
            v = {x.vin: x for x in Veicolo.query.all()}
            self.assertEqual(v["ZFA31200000123457"].colore, "")  # mai «314» come colore
            self.assertEqual(v["WVWZZZ1KZAW000888"].alimentazione, "")

    def test_veicoli_importati_prima_sistemati(self):
        with self.app.app_context():
            org = db.session.get(Sede, self.sede).org_id
            v = Veicolo(vin="ZFA31200000123999", marca="00", modello="500", versione="500 1.0 Hybrid Dolcevita Dolcevita",
                        colore="549 - BIANCO PASTELLO", targa="BT0045", condizione="nuovo", org_id=org,
                        sede_id=self.sede, stato="in_sede")
            w = Veicolo(vin="ZFA31200000123998", marca="Fiat", modello="Panda", versione="1.0 Hybrid City Life",
                        colore="Nero", targa="GA123BC", condizione="nuovo", org_id=org, sede_id=self.sede,
                        stato="in_sede")
            db.session.add_all([v, w])
            db.session.flush()
            for x in (v, w):
                db.session.add(Evento(veicolo=x, tipo="fatturata", org_id=org))
            db.session.commit()
            self.assertEqual(fatturate.sistema_importati(), 2)
            v, w = db.session.get(Veicolo, v.id), db.session.get(Veicolo, w.id)
            self.assertEqual((v.marca, v.targa, v.colore, v.alimentazione), ("Fiat", "", "Bianco pastello", "Ibrida benzina"))
            self.assertEqual(v.versione.lower().count("dolcevita"), 1)
            self.assertTrue(w.km0)
            self.assertEqual(fatturate.sistema_importati(), 0)  # una volta sola

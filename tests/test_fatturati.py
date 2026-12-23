"""21/12/2026: Excel dei veicoli fatturati in un periodo -> Veicoli in stock con i dati compilati (fatturate.py)."""
import io
import os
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
        self.assertIn("sede «Magazzino Marte» non trovata", testo)
        self.assertIn("telaio non valido", testo)
        self.assertIn("Da completare: versione", testo)
        with self.app.app_context():
            self.assertEqual(Veicolo.query.count(), 0)  # l'anteprima non scrive niente
        codice = testo.split('name="codice" value="')[1].split('"')[0]
        r = self.c.post("/stock/fatturati", data={"azione": "conferma", "codice": codice})
        self.assertIn("2 veicoli messi in stock", r.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(Veicolo.query.count(), 2)
            golf = Veicolo.query.filter_by(vin="WVWZZZ1KZAW000123").one()
            self.assertEqual((golf.marca, golf.modello, golf.colore, golf.anno, golf.alimentazione, golf.condizione),
                             ("Volkswagen", "Golf", "Bianco", 2024, "Benzina", "nuovo"))
            self.assertEqual((golf.sede_id, golf.stato), (self.sede, "in_sede"))
            self.assertIsNotNone(golf.impronta)
            seconda = Veicolo.query.filter_by(vin="WVWZZZCDZRW104381").one()
            self.assertEqual((seconda.alimentazione, seconda.colore), ("Diesel", "Blu"))
            self.assertEqual(Evento.query.filter_by(tipo="fatturata").count(), 2)
        # l'anteprima vale una volta sola
        r = self.c.post("/stock/fatturati", data={"azione": "conferma", "codice": codice})
        self.assertIn("scaduta o è già stata usata", r.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(Veicolo.query.count(), 2)

    def test_ogni_veicolo_prende_il_codice_digitale(self):
        # 21/12/2026, NFC digitale: niente adesivo da abbinare dopo, il codice progressivo arriva subito
        testo = self.carica().get_data(as_text=True)
        codice = testo.split('name="codice" value="')[1].split('"')[0]
        r = self.c.post("/stock/fatturati", data={"azione": "conferma", "codice": codice})
        self.assertIn("/adesivi/stampa.pdf?veicolo=", r.get_data(as_text=True))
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

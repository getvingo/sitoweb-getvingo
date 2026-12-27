"""La base comune del design (design-definitivo-v2.txt, sezione 0): valori scritti a mano fuori scala non entrano."""
import pathlib
import re
import unittest

QUI = pathlib.Path(__file__).resolve().parent.parent / "getvingo"
CSS = {n: re.sub(r"/\*.*?\*/", "", (QUI / "static" / n).read_text(), flags=re.S) for n in ("style.css", "ios.css", "chiedi.css")}
PAGINE = {str(p.relative_to(QUI)): p.read_text() for p in (QUI / "templates").rglob("*.html") if "email" not in p.parts}


class TestBaseComune(unittest.TestCase):
    def test_pesi(self):
        for nome, t in CSS.items():
            fuori = re.findall(r"font(?:-weight)?:\s*(?:100|200|300|500|650|750|800|900|bolder|lighter)\b[^;}]*", t)
            self.assertEqual(fuori, [], nome)

    def test_pesi_nelle_pagine(self):
        for nome, t in PAGINE.items():
            self.assertEqual(re.findall(r'style="[^"]*font-weight:\s*(?:500|650|750|800|900)', t), [], nome)

    def test_niente_finestra_del_browser(self):
        for nome, t in PAGINE.items():
            self.assertNotRegex(t, r"\bconfirm\(", nome + ": usare data-conferma")

    def test_niente_riga_sopra_il_titolo(self):
        for nome, t in PAGINE.items():
            self.assertNotRegex(t, r'class="sopratitolo">(?:(?!</div>).)*</div>\s*<h1', nome + ": usare sotto-titolo")

    def test_testi_in_scala(self):
        """Le dimensioni in px dirette sono solo per numeri speciali (bussola, foglio DDT, etichette)."""
        for nome, t in CSS.items():
            t = re.sub(r"@media print\s*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}", "", t)
            fuori = [x for x in re.findall(r"font-size:\s*([\d.]+)px", t) if float(x) not in AMMESSI and float(x) < 34]
            self.assertEqual(fuori, [], nome)


AMMESSI = {12, 13, 15, 17, 20, 28}

if __name__ == "__main__":
    unittest.main()

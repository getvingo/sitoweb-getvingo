"""27/12/2026: revisione di sicurezza. Un test per ogni problema trovato e corretto."""
import io
import os
import tempfile
import time
import unittest

from flask import g

from getvingo import auth, servizi
from getvingo.models import (adesso, Azienda, Azione, Ddt, DdtArchivio, InvitoLink, Organizzazione, Sede, Tag, TrasferimentoDealer,
                             Utente, Veicolo, db)
from tests.test_flusso import POS, VIN, Base

SVG = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><path d="M0 0h10v10z"/></svg>'


class DueDealer(Base):
    """Il dealer 1 (Test) e il dealer 2 (Altra Auto), con la P. IVA del secondo tra le destinazioni del primo."""
    def setUp(self):
        super().setUp()
        self.app.instance_path = tempfile.mkdtemp()
        with self.app.app_context():
            org = Organizzazione(nome="Altra Auto S.p.A.", sigla="ALTRA")
            db.session.add(org)
            db.session.flush()
            self.org2 = org.id
            db.session.add_all([
                Azienda(org_id=org.id, ragione_sociale="Altra Auto S.p.A.", piva="IT01234567890"),
                Sede(org_id=org.id, nome="Altra sede", tipo="propria", lat=46.0, lon=12.0),
                Sede(nome="Altra Auto Treviso", tipo="concessionario", piva="01234567890", lat=45.2, lon=12.2)])
            u = Utente(org_id=org.id, nome="Altro", email="altro@t.it", ruolo="admin")
            u.imposta_password("pw")
            db.session.add(u)
            db.session.commit()

    def leggi(self, funzione, org=1):
        with self.app.app_context():
            g.org_id = org
            return funzione()


class TestAccessi(DueDealer):
    def test_email_dei_gestori_non_si_puo_prendere(self):
        self.app.config["GESTORI"] = "capo@getvingo.com"
        with self.app.app_context():
            from getvingo import accessi
            g.org_id = 1
            inv = accessi.crea_invito_link(db.session.get(Organizzazione, 1), "backoffice")
            db.session.commit()
            codice = inv.codice
        dati = {"nome": "Finto", "cognome": "Capo", "email": "Capo@getvingo.com", "nuova": "Sicura-2026-x",
                "conferma": "Sicura-2026-x"}
        self.app.test_client().post(f"/invito/{codice}", data=dati)
        uid = self._id(Utente, email="ufficio@t.it")
        self.c.post(f"/admin/utenti/{uid}", data={"nome": "U", "email": "capo@getvingo.com", "attivo": "1"})
        self.c.post("/admin/concessionaria", data={"nome": "Finto", "email": "capo@getvingo.com", "ruolo": "backoffice"})
        self.assertEqual(self.leggi(lambda: Utente.query.filter_by(email="capo@getvingo.com").count()), 0)

    def test_il_dealer_non_tocca_l_account_di_un_gestore(self):
        self.app.config["GESTORI"] = "ufficio@t.it"
        uid = self._id(Utente, email="ufficio@t.it")
        r = self.c.post(f"/admin/utenti/{uid}", data={"azione": "link"}, follow_redirects=True).get_data(as_text=True)
        self.assertIn("gestore Getvingo", r)
        self.assertNotIn("/imposta-password/", r)

    def test_nessuno_sceglie_o_legge_la_password_di_un_altro(self):
        uid = self._id(Utente, email="ufficio@t.it")
        prima = self.leggi(lambda: db.session.get(Utente, uid).password_hash)
        self.c.post(f"/admin/utenti/{uid}", data={"azione": "genera_password"})
        self.c.post(f"/admin/utenti/{uid}", data={"nome": "Ufficio", "email": "ufficio@t.it", "attivo": "1",
                                                 "password": "Sicura-2026-x"})
        self.assertEqual(self.leggi(lambda: db.session.get(Utente, uid).password_hash), prima)
        html = self.c.get(f"/admin/utenti/{uid}").get_data(as_text=True)
        self.assertNotIn('name="password"', html)
        self.assertNotIn("genera_password", html)

    def test_esci_chiude_anche_le_copie_della_sessione(self):
        copia = self.app.test_client()
        with self.c.session_transaction() as s:
            dati = dict(s)
        with copia.session_transaction() as s:
            s.update(dati)
        self.assertEqual(copia.get("/admin/").status_code, 200)
        self.c.post("/logout")
        self.assertIn("/login", copia.get("/admin/").headers["Location"])
        self.entra("admin")
        self.assertEqual(self.c.get("/admin/").status_code, 200)

    def test_esci_vale_anche_dopo_vedi_come(self):
        copia = self.app.test_client()
        with self.c.session_transaction() as s:
            dati = dict(s)
        with copia.session_transaction() as s:
            s.update(dati)
        self.c.post("/admin/vedi-come/consegne")
        self.c.post("/logout")
        self.assertIn("/login", copia.get("/admin/").headers["Location"])

    def test_dopo_l_accesso_si_resta_sul_portale(self):
        for fuori in ("/%09/evil.example", "//evil.example", "/%5Cevil.example", "https://evil.example", "/%0A/evil.example"):
            self.c.post("/logout")
            r = self.c.post(f"/login?next={fuori}", data={"email": "admin@t.it", "password": "pw"})
            self.assertEqual(r.headers["Location"], "/", fuori)
        self.c.post("/logout")
        r = self.c.post("/login?next=/ddt?stato=aperto", data={"email": "admin@t.it", "password": "pw"})
        self.assertEqual(r.headers["Location"], "/ddt?stato=aperto")

    def test_il_tempo_non_dice_se_l_email_esiste(self):
        c = self.app.test_client()

        def tempo(email):
            auth._falliti.clear()
            t = time.perf_counter()
            c.post("/login", data={"email": email, "password": "sbagliata"})
            return time.perf_counter() - t
        tempo("nessuno@t.it")
        vero, finto = min(tempo("admin@t.it") for _ in range(3)), min(tempo("nessuno@t.it") for _ in range(3))
        self.assertLess(abs(vero - finto), max(vero, finto) * 0.6)

    def test_console_due_passaggi_facoltativi_per_ora(self):
        self.app.config["GESTORI"] = "admin@t.it"
        self.assertFalse(self.app.config["CONSOLE_2FA_OBBLIGATORIA"])
        self.assertNotIn("/sicurezza", self.c.get("/piattaforma/").headers.get("Location", ""))

    def test_console_solo_con_due_passaggi(self):
        self.app.config.update(GESTORI="admin@t.it", CONSOLE_2FA_OBBLIGATORIA=True)
        r = self.c.get("/piattaforma/")
        self.assertIn("/piattaforma/sicurezza", r.headers["Location"])
        self.assertIn("/piattaforma/sicurezza", self.c.post(f"/piattaforma/{self.org2}/entra").headers["Location"])
        self.assertEqual(self.c.get("/piattaforma/sicurezza").status_code, 200)
        with self.app.app_context():
            Utente.query.filter_by(email="admin@t.it").one().totp_attivo = True
            db.session.commit()
        self.assertEqual(self.c.get("/piattaforma/", follow_redirects=True).status_code, 200)


class TestDocumenti(DueDealer):
    def test_il_ddt_si_annulla_e_resta(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        d = self.ddt()
        self.c.post(f"/ddt/{d}/annulla")  # senza motivo no
        self.assertIsNone(self.leggi(lambda: db.session.get(Ddt, d).annullato_at))
        self.c.post(f"/ddt/{d}/annulla", data={"motivo": "Destinazione sbagliata"})

        def controlla():
            doc = db.session.get(Ddt, d)
            self.assertEqual((doc.annullato_da.nome, doc.motivo_annullamento), ("Admin", "Destinazione sbagliata"))
            self.assertEqual(db.session.get(Veicolo, vid).stato, "in_sede")
            self.assertGreaterEqual(DdtArchivio.query.count(), 1)
            return Azione.query.filter_by(tipo="annullamento").one().id, doc.numero
        azione, numero = self.leggi(controlla)
        self.c.post(f"/azione/{azione}/ripristina")  # definitivo
        self.assertIsNotNone(self.leggi(lambda: db.session.get(Ddt, d).annullato_at))
        self.assertIn("Destinazione sbagliata", self.c.get(f"/ddt/{d}").get_data(as_text=True))
        self.parti(vid, "Carrozzeria B")
        nuovo = self.leggi(lambda: Ddt.query.order_by(Ddt.id.desc()).first().numero)
        self.assertEqual(nuovo, numero + 1)  # il numero non si riusa

    def test_anche_l_amministratore_lascia_traccia(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        d = self.ddt()
        self.c.post(f"/ddt/{d}/modifica", data=self.dati("Carrozzeria B", conducente="Luca Neri"))

        def controlla():
            doc = db.session.get(Ddt, d)
            self.assertEqual(doc.movimento.conducente, "Luca Neri")
            self.assertEqual([r.utente.nome for r in doc.revisioni], ["Admin"])
        self.leggi(controlla)

    def test_strumenti_di_prova_solo_nelle_demo(self):
        self.abbina()
        for strada, dati in (("/admin/svuota", {"conferma": "SVUOTA"}), ("/admin/prova", {}),
                             ("/admin/firme-facoltative", {"attive": "1"})):
            self.assertEqual(self.c.post(strada, data=dati).status_code, 403, strada)
        self.assertEqual(self.leggi(lambda: Veicolo.query.count()), 1)
        self.assertNotIn("/admin/svuota", self.c.get("/admin/").get_data(as_text=True))

        def firme(prova):
            org = db.session.get(Organizzazione, 1)
            org.firme_facoltative, org.prova = True, prova
            return servizi.firme_facoltative()
        self.assertFalse(self.leggi(lambda: firme(False)))  # rimasto acceso: in un dealer vero non vale
        self.assertTrue(self.leggi(lambda: firme(True)))

    def test_niente_formule_nei_file(self):
        out = io.StringIO()
        servizi.scrittore_csv(out).writerow(["=1+1", "@SUM(A1)", "-cmd", "+39 0422", "-12,5", "Golf", 3])
        self.assertEqual(out.getvalue().strip(), "'=1+1;'@SUM(A1);'-cmd;'+39 0422;-12,5;Golf;3")


class TestSeparazione(DueDealer):
    def test_logo_solo_del_proprio_dealer(self):
        self.abbina()
        self.c.post("/admin/marchi", data={"marca": "Volkswagen", "file": (io.BytesIO(SVG), "vw.svg")},
                    content_type="multipart/form-data")
        mio = "/marchi/ufficiali/org-1/volkswagen.svg"
        self.assertIn(mio, self.c.get("/admin/marchi").get_data(as_text=True))
        self.assertEqual(self.c.get(mio).status_code, 200)
        self.entra("altro")
        self.assertEqual(self.c.get(mio).status_code, 404)
        with self.app.test_request_context():
            from getvingo import marchi
            g.org_id = self.org2
            self.assertNotIn("org-1", marchi.url("Volkswagen") or "")
            marchi.rimuovi_ufficiale("Volkswagen")
        self.assertTrue(os.path.exists(os.path.join(self.app.instance_path, mio[1:])))

    def test_svg_che_blocca_il_portale(self):
        from getvingo import marchi
        for cattivo in (b'<svg><image id="a" href="#a"/></svg>', b'<svg xmlns:s="x"><s:image/></svg>',
                        b'<!DOCTYPE svg [<!ENTITY a "b">]><svg/>', b"<svg><script/></svg>"):
            self.assertFalse(marchi.svg_sicuro(cattivo), cattivo)
        self.assertTrue(marchi.svg_sicuro(SVG))

    def test_i_link_degli_adesivi_non_dicono_niente(self):
        self.abbina()
        c = self.app.test_client()
        vero, finto = c.get("/t/ABCD2345"), c.get("/t/ABCD9999")
        self.assertEqual((vero.status_code, finto.status_code), (200, 200))
        pagina = vero.get_data(as_text=True)
        for dato in ("Golf", "Bianco", VIN[-4:]):
            self.assertNotIn(dato, pagina)
        self.assertEqual(pagina.replace("ABCD2345", "X"), finto.get_data(as_text=True).replace("ABCD9999", "X"))
        self.entra("altro")
        self.assertNotIn("Golf", self.c.get("/t/ABCD2345").get_data(as_text=True))

    def test_il_qr_stampato_mostra_ancora_i_dati(self):
        self.abbina()
        with self.app.app_context():
            from getvingo import adesivi_digitali
            g.org_id = 1
            db.session.get(Organizzazione, 1).sigla = "TEST"
            t = Tag.query.filter_by(codice="ABCD2345").one()
            t.codice = "TEST-0001"
            codice = adesivi_digitali.codice_completo(t)
            db.session.commit()
        self.assertIn("Golf", self.app.test_client().get(f"/q/{codice}").get_data(as_text=True))


class TestTrasferimenti(DueDealer):
    def proponi(self):
        vid = self.abbina()
        self.parti(vid, "Altra Auto Treviso", causale="Vendita", lavorazione="Nessuna (solo trasferimento)")
        self.c.post(f"/veicolo/{vid}/trasferisci")
        return vid, self.leggi(lambda: TrasferimentoDealer.query.one().id)

    def veicoli2(self):
        return self.leggi(lambda: Veicolo.query.filter_by(vin=VIN).count(), self.org2)

    def test_entra_solo_se_accetta(self):
        vid, p = self.proponi()
        self.assertEqual(self.veicoli2(), 0)
        self.assertIn("In attesa di Altra Auto", self.c.get(f"/veicolo/{vid}").get_data(as_text=True))
        self.assertEqual(self.c.post(f"/trasferimenti/{p}", data={"azione": "accetta"}).status_code, 404)  # non chi propone
        self.entra("altro")
        self.assertIn("da accettare", self.c.get("/").get_data(as_text=True))
        self.assertIn("Test S.r.l.", self.c.get("/trasferimenti").get_data(as_text=True))
        self.c.post(f"/trasferimenti/{p}", data={"azione": "accetta"})
        nuovo = self.leggi(lambda: Veicolo.query.filter_by(vin=VIN).one(), self.org2)
        self.assertEqual((nuovo.org_id, nuovo.stato), (self.org2, "in_sede"))
        self.assertEqual(self.leggi(lambda: db.session.get(Veicolo, vid).trasferita_a), "Altra Auto S.p.A.")
        self.assertEqual(self.c.post(f"/trasferimenti/{p}", data={"azione": "accetta"}).status_code, 404)  # una volta sola

    def test_rifiuto_e_ritiro(self):
        vid, p = self.proponi()
        self.entra("altro")
        self.c.post(f"/trasferimenti/{p}", data={"azione": "rifiuta"})
        self.assertEqual(self.veicoli2(), 0)
        self.assertEqual(self.leggi(lambda: db.session.get(Veicolo, vid).trasferita_a) or "", "")
        self.entra("admin")
        self.c.post(f"/veicolo/{vid}/trasferisci")
        self.c.post(f"/veicolo/{vid}/trasferisci", data={"azione": "ritira"})
        self.assertEqual(self.leggi(lambda: sorted(x.stato for x in TrasferimentoDealer.query)), ["rifiutato", "ritirato"])

    def test_chi_propone_non_scopre_lo_stock_dell_altro(self):
        with self.app.app_context():
            db.session.add(Veicolo(org_id=self.org2, vin=VIN, marca="VW", modello="Golf"))
            db.session.commit()
        _, p = self.proponi()  # nessun avviso a chi propone: la proposta parte lo stesso
        self.entra("altro")
        r = self.c.post(f"/trasferimenti/{p}", data={"azione": "accetta"}, follow_redirects=True)
        self.assertIn("Avete già un veicolo con questo telaio", r.get_data(as_text=True))
        self.assertEqual(self.veicoli2(), 1)

    def test_i_dealer_non_si_cercano_per_nome(self):
        self.assertEqual(self.c.get("/api/dealer?q=altra").status_code, 404)

        def stesso_nome():
            return servizi.dealer_della_sede(Sede(nome="Altra Auto S.p.A.", tipo="concessionario", piva=""))
        self.assertIsNone(self.leggi(stesso_nome))

    def test_ddt_annullato_dopo_la_proposta(self):
        vid, p = self.proponi()
        self.c.post(f"/ddt/{self.ddt()}/annulla", data={"motivo": "Vendita saltata"})
        self.entra("altro")
        r = self.c.post(f"/trasferimenti/{p}", data={"azione": "accetta"}, follow_redirects=True)
        self.assertIn("non è più pronto", r.get_data(as_text=True))
        self.assertEqual(self.veicoli2(), 0)


class TestEtichetteDallaConsole(DueDealer):
    """27/12/2026, scelta di Enrico: le etichette col QR le genera solo Getvingo, dalla scheda del dealer."""
    def setUp(self):
        super().setUp()
        self.app.config["GESTORI"] = "ufficio@t.it"
        self.c.post("/logout")
        self.c.post("/login", data={"email": "ufficio@t.it", "password": "pw"})

    def test_un_solo_file_da_stampare(self):
        """28/12/2026, scelta di Enrico: niente elenco di fogli, un file unico con le etichette non ancora abbinate."""
        from pypdf import PdfReader
        scheda, file = f"/piattaforma/cliente/{self.org2}?scheda=adesivi", f"/piattaforma/{self.org2}/adesivi/etichette.pdf"
        self.assertEqual(self.c.get(file).status_code, 302)  # vuoto
        for quante in ("5", "4"):
            self.assertEqual(self.c.post(f"/piattaforma/{self.org2}/adesivi/genera", data={"quante": quante}).status_code, 302)
        pagina = self.c.get(scheda).get_data(as_text=True)
        self.assertNotIn("Fogli generati", pagina)
        self.assertIn("9 etichette", pagina)

        def leggi():
            r = self.c.get(file)
            pdf = PdfReader(io.BytesIO(r.data))
            return len(pdf.pages), "".join(p.extract_text() for p in pdf.pages)
        pagine, testo = leggi()
        self.assertEqual(pagine, 3)
        for n in range(1, 10):
            self.assertIn(f"ALTRA-{n:04d}-", testo)
        self.assertEqual(leggi()[1], testo)  # ristampato, è identico: nessun codice nuovo
        self.assertEqual(self.leggi(lambda: Tag.query.count(), self.org2), 9)
        with self.app.app_context():  # attivata: esce dal file, le altre restano
            v = Veicolo(vin="WVWZZZ1KZAW000555", marca="Volkswagen", modello="Golf", org_id=self.org2)
            db.session.add(v)
            db.session.flush()
            t = Tag.query.filter_by(codice="ALTRA-0003").execution_options(tutte_le_organizzazioni=True).one()
            t.veicolo_id, t.primo_abbinamento_at, t.ultimo_veicolo_id = v.id, adesso(), v.id
            db.session.commit()
        pagine, testo = leggi()
        self.assertEqual(pagine, 2)
        self.assertNotIn("ALTRA-0003", testo)
        r = self.c.post(f"/piattaforma/{self.org2}/adesivi/ristampa", data={"codice": "altra-0003"})  # rovinata sul veicolo
        self.assertTrue(r.data.startswith(b"%PDF"))
        self.assertEqual(self.c.post("/piattaforma/1/adesivi/ristampa", data={"codice": "ALTRA-0003"}).status_code, 302)
        for quante in ("", "0", "101", "x"):
            self.assertEqual(self.c.post(f"/piattaforma/{self.org2}/adesivi/genera", data={"quante": quante}).status_code, 302)
        self.assertEqual(self.leggi(lambda: Tag.query.count(), self.org2), 9)

    def test_il_dealer_non_genera(self):
        self.entra("altro")
        r = self.c.post(f"/piattaforma/{self.org2}/adesivi/genera", data={"quante": "4"})
        self.assertEqual(r.status_code, 404)
        self.assertEqual(self.c.get(f"/piattaforma/{self.org2}/adesivi/etichette.pdf").status_code, 404)
        self.assertEqual(self.leggi(lambda: Tag.query.count(), self.org2), 0)


class TestDatiMalformati(Base):
    def test_errori_chiari_invece_di_500(self):
        for corpo in ([], "x", {"messaggi": "x"}, {"messaggi": [1]}, {}):
            self.assertEqual(self.c.post("/api/assistente/chat", json=corpo).status_code, 400, corpo)
        self.assertEqual(self.c.post("/admin/attiva/utente/1").status_code, 404)
        self.assertLess(self.c.post("/api/vin/leggi-foto", data={"foto": "x"}).status_code, 504)


class TestTelefono(Base):
    """27/12/2026, controllo di tutte le funzioni dal telefono: vicoli ciechi trovati e corretti."""
    def test_telaio_nuovo_si_registra_dal_telefono(self):
        r = self.c.post("/riconosci", data={"vin": "WVWZZZCDZRW777777"}, follow_redirects=True)
        pagina = r.get_data(as_text=True)
        self.assertIn("Nuovo veicolo in stock", pagina)
        self.assertNotIn("Questa pagina si usa dal computer", pagina)

    def test_firma_sopra_al_foglio_della_partenza(self):
        # il foglio della partenza è una <dialog> modale: la firma deve essere una <dialog> aperta dopo, o resta dietro
        with open(os.path.join(self.app.static_folder, "firma.js"), encoding="utf-8") as f:
            js = f.read()
        self.assertIn("createElement('dialog')", js)
        self.assertIn("foglio.showModal()", js)


if __name__ == "__main__":
    unittest.main()

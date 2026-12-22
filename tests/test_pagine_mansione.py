"""18/12/2026: pagine diverse per ogni mansione DAL COMPUTER.

Ogni mansione ha la sua pagina d'ingresso e il suo menu (funzioni.PAGINE, funzioni.MENU_DI_BASE); il gestore li
cambia dealer per dealer dalla console (scheda Funzioni, "Pagine dal computer"). Il computer si riconosce dal cookie
"getvingo-schermo" = "pc"; il telefono non cambia. Nascondere una pagina non cambia i permessi (funzioni.puo).
"""
import re
import unittest
from urllib.parse import urlparse

from flask import g

from getvingo import funzioni, servizi
from getvingo.models import Ddt, Organizzazione, Utente, Veicolo, db

from tests.test_flusso import Base, TestConsoleGetvingo

COOKIE = "getvingo-schermo"
RUOLI_DEALER = ("backoffice", "venditore", "consegne", "preparatore", "resp_commerciale")
URL_PAGINA = {"home": "/", "stock": "/stock", "lavorazioni": "/lavorazioni", "preparazione": "/preparazione",
              "ddt": "/ddt", "danni": "/danni", "consegne": "/consegne", "statistiche": "/analisi"}


def _pagine():
    """Chiavi di funzioni.PAGINE (elenco di tuple con la chiave per prima, o dizionario)."""
    return [p[0] if isinstance(p, (tuple, list)) else p for p in funzioni.PAGINE]


def _chiave(voce):
    if isinstance(voce, dict):
        return voce.get("chiave")
    return getattr(voce, "chiave", voce if isinstance(voce, str) else None)


def _altro(voce):
    if isinstance(voce, dict):
        return bool(voce.get("altro"))
    return bool(getattr(voce, "altro", False))


def _percorso(r):
    return urlparse(r.headers.get("Location", "")).path


def _menu_laterale(html):
    """Solo il menu della barra laterale (il logo in cima porta sempre a /)."""
    m = re.search(r'<nav class="bl-menu">(.*?)</nav>', html, re.S)
    return m.group(1) if m else ""


class BasePagine(Base):
    def setUp(self):
        super().setUp()
        with self.app.app_context():
            for nome, ruolo in [("venditore", "venditore"), ("prep", "preparatore"), ("resp", "resp_commerciale")]:
                u = Utente(nome=nome.capitalize(), email=f"{nome}@t.it", ruolo=ruolo)
                u.imposta_password("pw")
                db.session.add(u)
            db.session.commit()
        self.email_di = {"backoffice": "ufficio", "venditore": "venditore", "consegne": "autista",
                         "preparatore": "prep", "resp_commerciale": "resp", "admin": "admin", "fornitore": "carr"}

    # ---- aiuti
    def org(self):
        return db.session.get(Organizzazione, 1)

    def nascondi(self, ruolo, chiave, visibile=False):
        with self.app.app_context():
            funzioni.imposta_pagina_mansione(self.org(), ruolo, chiave, visibile, "test")
            db.session.commit()

    def ingresso(self, ruolo, chiave):
        with self.app.app_context():
            funzioni.imposta_ingresso_mansione(self.org(), ruolo, chiave, "test")
            db.session.commit()

    def pagine(self, ruolo, org_id=1):
        with self.app.app_context():
            g.org_id = org_id
            return funzioni.pagine_mansione(db.session.get(Organizzazione, org_id), ruolo)

    def menu(self, email):
        with self.app.test_request_context("/"):
            g.org_id = 1
            g.utente = Utente.query.filter_by(email=email).one()
            return funzioni.menu_pc(g.utente)

    def come(self, ruolo, schermo="pc"):
        self.entra(self.email_di[ruolo])
        if schermo is None:
            self.c.delete_cookie(COOKIE)
        else:
            self.c.set_cookie(COOKIE, schermo)


class TestCatalogoPagine(BasePagine):
    def test_pagine_e_menu_di_base_come_da_accordo(self):
        self.assertEqual(set(_pagine()), set(URL_PAGINA))
        attesi = {
            "backoffice": ("home", ["home", "ddt", "lavorazioni", "stock", "danni"]),
            "venditore": ("home", ["home", "stock", "ddt"]),
            "consegne": ("ddt", ["ddt", "preparazione", "stock"]),
            "preparatore": ("preparazione", ["preparazione", "danni", "stock"]),
            "resp_commerciale": ("home", ["home", "statistiche", "stock", "preparazione"]),
        }
        for ruolo, (ingr, ordine) in attesi.items():
            self.assertEqual(funzioni.MENU_DI_BASE[ruolo]["ingresso"], ingr, ruolo)
            self.assertEqual(list(funzioni.MENU_DI_BASE[ruolo]["ordine"]), ordine, ruolo)
        if "admin" in funzioni.MENU_DI_BASE:
            self.assertEqual(set(funzioni.MENU_DI_BASE["admin"]["ordine"]), set(URL_PAGINA))

    def test_pagine_mansione_di_base(self):
        for ruolo in RUOLI_DEALER:
            p = self.pagine(ruolo)
            self.assertEqual(p["ingresso"], funzioni.MENU_DI_BASE[ruolo]["ingresso"], ruolo)
            self.assertEqual(len(p["nascoste"]), 0, ruolo)


class TestSceltePerDealer(BasePagine):
    def test_nascondi_e_rimostra(self):
        self.nascondi("backoffice", "danni")
        self.assertIn("danni", self.pagine("backoffice")["nascoste"])
        self.nascondi("backoffice", "danni", visibile=True)
        self.assertNotIn("danni", self.pagine("backoffice")["nascoste"])

    def test_home_non_si_nasconde(self):
        try:
            self.nascondi("backoffice", "home")
        except Exception:  # rifiutarla esplicitamente va bene lo stesso
            pass
        self.assertNotIn("home", self.pagine("backoffice")["nascoste"])

    def test_nascondere_l_ingresso_riporta_a_home(self):
        self.assertEqual(self.pagine("preparatore")["ingresso"], "preparazione")
        self.nascondi("preparatore", "preparazione")
        p = self.pagine("preparatore")
        self.assertIn("preparazione", p["nascoste"])
        self.assertEqual(p["ingresso"], "home")

    def test_ingresso_su_una_nascosta_la_rende_visibile(self):
        self.nascondi("preparatore", "danni")
        self.ingresso("preparatore", "danni")
        p = self.pagine("preparatore")
        self.assertEqual(p["ingresso"], "danni")
        self.assertNotIn("danni", p["nascoste"])

    def test_un_altro_dealer_non_cambia(self):
        with self.app.app_context():
            org2 = servizi.crea_organizzazione("Altra Auto S.r.l.", "admin@altra.it", "Xpassword2!").id
            db.session.commit()
        self.nascondi("preparatore", "danni")
        self.ingresso("preparatore", "stock")
        self.nascondi("backoffice", "ddt")
        p2 = self.pagine("preparatore", org2)
        self.assertEqual(p2["ingresso"], "preparazione")
        self.assertEqual(len(p2["nascoste"]), 0)
        self.assertEqual(len(self.pagine("backoffice", org2)["nascoste"]), 0)
        # ...e dal computer il preparatore dell'altro dealer entra ancora nella sua Preparazioni
        with self.app.app_context():
            g.org_id = org2
            u = Utente(org_id=org2, nome="Prep2", email="prep2@altra.it", ruolo="preparatore")
            u.imposta_password("Xpassword2!")
            db.session.add(u)
            db.session.commit()
        self.c.post("/logout")
        self.c.post("/login", data={"email": "prep2@altra.it", "password": "Xpassword2!"})
        self.c.set_cookie(COOKIE, "pc")
        r = self.c.get("/")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(_percorso(r), "/preparazione")


class TestMenuPc(BasePagine):
    def test_ordine_della_mansione_poi_le_altre(self):
        for ruolo in RUOLI_DEALER:
            voci = self.menu(f"{self.email_di[ruolo]}@t.it")
            self.assertIsNotNone(voci, ruolo)
            chiavi = [_chiave(v) for v in voci]
            self.assertEqual(len(chiavi), len(set(chiavi)), f"{ruolo}: voci doppie {chiavi}")
            self.assertTrue(set(chiavi) <= set(_pagine()), f"{ruolo}: {chiavi}")
            # le voci della mansione per prime, nel loro ordine; può mancare solo una pagina che la mansione non può
            # aprire (es. Preparazioni per il venditore, vietata da routes.PAGINE_NON_VENDITORE)
            ordine = [k for k in funzioni.MENU_DI_BASE[ruolo]["ordine"] if k in chiavi]
            n = len(ordine)
            self.assertEqual(chiavi[:n], ordine, ruolo)
            self.assertGreaterEqual(n, 2, f"{ruolo}: menu della mansione quasi vuoto {chiavi}")
            self.assertTrue(all(not _altro(v) for v in voci[:n]), ruolo)
            self.assertTrue(all(_altro(v) for v in voci[n:]), f"{ruolo}: {[(_chiave(v), _altro(v)) for v in voci]}")

    def test_nessuna_voce_porta_a_una_pagina_vietata(self):
        """Ogni voce del menu da computer si apre (niente 403 dietro una voce): vale per tutte le mansioni."""
        for ruolo in RUOLI_DEALER + ("admin",):
            voci = self.menu(f"{self.email_di[ruolo]}@t.it")
            self.come(ruolo)
            for v in voci:
                url = v["url"] if isinstance(v, dict) else URL_PAGINA[_chiave(v)]
                r = self.c.get(url)
                self.assertIn(r.status_code, (200, 302), f"{ruolo}: {_chiave(v)} {url}")

    def test_admin_tutte_senza_altro(self):
        voci = self.menu("admin@t.it")
        self.assertEqual({_chiave(v) for v in voci}, set(_pagine()))
        self.assertTrue(all(not _altro(v) for v in voci))

    def test_fornitore_nessun_menu(self):
        self.assertIsNone(self.menu("carr@t.it"))

    def test_nascoste_fuori_dal_menu(self):
        self.nascondi("preparatore", "danni")
        self.nascondi("preparatore", "statistiche")
        chiavi = [_chiave(v) for v in self.menu("prep@t.it")]
        self.assertNotIn("danni", chiavi)
        self.assertNotIn("statistiche", chiavi)
        self.assertEqual(chiavi[:2], ["preparazione", "stock"])

    def test_funzione_spenta_per_la_mansione_voce_assente(self):
        with self.app.app_context():
            funzioni.imposta_funzione_mansione(self.org(), "preparatore", "danni", False, "test")
            db.session.commit()
        chiavi = [_chiave(v) for v in self.menu("prep@t.it")]
        self.assertNotIn("danni", chiavi)
        self.assertIn("preparazione", chiavi)


class TestIngressoDalComputer(BasePagine):
    def test_preparatore_dal_computer_entra_in_preparazione(self):
        self.come("preparatore")
        r = self.c.get("/")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(_percorso(r), "/preparazione")

    def test_consegne_dal_computer_entra_nei_ddt(self):
        self.come("consegne")
        r = self.c.get("/")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(_percorso(r), "/ddt")

    def test_mansioni_con_ingresso_home_restano_in_home(self):
        for ruolo in ("backoffice", "venditore", "resp_commerciale", "admin"):
            self.come(ruolo)
            self.assertEqual(self.c.get("/").status_code, 200, ruolo)

    def test_panoramica_senza_redirect(self):
        self.come("preparatore")
        self.assertEqual(self.c.get("/?panoramica=1").status_code, 200)

    def test_telefono_non_cambia(self):
        self.come("preparatore", schermo=None)
        self.assertEqual(self.c.get("/").status_code, 200)
        self.come("preparatore", schermo="tel")
        self.assertEqual(self.c.get("/").status_code, 200)

    def test_admin_mai_redirect(self):
        self.come("admin")
        for url in ("/", "/ddt", "/lavorazioni", "/stock", "/danni"):
            self.assertEqual(self.c.get(url).status_code, 200, url)

    def test_fornitore_dal_computer_resta_nella_sua_home(self):
        self.come("fornitore")
        self.assertEqual(self.c.get("/").status_code, 200)

    def test_ingresso_su_pagina_vietata_non_porta_a_un_errore(self):
        # il venditore non può aprire Preparazioni (routes.PAGINE_NON_VENDITORE): scelta come ingresso, dal computer
        # non deve finire su un 403
        self.ingresso("venditore", "preparazione")
        self.come("venditore")
        r = self.c.get("/", follow_redirects=True)
        self.assertEqual(r.status_code, 200)

    def test_ruolo_in_piu_segue_la_sua_base_e_le_sue_scelte(self):
        with self.app.app_context():
            org = self.org()
            chiave = funzioni.crea_tipologia(org, "preparatore", "Lavaggio", "test")
            u = Utente(nome="Lava", email="lava@t.it", ruolo="preparatore", tipologia=chiave)
            u.imposta_password("pw")
            db.session.add(u)
            db.session.commit()
        self.entra("lava")
        self.c.set_cookie(COOKIE, "pc")
        r = self.c.get("/")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(_percorso(r), "/preparazione")
        # la scelta per "Lavaggio" non cambia il Preparatore di Getvingo, e viceversa
        with self.app.app_context():
            funzioni.imposta_ingresso_mansione(self.org(), chiave, "stock", "test")
            db.session.commit()
        self.assertEqual(_percorso(self.c.get("/")), "/stock")
        self.assertEqual(self.pagine("preparatore")["ingresso"], "preparazione")

    def test_ingresso_scelto_dal_dealer(self):
        self.ingresso("preparatore", "stock")
        self.come("preparatore")
        r = self.c.get("/")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(_percorso(r), "/stock")


class TestPaginaNascosta(BasePagine):
    def test_elenco_nascosto_riporta_all_ingresso(self):
        self.nascondi("backoffice", "lavorazioni")
        self.nascondi("backoffice", "ddt")
        self.come("backoffice")
        for url in ("/lavorazioni", "/ddt"):
            r = self.c.get(url)
            self.assertEqual(r.status_code, 302, url)
            self.assertEqual(_percorso(r), "/", url)
        self.assertEqual(self.c.get("/stock").status_code, 200)  # le altre restano

    def test_elenco_nascosto_porta_all_ingresso_della_mansione(self):
        self.nascondi("preparatore", "danni")
        self.come("preparatore")
        r = self.c.get("/danni")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(_percorso(r), "/preparazione")

    def test_dettaglio_resta_aperto(self):
        vid = self.abbina()
        self.parti(vid, "Carrozzeria B")
        ddt_id = self.ddt()
        self.nascondi("backoffice", "ddt")
        self.nascondi("backoffice", "stock")
        self.come("backoffice")
        self.assertEqual(self.c.get(f"/ddt/{ddt_id}").status_code, 200)
        self.assertEqual(self.c.get(f"/veicolo/{vid}").status_code, 200)

    def test_admin_vede_sempre_tutto(self):
        for ruolo in RUOLI_DEALER:
            self.nascondi(ruolo, "ddt")
            self.nascondi(ruolo, "lavorazioni")
        self.come("admin")
        self.assertEqual(self.c.get("/ddt").status_code, 200)
        self.assertEqual(self.c.get("/lavorazioni").status_code, 200)

    def test_permessi_invariati(self):
        def permessi_ufficio():
            with self.app.test_request_context("/"):
                g.org_id = 1
                u = Utente.query.filter_by(email="ufficio@t.it").one()
                return {a[0]: funzioni.puo(u, a[0]) for a in funzioni.AUTORIZZAZIONI}
        prima = permessi_ufficio()
        for chiave in _pagine():
            if chiave != "home":
                self.nascondi("backoffice", chiave)
        self.assertEqual(permessi_ufficio(), prima)


class TestMenuDisegnato(BasePagine):
    def test_ogni_mansione_apre_la_sua_pagina_d_ingresso(self):
        for ruolo in RUOLI_DEALER + ("admin",):
            self.come(ruolo)
            ingr = funzioni.MENU_DI_BASE.get(ruolo, {}).get("ingresso", "home")
            url = URL_PAGINA[ingr]
            r = self.c.get(url + ("?panoramica=1" if ingr == "home" else ""))
            self.assertEqual(r.status_code, 200, f"{ruolo} {url}")
            html = r.get_data(as_text=True)
            self.assertNotIn("None", html, f"{ruolo} {url}")
            self.assertTrue(_menu_laterale(html), f"{ruolo}: barra laterale non trovata")

    def test_voci_nascoste_non_nella_barra(self):
        self.nascondi("preparatore", "danni")
        self.nascondi("preparatore", "stock")
        self.come("preparatore")
        html = self.c.get("/preparazione").get_data(as_text=True)
        menu = _menu_laterale(html)
        self.assertIn('href="/preparazione"', menu)
        self.assertNotIn('href="/danni"', menu)
        self.assertNotIn('href="/stock"', menu)

    def test_voci_nascoste_non_nella_barra_dell_ufficio(self):
        self.nascondi("backoffice", "lavorazioni")
        self.nascondi("backoffice", "ddt")
        self.come("backoffice")
        menu = _menu_laterale(self.c.get("/").get_data(as_text=True))
        self.assertTrue(menu)
        self.assertNotIn('href="/lavorazioni"', menu)
        self.assertNotIn('href="/ddt"', menu)
        self.assertIn('href="/stock"', menu)


class TestConsolePagine(Base):
    """Stesso avvio di TestConsoleGetvingo, senza ereditarne (e rifarne) i test."""
    def setUp(self):
        Base.setUp(self)
        self.app.config.update(POSTA_ATTIVA=False, GESTORI="console@getvingo.com,admin@t.it")
        with self.app.app_context():
            from getvingo import console
            self.org2 = servizi.crea_organizzazione("Altra Auto S.r.l.", "admin@altra.it", "Xpassword2!").id
            piatt = console.piattaforma_org()
            g.org_id = piatt.id
            u = Utente(org_id=piatt.id, nome="Getvingo", email="console@getvingo.com", ruolo="admin")
            u.imposta_password("pw")
            db.session.add(u)
            db.session.commit()
        self.entra("console")

    entra = TestConsoleGetvingo.entra

    def _pagine(self, ruolo, org_id=1):
        with self.app.app_context():
            g.org_id = org_id
            return funzioni.pagine_mansione(db.session.get(Organizzazione, org_id), ruolo)

    def test_gestore_nasconde_e_sceglie_l_ingresso(self):
        url = "/piattaforma/1/mansione/preparatore/voce"
        r = self.c.post(url, data={"tipo": "pagina", "chiave": "danni", "attiva": "0"})
        self.assertIn(r.status_code, (200, 302))
        self.assertIn("danni", self._pagine("preparatore")["nascoste"])
        self.c.post(url, data={"tipo": "pagina", "chiave": "danni", "attiva": "1"})
        self.assertNotIn("danni", self._pagine("preparatore")["nascoste"])
        r = self.c.post(url, data={"tipo": "ingresso", "chiave": "stock"})
        self.assertIn(r.status_code, (200, 302))
        self.assertEqual(self._pagine("preparatore")["ingresso"], "stock")
        # l'altro dealer resta com'era
        p2 = self._pagine("preparatore", self.org2)
        self.assertEqual(p2["ingresso"], "preparazione")

    def test_mansione_admin_rifiutata(self):
        r = self.c.post("/piattaforma/1/mansione/admin/voce", data={"tipo": "pagina", "chiave": "ddt", "attiva": "0"})
        self.assertEqual(r.status_code, 400)
        r = self.c.post("/piattaforma/1/mansione/admin/voce", data={"tipo": "ingresso", "chiave": "ddt"})
        self.assertEqual(r.status_code, 400)

    def test_solo_il_gestore(self):
        self.entra("ufficio")
        r = self.c.post("/piattaforma/1/mansione/preparatore/voce", data={"tipo": "pagina", "chiave": "danni", "attiva": "0"})
        self.assertEqual(r.status_code, 404)
        self.entra("admin@altra.it")
        r = self.c.post("/piattaforma/1/mansione/preparatore/voce", data={"tipo": "ingresso", "chiave": "stock"})
        self.assertEqual(r.status_code, 404)
        p = self._pagine("preparatore")
        self.assertEqual(len(p["nascoste"]), 0)
        self.assertEqual(p["ingresso"], "preparazione")

    def test_pagina_della_console(self):
        for ruolo in RUOLI_DEALER:
            r = self.c.get(f"/piattaforma/cliente/1?scheda=funzioni&mansione={ruolo}")
            self.assertEqual(r.status_code, 200, ruolo)
            self.assertIn("Pagine dal computer", r.get_data(as_text=True), ruolo)


if __name__ == "__main__":
    unittest.main()

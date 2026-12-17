"""Demo nuove idee (15/12/2026, richiesta dell'utente: "la nuova proposta la voglio funzionante in demo nuove idee").

Tre demo nella console: versione attuale ("come i dealer"), nuove idee (la Demo Getvingo) e quelle per l'onboarding dei
clienti. Le pagine di questo modulo sono la proposta "Nuovo aspetto" fatta coi dati veri e girano SOLO nella Demo
Getvingo (`console.nuove_idee`): per tutti gli altri rispondono 404 e nel portale non cambia niente.

- Home del telefono nuova (carta della giornata, azioni rapide, Da fare per te con gli orari, foglio Registra)
- Riepilogo di giornata (si scrive da solo dai dati del giorno; numeri correggibili, note a voce, meteo, ritardi)
- Centro di comando (Ha bisogno di te, mappa dei viaggi, viaggio scelto, quattro numeri)
- Veicolo (il veicolo grande al centro, numeri e anagrafica, ultimi ingressi)
- Numeri (quattro numeri con l'andamento, entrate e consegne, stati, lavorazioni nei tempi, partner puntuali)
"""
from collections import Counter
from datetime import datetime, time, timedelta

from flask import Blueprint, abort, flash, g, jsonify, redirect, render_template, request, url_for

from . import console, dashboard, funzioni, servizi
from .models import (Azione, Danno, Ddt, Evento, Movimento, Preparazione, RiepilogoGiornata, Sede, Tag, Veicolo,
                     adesso, db)

bp = Blueprint("idee", __name__, url_prefix="/nuove-idee")

# colore dichiarato del veicolo → colore della sagoma
COLORI = (("bianc", "#E9ECEB"), ("ner", "#1B1F21"), ("argent", "#BFC5C8"), ("grigi", "#8E979B"), ("azzurr", "#4A90C2"),
          ("blu", "#1F3A5F"), ("ross", "#C8102E"), ("verd", "#2E6B4F"), ("giall", "#E3B505"), ("aranc", "#E07B24"),
          ("marron", "#6B4A2F"), ("beige", "#CDBA96"), ("bronz", "#8C6A3F"), ("oro", "#C9A64B"), ("viol", "#5B3A8C"))
# fase del veicolo → colore dell'etichetta
TAG_FASE = {"in_viaggio": "viola", "lavorazione": "giallo", "da_ritirare": "rosso", "preparazione": "verde",
            "pronta": "verde", "in_sede": "grigio", "consegnato": "grigio"}
# voci del riepilogo di giornata
VOCI = (("ingressi", "Ingressi in stock"), ("ddt", "DDT emessi"), ("arrivi", "Arrivi confermati"),
        ("passi", "Passi di preparazione"), ("consegne", "Consegne ai clienti"))


PARTNER_CORNICE = {"idee.leggi", "idee.cornice_link", "idee.leggi_invia", "idee.lettura", "idee.lettura_continua",
                   "idee.lettura_foto"}


@bp.before_request
def _solo_nella_demo_nuove_idee():
    if g.get("utente") is None:
        return redirect(url_for("auth.login", next=request.full_path))
    if not console.nuove_idee():
        if request.endpoint in ("idee.bindella", "idee.cornice_link"):
            from .piattaforma import _apri_etichetta_nella_demo
            r = _apri_etichetta_nella_demo()  # un gestore entra da solo nella Demo nuove idee
            if r is not None:
                return r
            abort(404, f"Questa etichetta è della Demo nuove idee di Getvingo: si apre con un account della demo "
                       f"o con l'account della console. Adesso sei entrato come {g.utente.nome} "
                       f"({g.utente.organizzazione.nome}).")
        abort(404)
    # 17/12/2026: la Cornice VIN prende il posto dell'NFC anche per i partner, ma solo per leggerla
    if not g.utente.interno and request.endpoint not in PARTNER_CORNICE:
        abort(404)
    chiave = console.IDEA_DI.get(request.endpoint)
    if chiave and not console.idea(chiave):  # 15/12/2026: spenta dalla console (Demo → Nuove idee)
        nome = next((x[1] for x in console.IDEE if x[0] == chiave), chiave)
        abort(404, f"L'idea «{nome}» è spenta: si accende dalla console, Demo → Nuove idee → Le idee in prova.")


def colore_hex(nome):
    n = (nome or "").lower()
    return next((c for k, c in COLORI if k in n), "#8E979B")


def _giorno():
    return dashboard._giorno(adesso().date())


def _durata(minuti):
    minuti = int(minuti or 0)
    return f"{minuti // 60} h {minuti % 60:02d}" if minuti >= 60 else f"{minuti} min"


def _ora(d):
    return f"{d:%H:%M}" if d else ""


# ---------------------------------------------------------------- numeri di oggi

def numeri_giornata():
    """Numeri del giorno di tutto il dealer, dai dati del portale: (valori, altre azioni, tocchi, persone)."""
    dal, al = _giorno()
    tipi = Counter(t for (t,) in Azione.query.join(Veicolo, Azione.veicolo_id == Veicolo.id)
                   .filter(Azione.at >= dal, Azione.at < al, Azione.ripristinata_at.is_(None))
                   .with_entities(Azione.tipo))
    tocchi = (Evento.query.join(Veicolo, Evento.veicolo_id == Veicolo.id)
              .filter(Evento.tipo == "tocco", Evento.at >= dal, Evento.at < al))
    valori = {"ingressi": Veicolo.query.filter(Veicolo.creato_at >= dal, Veicolo.creato_at < al).count(),
              "ddt": tipi["partenza"], "arrivi": tipi["arrivo"], "passi": tipi["preparazione_fase"],
              "consegne": tipi["consegna"]}
    altri = sum(tipi[k] for k in ("predisposizione", "presa_in_carico", "lavorazione_completata", "danno", "danno_risolto"))
    return valori, altri, tocchi.count(), tocchi.with_entities(Evento.utente_id).distinct().count()


def ritardi():
    """Cose in ritardo adesso: viaggi oltre l'arrivo atteso, lavorazioni oltre la fine prevista, preparazioni oltre
    l'orario."""
    out = []
    for r in dashboard.in_viaggio():
        if r["ritardo_min"]:
            m = r["m"]
            out.append({"tipo": "ddt", "testo": f"DDT {m.ddt.sigla} in ritardo di {_durata(r['ritardo_min'])}",
                        "sotto": f"{r['v'].descrizione} verso {m.a_sede.nome}",
                        "url": url_for("main.ddt_dettaglio", ddt_id=m.ddt_id)})
    for sede, elenco in servizi.presso_fornitori():
        for v, m in elenco:
            if m and m.con_lavorazione and not m.lavorazione_completata_at and m.giorni_ritardo:
                out.append({"tipo": "lavorazione", "testo": f"{sede.nome}: {m.giorni_ritardo} g di ritardo",
                            "sotto": f"{v.descrizione} · {m.lavorazione or 'lavorazione'}",
                            "url": url_for("main.veicolo", veicolo_id=v.id)})
    if funzioni.del_dealer("preparazione"):
        for p in Preparazione.query.join(Veicolo, Preparazione.veicolo_id == Veicolo.id).filter(
                Preparazione.completata_at.is_(None), Preparazione.pronta_entro_at < adesso()):
            out.append({"tipo": "preparazione", "testo": f"Preparazione oltre l'orario ({p.pronta_entro_at:%d/%m %H:%M})",
                        "sotto": p.veicolo.descrizione, "url": url_for("main.veicolo", veicolo_id=p.veicolo_id)})
    return out


def _sede_di_lavoro():
    s = getattr(g.utente, "sede_lavoro", None) or Sede.query.filter_by(sede_legale=True).first()
    return s


# ---------------------------------------------------------------- Home del telefono

def home_telefono():
    """Dati della Home nuova dal telefono (inclusa in home.html solo nella demo nuove idee)."""
    viaggi = dashboard.in_viaggio()
    giornata = dashboard.giornata(None)
    ora = adesso()
    carta = None
    if viaggi:
        r = min(viaggi, key=lambda x: x["atteso"] or ora + timedelta(days=99))
        m, atteso = r["m"], r["atteso"]
        pct = 50
        if atteso and m.partenza_at and atteso > m.partenza_at:
            pct = round(100 * (ora - m.partenza_at).total_seconds() / (atteso - m.partenza_at).total_seconds())
        carta = {"pill": "In viaggio", "titolo": (f"{len(viaggi)} veicoli in viaggio" if len(viaggi) > 1 else "1 veicolo in viaggio"),
                 "sotto": f"{r['v'].descrizione} · DDT {m.ddt.sigla} · da {m.da_sede.nome if m.da_sede else '—'} a {m.a_sede.nome}",
                 "pct": max(4, min(100, pct)), "barra": f"Arrivo {'previsto ' if r['stimato'] else ''}{_ora(atteso)}" if atteso else "In viaggio",
                 "sx": f"Partito {_ora(m.partenza_at)}", "dx": (f"In ritardo di {_durata(r['ritardo_min'])}" if r["ritardo_min"] else f"Ora {ora:%H:%M}"),
                 "ritardo": bool(r["ritardo_min"]), "url": url_for("main.ddt_dettaglio", ddt_id=m.ddt_id)}
    else:
        mov = giornata["mov"]
        carta = {"pill": "Giornata in piazzale", "titolo": f"{mov['totale']} movimenti oggi" if mov["totale"] != 1 else "1 movimento oggi",
                 "sotto": "Partenze, arrivi e consegne in agenda", "pct": round(100 * mov["fatto"] / mov["totale"]) if mov["totale"] else 0,
                 "barra": f"{mov['fatto']} fatti", "sx": f"Ora {ora:%H:%M}", "dx": f"{mov['corso']} in corso", "ritardo": False,
                 "url": url_for("main.home")}
    miei = (Movimento.query.join(Ddt, Movimento.ddt_id == Ddt.id)
            .filter(Ddt.annullato_at.is_(None), Movimento.stato == "aperto", Movimento.partenza_utente_id == g.utente.id).count())
    danni = (Danno.query.join(Veicolo, Danno.veicolo_id == Veicolo.id)
             .filter(Danno.risolto_at.is_(None), Danno.rimosso.is_(False)).count())
    sede = _sede_di_lavoro()
    ultima = dashboard.registro_oggi(1)
    return {"carta": carta, "giornata": giornata, "da_ritirare": len(dashboard.da_ritirare()), "danni": danni,
            "miei_ddt": miei, "ultima": ultima[0] if ultima else None, "sede": sede.nome if sede else "",
            "ritardi": len(ritardi()), "nome": (g.utente.nome_proprio if hasattr(g.utente, "nome_proprio") else g.utente.nome)}


# ---------------------------------------------------------------- Riepilogo di giornata

def _riepilogo_di_oggi(crea=False):
    oggi = adesso().date()
    rep = RiepilogoGiornata.query.filter_by(giorno=oggi, utente_id=g.utente.id).first()
    if rep is None and crea:
        rep = RiepilogoGiornata(giorno=oggi, utente_id=g.utente.id, conteggi={}, note="")
        db.session.add(rep)
    return rep


@bp.route("/riepilogo", methods=["GET", "POST"])
def riepilogo():
    valori, altri, tocchi, persone = numeri_giornata()
    if request.method == "POST":
        rep = _riepilogo_di_oggi(crea=True)
        corretti = {}
        for k, _ in VOCI:
            x = request.form.get("c_" + k, type=int)
            if x is not None and x >= 0 and x != valori[k]:
                corretti[k] = x
        rep.conteggi = corretti
        rep.note = (request.form.get("note") or "").strip()[:5000]
        rep.meteo = (request.form.get("meteo") or rep.meteo or "").strip()[:200]
        rep.ritardi_inclusi = request.form.get("ritardi") == "1"
        rep.aggiornato_at = adesso()
        if request.form.get("azione") == "invia":
            rep.inviato_at = adesso()
            flash("Riepilogo inviato: lo vede l'amministratore in fondo a questa pagina.", "ok")
        else:
            flash("Bozza salvata.", "ok")
        db.session.commit()
        return redirect(url_for("idee.riepilogo"))
    rep = _riepilogo_di_oggi()
    corretti = (rep.conteggi or {}) if rep else {}
    voci = [{"chiave": k, "nome": n, "dal_portale": valori[k], "valore": corretti.get(k, valori[k]),
             "corretto": k in corretti} for k, n in VOCI]
    inviati = []
    if g.utente.ruolo == "admin":
        inviati = (RiepilogoGiornata.query.filter(RiepilogoGiornata.giorno == adesso().date(),
                                                  RiepilogoGiornata.inviato_at.isnot(None),
                                                  RiepilogoGiornata.utente_id != g.utente.id).all())
    sede = _sede_di_lavoro()
    adesso_ritardi = ritardi()
    storico = (RiepilogoGiornata.query.filter(RiepilogoGiornata.utente_id == g.utente.id,
                                              RiepilogoGiornata.giorno < adesso().date())
               .order_by(RiepilogoGiornata.giorno.desc()).limit(7).all())
    return render_template("idee/riepilogo.html", rep=rep, voci=voci, altri=altri, tocchi=tocchi, persone=persone,
                           ritardi=adesso_ritardi, inviati=inviati, sede=sede, oggi=adesso(), storico=storico,
                           testo=testo_riepilogo(rep, voci, adesso_ritardi, sede),
                           data_lunga=dashboard.data_lunga(adesso().date()), VOCI=dict(VOCI))


@bp.route("/riepilogo/nota", methods=["POST"])
def riepilogo_nota():
    """Nota a voce dal foglio Registra: si aggiunge alle note del riepilogo di oggi, con l'ora."""
    testo = (request.form.get("testo") or "").strip()
    if not testo:
        return jsonify(ok=False, errore="La nota è vuota."), 400
    rep = _riepilogo_di_oggi(crea=True)
    riga = f"{adesso():%H:%M} · {testo[:1000]}"
    rep.note = f"{rep.note}\n{riga}" if rep.note else riga
    rep.aggiornato_at = adesso()
    db.session.commit()
    return jsonify(ok=True, riga=riga)


# ---------------------------------------------------------------- Centro di comando

def compiti_comando():
    """"Ha bisogno di te": una carta per cosa da fare, con un'azione sola."""
    out = []
    for r in dashboard.in_viaggio():
        if r["ritardo_min"]:
            m, v = r["m"], r["v"]
            out.append({"cat": "ddt", "ico": "camion", "chi": f"DDT · partito alle {_ora(m.partenza_at)}",
                        "titolo": f"Viaggio in ritardo: {v.descrizione} verso {m.a_sede.nome}",
                        "tre": [("DDT", m.ddt.sigla), ("Ritardo", _durata(r["ritardo_min"])), ("Conducente", m.conducente or "—")],
                        "azione": "Apri il DDT", "url": url_for("main.ddt_dettaglio", ddt_id=m.ddt_id), "peso": 0})
    for r in dashboard.da_ritirare():
        v = r["v"]
        if r["ddt"] is None:
            out.append({"cat": "lavorazioni", "ico": "chiave", "chi": f"Lavori finiti · {r['finita']:%d/%m %H:%M}",
                        "titolo": f"Prepara il rientro da {r['dove']}: {v.descrizione}",
                        "tre": [("Dove", r["dove"]), ("Lavorazione", r.get("lavorazione") or "—"), ("Telaio", "…" + (v.vin or "")[-8:])],
                        "azione": "Prepara il rientro", "url": r["url"], "peso": 1})
        elif r["scaduto"]:
            out.append({"cat": "ddt", "ico": "orologio", "chi": "Ritiro scaduto",
                        "titolo": f"Ritiro da {r['dove']} scaduto: {v.descrizione}",
                        "tre": [("DDT", r["ddt"].sigla), ("Assegnato a", r["chi"] or "—"), ("Verso", r["verso"] or "—")],
                        "azione": "Rinnova il ritiro", "url": r["url"], "peso": 1})
    for sede, elenco in servizi.presso_fornitori():
        for v, m in elenco:
            if m and m.con_lavorazione and not m.lavorazione_completata_at and m.giorni_ritardo:
                out.append({"cat": "lavorazioni", "ico": "chiave", "chi": f"Lavorazioni · fine prevista {m.lavorazione_prevista_at:%d/%m}",
                            "titolo": f"Sollecita {sede.nome} per {v.descrizione}",
                            "tre": [("Ritardo", f"{m.giorni_ritardo} g"), ("Lavorazione", m.lavorazione or "—"), ("Telaio", "…" + (v.vin or "")[-8:])],
                            "azione": "Sollecita", "url": url_for("main.sollecito_pagina", mov_id=m.id), "peso": 2})
    for d in (Danno.query.join(Veicolo, Danno.veicolo_id == Veicolo.id)
              .filter(Danno.risolto_at.is_(None), Danno.rimosso.is_(False)).order_by(Danno.segnalato_at.desc()).limit(10)):
        out.append({"cat": "danni", "ico": "attenzione", "chi": f"Danni · segnalato {d.segnalato_at:%d/%m %H:%M}",
                    "titolo": f"{d.zona}: {d.veicolo.descrizione}, decidi cosa fare",
                    "tre": [], "azione": "Verifica il danno", "url": url_for("main.danno", danno_id=d.id), "peso": 3})
    for v in Veicolo.query.filter(Veicolo.stato == "in_sede", Veicolo.lat.isnot(None)).all():
        if v.fuori_posto:
            out.append({"cat": "ddt", "ico": "pin", "chi": "Spostata senza DDT",
                        "titolo": f"{v.descrizione} trovata a {servizi._distanza_leggibile(v.fuori_posto)} da {v.sede.nome}",
                        "tre": [], "azione": "Regolarizza", "url": url_for("main.regolarizza", veicolo_id=v.id), "peso": 0})
    oggi = adesso().date()
    for v in Veicolo.query.filter(Veicolo.stato != "consegnato", Veicolo.consegna_prevista_at.isnot(None)).all():
        if v.consegna_prevista_at.date() == oggi:
            pronta = v.da_consegnare
            out.append({"cat": "consegne", "ico": "bandiera", "chi": f"Consegna alle {v.consegna_prevista_at:%H:%M}",
                        "titolo": f"{v.descrizione}: {'pronta, consegnala' if pronta else 'non è ancora pronta'}",
                        "tre": [("Stato", Veicolo.FASI[v.fase]), ("Dove", v.sede.nome if v.sede else "—"),
                                ("Telaio", "…" + (v.vin or "")[-8:])],
                        "azione": "Apri il veicolo", "url": url_for("idee.veicolo", veicolo_id=v.id),
                        "peso": 1 if pronta else 0})
    out.sort(key=lambda x: x["peso"])
    return out


def mappa_comando():
    """Punti della mappa: viaggi in corso (da → a, posizione stimata), partner con veicoli, sedi."""
    ora = adesso()
    viaggi = []
    for r in dashboard.in_viaggio():
        m, v = r["m"], r["v"]
        da, a = m.da_sede, m.a_sede
        if not (da and a and da.lat is not None and a.lat is not None):
            continue
        atteso = r["atteso"]
        pct = 50
        if atteso and m.partenza_at and atteso > m.partenza_at:
            pct = max(2, min(98, round(100 * (ora - m.partenza_at).total_seconds() / (atteso - m.partenza_at).total_seconds())))
        pos = [da.lat + (a.lat - da.lat) * pct / 100, da.lon + (a.lon - da.lon) * pct / 100]
        viaggi.append({"id": m.ddt_id, "sigla": m.ddt.sigla, "veicolo": v.descrizione, "vin": (v.vin or "")[-8:],
                       "da": [da.lat, da.lon], "a": [a.lat, a.lon], "da_nome": da.nome, "a_nome": a.nome,
                       "partito": _ora(m.partenza_at), "atteso": _ora(atteso), "stimato": bool(r["stimato"]), "pct": pct,
                       "ritardo": _durata(r["ritardo_min"]) if r["ritardo_min"] else "", "conducente": m.conducente or "—",
                       "mezzo": m.mezzo or "", "causale": m.causale if hasattr(m, "causale") else "",
                       "url": url_for("main.ddt_dettaglio", ddt_id=m.ddt_id), "pos": pos})
    partner = []
    for sede, elenco in servizi.presso_fornitori():
        if sede.lat is None:
            continue
        n_rit = sum(1 for v, m in elenco if m and m.con_lavorazione and not m.lavorazione_completata_at and m.giorni_ritardo)
        partner.append({"nome": sede.nome, "pos": [sede.lat, sede.lon], "n": len(elenco), "ritardo": n_rit,
                        "veicoli": [{"nome": v.descrizione, "vin": (v.vin or "")[-8:], "url": url_for("main.veicolo", veicolo_id=v.id)}
                                    for v, m in elenco][:8]})
    sedi = [{"nome": s.nome, "pos": [s.lat, s.lon]} for s in Sede.query.filter_by(tipo="propria", attiva=True)
            if s.lat is not None]
    return {"viaggi": viaggi, "partner": partner, "sedi": sedi}


@bp.route("/comando")
def comando():
    dal, al = _giorno()
    mappa = mappa_comando()
    numeri = {"viaggio": len(mappa["viaggi"]), "ritardo": sum(1 for x in mappa["viaggi"] if x["ritardo"]),
              "partner": sum(p["n"] for p in mappa["partner"]),
              "ddt_oggi": Ddt.query.filter(Ddt.emesso_at >= dal, Ddt.emesso_at < al, Ddt.annullato_at.is_(None)).count()}
    compiti = compiti_comando()
    return render_template("idee/comando.html", compiti=compiti, conta=Counter(c["cat"] for c in compiti),
                           mappa=mappa, numeri=numeri, aggiornato=adesso())


# ---------------------------------------------------------------- Veicolo

@bp.route("/veicolo")
@bp.route("/veicolo/<int:veicolo_id>")
def veicolo(veicolo_id=None):
    ultimi = Veicolo.query.filter(Veicolo.stato != "consegnato").order_by(Veicolo.creato_at.desc()).limit(6).all()
    q = (request.args.get("q") or "").strip()
    if q and veicolo_id is None:
        # ogni parola deve stare in telaio, targa, marca, modello o colore (come Cerca)
        trovati = []
        for x in Veicolo.query.filter(Veicolo.stato != "consegnato").all():
            testo = " ".join(str(y or "") for y in (x.vin, x.targa, x.marca, x.modello, x.versione, x.colore)).lower()
            if all(p.lower() in testo for p in q.split()):
                trovati.append(x)
        if len(trovati) == 1:
            return redirect(url_for("idee.veicolo", veicolo_id=trovati[0].id))
        if not trovati:
            flash(f"Nessun veicolo in stock con «{q}».", "errore")
        else:
            ultimi = trovati[:12]
            flash(f"{len(trovati)} veicoli con «{q}»: scegli a destra.", "ok")
    if veicolo_id is not None:
        v = Veicolo.query.filter_by(id=veicolo_id).first_or_404()
    elif ultimi:
        v = ultimi[0]
    else:
        return render_template("idee/veicolo.html", v=None, ultimi=[])
    prep = v.preparazione_attiva or v.ultima_preparazione
    fatte = {f.indice: f for f in prep.fasi_fatte} if prep else {}
    passi = [{"nome": n, "fatto": k in fatte, "chi": fatte[k].utente.nome if k in fatte and fatte[k].utente else "",
              "at": fatte[k].at if k in fatte else None} for k, n in enumerate(Preparazione.FASI)] if prep else []
    tocco = Evento.query.filter_by(veicolo_id=v.id, tipo="tocco").order_by(Evento.at.desc()).first()
    tag = Tag.query.filter_by(veicolo_id=v.id).first()
    lat, lon = (v.lat, v.lon) if v.lat is not None else ((v.sede.lat, v.sede.lon) if v.sede and v.sede.lat is not None else (None, None))
    storia = [{"at": a.at, "chi": a.utente.nome if a.utente else "—", "frase": dashboard._frase(a)}
              for a in Azione.query.filter(Azione.veicolo_id == v.id, Azione.ripristinata_at.is_(None))
              .order_by(Azione.at.desc()).limit(5)]
    return render_template("idee/veicolo.html", v=v, ultimi=ultimi, prep=prep, q=q, passi=passi, tocco=tocco, tag=tag,
                           giorni=(adesso() - v.creato_at).days if v.creato_at else None, lat=lat, lon=lon,
                           storia=storia, colore=colore_hex, TAG_FASE=TAG_FASE, FASI=Veicolo.FASI)


# ---------------------------------------------------------------- Numeri

def _punti(serie, larghezza=100, altezza=26, margine=3):
    """Serie di numeri → punti di una polilinea SVG (la più alta in cima)."""
    if not serie:
        return ""
    alto, basso = max(serie), min(serie)
    passo = larghezza / max(1, len(serie) - 1)
    def y(x):
        return altezza - margine if alto == basso else altezza - margine - (x - basso) * (altezza - 2 * margine) / (alto - basso)
    return " ".join(f"{round(i * passo, 1)},{round(y(x), 1)}" for i, x in enumerate(serie))


@bp.route("/numeri")
def numeri():
    ora = adesso()
    oggi = ora.date()
    tutte = Veicolo.query.with_entities(Veicolo.creato_at, Veicolo.consegnato_at, Veicolo.stato).all()

    def in_stock(fine):
        return sum(1 for c, k, s in tutte if c and c < fine and not (s == "consegnato" and (k is None or k < fine)))
    fine_giorno = [datetime.combine(oggi - timedelta(days=d), time.max) for d in range(7, -1, -1)]
    serie_stock = [in_stock(f) for f in fine_giorno]
    attive = dashboard.attive(None)
    eta = [(ora - v.creato_at).days for v in attive if v.creato_at]
    # entrate e consegne degli ultimi 7 o 30 giorni
    periodo = 30 if request.args.get("giorni") == "30" else 7
    giorni = [oggi - timedelta(days=d) for d in range(periodo - 1, -1, -1)]
    entrate = [sum(1 for c, k, s in tutte if c and c.date() == d) for d in giorni]
    consegne = [sum(1 for c, k, s in tutte if s == "consegnato" and k and k.date() == d) for d in giorni]
    alto = max(entrate + consegne + [1])
    def xy(serie):
        passo = 480 / max(1, len(serie) - 1)
        return [(round(30 + i * passo, 1), round(165 - 135 * n / alto)) for i, n in enumerate(serie)]
    p_entrate, p_consegne = xy(entrate), xy(consegne)
    # DDT del mese contro lo stesso periodo del mese scorso
    inizio = datetime(oggi.year, oggi.month, 1)
    prima = (inizio - timedelta(days=1)).replace(day=1)
    stesso = prima + (ora - inizio)
    ddt_q = Ddt.query.filter(Ddt.annullato_at.is_(None))
    ddt_mese = ddt_q.filter(Ddt.emesso_at >= inizio).count()
    ddt_prima = ddt_q.filter(Ddt.emesso_at >= prima, Ddt.emesso_at < stesso).count()
    serie_ddt = [ddt_q.filter(Ddt.emesso_at >= datetime.combine(d, time.min), Ddt.emesso_at <= datetime.combine(d, time.max)).count()
                 for d in [oggi - timedelta(days=k) for k in range(7, -1, -1)]]
    # lavorazioni
    forn = dashboard.fornitori_30()
    finiti, entro = sum(r["finiti"] for r in forn), sum(r["entro"] for r in forn)
    lav = Counter()
    for sede, elenco in servizi.presso_fornitori():
        for v, m in elenco:
            if not (m and m.con_lavorazione) or m.lavorazione_completata_at:
                continue
            if m.giorni_ritardo:
                lav["ritardo"] += 1
            elif m.lavorazione_prevista_at and m.lavorazione_prevista_at.date() == oggi:
                lav["oggi"] += 1
            else:
                lav["tempi"] += 1
    puntuali = sorted([r for r in forn if r["finiti"]], key=lambda r: (-(r["pct"] or 0), r["ritardo_medio"] or 0))[:5]
    stati = Counter(v.fase for v in attive)
    tocchi = (Evento.query.join(Veicolo, Evento.veicolo_id == Veicolo.id)
              .filter(Evento.tipo == "tocco", Evento.at >= ora - timedelta(days=30)).count())
    con_adesivo = Tag.query.filter(Tag.veicolo_id.in_([v.id for v in attive] or [0])).count()
    if console.idea("cornice"):  # 17/12/2026: la Cornice VIN al posto dell'adesivo NFC
        from .models import CorniceVin
        con_adesivo = (CorniceVin.query.filter(CorniceVin.veicolo_id.in_([v.id for v in attive] or [0]),
                                               CorniceVin.stato == "certificata")
                       .with_entities(CorniceVin.veicolo_id).distinct().count())
    return render_template(
        "idee/numeri.html", n_stock=len(attive), delta_stock=serie_stock[-1] - serie_stock[0], punti_stock=_punti(serie_stock),
        giorni_medi=round(sum(eta) / len(eta)) if eta else 0, pct_tempi=round(100 * entro / finiti) if finiti else None,
        finiti=finiti, ddt_mese=ddt_mese, ddt_prima=ddt_prima, punti_ddt=_punti(serie_ddt),
        giorni=[(dashboard.GIORNI_BREVI[d.weekday()].capitalize() if periodo == 7 else f"{d.day}/{d.month}") for d in giorni],
        periodo=periodo, entrate=entrate, consegne=consegne,
        p_entrate=p_entrate, p_consegne=p_consegne, lav=lav, puntuali=puntuali, stati=stati, FASI=Veicolo.FASI,
        tocchi=tocchi, con_adesivo=con_adesivo, ritardi=ritardi(), nome=getattr(g.utente, "nome_proprio", g.utente.nome),
        ora=ora)


# ---------------------------------------------------------------- Flusso dei veicoli (15/12/2026, seconda tornata)

COLONNE_FLUSSO = (("lavorazione", "Dai partner"), ("da_ritirare", "Da ritirare"), ("in_viaggio", "In viaggio"),
                  ("preparazione", "In preparazione"), ("pronta", "Pronte per la consegna"))


def _carta_flusso(v, fase, ora):
    """Una carta del flusso: cosa, dove, da quanto, ed eventuale ritardo (che la porta in cima alla colonna)."""
    dal = v.stato_dal
    giorni = (ora - dal).days if dal else None
    allarme, nota = "", ""
    if fase in ("lavorazione", "da_ritirare"):
        m = v.arrivo_qui
        if m and m.con_lavorazione and not m.lavorazione_completata_at:
            if m.giorni_ritardo:
                allarme = f"{m.giorni_ritardo} g di ritardo"
            elif m.lavorazione_prevista_at:
                nota = f"fine prevista {m.lavorazione_prevista_at:%d/%m}"
        if fase == "da_ritirare":
            p = v.movimento_predisposto
            nota = f"ritiro: {p.assegnato_a.nome}" if p and p.assegnato_a else "manca il DDT di rientro"
            if not p:
                allarme = allarme or "manca il DDT di rientro"
    elif fase == "in_viaggio":
        m = v.movimento_aperto
        if m:
            nota = f"verso {m.a_sede.nome}"
            rit = servizi.viaggio_in_ritardo(m) or 0
            if rit > 60:
                allarme = f"in ritardo di {_durata(rit)}"
    elif fase == "preparazione":
        p = v.preparazione_attiva
        if p:
            nota = f"{p.avanzamento}% · {(p.prossima_fase or 'pronta').lower()}"
            if p.pronta_entro_at and p.pronta_entro_at < ora:
                allarme = f"doveva essere pronta il {p.pronta_entro_at:%d/%m %H:%M}"
    elif fase == "pronta" and v.consegna_prevista_at:
        nota = f"consegna {v.consegna_prevista_at:%d/%m %H:%M}"
        if v.consegna_prevista_at.date() == ora.date():
            allarme = "consegna oggi"
    luogo = v.sede.nome if v.sede else ""
    return {"v": v, "giorni": giorni, "allarme": allarme, "nota": nota, "luogo": luogo,
            "url": url_for("idee.veicolo", veicolo_id=v.id)}


@bp.route("/flusso")
def flusso():
    ora = adesso()
    colonne = {k: [] for k, _ in COLONNE_FLUSSO}
    in_sede = 0
    for v in Veicolo.query.filter(Veicolo.stato != "consegnato").all():
        f = v.fase
        if f in colonne:
            colonne[f].append(_carta_flusso(v, f, ora))
        elif f == "in_sede":
            in_sede += 1
    if not funzioni.del_dealer("preparazione"):
        colonne.pop("preparazione", None)
    for carte in colonne.values():
        carte.sort(key=lambda c: (not c["allarme"], -(c["giorni"] or 0)))
    oggi = ora.date()
    consegnate_oggi = Veicolo.query.filter(Veicolo.stato == "consegnato",
                                           Veicolo.consegnato_at >= datetime.combine(oggi, time.min)).count()
    return render_template("idee/flusso.html", colonne=[(k, n, colonne[k]) for k, n in COLONNE_FLUSSO if k in colonne],
                           in_sede=in_sede, consegnate_oggi=consegnate_oggi,
                           allarmi=sum(1 for c in colonne.values() for x in c if x["allarme"]))


# ---------------------------------------------------------------- Stock che invecchia

FASCE = ((0, 30, "fino a 30 giorni"), (31, 60, "31–60 giorni"), (61, 90, "61–90 giorni"), (91, None, "oltre 90 giorni"))


@bp.route("/stock-fermo")
def stock_fermo():
    """I veicoli in stock per età (dall'ingresso), i più vecchi prima: per decidere cosa spingere."""
    ora = adesso()
    righe = []
    for v in dashboard.attive(None):
        if not v.creato_at:
            continue
        righe.append({"v": v, "giorni": (ora - v.creato_at).days, "fase": v.fase})
    righe.sort(key=lambda r: -r["giorni"])
    fasce = []
    for da, a, nome in FASCE:
        n = sum(1 for r in righe if r["giorni"] >= da and (a is None or r["giorni"] <= a))
        fasce.append({"nome": nome, "n": n, "classe": ("verde", "grigio", "giallo", "rosso")[len(fasce)]})
    per_marca = {}
    for r in righe:
        per_marca.setdefault(r["v"].marca or "—", []).append(r["giorni"])
    marche = sorted(((m, round(sum(x) / len(x)), len(x)) for m, x in per_marca.items()), key=lambda t: -t[1])[:8]
    soglia = request.args.get("oltre", type=int, default=60)
    if soglia not in (0, 30, 60, 90):
        soglia = 60
    return render_template("idee/stock_fermo.html", righe=[r for r in righe if r["giorni"] > soglia] if soglia else righe,
                           tutte=len(righe), fasce=fasce, marche=marche, soglia=soglia, FASI=Veicolo.FASI, TAG_FASE=TAG_FASE,
                           medio=round(sum(r["giorni"] for r in righe) / len(righe)) if righe else 0)


# ---------------------------------------------------------------- testo del riepilogo da condividere

def testo_riepilogo(rep, voci, ritardi_adesso, sede):
    righe = [f"Riepilogo di giornata · {sede.nome + ' · ' if sede else ''}{adesso():%d/%m/%Y}"]
    if rep and rep.meteo:
        righe.append(f"Meteo: {rep.meteo}")
    righe += [f"- {v['nome']}: {v['valore']}" for v in voci]
    if rep and rep.note:
        righe += ["", "Note:", rep.note]
    if ritardi_adesso and (rep is None or rep.ritardi_inclusi):
        righe += ["", "Ritardi:"] + [f"- {r['testo']} ({r['sotto']})" for r in ritardi_adesso]
    return "\n".join(righe)


# ================================================================ terza tornata (15/12/2026): inventario, consegne, partner

import re
from io import BytesIO
from urllib.parse import parse_qs, urlparse

from flask import send_file

from .models import Azienda, Inventario, Sollecito, Utente, VerbaleConsegna


# ---------------------------------------------------------------- Conta lo stock (inventario a tocchi)

def _inventario_aperto():
    return Inventario.query.filter(Inventario.chiuso_at.is_(None)).order_by(Inventario.id.desc()).first()


def stato_inventario(inv):
    """Veicoli attesi (in sede, non in viaggio né dai partner, nelle sedi scelte), toccati durante il giro, mancanti e
    trovati ma attesi altrove."""
    ids = dashboard.sedi_filtro(inv.sede_id)
    attesi = [v for v in Veicolo.query.filter(Veicolo.stato == "in_sede").all()
              if v.sede is not None and not v.sede.esterna and v.sede.tipo == "propria" and (ids is None or v.sede_id in ids)]
    q = (Evento.query.join(Veicolo, Evento.veicolo_id == Veicolo.id)
         .filter(Evento.tipo == "tocco", Evento.at >= inv.avviato_at))
    if inv.chiuso_at:
        q = q.filter(Evento.at <= inv.chiuso_at)
    ultimi = {}
    for e in q.order_by(Evento.at).all():
        ultimi[e.veicolo_id] = e
    attesi_ids = {v.id for v in attesi}
    trovati = [{"v": v, "e": ultimi[v.id], "fuori": v.fuori_posto} for v in attesi if v.id in ultimi]
    trovati.sort(key=lambda r: r["e"].at, reverse=True)
    mancanti = sorted([v for v in attesi if v.id not in ultimi], key=lambda v: ((v.sede.nome if v.sede else ""), v.descrizione))
    altrove = [{"v": e.veicolo, "e": e} for vid, e in ultimi.items() if vid not in attesi_ids]
    persone = sorted({e.utente.nome for e in ultimi.values() if e.utente_id and e.utente})
    n = len(attesi)
    return {"attesi": n, "trovati": trovati, "mancanti": mancanti, "altrove": altrove, "persone": persone,
            "pct": round(100 * len(trovati) / n) if n else 0}


@bp.route("/inventario")
def inventario():
    inv = _inventario_aperto()
    if inv is None:
        storico = Inventario.query.filter(Inventario.chiuso_at.isnot(None)).order_by(Inventario.id.desc()).limit(6).all()
        sedi = (Sede.query.filter_by(tipo="propria", attiva=True).filter(Sede.sede_rif_id.is_(None))
                .order_by(Sede.nome).all())
        return render_template("idee/inventario.html", inv=None, storico=storico, sedi=sedi)
    stato = stato_inventario(inv)
    if request.args.get("parziale"):
        return render_template("idee/_inventario_liste.html", inv=inv, s=stato)
    return render_template("idee/inventario.html", inv=inv, s=stato)


@bp.route("/inventario/avvia", methods=["POST"])
def inventario_avvia():
    if _inventario_aperto() is None:
        sede_id = request.form.get("sede_id", type=int)
        if sede_id and not Sede.query.filter_by(id=sede_id, tipo="propria").first():
            sede_id = None
        db.session.add(Inventario(sede_id=sede_id, utente_id=g.utente.id, esito={}))
        db.session.commit()
        flash("Giro avviato: leggi gli adesivi dei veicoli uno dopo l'altro.", "ok")
    return redirect(url_for("idee.inventario"))


@bp.route("/inventario/<int:inv_id>/chiudi", methods=["POST"])
def inventario_chiudi(inv_id):
    inv = Inventario.query.filter_by(id=inv_id).first_or_404()
    if inv.chiuso_at is None:
        s = stato_inventario(inv)
        inv.chiuso_at = adesso()
        inv.esito = {"attesi": s["attesi"], "trovati": [r["v"].id for r in s["trovati"]],
                     "mancanti": [v.id for v in s["mancanti"]], "altrove": [r["v"].id for r in s["altrove"]],
                     "persone": s["persone"]}
        db.session.commit()
        flash(f"Giro chiuso: {len(s['trovati'])} trovati su {s['attesi']}, {len(s['mancanti'])} da cercare.", "ok")
    return redirect(url_for("idee.inventario_esito", inv_id=inv.id))


@bp.route("/inventario/<int:inv_id>")
def inventario_esito(inv_id):
    inv = Inventario.query.filter_by(id=inv_id).first_or_404()
    if inv.chiuso_at is None:
        return redirect(url_for("idee.inventario"))
    return render_template("idee/inventario.html", inv=inv, s=stato_inventario(inv), chiuso=True)


def _tag_da_lettura(link, serie):
    """L'adesivo letto dal telefono: dal link scritto (/t/<codice> o /t?uid=) o dal numero di serie del chip."""
    from .routes import pulisci_uid
    tag = None
    m = re.search(r"/t/([A-Za-z0-9-]{3,16})", link or "")
    if m:
        codice = m.group(1).upper()
        tag = Tag.query.filter((Tag.codice == codice) | (Tag.codice_precedente == codice)).first()
    if tag is None:
        uid = pulisci_uid((parse_qs(urlparse(link or "").query).get("uid") or [""])[0]) or pulisci_uid(serie)
        if uid:
            tag = Tag.query.filter_by(uid=uid).first()
    return tag


@bp.route("/inventario/tocco", methods=["POST"])
def inventario_tocco():
    """Lettura continua dal telefono (Android con Chrome): ogni adesivo letto è un tocco, senza uscire dalla pagina."""
    inv = _inventario_aperto()
    if inv is None:
        return jsonify(ok=False, errore="Nessun giro aperto."), 400
    link = request.form.get("link") or ""
    if "/cv/" in link.lower():
        # 17/12/2026: Cornice VIN al posto dell'NFC, il QR inquadrato dal vivo
        from .idee_cornice import veicolo_dal_qr
        v, errore = veicolo_dal_qr(link)
        if v is None:
            return jsonify(ok=False, errore=errore), 404
    else:
        tag = _tag_da_lettura(link, request.form.get("serie"))
        if tag is None or not tag.veicolo_id:
            return jsonify(ok=False, errore="Adesivo non abbinato a un veicolo di questo dealer."), 404
        v = Veicolo.query.filter_by(id=tag.veicolo_id).first()
    if v is None:
        return jsonify(ok=False, errore="Veicolo non trovato."), 404
    lat, lon, acc = (request.form.get(k, type=float) for k in ("lat", "lon", "acc"))
    if lat is None or lon is None or acc is None or acc > servizi.PRECISIONE_MAX_M:
        lat = lon = acc = None  # la posizione vale solo se precisa, come nel tocco normale
    servizi.registra_evento(v, "tocco", g.utente, lat, lon, precisione=acc)
    db.session.commit()
    s = stato_inventario(inv)
    atteso = any(r["v"].id == v.id for r in s["trovati"])
    return jsonify(ok=True, veicolo=v.descrizione, vin=(v.vin or "")[-8:], atteso=atteso,
                   trovati=len(s["trovati"]), attesi=s["attesi"])


# ---------------------------------------------------------------- Giro delle consegne e verbale firmato

CONTROLLI_CONSEGNA = (("targa", "Targa montata"), ("pieno", "Pieno o ricarica fatta"), ("lavaggio", "Lavaggio e interni puliti"),
                      ("documenti", "Libretto e documenti consegnati"), ("chiavi", "Tutte le chiavi consegnate"),
                      ("spiegazione", "Comandi spiegati al cliente"))


@bp.route("/consegne")
def consegne():
    ora = adesso()
    oggi, domani = ora.date(), ora.date() + timedelta(days=1)
    da_fare, domani_l = [], []
    for v in Veicolo.query.filter(Veicolo.stato != "consegnato", Veicolo.consegna_prevista_at.isnot(None)).all():
        d = v.consegna_prevista_at.date()
        if d <= oggi:
            da_fare.append(v)
        elif d == domani:
            domani_l.append(v)
    da_fare.sort(key=lambda v: v.consegna_prevista_at)
    domani_l.sort(key=lambda v: v.consegna_prevista_at)
    fatte = (Veicolo.query.filter(Veicolo.stato == "consegnato", Veicolo.consegnato_at >= datetime.combine(oggi, time.min))
             .order_by(Veicolo.consegnato_at).all())
    verbali = {x.veicolo_id: x for x in VerbaleConsegna.query.filter(
        VerbaleConsegna.veicolo_id.in_([v.id for v in da_fare + fatte] or [0])).all()}
    return render_template("idee/consegne.html", da_fare=da_fare, domani=domani_l, fatte=fatte, verbali=verbali, ora=ora,
                           FASI=Veicolo.FASI, TAG_FASE=TAG_FASE)


@bp.route("/consegne/<int:veicolo_id>", methods=["GET", "POST"])
def consegna(veicolo_id):
    v = Veicolo.query.filter_by(id=veicolo_id).first_or_404()
    verbale = VerbaleConsegna.query.filter_by(veicolo_id=v.id).order_by(VerbaleConsegna.id.desc()).first()
    if request.method == "POST":
        cliente = (request.form.get("cliente") or "").strip()[:200]
        firma = request.form.get("firma") or ""
        errori = []
        if not cliente:
            errori.append("Scrivi il nome del cliente.")
        if not firma.startswith("data:image/png;base64,") or len(firma) > 600_000:
            errori.append("Manca la firma del cliente.")
        if errori:
            for e in errori:
                flash(e, "errore")
            return redirect(url_for("idee.consegna", veicolo_id=v.id))
        chiavi = dict(CONTROLLI_CONSEGNA)
        verbale = VerbaleConsegna(veicolo_id=v.id, utente_id=g.utente.id, cliente=cliente, firma_cliente=firma,
                                  controlli=[k for k in request.form.getlist("controlli") if k in chiavi],
                                  km=request.form.get("km", type=int), note=(request.form.get("note") or "").strip()[:2000])
        db.session.add(verbale)
        if not v.cliente_nome:
            v.cliente_nome = cliente
        db.session.commit()
        flash("Verbale firmato. Per chiudere la consegna leggi l'adesivo del veicolo.", "ok")
        return redirect(url_for("idee.consegna", veicolo_id=v.id))
    return render_template("idee/consegna.html", v=v, verbale=verbale, CONTROLLI=CONTROLLI_CONSEGNA,
                           FASI=Veicolo.FASI, TAG_FASE=TAG_FASE)


@bp.route("/consegne/verbale/<int:verbale_id>.pdf")
def verbale_pdf(verbale_id):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.lib.utils import ImageReader, simpleSplit
    from reportlab.pdfgen import canvas
    import base64
    vb = VerbaleConsegna.query.filter_by(id=verbale_id).first_or_404()
    v, az = vb.veicolo, Azienda.query.first()
    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setTitle(f"Verbale di consegna {v.descrizione}")
    w, h = A4
    y = h - 25 * mm
    c.setFont("Helvetica-Bold", 18)
    c.drawString(20 * mm, y, "Verbale di consegna")
    c.setFont("Helvetica", 10)
    if az:
        c.drawRightString(w - 20 * mm, y, az.ragione_sociale)
    y -= 6 * mm
    c.drawString(20 * mm, y, f"{vb.creato_at:%d/%m/%Y alle %H:%M} · consegnato da {vb.utente.nome if vb.utente else '—'}")
    c.setStrokeColorRGB(0, 0.66, 0.42)
    c.setLineWidth(1.2)
    c.line(20 * mm, y - 4 * mm, w - 20 * mm, y - 4 * mm)
    y -= 14 * mm
    righe = [("Veicolo", f"{v.marca or ''} {v.modello or ''} {v.versione or ''}".strip()), ("Telaio", v.vin or "—"),
             ("Targa", v.targa or "—"), ("Colore", v.colore or "—"), ("Km alla consegna", str(vb.km) if vb.km is not None else "—"),
             ("Cliente", vb.cliente)]
    for k, x in righe:
        c.setFont("Helvetica", 9)
        c.drawString(20 * mm, y, k)
        c.setFont("Helvetica-Bold", 11)
        c.drawString(60 * mm, y, x)
        y -= 7 * mm
    y -= 4 * mm
    c.setFont("Helvetica-Bold", 12)
    c.drawString(20 * mm, y, "Controlli alla consegna")
    y -= 7 * mm
    for k, nome in CONTROLLI_CONSEGNA:
        fatto = k in (vb.controlli or [])
        c.setFont("Helvetica", 10)
        c.drawString(22 * mm, y, ("[x]  " if fatto else "[  ]  ") + nome + ("" if fatto else "  (non spuntato)"))
        y -= 6 * mm
    if vb.note:
        y -= 4 * mm
        c.setFont("Helvetica-Bold", 12)
        c.drawString(20 * mm, y, "Note")
        y -= 6 * mm
        c.setFont("Helvetica", 10)
        for riga in simpleSplit(vb.note, "Helvetica", 10, w - 40 * mm)[:12]:
            c.drawString(20 * mm, y, riga)
            y -= 5 * mm
    y -= 8 * mm
    c.setFont("Helvetica", 9)
    c.drawString(20 * mm, y, "Il cliente dichiara di aver ricevuto il veicolo descritto, nelle condizioni indicate.")
    y -= 8 * mm
    c.setFont("Helvetica-Bold", 11)
    c.drawString(20 * mm, y, f"Firma del cliente · {vb.cliente}")
    try:
        img = ImageReader(BytesIO(base64.b64decode(vb.firma_cliente.split(",", 1)[1])))
        c.drawImage(img, 20 * mm, y - 32 * mm, width=80 * mm, height=28 * mm, preserveAspectRatio=True, mask="auto")
    except Exception:  # noqa: BLE001 — firma illeggibile: il verbale esce lo stesso
        pass
    c.line(20 * mm, y - 34 * mm, 100 * mm, y - 34 * mm)
    c.setFont("Helvetica", 8)
    c.drawString(20 * mm, 12 * mm, "Generato da Getvingo · demo nuove idee")
    c.showPage()
    c.save()
    buf.seek(0)
    return send_file(buf, mimetype="application/pdf", download_name=f"verbale-consegna-{(v.vin or 'veicolo')[-8:]}.pdf")


# ---------------------------------------------------------------- Pagella dei partner

def pagella(sede, dal):
    """Numeri di un partner dal giorno `dal`: lavori finiti, nei tempi, giorni medi, ritardo medio, solleciti, danni al
    rientro; e adesso: veicoli da lui, in ritardo."""
    movs = (Movimento.query.join(Ddt, Movimento.ddt_id == Ddt.id)
            .filter(Ddt.annullato_at.is_(None), Movimento.lavorazione_completata_at >= dal).all())
    movs = [m for m in movs if m.con_lavorazione and m.sede_arrivo_effettiva and m.sede_arrivo_effettiva.id == sede.id]
    finiti, entro, durate, ritardi_g = len(movs), 0, [], []
    for m in movs:
        if m.arrivo_at:
            durate.append(max(0, servizi.giorni_lavorativi_tra(m.arrivo_at, m.lavorazione_completata_at)))
        if m.lavorazione_prevista_at and m.lavorazione_completata_at <= m.lavorazione_prevista_at:
            entro += 1
        elif m.lavorazione_prevista_at:
            ritardi_g.append(max(1, servizi.giorni_lavorativi_tra(m.lavorazione_prevista_at, m.lavorazione_completata_at)))
    solleciti = (Sollecito.query.join(Movimento, Sollecito.movimento_id == Movimento.id)
                 .filter(Sollecito.at >= dal, Movimento.a_sede_id == sede.id).count())
    rientri = Movimento.query.filter(Movimento.da_sede_id == sede.id, Movimento.arrivo_at >= dal).with_entities(Movimento.id).all()
    danni = (Danno.query.filter(Danno.movimento_id.in_([r[0] for r in rientri] or [0]), Danno.rimosso.is_(False)).all())
    adesso_da_lui, in_ritardo = [], []
    for s, elenco in servizi.presso_fornitori(solo_sede_id=sede.id):
        for v, m in elenco:
            adesso_da_lui.append((v, m))
            if m and m.con_lavorazione and not m.lavorazione_completata_at and m.giorni_ritardo:
                in_ritardo.append((v, m))
    pct = round(100 * entro / finiti) if finiti else None
    voto = None
    if finiti:
        voto = pct - 10 * len(danni) - 3 * solleciti
        voto = "A" if voto >= 90 else ("B" if voto >= 75 else ("C" if voto >= 55 else "D"))
    return {"sede": sede, "finiti": finiti, "entro": entro, "pct": pct, "voto": voto,
            "giorni_medi": (sum(durate) / len(durate)) if durate else None,
            "ritardo_medio": (sum(ritardi_g) / len(ritardi_g)) if ritardi_g else None,
            "solleciti": solleciti, "danni": danni, "adesso": adesso_da_lui, "in_ritardo": in_ritardo, "movs": movs}


def _partner():
    return (Sede.query.filter(Sede.tipo.in_(Sede.FORNITORI), Sede.sede_rif_id.is_(None))
            .filter_by(attiva=True).order_by(Sede.nome).all())


@bp.route("/partner")
def partner():
    dal = adesso() - timedelta(days=90)
    schede = [pagella(s, dal) for s in _partner()]
    schede.sort(key=lambda p: (p["pct"] is None, -(p["pct"] or 0), -p["finiti"]))
    return render_template("idee/partner.html", schede=schede, TIPI=Sede.TIPI)


@bp.route("/partner/<int:sede_id>")
def partner_scheda(sede_id):
    sede = Sede.query.filter_by(id=sede_id).first_or_404()
    if not sede.esterna:
        abort(404)
    ora = adesso()
    p = pagella(sede, ora - timedelta(days=90))
    # andamento degli ultimi 6 mesi: % nei tempi per mese
    mesi = []
    inizio = datetime(ora.year, ora.month, 1)
    for k in range(5, -1, -1):
        y, mth = inizio.year, inizio.month - k
        while mth <= 0:
            mth += 12
            y -= 1
        dal = datetime(y, mth, 1)
        al = datetime(y + (mth == 12), mth % 12 + 1, 1)
        ms = [m for m in pagella(sede, dal)["movs"] if m.lavorazione_completata_at < al]
        fatti = [m for m in ms if m.lavorazione_prevista_at]
        ok = sum(1 for m in fatti if m.lavorazione_completata_at <= m.lavorazione_prevista_at)
        mesi.append({"nome": dashboard.MESI[mth - 1][:3].capitalize(), "n": len(ms),
                     "pct": round(100 * ok / len(fatti)) if fatti else None})
    return render_template("idee/partner_scheda.html", p=p, mesi=mesi, TIPI=Sede.TIPI)


# 17/12/2026: Cornice VIN, scansione del DDT d'ingresso ed etichetta per le chiavi (rotte sullo stesso blueprint)
from . import idee_cornice  # noqa: E402,F401

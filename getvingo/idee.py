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


@bp.before_request
def _solo_nella_demo_nuove_idee():
    if g.get("utente") is None:
        return redirect(url_for("auth.login", next=request.full_path))
    if not g.utente.interno or not console.nuove_idee():
        abort(404)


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
    return render_template("idee/riepilogo.html", rep=rep, voci=voci, altri=altri, tocchi=tocchi, persone=persone,
                           ritardi=ritardi(), inviati=inviati, sede=sede, oggi=adesso(),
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
                           mappa=mappa, numeri=numeri)


# ---------------------------------------------------------------- Veicolo

@bp.route("/veicolo")
@bp.route("/veicolo/<int:veicolo_id>")
def veicolo(veicolo_id=None):
    ultimi = Veicolo.query.filter(Veicolo.stato != "consegnato").order_by(Veicolo.creato_at.desc()).limit(6).all()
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
    return render_template("idee/veicolo.html", v=v, ultimi=ultimi, prep=prep, passi=passi, tocco=tocco, tag=tag,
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
    # entrate e consegne degli ultimi 7 giorni
    giorni = [oggi - timedelta(days=d) for d in range(6, -1, -1)]
    entrate = [sum(1 for c, k, s in tutte if c and c.date() == d) for d in giorni]
    consegne = [sum(1 for c, k, s in tutte if s == "consegnato" and k and k.date() == d) for d in giorni]
    alto = max(entrate + consegne + [1])
    def xy(serie):
        return [(30 + i * 80, round(165 - 135 * n / alto)) for i, n in enumerate(serie)]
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
    return render_template(
        "idee/numeri.html", n_stock=len(attive), delta_stock=serie_stock[-1] - serie_stock[0], punti_stock=_punti(serie_stock),
        giorni_medi=round(sum(eta) / len(eta)) if eta else 0, pct_tempi=round(100 * entro / finiti) if finiti else None,
        finiti=finiti, ddt_mese=ddt_mese, ddt_prima=ddt_prima, punti_ddt=_punti(serie_ddt),
        giorni=[dashboard.GIORNI_BREVI[d.weekday()].capitalize() for d in giorni], entrate=entrate, consegne=consegne,
        p_entrate=p_entrate, p_consegne=p_consegne, lav=lav, puntuali=puntuali, stati=stati, FASI=Veicolo.FASI,
        tocchi=tocchi, con_adesivo=con_adesivo, ritardi=ritardi(), nome=getattr(g.utente, "nome_proprio", g.utente.nome),
        ora=ora)

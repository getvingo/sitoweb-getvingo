// 15/12/2026, demo nuove idee (solo nella Demo Getvingo): foglio Registra con le note a voce, riepilogo di giornata
// (contatori, dettatura, meteo), centro di comando (mappa, filtri, viaggio scelto) e mappa del veicolo.
(function () {
  var pz = document.querySelector('.pz');
  if (!pz) return;

  // ---------------------------------------------------------------- notifica
  var toast = pz.querySelector('.pz-toast'), timer;
  function avvisa(testo, tipo) {
    if (!toast) { if (window.getvingoAvviso) window.getvingoAvviso(testo, tipo || 'ok'); return; }
    toast.querySelector('[data-pz-toast-testo]').textContent = testo;
    toast.hidden = false;
    clearTimeout(timer);
    timer = setTimeout(function () { toast.hidden = true; }, 4000);
  }

  function invia(url, dati) {
    var corpo = new URLSearchParams(dati);
    return fetch(url, { method: 'POST', headers: { 'X-CSRF': window.DOVIN_CSRF || '' }, body: corpo, credentials: 'same-origin' })
      .then(function (r) { return r.json().then(function (j) { if (!r.ok || !j.ok) throw new Error(j.errore || 'Non salvato'); return j; }); });
  }

  // ---------------------------------------------------------------- foglio Registra (Home del telefono)
  var foglio = pz.querySelector('[data-pz-foglio-el]'), velo = pz.querySelector('[data-pz-velo]');
  function apriFoglio(apri) {
    if (!foglio) return;
    foglio.hidden = !apri;
    if (velo) velo.hidden = !apri;
    pz.querySelectorAll('[data-pz-foglio]').forEach(function (b) { b.setAttribute('aria-expanded', apri); });
    if (apri) { var c = foglio.querySelector('.pz-chiudi'); if (c) c.focus(); }
  }
  pz.querySelectorAll('[data-pz-foglio]').forEach(function (b) {
    b.addEventListener('click', function () { apriFoglio(foglio.hidden); });
  });
  if (velo) velo.addEventListener('click', function () { apriFoglio(false); });
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && foglio && !foglio.hidden) apriFoglio(false); });

  function salvaNota(testo) {
    testo = (testo || '').trim();
    if (!testo) return;
    invia('/nuove-idee/riepilogo/nota', { testo: testo }).then(function () {
      avvisa('Nota aggiunta al riepilogo di oggi');
      var f = pz.querySelector('[data-pz-nota]'); if (f) { f.reset(); f.hidden = true; }
    }).catch(function (e) { avvisa(e.message, 'errore'); });
  }
  var voce = pz.querySelector('[data-pz-ascolta]'), formNota = pz.querySelector('[data-pz-nota]');
  if (voce) {
    var etichetta = voce.querySelector('[data-pz-voce-testo]'), base = etichetta.textContent;
    voce.addEventListener('click', function () {
      var puo = window.DovinVoce && (window.SpeechRecognition || window.webkitSpeechRecognition);
      if (!puo) { formNota.hidden = false; formNota.querySelector('textarea').focus(); return; }
      var ultimo = '';
      voce.classList.add('ascolta');
      etichetta.textContent = 'Sto ascoltando…';
      if (navigator.vibrate) navigator.vibrate(20);
      window.DovinVoce.ascolta(voce, function (testo, finale) {
        ultimo = testo;
        etichetta.textContent = testo || 'Sto ascoltando…';
        if (finale) {
          voce.classList.remove('ascolta');
          etichetta.textContent = base;
          // la nota si può correggere prima di salvarla
          formNota.hidden = false;
          formNota.querySelector('textarea').value = ultimo;
        }
      });
    });
  }
  if (formNota) formNota.addEventListener('submit', function (e) { e.preventDefault(); salvaNota(formNota.querySelector('textarea').value); });

  // ---------------------------------------------------------------- riepilogo di giornata
  pz.querySelectorAll('[data-pz-piu],[data-pz-meno]').forEach(function (b) {
    b.addEventListener('click', function () {
      var campo = b.parentNode.querySelector('input');
      campo.value = Math.max(0, (parseInt(campo.value, 10) || 0) + (b.hasAttribute('data-pz-piu') ? 1 : -1));
    });
  });
  var detta = pz.querySelector('[data-pz-detta]'), note = pz.querySelector('[data-pz-note]');
  if (detta && note) {
    detta.addEventListener('click', function () {
      if (!window.DovinVoce) { note.focus(); return; }
      var prima = note.value;
      window.DovinVoce.ascolta(detta, function (testo) {
        note.value = (prima ? prima + '\n' : '') + testo;
      });
    });
  }
  var meteo = pz.querySelector('[data-pz-meteo]');
  if (meteo && meteo.dataset.lat) {
    // Open-Meteo: servizio pubblico senza chiave; si manda solo la posizione della sede
    var codici = { 0: 'Sereno', 1: 'Poco nuvoloso', 2: 'Nuvoloso', 3: 'Coperto', 45: 'Nebbia', 48: 'Nebbia', 51: 'Pioviggine',
      53: 'Pioviggine', 55: 'Pioviggine', 61: 'Pioggia', 63: 'Pioggia', 65: 'Pioggia forte', 71: 'Neve', 73: 'Neve', 75: 'Neve',
      80: 'Rovesci', 81: 'Rovesci', 82: 'Rovesci forti', 95: 'Temporale', 96: 'Temporale', 99: 'Temporale' };
    fetch('https://api.open-meteo.com/v1/forecast?latitude=' + meteo.dataset.lat + '&longitude=' + meteo.dataset.lon +
          '&daily=weathercode,temperature_2m_max,temperature_2m_min,precipitation_probability_max&timezone=Europe%2FRome&forecast_days=1')
      .then(function (r) { return r.json(); }).then(function (d) {
        var g = d.daily;
        var testo = Math.round(g.temperature_2m_min[0]) + '°–' + Math.round(g.temperature_2m_max[0]) + '° · ' +
          (codici[g.weathercode[0]] || 'Variabile') + ' · pioggia ' + g.precipitation_probability_max[0] + '%';
        meteo.innerHTML = '';
        var s = document.createElement('span'); s.textContent = '☀︎ ' + testo; meteo.appendChild(s);
        var campo = pz.querySelector('[data-pz-meteo-campo]'); if (campo) campo.value = testo;
      }).catch(function () { meteo.querySelector('span').textContent = 'Meteo non disponibile'; });
  }

  // ---------------------------------------------------------------- centro di comando
  pz.querySelectorAll('[data-pz-filtro]').forEach(function (b) {
    b.addEventListener('click', function () {
      pz.querySelectorAll('[data-pz-filtro]').forEach(function (x) { x.classList.toggle('attivo', x === b); });
      pz.querySelectorAll('.pz-compito').forEach(function (c) { c.hidden = !!b.dataset.pzFiltro && c.dataset.cat !== b.dataset.pzFiltro; });
    });
  });

  function el(tag, classe, testo) { var e = document.createElement(tag); if (classe) e.className = classe; if (testo != null) e.textContent = testo; return e; }
  function tre(coppie) {
    var d = el('div', 'pz-tre bordo');
    coppie.forEach(function (c) { var x = el('div'); x.appendChild(el('small', '', c[0])); x.appendChild(el('b', '', c[1])); d.appendChild(x); });
    return d;
  }
  var det = pz.querySelector('[data-pz-dettaglio]');
  function mostraViaggio(v) {
    det.innerHTML = '';
    var testa = el('div', 'pz-det-testa'), t = el('div');
    t.appendChild(el('h2', 'pz-h', 'DDT ' + v.sigla)); t.appendChild(el('small', '', v.veicolo + ' · …' + v.vin));
    testa.appendChild(t); testa.appendChild(el('span', 'pz-pill ' + (v.ritardo ? 'rossa' : 'chiara'), v.ritardo ? 'In ritardo' : 'In viaggio'));
    det.appendChild(testa);
    var tr = el('div', 'pz-tratta'), a = el('div'), b = el('div'), linea = el('div', 'pz-tratta-linea'), sp = el('span');
    a.appendChild(el('b', '', v.da_nome)); a.appendChild(el('small', '', 'partito ' + v.partito));
    b.appendChild(el('b', '', v.a_nome)); b.appendChild(el('small', '', v.atteso ? (v.stimato ? 'arrivo stimato ' : 'arrivo ') + v.atteso : 'arrivo non stimato'));
    sp.style.width = v.pct + '%'; linea.appendChild(sp);
    tr.appendChild(a); tr.appendChild(linea); tr.appendChild(b); det.appendChild(tr);
    det.appendChild(tre([['Conducente', v.conducente], ['Mezzo', v.mezzo || '—'], [v.ritardo ? 'Ritardo' : 'Fatto', v.ritardo || (v.pct + '%')]]));
    if (v.causale) det.appendChild(el('p', 'pz-perche', 'Causale: ' + v.causale));
    var piede = el('div', 'pz-rep-piede'), apri = el('a', 'pz-btn-scuro', 'Apri il DDT'); apri.href = v.url;
    piede.appendChild(el('span')); piede.appendChild(apri); det.appendChild(piede);
  }
  function mostraPartner(p) {
    det.innerHTML = '';
    var testa = el('div', 'pz-det-testa'), t = el('div');
    t.appendChild(el('h2', 'pz-h', p.nome)); t.appendChild(el('small', '', p.n + (p.n === 1 ? ' veicolo' : ' veicoli') + ' in lavorazione'));
    testa.appendChild(t); testa.appendChild(el('span', 'pz-pill ' + (p.ritardo ? 'rossa' : 'chiara'), p.ritardo ? p.ritardo + ' in ritardo' : 'Nei tempi'));
    det.appendChild(testa);
    var lista = el('div', 'pz-veicoli'); lista.appendChild(el('b', '', 'Veicoli'));
    p.veicoli.forEach(function (v) { var r = el('a'); r.href = v.url; r.appendChild(el('span', '', v.nome)); r.appendChild(el('small', 'pz-mono', '…' + v.vin)); lista.appendChild(r); });
    det.appendChild(lista);
  }

  var areaMappa = document.getElementById('pz-mappa'), datiMappa = document.getElementById('pz-dati-mappa');
  if (areaMappa && datiMappa && window.L) {
    var dati = JSON.parse(datiMappa.textContent), mappa = L.map(areaMappa, { zoomControl: false, attributionControl: true });
    L.control.zoom({ position: 'bottomright' }).addTo(mappa);
    if (window.GetvingoMappa) window.GetvingoMappa.sfondo(mappa); else L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png').addTo(mappa);
    var strati = { viaggio: [], ritardo: [], partner: [], sede: [] }, limiti = [], segni = [];
    function segno(classe, icona) {
      return L.divIcon({ className: 'pz-lf ' + classe, html: '<svg class="icona"><use href="#i-' + icona + '"/></svg>', iconSize: [30, 30], iconAnchor: [15, 15] });
    }
    function scegli(m, fn) { segni.forEach(function (s) { var e = s.getElement(); if (e) e.classList.toggle('attivo', s === m); }); fn(); }
    dati.sedi.forEach(function (s) {
      var m = L.marker(s.pos, { icon: segno('sede', 'sede'), title: s.nome, keyboard: true }).bindTooltip(s.nome).addTo(mappa);
      strati.sede.push(m); limiti.push(s.pos);
    });
    dati.viaggi.forEach(function (v) {
      var tipo = v.ritardo ? 'ritardo' : 'viaggio';
      var fatta = L.polyline([v.da, v.pos], { color: '#14181A', weight: 4, opacity: .85 }).addTo(mappa);
      var resto = L.polyline([v.pos, v.a], { color: v.ritardo ? '#C8102E' : '#007A4E', weight: 3, dashArray: '2 8' }).addTo(mappa);
      var m = L.marker(v.pos, { icon: segno(tipo, 'camion'), title: 'DDT ' + v.sigla, keyboard: true }).addTo(mappa);
      m.bindTooltip('DDT ' + v.sigla + ' · ' + v.veicolo);
      m.on('click', function () { scegli(m, function () { mostraViaggio(v); }); });
      strati[tipo].push(m, fatta, resto); segni.push(m); limiti.push(v.da, v.a);
    });
    dati.partner.forEach(function (p) {
      var m = L.marker(p.pos, { icon: segno('partner' + (p.ritardo ? ' ritardo' : ''), 'chiave'), title: p.nome, keyboard: true }).addTo(mappa);
      m.bindTooltip(p.nome + ' · ' + p.n);
      m.on('click', function () { scegli(m, function () { mostraPartner(p); }); });
      strati.partner.push(m); segni.push(m); limiti.push(p.pos);
    });
    if (limiti.length > 1) mappa.fitBounds(limiti, { padding: [40, 40], maxZoom: 14 });
    else if (limiti.length === 1) mappa.setView(limiti[0], 13);
    else mappa.setView([45.67, 12.24], 9);
    // il viaggio più importante si apre da solo
    var primo = dati.viaggi.filter(function (v) { return v.ritardo; })[0] || dati.viaggi[0];
    if (primo) { mostraViaggio(primo); setTimeout(function () { var s = segni[dati.viaggi.indexOf(primo)]; if (s && s.getElement()) s.getElement().classList.add('attivo'); }, 0); }
    else if (dati.partner[0]) mostraPartner(dati.partner[0]);
    pz.querySelectorAll('[data-pz-strato]').forEach(function (b) {
      b.addEventListener('click', function () {
        var scelto = b.dataset.pzStrato;
        pz.querySelectorAll('[data-pz-strato]').forEach(function (x) { x.classList.toggle('attivo', x === b); });
        Object.keys(strati).forEach(function (k) {
          var vedi = !scelto || k === scelto || k === 'sede';
          strati[k].forEach(function (s) { if (vedi) s.addTo(mappa); else s.remove(); });
        });
      });
    });
  }

  // ---------------------------------------------------------------- riepilogo da condividere (WhatsApp, email…)
  var condividi = pz.querySelector('[data-pz-condividi]'), testoC = pz.querySelector('[data-pz-testo-condividi]');
  if (condividi && testoC) {
    condividi.addEventListener('click', function () {
      var t = testoC.value;
      if (navigator.share) { navigator.share({ title: 'Riepilogo di giornata', text: t }).catch(function () {}); return; }
      (navigator.clipboard ? navigator.clipboard.writeText(t) : Promise.reject()).then(function () {
        avvisa('Riepilogo copiato: incollalo dove vuoi');
      }, function () { testoC.hidden = false; testoC.select(); });
    });
  }

  // ---------------------------------------------------------------- centro di comando: si aggiorna da solo
  var agg = pz.querySelector('[data-pz-aggiorna]');
  if (agg) {
    var secondi = parseInt(agg.dataset.pzAggiorna, 10) || 120, partito = Date.now();
    setInterval(function () {
      // solo se la pagina è in vista e nessuno sta scrivendo
      if (document.hidden || (document.activeElement && /INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName))) return;
      if (Date.now() - partito >= secondi * 1000) location.reload();
    }, 5000);
  }

  // ---------------------------------------------------------------- veicolo
  var mini = document.getElementById('pz-mini-mappa');
  if (mini && window.L) {
    var pos = [parseFloat(mini.dataset.lat), parseFloat(mini.dataset.lon)];
    var mm = L.map(mini, { zoomControl: false, attributionControl: false, dragging: false, scrollWheelZoom: false }).setView(pos, 18);
    if (window.GetvingoMappa) window.GetvingoMappa.sfondo(mm);
    L.marker(pos, { icon: L.divIcon({ className: 'pz-lf viaggio attivo', html: '<svg class="icona"><use href="#i-auto"/></svg>', iconSize: [30, 30], iconAnchor: [15, 15] }) }).addTo(mm);
  }
})();

// ---------------------------------------------------------------- Conta lo stock: lettura continua e liste aggiornate
(function () {
  var liste = document.querySelector('[data-inv-liste][data-url]');
  if (!liste) return;
  var stato = document.querySelector('[data-inv-stato]'), btn = document.querySelector('[data-inv-leggi]');
  function ricarica() {
    fetch(liste.dataset.url, { credentials: 'same-origin' }).then(function (r) { return r.ok ? r.text() : null; }).then(function (h) {
      if (h) { liste.innerHTML = h; }
    }).catch(function () {});
  }
  function aggiornaNumeri(j) {
    var anello = document.querySelector('.pz-inv-anello');
    if (anello && j.attesi) {
      anello.style.setProperty('--p', Math.round(100 * j.trovati / j.attesi));
      anello.querySelector('b').textContent = j.trovati;
      anello.classList.remove('pz-inv-lampo'); void anello.offsetWidth; anello.classList.add('pz-inv-lampo');
    }
  }
  // da iPhone (o da un altro telefono) i tocchi arrivano dal tocco normale: le liste si aggiornano da sole
  setInterval(function () { if (!document.hidden) ricarica(); }, 8000);
  document.addEventListener('visibilitychange', function () { if (!document.hidden) location.reload(); });
  if (!btn) return;
  var ultimo = {}, posizione = {};
  var conGps = function () {
    if (navigator.geolocation) navigator.geolocation.watchPosition(function (p) {
      posizione = { lat: p.coords.latitude, lon: p.coords.longitude, acc: Math.round(p.coords.accuracy) };
    }, function () {}, { enableHighAccuracy: true, maximumAge: 5000 });
  };
  var registra = function (link, serie) {
    var dati = new URLSearchParams({ link: link, serie: serie || '' });
    if (posizione.lat) { dati.set('lat', posizione.lat); dati.set('lon', posizione.lon); dati.set('acc', posizione.acc); }
    fetch(btn.dataset.url, { method: 'POST', headers: { 'X-CSRF': window.DOVIN_CSRF || '' }, body: dati, credentials: 'same-origin' })
      .then(function (r) { return r.json(); }).then(function (j) {
        if (!j.ok) { if (stato) stato.textContent = j.errore; if (navigator.vibrate) navigator.vibrate([60, 60, 60]); return; }
        if (navigator.vibrate) navigator.vibrate(j.atteso ? 40 : [40, 80, 40]);
        if (stato) stato.textContent = (j.atteso ? '✓ ' : '⚠ atteso altrove · ') + j.veicolo + ' …' + j.vin + ' · ' + j.trovati + ' di ' + j.attesi;
        aggiornaNumeri(j); ricarica();
      }).catch(function () { if (stato) stato.textContent = 'Lettura non salvata: controlla la rete.'; });
  };
  // 17/12/2026: con la Cornice VIN si inquadrano i QR, uno dopo l'altro, con la fotocamera sempre accesa
  if (btn.hasAttribute('data-inv-qr')) {
    var video = document.querySelector('[data-inv-video]'), stop = null;
    btn.addEventListener('click', function () {
      if (stop) { stop(); stop = null; video.hidden = true; btn.textContent = 'Inquadra i QR'; return; }
      conGps();
      video.hidden = false; btn.textContent = 'Spegni la fotocamera';
      if (stato) stato.textContent = 'Inquadra il QR di un adesivo dopo l’altro.';
      stop = window.getvingoScansionaQr(video, function (testo) {
        if (!window.getvingoQrCornice(testo)) { if (stato) stato.textContent = 'Questo QR non è di una Cornice VIN.'; return false; }
        if (ultimo[testo] && Date.now() - ultimo[testo] < 6000) return false;  // lo stesso QR ancora inquadrato
        ultimo[testo] = Date.now();
        registra(testo);
        return false;  // la fotocamera resta accesa per il prossimo
      }, function (msg) { if (stato) stato.textContent = msg; video.hidden = true; stop = null; btn.textContent = 'Inquadra i QR'; });
    });
    return;
  }
  if (!('NDEFReader' in window)) { btn.hidden = true; return; }
  conGps();
  btn.addEventListener('click', function () {
    var lettore = new NDEFReader();
    lettore.scan().then(function () {
      btn.disabled = true; btn.textContent = 'Lettura attiva: tocca gli adesivi';
      if (stato) stato.textContent = 'Appoggia il telefono su un adesivo dopo l’altro.';
      lettore.onreading = function (e) {
        var link = '';
        (e.message.records || []).forEach(function (r) {
          if (r.recordType === 'url' || r.recordType === 'absolute-url') { try { link = new TextDecoder().decode(r.data); } catch (x) {} }
        });
        var chiave = link || e.serialNumber;
        if (ultimo[chiave] && Date.now() - ultimo[chiave] < 4000) return;  // lo stesso adesivo letto due volte di fila
        ultimo[chiave] = Date.now();
        registra(link, e.serialNumber);
      };
    }).catch(function (err) { if (stato) stato.textContent = 'Lettura non avviata: ' + (err && err.message || err); });
  });
})();

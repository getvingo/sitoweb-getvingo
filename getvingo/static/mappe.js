// Sfondo realistico per tutte le mappe del portale (Leaflet).
// Con la chiave Google (GETVINGO_GOOGLE_MAPS_KEY sul server): satellite Google con strade e nomi
// (Map Tiles API). Senza chiave: satellite Esri con strade e nomi dei luoghi sovrapposti.
window.GetvingoMappa = (function () {
  var CHIAVE = window.GETVINGO_GMAPS || '';
  var ESRI = 'https://server.arcgisonline.com/ArcGIS/rest/services/';
  var HD = (window.devicePixelRatio || 1) > 1.2;
  // 22/12/2026, richiesta dell'utente ("aumenta la qualità della visualizzazione"): sfondo vettoriale OpenFreeMap
  // (dati OpenStreetMap, gratuito anche per uso commerciale, senza chiave) disegnato da MapLibre: strade e nomi
  // nitidi a ogni zoom e su schermi retina. Se il telefono non ha WebGL o il servizio non risponde: grigio Esri.
  var LIB = { css: 'https://unpkg.com/maplibre-gl@5.6.0/dist/maplibre-gl.css', js: 'https://unpkg.com/maplibre-gl@5.6.0/dist/maplibre-gl.js',
              ponte: 'https://unpkg.com/@maplibre/maplibre-gl-leaflet@0.1.3/leaflet-maplibre-gl.js' };
  var caricata = null;
  function script(src) {
    return new Promise(function (ok, ko) { var s = document.createElement('script'); s.src = src; s.onload = ok; s.onerror = ko; document.head.appendChild(s); });
  }
  function caricaVettoriale() {
    if (caricata) return caricata;
    var l = document.createElement('link'); l.rel = 'stylesheet'; l.href = LIB.css; document.head.appendChild(l);
    caricata = (window.maplibregl ? Promise.resolve() : script(LIB.js)).then(function () { return L.maplibreGL ? null : script(LIB.ponte); });
    return caricata;
  }
  function webgl() {
    try { var c = document.createElement('canvas'); return !!(c.getContext('webgl2') || c.getContext('webgl')); } catch (e) { return false; }
  }

  function sessioneGoogle() {
    // la sessione delle tessere dura circa due settimane: si riusa finché non scade
    try {
      var s = JSON.parse(localStorage.getItem('gv-gmaps') || 'null');
      if (s && s.chiave === CHIAVE && s.hd === HD && s.scade > Date.now() + 3600e3) return Promise.resolve(s.session);
    } catch (e) {}
    return fetch('https://tile.googleapis.com/v1/createSession?key=' + encodeURIComponent(CHIAVE), {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      // 22/12/2026: sugli schermi retina tessere a doppia risoluzione (nitide)
      body: JSON.stringify(Object.assign({ mapType: 'satellite', language: 'it-IT', region: 'IT', layerTypes: ['layerRoadmap'] },
                                         HD ? { scale: 'scaleFactor2x', highDpi: true } : {}))
    }).then(function (r) { if (!r.ok) throw new Error('sessione'); return r.json(); }).then(function (d) {
      try { localStorage.setItem('gv-gmaps', JSON.stringify({ chiave: CHIAVE, hd: HD, session: d.session, scade: Number(d.expiry) * 1000 })); } catch (e) {}
      return d.session;
    });
  }

  function esri(mappa, classe) {
    var opz = { maxZoom: 20, maxNativeZoom: L.Browser.retina ? 18 : 19, detectRetina: true, className: classe || '', zIndex: 2 };
    L.tileLayer(ESRI + 'World_Imagery/MapServer/tile/{z}/{y}/{x}', Object.assign({ attribution: 'Tiles © Esri' }, opz)).addTo(mappa);
    // strade e nomi sopra il satellite: si riconosce dove si è
    L.tileLayer(ESRI + 'Reference/World_Transportation/MapServer/tile/{z}/{y}/{x}', opz).addTo(mappa);
    L.tileLayer(ESRI + 'Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}', opz).addTo(mappa);
  }

  // 16/12/2026, richiesta dell'utente: il fumetto dell'auto sulla mappa come una piccola carta
  // 24/12/2026, richiesta dell'utente ("troppo accavallata e confusionaria"): nome e allestimento in testa, condizione
  // e stato su una riga, poi i dati in una griglia a due colonne con l'etichetta sopra il valore
  function schedaAuto(a, colore) {
    function el(tag, cls, testo) { var e = document.createElement(tag); if (cls) e.className = cls; if (testo) e.textContent = testo; return e; }
    var d = el('div', 'mappa-auto');
    var testa = el('div', 'mappa-auto-testa');
    if (a.logo) { var img = el('img', 'mappa-auto-logo'); img.src = a.logo; img.alt = ''; testa.appendChild(img); }
    var nome = el('div', 'mappa-auto-nome'); nome.appendChild(el('b', '', a.titolo));
    if (a.versione) nome.appendChild(el('small', '', a.versione));
    testa.appendChild(nome); d.appendChild(testa);
    var stato = el('div', 'mappa-auto-stato');
    if (a.cond) stato.appendChild(el('span', 'mappa-auto-cond ' + (a.cond_tipo || ''), a.cond));
    var p = el('span', 'mappa-auto-pillola', a.stato); p.style.setProperty('--c', colore || '#00A86B'); stato.appendChild(p);
    if (a.luogo) stato.appendChild(el('span', 'mappa-auto-luogo', a.luogo));
    d.appendChild(stato);
    var voci = [['Telaio', '…' + a.vin8, 'mono'], ['Targa', a.targa || 'Senza targa', a.targa ? '' : 'tenue']];
    if (a.alim !== undefined) {
      voci.push(['Alimentazione', a.alim || '—', a.alim ? '' : 'tenue']);
      voci.push(['Immatricolazione', a.immatricolato || 'non immatricolato', a.immatricolato ? 'mono' : 'tenue']);
      if (a.colore) voci.push(['Colore', a.colore, '']);
      if (a.km) voci.push(['Km', a.km, '']);
      if (a.adesivo) voci.push(['Adesivo', a.adesivo, 'mono']);
    }
    var dl = el('dl', 'mappa-auto-dati');
    voci.forEach(function (v) {
      var c = el('div'); c.appendChild(el('dt', '', v[0])); c.appendChild(el('dd', v[2], v[1])); dl.appendChild(c);
    });
    d.appendChild(dl);
    if (a.nota) d.appendChild(el('p', 'mappa-auto-nota', a.nota));
    var az = el('div', 'mappa-auto-azioni');
    var apri = el('a', 'btn piccolo primario', 'Apri'); apri.href = a.url; az.appendChild(apri);
    if (a.trova) { var t = el('a', 'btn piccolo', 'Trova l’auto'); t.href = a.trova; az.appendChild(t); }
    d.appendChild(az);
    return d;
  }

  // 18/12/2026, design definitivo v2 (stile "tracciamento"): mappe a toni chiari e desaturati (Esri Light/Dark Gray,
  // col tema del portale); da "vicino" in su si aggiunge il satellite schiarito (classe mappa-sat in ios.css), così in
  // piazzale si riconoscono ancora le file delle auto
  function grigioEsri(mappa, scuro) {
    var G = ESRI + 'Canvas/World_' + (scuro ? 'Dark' : 'Light') + '_Gray_';
    var opz = { maxZoom: 20, maxNativeZoom: 16, detectRetina: true, zIndex: 0 };
    L.tileLayer(G + 'Base/MapServer/tile/{z}/{y}/{x}', Object.assign({ attribution: 'Tiles © Esri' }, opz)).addTo(mappa);
    L.tileLayer(G + 'Reference/MapServer/tile/{z}/{y}/{x}', opz).addTo(mappa);
  }
  function sfondoChiaro(mappa, vicino) {
    var scuro = document.documentElement.getAttribute('data-tema') === 'scuro';
    grigioEsri(mappa, scuro);  // sempre sotto: se il vettoriale non si disegna la mappa non resta vuota
    // nel tema scuro lo stile vettoriale "dark" di OpenFreeMap restava nero (provato il 22/12/2026): lì il grigio Esri
    if (!scuro && window.L && webgl()) {
      caricaVettoriale().then(function () {
        L.maplibreGL({ style: 'https://tiles.openfreemap.org/styles/positron', interactive: false,
                       attribution: '© <a href="https://openfreemap.org" target="_blank">OpenFreeMap</a> © <a href="https://www.openstreetmap.org/copyright" target="_blank">OpenStreetMap</a>' })
          .addTo(mappa);
        mappa.getContainer().classList.add('mappa-vettoriale');
      }).catch(function () {});
    }
    var sat = L.layerGroup();
    esri(sat, 'mappa-sat');
    mappa.getContainer().classList.add('mappa-chiara');
    function aggiorna() {
      var z = mappa.getZoom();
      if (z >= (vicino || 17)) { if (!mappa.hasLayer(sat)) sat.addTo(mappa); }
      else if (mappa.hasLayer(sat)) mappa.removeLayer(sat);
    }
    mappa.on('zoomend', aggiorna);
    mappa.whenReady(aggiorna);
  }

  // 22/12/2026: segnaposto di un luogo con il numero dei veicoli e il nome accanto (sede in verde, partner in senape)
  function iconaLuogo(p) {
    var d = document.createElement('div');
    d.className = 'marker-luogo' + (p.esterna ? ' partner' : '') + (p.n ? '' : ' senza-veicoli');
    var b = document.createElement('b'); b.textContent = p.n; d.appendChild(b);
    if (p.nome) { var s = document.createElement('span'); s.textContent = p.nome; d.appendChild(s); }
    return L.divIcon({ className: 'marker-luogo-ancora', html: d.outerHTML, iconSize: null, iconAnchor: [0, 0] });
  }

  return {
    iconaLuogo: iconaLuogo,
    schedaAuto: schedaAuto,
    sfondoChiaro: sfondoChiaro,
    google: !!CHIAVE,
    chiave: CHIAVE,
    sfondo: function (mappa) {
      if (!CHIAVE) return esri(mappa);
      sessioneGoogle().then(function (s) {
        L.tileLayer('https://tile.googleapis.com/v1/2dtiles/{z}/{x}/{y}?session=' + s + '&key=' + encodeURIComponent(CHIAVE),
                    { maxZoom: 21, maxNativeZoom: 21, attribution: 'Immagini e dati © Google' }).addTo(mappa);
      }).catch(function () { esri(mappa); });  // chiave non valida o servizio non attivo: sfondo Esri
    }
  };
})();

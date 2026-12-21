// Sfondo realistico per tutte le mappe del portale (Leaflet).
// Con la chiave Google (GETVINGO_GOOGLE_MAPS_KEY sul server): satellite Google con strade e nomi
// (Map Tiles API). Senza chiave: satellite Esri con strade e nomi dei luoghi sovrapposti.
window.GetvingoMappa = (function () {
  var CHIAVE = window.GETVINGO_GMAPS || '';
  var ESRI = 'https://server.arcgisonline.com/ArcGIS/rest/services/';

  function sessioneGoogle() {
    // la sessione delle tessere dura circa due settimane: si riusa finché non scade
    try {
      var s = JSON.parse(localStorage.getItem('gv-gmaps') || 'null');
      if (s && s.chiave === CHIAVE && s.scade > Date.now() + 3600e3) return Promise.resolve(s.session);
    } catch (e) {}
    return fetch('https://tile.googleapis.com/v1/createSession?key=' + encodeURIComponent(CHIAVE), {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mapType: 'satellite', language: 'it-IT', region: 'IT', layerTypes: ['layerRoadmap'] })
    }).then(function (r) { if (!r.ok) throw new Error('sessione'); return r.json(); }).then(function (d) {
      try { localStorage.setItem('gv-gmaps', JSON.stringify({ chiave: CHIAVE, session: d.session, scade: Number(d.expiry) * 1000 })); } catch (e) {}
      return d.session;
    });
  }

  function esri(mappa, classe) {
    var opz = { maxZoom: 20, maxNativeZoom: L.Browser.retina ? 18 : 19, detectRetina: true, className: classe || '' };
    L.tileLayer(ESRI + 'World_Imagery/MapServer/tile/{z}/{y}/{x}', Object.assign({ attribution: 'Tiles © Esri' }, opz)).addTo(mappa);
    // strade e nomi sopra il satellite: si riconosce dove si è
    L.tileLayer(ESRI + 'Reference/World_Transportation/MapServer/tile/{z}/{y}/{x}', opz).addTo(mappa);
    L.tileLayer(ESRI + 'Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}', opz).addTo(mappa);
  }

  // 16/12/2026, richiesta dell'utente: il fumetto dell'auto sulla mappa come una piccola carta
  function schedaAuto(a, colore) {
    function el(tag, cls, testo) { var e = document.createElement(tag); if (cls) e.className = cls; if (testo) e.textContent = testo; return e; }
    var d = el('div', 'mappa-auto');
    var testa = el('div', 'mappa-auto-testa');
    if (a.logo) { var img = el('img', 'mappa-auto-logo'); img.src = a.logo; img.alt = ''; testa.appendChild(img); }
    var nome = el('div', 'mappa-auto-nome'); nome.appendChild(el('b', '', a.titolo));
    var dati = el('small', '', [a.cond, a.targa, '…' + a.vin8].filter(Boolean).join(' · ')); nome.appendChild(dati);
    testa.appendChild(nome); d.appendChild(testa);
    var stato = el('div', 'mappa-auto-stato');
    var p = el('span', 'mappa-auto-pillola', a.stato); p.style.setProperty('--c', colore || '#00A86B'); stato.appendChild(p);
    if (a.luogo) stato.appendChild(el('span', '', a.luogo));
    d.appendChild(stato);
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
  function sfondoChiaro(mappa, vicino) {
    var scuro = document.documentElement.getAttribute('data-tema') === 'scuro';
    var G = ESRI + 'Canvas/World_' + (scuro ? 'Dark' : 'Light') + '_Gray_';
    L.tileLayer(G + 'Base/MapServer/tile/{z}/{y}/{x}', { maxZoom: 20, maxNativeZoom: 16, attribution: 'Tiles © Esri' }).addTo(mappa);
    L.tileLayer(G + 'Reference/MapServer/tile/{z}/{y}/{x}', { maxZoom: 20, maxNativeZoom: 16 }).addTo(mappa);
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

  return {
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

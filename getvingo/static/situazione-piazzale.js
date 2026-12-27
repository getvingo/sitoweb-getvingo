// Situazione di un piazzale (26/12/2026): mappa dei mezzi e giorni di ingressi e uscite
(function () {
  // ingressi e uscite: chiusi all'apertura, il pulsante mostra il grafico e i giorni (aperti se si è scelto un periodo)
  var apriMov = document.querySelector('[data-pz-apri]'), aperto = document.getElementById('pz-aperto');
  if (apriMov && aperto) {
    var segna = function () { apriMov.setAttribute('aria-expanded', String(!aperto.hidden)); apriMov.textContent = aperto.hidden ? 'Vedi giorno per giorno' : 'Chiudi il dettaglio'; };
    apriMov.addEventListener('click', function () { aperto.hidden = !aperto.hidden; segna(); });
    if (/^#g\d{4}-/.test(location.hash)) aperto.hidden = false;
    segna();
  }
  // toccando una colonna del grafico si apre il giorno con i suoi DDT
  document.querySelectorAll('[data-pz-giorno]').forEach(function (a) {
    a.addEventListener('click', function () {
      var d = document.getElementById(a.getAttribute('href').slice(1)); if (d) d.open = true;
    });
  });
  var el = document.getElementById('mappa-piazzale');
  if (!el || !window.L || !window.PZ) return;
  var auto = PZ.auto, mappa = L.map(el, { zoomControl: false, maxZoom: 20 });
  mappa.attributionControl.setPosition('bottomleft');  // a destra ci sono i pulsanti
  if (window.bloccaMappa) bloccaMappa(mappa);
  GetvingoMappa.sfondoChiaro(mappa, 16);  // satellite: si riconoscono le file del piazzale
  function colore(fase) {
    var x = document.createElement('i'); x.className = fase; document.body.appendChild(x);
    var c = getComputedStyle(x).getPropertyValue('--fase').trim() || '#00A86B'; x.remove(); return c;
  }
  var scheda = document.getElementById('pz-scheda'), corpo = scheda.querySelector('[data-pz-corpo]'), punti = {};
  function chiudi() { if (scheda.hidden) return false; scheda.hidden = true; return true; }
  function apri(gruppo) {
    corpo.replaceChildren.apply(corpo, gruppo.map(function (a) { return GetvingoMappa.schedaAuto(a, colore(a.fase)); }));
    scheda.querySelector('.trk-scheda-testa b').textContent = gruppo.length > 1 ? gruppo.length + ' veicoli in questo punto' : 'Veicolo scelto';
    scheda.hidden = false;
  }
  // i mezzi nello stesso punto (circa un metro) si coprirebbero: un solo pallino con quanti sono
  auto.forEach(function (a) { var k = a.lat.toFixed(5) + ',' + a.lon.toFixed(5); (punti[k] = punti[k] || []).push(a); });
  Object.keys(punti).forEach(function (k) {
    var gruppo = punti[k], a = gruppo[0], piu = gruppo.length > 1;
    var uguali = gruppo.every(function (x) { return x.fase === a.fase; });
    var p = L.circleMarker([a.lat, a.lon], { radius: piu ? 13 : 9, color: '#fff', weight: 2, fillColor: uguali ? colore(a.fase) : '#1C1C1E', fillOpacity: 1, className: 'punto-auto' })
      .on('click', function () { apri(gruppo); }).addTo(mappa);
    if (piu) p.bindTooltip(String(gruppo.length), { permanent: true, direction: 'center', className: 'pz-quanti' });
    else p.bindTooltip(a.titolo + ' · …' + a.vin8, { direction: 'top', offset: [0, -8], className: 'etichetta-mappa' });
  });
  function centra() {
    if (auto.length) mappa.fitBounds(L.latLngBounds(auto.map(function (a) { return [a.lat, a.lon]; })).pad(0.2), { maxZoom: 19 });
    else mappa.setView(PZ.centro, 18);
  }
  centra();
  document.querySelectorAll('[data-pz-zoom]').forEach(function (b) {
    b.addEventListener('click', function () {
      if (b.dataset.pzZoom === 'piu') mappa.zoomIn(); else if (b.dataset.pzZoom === 'meno') mappa.zoomOut(); else centra();
    });
  });
  scheda.querySelector('[data-pz-chiudi]').addEventListener('click', chiudi);
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && chiudi()) e.stopPropagation(); });
})();

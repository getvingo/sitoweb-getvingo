// Console Getvingo (02/12/2026): mappe della rete di un dealer e di tutti i dealer.
// 03/12/2026: nelle mappe della rete solo sede legale (punto più grande) e sedi secondarie, coi veicoli dei loro piazzali.
// <div data-mappa-console data-punti='[{lat, lon, nome, dove, tipo: sede|partner|altro, colore?, dealer?, auto, condiviso, url?}]'>
(function () {
  if (!window.L) return;
  document.querySelectorAll('[data-mappa-console]').forEach(function (box) {
    var punti = [];
    try { punti = JSON.parse(box.getAttribute('data-punti') || '[]'); } catch (e) { return; }
    var mappa = L.map(box, { scrollWheelZoom: false, zoomControl: true });
    if (window.GetvingoMappa) window.GetvingoMappa.sfondo(mappa);
    var limiti = [];
    punti.forEach(function (p) {
      if (p.lat == null || p.lon == null) return;
      var colore = p.colore || (p.tipo === 'sede' ? '#007A4E' : p.tipo === 'partner' ? '#E8830C' : '#64748B');
      var raggio = p.tipo === 'sede' ? (p.legale ? 11 : 9) : (p.condiviso ? 11 : 7);
      var m = L.circleMarker([p.lat, p.lon], {
        radius: raggio, color: '#fff', weight: p.condiviso ? 3 : 2, fillColor: colore, fillOpacity: .95
      }).addTo(mappa);
      var testo = '<b>' + p.nome.replace(/</g, '&lt;') + '</b><br>' + (p.dove || '').replace(/</g, '&lt;') +
        (p.dealer ? '<br><small>' + p.dealer.replace(/</g, '&lt;') + '</small>' : '') +
        '<br><small>' + (p.tipo === 'sede' ? (p.legale ? 'Sede legale' : 'Sede secondaria') + (p.piazzali ? ' · ' + p.piazzali + (p.piazzali > 1 ? ' piazzali' : ' piazzale') : '') : p.tipo === 'partner' ? (p.condiviso ? 'Partner di più dealer' : 'Partner') : 'Altro luogo') +
        (p.auto ? ' · ' + p.auto + ' veicoli' : '') + '</small>' +
        (p.url ? '<br><a href="' + p.url + '">Apri il dealer</a>' : '');
      m.bindPopup(testo);
      limiti.push([p.lat, p.lon]);
    });
    if (limiti.length) mappa.fitBounds(limiti, { padding: [36, 36], maxZoom: 13 });
    else mappa.setView([45.67, 12.24], 8);
    // la mappa si sblocca al primo clic (come le altre del portale): lo scorrimento della pagina resta libero
    mappa.on('click', function () { mappa.scrollWheelZoom.enable(); });
  });
})();

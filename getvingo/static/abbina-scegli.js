// Etichetta QR libera (28/12/2026, solo Beta): scegli il veicolo già in Getvingo invece di leggere il telaio.
// La scelta scrive il telaio nel modulo: da lì vale lo stesso percorso della foto (nuova-auto.js, "già in Getvingo").
(function () {
  var box = document.querySelector('[data-scegli-veicolo]');
  if (!box) return;
  var campo = box.querySelector('input'), lista = box.querySelector('[data-scegli-lista]'), vin = document.getElementById('vin');
  var attesa, giro = 0;
  function nodo(tag, classe, testo) { var x = document.createElement(tag); if (classe) x.className = classe; if (testo) x.textContent = testo; return x; }
  function voce(v) {
    var b = nodo('button', 'scelta-destinazione'); b.type = 'button';
    var logo = nodo('span', 'tondo-piccolo');
    if (v.logo) { var img = nodo('img'); img.src = v.logo; img.alt = ''; logo.appendChild(img); } else logo.textContent = (v.marca || '?').slice(0, 2);
    var t = nodo('span'); t.appendChild(nodo('b', '', v.nome));
    t.appendChild(nodo('small', '', ['…' + v.vin.slice(-8), v.targa, v.colore].filter(Boolean).join(' · ')));
    t.appendChild(nodo('small', '', v.dove));
    b.appendChild(logo); b.appendChild(t);
    b.addEventListener('click', function () { vin.value = v.vin; vin.dispatchEvent(new Event('input', { bubbles: true })); });
    return b;
  }
  function gruppo(titolo, voci, totale) {
    if (!voci.length) return;
    var t = nodo('div', 'na-sez-t'); t.appendChild(nodo('span', '', titolo + ' · ' + totale));
    if (totale > voci.length) t.appendChild(nodo('small', '', 'scrivi per trovare gli altri'));
    lista.appendChild(t);
    voci.forEach(function (v) { lista.appendChild(voce(v)); });
  }
  function cerca() {
    var mio = ++giro;
    fetch(box.dataset.scegliVeicolo + '?q=' + encodeURIComponent(campo.value.trim())).then(function (r) {
      if (!r.ok) throw new Error(r.status);
      return r.json();
    }).then(function (d) {
      if (mio !== giro) return;
      lista.innerHTML = '';
      gruppo('In arrivo', d.arrivo, d.arrivo_totale);
      gruppo('In stock senza etichetta', d.stock, d.stock_totale);
      if (!lista.children.length) lista.appendChild(nodo('p', 'tenue', campo.value.trim() ? 'Nessun veicolo trovato: inquadra il telaio per caricarlo.' : 'Nessun veicolo aspetta un\'etichetta.'));
    }).catch(function () {
      if (mio !== giro) return;
      lista.innerHTML = ''; lista.appendChild(nodo('p', 'tenue', 'Elenco non disponibile: inquadra il telaio.'));
    });
  }
  campo.addEventListener('input', function () { clearTimeout(attesa); attesa = setTimeout(cerca, 250); });
  campo.addEventListener('keydown', function (e) { if (e.key === 'Enter') { e.preventDefault(); cerca(); } });
  cerca();
})();

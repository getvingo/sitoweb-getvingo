// Indirizzo (macro campi_indirizzo). 13/12/2026 sera, richiesta dell'utente: rifatto da capo, "quello di prima non
// funziona". Ricerca in due passi con i suggerimenti mentre si scrive: 1 il comune, 2 via e civico (o il nome del
// luogo) cercati solo dentro quel comune (Photon/OpenStreetMap, fatto apposta per i suggerimenti; Google Places per
// la via se c'è la chiave). In una riga sola "Via Roma 12 Treviso" dava vie di altri comuni della provincia di
// Treviso. Scelto un suggerimento si compilano via, civico, CAP,
// comune, provincia, stato e il punto; poi la scheda dell'indirizzo con la mappa per spostare il segnaposto sul punto
// esatto. "Scrivi a mano" / "Correggi a mano" aprono i campi: scritti a mano, l'indirizzo si verifica sulla mappa
// (OpenStreetMap). Senza punto sulla mappa il modulo non parte (e il server rifiuta).
(function () {
  var blocchi = document.querySelectorAll('[data-indirizzo]');
  if (!blocchi.length) return;
  var NOMINATIM = 'https://nominatim.openstreetmap.org/';
  var PHOTON = 'https://photon.komoot.io/';
  var CENTRO = [45.67, 12.24];  // senza altri riferimenti i suggerimenti partono dal Veneto
  var leaflet = null;
  function caricaLeaflet() {
    if (leaflet) return leaflet;
    leaflet = new Promise(function (ok) {
      if (window.L) return ok();
      var css = document.createElement('link'); css.rel = 'stylesheet';
      css.href = 'https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/leaflet.css'; document.head.appendChild(css);
      var js = document.createElement('script'); js.src = 'https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/leaflet.js';
      js.onload = ok; document.head.appendChild(js);
    });
    return leaflet;
  }
  var google = window.GetvingoMappa && GetvingoMappa.google;

  // ---- testo: via e civico
  // "Via Roma, n. 12/a" → strada "Via Roma", civico "12/A" (anche 12 bis, snc). Il numero deve stare in fondo:
  // "Via 4 Novembre" non ha civico.
  function separa(via) {
    var v = (via || '').replace(/\s+/g, ' ').trim();
    if (/[\s,]s\.?\s?n\.?\s?c\.?$/i.test(v)) return { strada: v.replace(/[\s,]+s\.?\s?n\.?\s?c\.?$/i, ''), civico: 'snc' };
    var m = v.match(/^(.*?\D)[\s,]+(?:n(?:r|um(?:ero)?)?\s?[.°º]?\s*)?(\d+)\s*(?:\/?\s*([a-z])|\s+(bis|ter|quater))?$/i);
    if (!m) return { strada: v, civico: '' };
    return { strada: m[1].replace(/[\s,]+$/, ''), civico: m[2] + (m[3] ? '/' + m[3].toUpperCase() : m[4] ? ' ' + m[4].toLowerCase() : '') };
  }
  function numero(civ) { return ((civ || '').split(/[;,]/)[0].match(/\d+/) || [''])[0]; }
  function semplice(t) { return (t || '').toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g, '').replace(/\(.*?\)/g, '').replace(/[^a-z0-9]/g, ''); }
  // civico scritto nella ricerca ma assente nel risultato: il numero che non fa parte del nome della via
  function civicoDallaRicerca(q, strada) {
    var nella = (strada || '').match(/\d+/g) || [];
    var m = (q || '').match(/\b(\d+)\s*(?:\/?\s*([a-z])\b|\s+(bis|ter)\b)?/gi) || [];
    for (var i = 0; i < m.length; i++) {
      var n = numero(m[i]);
      if (n && nella.indexOf(n) < 0 && !/^\d{5}$/.test(m[i].trim())) return separa('x ' + m[i].trim()).civico || n;
    }
    return '';
  }
  function provinciaOsm(a) { return (a['ISO3166-2-lvl6'] || '').replace(/^IT-/, ''); }
  function comuneOsm(a) { return a.municipality || a.city || a.town || a.village || ''; }
  function italia(stato) { return !stato || /^(italia|italy|it)$/i.test(stato); }

  // ---- fornitori dei suggerimenti: ognuno restituisce [{titolo, sotto, prendi() → Promise(dati)}]
  // dati = {via, civico, comune, cap, provincia, stato, lat, lon, nome}
  function reverseOsm(la, lo) {
    return fetch(NOMINATIM + 'reverse?format=jsonv2&addressdetails=1&zoom=18&accept-language=it&lat=' + la + '&lon=' + lo)
      .then(function (r) { return r.json(); }).then(function (d) { return (d && d.address) || {}; });
  }
  function comuneDi(p) { return p.city || p.town || p.village || p.locality || p.district || ''; }
  // passo 1: i comuni (in Italia prima, poi gli altri), con il loro riquadro per cercare la via solo lì dentro
  function suggerimentiComuni(q, rif) {
    var par = new URLSearchParams({ q: q, limit: 10, layer: 'city', lat: rif[0], lon: rif[1] });
    return fetch(PHOTON + 'api/?' + par).then(function (r) { return r.json(); }).then(function (d) {
      var visti = {}, ris = [];
      (d.features || []).forEach(function (f) {
        var p = f.properties || {}, c = f.geometry && f.geometry.coordinates;
        if (!p.name || !c || p.osm_value === 'hamlet') return;
        var chiave = semplice(p.name + (p.county || '') + (p.country || ''));
        if (visti[chiave]) return;
        visti[chiave] = 1;
        ris.push({ titolo: p.name, sotto: [p.county && semplice(p.county) !== semplice(p.name) ? 'provincia di ' + p.county : '',
                                          p.state, p.country && !italia(p.country) ? p.country : ''].filter(Boolean).join(' · '),
                   italia: p.countrycode === 'IT', dati: { nome: p.name, stato: p.country || 'Italia', centro: [c[1], c[0]],
                   riquadro: p.extent || null } });
      });
      // all'estero solo i nomi che iniziano davvero con quello scritto (niente "Sulewana" per "susegana")
      ris = ris.filter(function (r) { return r.italia || semplice(r.titolo).indexOf(semplice(q)) === 0; });
      ris.sort(function (a, b) { return (b.italia ? 1 : 0) - (a.italia ? 1 : 0); });
      return ris.slice(0, 8).map(function (r) { r.prendi = function () { return Promise.resolve(r.dati); }; return r; });
    });
  }
  // passo 2: via e civico (o un luogo) nel comune scelto: dentro il suo riquadro e solo se è proprio di quel comune
  function suggerimentiPhoton(q, rif, comune) {
    var par = new URLSearchParams({ q: q, limit: 15 });
    if (comune && comune.riquadro) par.set('bbox', [comune.riquadro[0], comune.riquadro[3], comune.riquadro[2], comune.riquadro[1]].join(','));
    else { par.set('lat', rif[0]); par.set('lon', rif[1]); par.set('zoom', 13); par.set('location_bias_scale', 0.1); }
    return fetch(PHOTON + 'api/?' + par).then(function (r) { return r.json(); }).then(function (d) {
      var visti = {};
      return (d.features || []).map(function (f) {
        var p = f.properties || {}, c = f.geometry && f.geometry.coordinates;
        var strada = p.street || (p.osm_key === 'highway' ? p.name : '');
        if (!strada || !c) return null;
        // nel riquadro del comune entrano pezzi dei comuni vicini e le frazioni (che OpenStreetMap scrive come città):
        // si tengono tutti, prima quelli che dicono il nome del comune; il comune vero lo dà poi il punto scelto
        var delComune = !comune || !comune.nome || [p.city, p.town, p.village, p.locality, p.district]
          .some(function (x) { return x && semplice(x) === semplice(comune.nome); });
        if (comune && comune.nome && !comune.riquadro && !delComune) return null;
        var poi = p.name && p.osm_key !== 'highway' && p.osm_key !== 'place' && p.osm_key !== 'building'
          && semplice(p.name).indexOf(semplice(strada)) !== 0;
        var nomeComune = delComune && comune && comune.nome ? comune.nome : comuneDi(p);
        var civico = p.housenumber ? (separa('x ' + p.housenumber.split(/[;,]/)[0]).civico || p.housenumber) : '';
        var scritto = civico || civicoDallaRicerca(q, strada);  // il civico scritto, se OpenStreetMap non ce l'ha
        var titolo = poi ? p.name : (strada + (scritto ? ' ' + scritto : ''));
        var frazione = p.district && semplice(p.district) !== semplice(nomeComune) ? p.district : '';
        var sotto = [poi ? strada + (civico ? ' ' + civico : '') : '', [p.postcode, frazione ? frazione + ' (' + nomeComune + ')' : nomeComune].filter(Boolean).join(' ')]
          .filter(Boolean).join(' · ');
        var chiave = semplice(titolo + sotto);
        if (visti[chiave]) return null;
        visti[chiave] = 1;
        return { titolo: titolo, sotto: sotto, primo: delComune, prendi: function () {
          var dati = { via: strada, civico: civico || civicoDallaRicerca(q, strada), comune: nomeComune, cap: p.postcode || '',
                       provincia: '', stato: p.country || (comune && comune.stato) || 'Italia', lat: c[1], lon: c[0],
                       nome: poi ? p.name : '', civico_trovato: !!civico };
          // la sigla della provincia (e il CAP se manca) li dà OpenStreetMap dal punto
          return reverseOsm(c[1], c[0]).then(function (a) {
            dati.provincia = provinciaOsm(a);
            if (!dati.cap) dati.cap = a.postcode || '';
            dati.comune = comuneOsm(a) || dati.comune;  // il comune vero del punto (non la frazione)
            return dati;
          }).catch(function () { return dati; });
        } };
      }).filter(Boolean).sort(function (a, b) { return (b.primo ? 1 : 0) - (a.primo ? 1 : 0); }).slice(0, 8);
    });
  }
  var sessioneG = null;

  // ---- 22/12/2026, richiesta dell'utente ("le posizioni degli indirizzi non sono mai precise"):
  // quando la via c'è ma il civico no, il punto finiva a metà della via (anche centinaia di metri lontano).
  // Ora si cerca il punto del civico: 1) Google (con la chiave), 2) il civico esatto su OpenStreetMap,
  // 3) stima fra i civici vicini dello stesso lato della via (pari/dispari), 4) il civico vicino più prossimo.
  function stessaVia(a, b) { return semplice(a) && semplice(a) === semplice(b); }
  function distanza(a, b) {
    var R = 6371000, r = Math.PI / 180, dLa = (b[0] - a[0]) * r, dLo = (b[1] - a[1]) * r;
    var h = Math.sin(dLa / 2) * Math.sin(dLa / 2) + Math.cos(a[0] * r) * Math.cos(b[0] * r) * Math.sin(dLo / 2) * Math.sin(dLo / 2);
    return 2 * R * Math.asin(Math.sqrt(h));
  }
  function civicoGoogle(via, civ, comune, rif) {
    if (!google) return Promise.resolve(null);
    return fetch('https://places.googleapis.com/v1/places:searchText', {
      method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Goog-Api-Key': GetvingoMappa.chiave,
                                 'X-Goog-FieldMask': 'places.location,places.addressComponents' },
      body: JSON.stringify({ textQuery: via + ' ' + civ + ', ' + comune, languageCode: 'it', regionCode: 'IT', pageSize: 3,
        locationBias: { circle: { center: { latitude: rif[0], longitude: rif[1] }, radius: 5000 } } })
    }).then(function (r) { return r.json(); }).then(function (d) {
      var giusto = (d.places || []).filter(function (p) {
        var t = {}; (p.addressComponents || []).forEach(function (x) { (x.types || []).forEach(function (ty) { t[ty] = x.longText; }); });
        return numero(t.street_number) === numero(civ) && stessaVia(t.route, via);
      })[0];
      return giusto ? { lat: giusto.location.latitude, lon: giusto.location.longitude, modo: 'esatto' } : null;
    }).catch(function () { return null; });
  }
  // un civico preciso su OpenStreetMap (Photon), solo sulla stessa via e entro 3 km dal punto della via
  function civicoOsm(via, n, rif) {
    var par = new URLSearchParams({ q: via + ' ' + n, limit: 10, lat: rif[0], lon: rif[1], zoom: 15, location_bias_scale: 0.05 });
    return fetch(PHOTON + 'api/?' + par).then(function (r) { return r.json(); }).then(function (d) {
      var f = (d.features || []).filter(function (f) {
        var p = f.properties || {}, c = f.geometry && f.geometry.coordinates;
        return c && numero(p.housenumber) === String(n) && stessaVia(p.street, via) && distanza(rif, [c[1], c[0]]) < 3000;
      })[0];
      return f ? { n: Number(n), lat: f.geometry.coordinates[1], lon: f.geometry.coordinates[0] } : null;
    }).catch(function () { return null; });
  }
  function trovaCivico(via, civ, comune, rif) {
    var num = Number(numero(civ));
    if (!via || !num || !rif) return Promise.resolve(null);
    return civicoGoogle(via, civ, comune, rif).then(function (g) {
      if (g) return g;
      return civicoOsm(via, num, rif).then(function (es) {
        if (es) return { lat: es.lat, lon: es.lon, modo: 'esatto' };
        var vicini = [];
        for (var k = 2; k <= 10; k += 2) { if (num - k > 0) vicini.push(num - k); vicini.push(num + k); }
        return Promise.all(vicini.map(function (n) { return civicoOsm(via, n, rif); })).then(function (tr) {
          tr = tr.filter(Boolean);
          if (!tr.length) return null;
          var sotto = tr.filter(function (t) { return t.n < num; }).sort(function (a, b) { return b.n - a.n; })[0];
          var sopra = tr.filter(function (t) { return t.n > num; }).sort(function (a, b) { return a.n - b.n; })[0];
          if (sotto && sopra && distanza([sotto.lat, sotto.lon], [sopra.lat, sopra.lon]) < 600) {
            var f = (num - sotto.n) / (sopra.n - sotto.n);
            return { lat: sotto.lat + (sopra.lat - sotto.lat) * f, lon: sotto.lon + (sopra.lon - sotto.lon) * f, modo: 'stimato',
                     tra: [sotto.n, sopra.n] };
          }
          var piu = tr.sort(function (a, b) { return Math.abs(a.n - num) - Math.abs(b.n - num); })[0];
          return { lat: piu.lat, lon: piu.lon, modo: 'vicino', vicino: piu.n };
        });
      });
    });
  }
  function suggerimentiGoogle(q, rif, comune) {
    sessioneG = sessioneG || (Date.now().toString(36) + Math.random().toString(36).slice(2));
    if (comune && comune.nome) q = q + ', ' + comune.nome;
    return fetch('https://places.googleapis.com/v1/places:autocomplete', {
      method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Goog-Api-Key': GetvingoMappa.chiave },
      body: JSON.stringify({ input: q, languageCode: 'it', regionCode: 'IT', sessionToken: sessioneG,
        locationBias: { circle: { center: { latitude: rif[0], longitude: rif[1] }, radius: 50000 } } })
    }).then(function (r) { return r.json(); }).then(function (d) {
      return (d.suggestions || []).map(function (s) {
        var pp = s.placePrediction; if (!pp) return null;
        var sf = pp.structuredFormat || {};
        return { titolo: (sf.mainText && sf.mainText.text) || pp.text.text, sotto: (sf.secondaryText && sf.secondaryText.text) || '',
          prendi: function () {
            var token = sessioneG; sessioneG = null;
            return fetch('https://places.googleapis.com/v1/places/' + pp.placeId + '?languageCode=it&sessionToken=' + token, {
              headers: { 'X-Goog-Api-Key': GetvingoMappa.chiave,
                         'X-Goog-FieldMask': 'displayName,addressComponents,location,types' }
            }).then(function (r) { return r.json(); }).then(function (p) {
              var t = {}, breve = {};
              (p.addressComponents || []).forEach(function (x) { (x.types || []).forEach(function (ty) { t[ty] = x.longText; breve[ty] = x.shortText; }); });
              var tipi = p.types || [], indirizzo = tipi.indexOf('street_address') >= 0 || tipi.indexOf('route') >= 0 || tipi.indexOf('premise') >= 0;
              return { via: t.route || '', civico: t.street_number || civicoDallaRicerca(q, t.route), civico_trovato: !!t.street_number,
                       comune: t.administrative_area_level_3 || t.locality || '', cap: t.postal_code || '',
                       provincia: breve.administrative_area_level_2 || '', stato: t.country || 'Italia',
                       lat: p.location.latitude, lon: p.location.longitude,
                       nome: !indirizzo && p.displayName ? p.displayName.text : '' };
            });
          } };
      }).filter(Boolean);
    });
  }

  blocchi.forEach(function (box) {
    var form = box.closest('form');
    var c = function (n) { return box.querySelector('[data-campo=' + n + ']'); };
    var lat = box.querySelector('[name=lat]'), lon = box.querySelector('[name=lon]');
    var esito = box.querySelector('[data-esito]'), obbligatorio = box.hasAttribute('data-obbligatorio');
    var ricerca = box.querySelector('[data-ricerca]'), campo = box.querySelector('[data-cerca]');
    var lista = box.querySelector('[data-risultati]'), scelto = box.querySelector('[data-scelto]');
    var campi = box.querySelector('[data-campi]'), mappaBox = box.querySelector('[data-mappa-box]');
    var campoNome = form && (form.querySelector('[name=nome]:not([disabled])') || form.querySelector('[name=nuova_destinazione]') ||
                             form.querySelector('[name=ragione_sociale]'));
    var mappa = null, segnaposto = null, giro = 0, giroCivico = 0, verificaTimer = null;

    function stato(testo, tipo) { esito.textContent = testo || ''; esito.className = 'indirizzo-esito ' + (tipo || ''); }
    function riferimento() {
      if (lat.value && lon.value) return [Number(lat.value), Number(lon.value)];
      if (mappa) { var m = mappa.getCenter(); return [m.lat, m.lng]; }
      return window.GETVINGO_CENTRO_INDIRIZZI || CENTRO;
    }
    function viaIntera() { return (c('indirizzo').value.trim() + ' ' + c('civico').value.trim()).trim(); }
    function aggiornaScheda() {
      var v = viaIntera(), prov = c('provincia').value.trim(), st = c('stato').value.trim();
      box.querySelector('[data-riga1]').textContent = v || 'Indirizzo da completare';
      box.querySelector('[data-riga2]').textContent = [c('cap').value.trim(), c('comune').value.trim()].filter(Boolean).join(' ')
        + (prov ? ' (' + prov + ')' : '') + (st && !italia(st) ? ' · ' + st : '');
    }
    function mostra(parte) {  // 'ricerca' | 'scelto'
      ricerca.hidden = parte !== 'ricerca';
      scelto.hidden = parte !== 'scelto';
      if (parte === 'scelto') aggiornaScheda();
    }
    function apriCampi(fuoco) {
      campi.hidden = false;
      if (fuoco) c(fuoco).focus();
    }

    // ---- mappa: 14/12/2026, richiesta dell'utente: sempre visibile dall'inizio (prima compariva solo con un punto).
    // Senza indirizzo mostra la zona (sede legale o centro), scelto il comune ci vola sopra; toccandola si compila
    // l'indirizzo da quel punto
    function apriMappa(la, lo, zoom) {
      mappaBox.hidden = false;
      return caricaLeaflet().then(function () {
        if (!mappa) {
          mappa = L.map(box.querySelector('[data-mappa]'), { zoomControl: true, scrollWheelZoom: false }).setView([la, lo], zoom);
          if (window.GetvingoMappa) GetvingoMappa.sfondo(mappa);
          mappa.on('click', function (e) { spostato(e.latlng.lat, e.latlng.lng); });
        }
        mappa.invalidateSize();
        // in un modulo nascosto (foglio, scheda chiusa) la mappa si ridisegna quando diventa visibile
        if (!mappa._getvingoVista && window.IntersectionObserver) {
          mappa._getvingoVista = true;
          new IntersectionObserver(function (v) { if (v[0].isIntersecting) mappa.invalidateSize(); })
            .observe(box.querySelector('[data-mappa]'));
        }
        return mappa;
      });
    }
    function vaiAlComune(d) {
      if (!d) return;
      apriMappa(d.centro[0], d.centro[1], 14).then(function (m) {
        if (d.riquadro) m.fitBounds([[d.riquadro[3], d.riquadro[0]], [d.riquadro[1], d.riquadro[2]]], { maxZoom: 16 });
        else m.setView(d.centro, 14);
      });
    }
    function punto(la, lo, centra) {
      lat.value = la != null && la !== '' ? Number(la).toFixed(6) : '';
      lon.value = lo != null && lo !== '' ? Number(lo).toFixed(6) : '';
      if (!lat.value) { if (segnaposto && mappa) { mappa.removeLayer(segnaposto); segnaposto = null; } return; }
      apriMappa(la, lo, 18).then(function () {
        if (!segnaposto) {
          segnaposto = L.marker([la, lo], { draggable: true }).addTo(mappa);
          segnaposto.on('dragend', function () { var p = segnaposto.getLatLng(); spostato(p.lat, p.lng); });
        } else segnaposto.setLatLng([la, lo]);
        if (centra !== false) mappa.setView([la, lo], Math.max(mappa.getZoom(), 19));
      });
    }
    function spostato(la, lo) {
      if (viaIntera() && c('comune').value.trim()) {
        punto(la, lo, false);
        return stato('Punto spostato ✓ · l’indirizzo scritto resta quello', 'ok');
      }
      daPosizione(la, lo);
    }

    // ---- compila da un risultato
    function compila(d) {
      c('indirizzo').value = d.via || ''; c('civico').value = d.civico || '';
      c('comune').value = d.comune || ''; c('cap').value = d.cap || '';
      c('provincia').value = d.provincia || ''; c('stato').value = d.stato || 'Italia';
      if (campoNome && !campoNome.value.trim() && d.nome) campoNome.value = d.nome;
      punto(d.lat, d.lon);
      mostra('scelto');
      var manca = [];
      if (!d.via) manca.push('la via');
      if (!d.civico) manca.push('il numero civico (snc se non c’è)');
      if (!d.cap) manca.push('il CAP');
      if (italia(d.stato) && !d.provincia) manca.push('la provincia');
      if (manca.length) {
        apriCampi(!d.via ? 'indirizzo' : !d.civico ? 'civico' : !d.cap ? 'cap' : 'provincia');
        return stato('Quasi fatto: manca ' + manca.join(', ') + '.', 'errore');
      }
      campi.hidden = true;
      if (d.civico && d.civico_trovato === false && d.civico !== 'snc') return affina(d.via, d.civico, d.comune, d.lat, d.lon);
      stato('Indirizzo trovato ✓', 'ok');
    }
    // il civico non c'era nel risultato: si cerca il suo punto preciso (vedi trovaCivico)
    function affina(via, civ, comune, la, lo) {
      var mio = ++giroCivico;
      stato('Cerco il punto preciso del civico ' + civ + '…');
      return trovaCivico(via, civ, comune, [Number(la), Number(lo)]).then(function (r) {
        if (mio !== giroCivico) return;
        if (!r) return stato('Via trovata ✓ · il civico ' + civ + ' non è sulla mappa: sposta il segnaposto sul numero giusto', 'errore');
        punto(r.lat, r.lon);
        stato(r.modo === 'esatto' ? 'Indirizzo trovato ✓ · punto sul civico ' + civ
          : r.modo === 'stimato' ? 'Indirizzo trovato ✓ · punto stimato fra il ' + r.tra[0] + ' e il ' + r.tra[1] + ': controlla sulla foto e sposta il segnaposto se serve'
          : 'Indirizzo trovato ✓ · punto vicino al civico ' + r.vicino + ': controlla sulla foto e sposta il segnaposto sul ' + civ, 'ok');
      });
    }
    function daPosizione(la, lo) {
      stato('Leggo l’indirizzo del punto…');
      reverseOsm(la, lo).then(function (a) {
        if (!a.road) { punto(la, lo, false); return stato('Qui non c’è una via: avvicina il segnaposto alla strada o scrivi l’indirizzo.', 'errore'); }
        var civ = a.house_number ? separa('x ' + a.house_number.split(/[;,]/)[0]).civico || a.house_number : '';
        compila({ via: a.road, civico: civ, civico_trovato: !!civ, comune: comuneOsm(a), cap: a.postcode || '',
                  provincia: provinciaOsm(a), stato: a.country || 'Italia', lat: la, lon: lo });
      }).catch(function () { stato('Lettura non riuscita: riprova.', 'errore'); });
    }

    // ---- suggerimenti mentre si scrive: una tendina per campo (comune, via)
    function tendina(input, ul, carica, quando, vuoto) {
      var t = { voci: [], attiva: -1, giro: 0, timer: null };
      t.chiudi = function () { ul.hidden = true; ul.innerHTML = ''; t.voci = []; t.attiva = -1; input.setAttribute('aria-expanded', 'false'); };
      function evidenzia(n) {
        t.attiva = n;
        ul.querySelectorAll('[role=option]').forEach(function (el, i) { el.classList.toggle('attiva', i === n); el.setAttribute('aria-selected', i === n); });
      }
      function scegli(n) { var v = t.voci[n]; if (!v) return; t.chiudi(); quando(v); }
      t.cerca = function () {
        var q = input.value.trim(), mio = ++t.giro;
        if (q.length < 2) return t.chiudi();
        carica(q).then(function (ris) {
          if (mio !== t.giro) return;  // nel frattempo si è scritto altro
          t.riprova = false; t.voci = ris; ul.innerHTML = ''; t.attiva = -1;
          if (!ris.length) { ul.innerHTML = vuoto; var am = ul.querySelector('[data-a-mano-lista]'); if (am) am.addEventListener('click', aMano); }
          ris.forEach(function (r, i) {
            var li = document.createElement('li'); li.setAttribute('role', 'option'); li.className = 'ind-voce';
            var b = document.createElement('b'); b.textContent = r.titolo; li.appendChild(b);
            if (r.sotto) { var s2 = document.createElement('small'); s2.textContent = r.sotto; li.appendChild(s2); }
            li.addEventListener('mousedown', function (e) { e.preventDefault(); });  // il campo non perde il fuoco
            li.addEventListener('click', function () { scegli(i); });
            ul.appendChild(li);
          });
          if (r0(ris) && ris.fonte) { var g = document.createElement('li'); g.className = 'ind-fonte'; g.textContent = ris.fonte; ul.appendChild(g); }
          ul.hidden = false; input.setAttribute('aria-expanded', 'true');
        }).catch(function () {
          if (mio !== t.giro) return;
          if (!t.riprova) { t.riprova = true; return setTimeout(function () { if (mio === t.giro) t.cerca(); }, 700); }  // una seconda volta da solo
          t.riprova = false;
          ul.hidden = false; ul.innerHTML = '<li class="ind-vuoto">Ricerca non riuscita: controlla la connessione e riprova.</li>';
        });
      };
      function r0(l) { return l && l.length; }
      input.addEventListener('input', function () { clearTimeout(t.timer); t.timer = setTimeout(t.cerca, 250); });
      input.addEventListener('keydown', function (e) {
        if (e.key === 'ArrowDown' && t.voci.length) { e.preventDefault(); evidenzia((t.attiva + 1) % t.voci.length); }
        else if (e.key === 'ArrowUp' && t.voci.length) { e.preventDefault(); evidenzia((t.attiva - 1 + t.voci.length) % t.voci.length); }
        else if (e.key === 'Enter') { e.preventDefault(); if (t.voci.length) scegli(t.attiva >= 0 ? t.attiva : 0); else { clearTimeout(t.timer); t.cerca(); } }
        else if (e.key === 'Escape') t.chiudi();
      });
      input.addEventListener('blur', function () { setTimeout(t.chiudi, 150); });
      return t;
    }

    // passo 1: il comune
    var campoComune = box.querySelector('[data-cerca-comune]'), comuneScelto = null;
    var tComune = tendina(campoComune, box.querySelector('[data-risultati-comune]'),
      function (q) { return suggerimentiComuni(q, riferimento()); },
      function (v) {
        campoComune.value = v.titolo; comuneScelto = v.dati;
        stato('');
        if (!lat.value) vaiAlComune(v.dati);
        campo.focus();
        if (campo.value.trim().length >= 2) tVia.cerca();
      },
      '<li class="ind-vuoto">Comune non trovato: controlla come è scritto.</li>');
    campoComune.addEventListener('input', function () { comuneScelto = null; });
    // comune scritto ma non scelto dalla tendina (o già salvato): lo si cerca per nome
    function comuneDaNome() {
      var nome = campoComune.value.trim();
      if (comuneScelto || !nome) return Promise.resolve(comuneScelto);
      return suggerimentiComuni(nome, riferimento()).then(function (ris) {
        var giusto = ris.filter(function (r) { return semplice(r.titolo) === semplice(nome); })[0];
        comuneScelto = giusto ? giusto.dati : null;
        return comuneScelto;
      }).catch(function () { return null; });
    }

    // passo 2: via e civico (o il nome del luogo) nel comune
    var tVia = tendina(campo, lista,
      function (q) {
        return comuneDaNome().then(function (com) {
          return (google ? suggerimentiGoogle(q, com ? com.centro : riferimento(), com)
                         : suggerimentiPhoton(q, com ? com.centro : riferimento(), com)).then(function (ris) {
            if (google) ris.fonte = 'Suggerimenti di Google';
            return ris;
          });
        });
      },
      function (v) {
        campo.value = '';
        stato('Compilo l’indirizzo…');
        v.prendi().then(compila).catch(function () { stato('Non riesco a leggere questo indirizzo: riprova o scrivilo a mano.', 'errore'); });
      },
      '<li class="ind-vuoto">Nessuna via trovata' + ' in questo comune: controlla come è scritta, oppure <button type="button" data-a-mano-lista>scrivila a mano</button>.</li>');
    campo.addEventListener('focus', function () {
      if (!campoComune.value.trim()) stato('Scrivi prima il comune: la via si cerca lì dentro.', '');
    });
    function chiudiLista() { tVia.chiudi(); tComune.chiudi(); }

    // ---- pulsanti
    function aMano() {
      chiudiLista();
      var q = campo.value.trim();
      if (q && !c('indirizzo').value.trim()) { var p = separa(q); c('indirizzo').value = p.strada; c('civico').value = p.civico; }
      if (campoComune.value.trim() && !c('comune').value.trim()) c('comune').value = campoComune.value.trim();
      mostra('scelto'); apriCampi(c('indirizzo').value ? 'comune' : 'indirizzo');
      stato('Scrivi i dati: l’indirizzo si cerca sulla mappa da solo.', '');
    }
    box.querySelector('[data-a-mano]').addEventListener('click', aMano);
    box.querySelector('[data-correggi]').addEventListener('click', function () { apriCampi('indirizzo'); });
    box.querySelector('[data-cambia]').addEventListener('click', function () {
      mostra('ricerca'); campi.hidden = true; stato('');
      if (c('comune').value.trim()) { if (semplice(campoComune.value) !== semplice(c('comune').value)) comuneScelto = null;
                                      campoComune.value = c('comune').value.trim(); campo.focus(); }
      else campoComune.focus();
    });
    box.querySelector('[data-sono-qui]').addEventListener('click', function () {
      if (!navigator.geolocation) return stato('Questo browser non dà la posizione.', 'errore');
      stato('Rilevo la posizione…');
      navigator.geolocation.getCurrentPosition(function (p) { daPosizione(p.coords.latitude, p.coords.longitude); },
        function (e) { stato(e.code === 1 ? 'Hai negato la posizione: consentila nel browser e riprova.' : 'Posizione non disponibile.', 'errore'); },
        { enableHighAccuracy: true, timeout: 20000, maximumAge: 0 });
    });

    // ---- scritto a mano: si verifica sulla mappa (OpenStreetMap, solo risultati del comune scritto)
    function stessoComune(a, comune) {
      var c0 = semplice(comune);
      return [a.municipality, a.city, a.town, a.village, a.hamlet, a.suburb].some(function (x) { return x && semplice(x) === c0; });
    }
    function verifica() {
      var via = c('indirizzo').value.trim(), civ = c('civico').value.trim(), comune = c('comune').value.trim();
      aggiornaScheda();
      if (!via || !comune) return;
      var mio = ++giro, num = numero(civ);
      stato('Cerco l’indirizzo sulla mappa…');
      var tentativi = [num ? num + ' ' + via : '', via].filter(Boolean);
      function prova(i) {
        if (i >= tentativi.length) return Promise.resolve(null);
        var q = new URLSearchParams({ format: 'jsonv2', addressdetails: 1, limit: 10, 'accept-language': 'it',
                                      street: tentativi[i], city: comune, country: c('stato').value || 'Italia' });
        return fetch(NOMINATIM + 'search?' + q).then(function (r) { return r.json(); }).then(function (ris) {
          var qui = (ris || []).filter(function (r) { return r.address && r.address.road && stessoComune(r.address, comune); });
          if (!qui.length) return prova(i + 1);
          return qui.filter(function (r) { return num && numero(r.address.house_number) === num; })[0] || qui[0];
        });
      }
      prova(0).then(function (r) {
        if (mio !== giro) return;
        if (!r) { punto(null); return stato('Via non trovata a ' + comune + ': controlla come è scritta, oppure sposta il segnaposto sul punto.', 'errore'); }
        var a = r.address;
        if (!c('cap').value.trim() && a.postcode) c('cap').value = a.postcode;
        if (!c('provincia').value.trim() && provinciaOsm(a)) c('provincia').value = provinciaOsm(a);
        aggiornaScheda();
        punto(r.lat, r.lon);
        if (!civ) return stato('Via trovata · scrivi il numero civico (snc se non c’è)', 'ok');
        if (numero(a.house_number) === num || civ === 'snc') return stato('Indirizzo trovato ✓', 'ok');
        affina(a.road || via, civ, comune, r.lat, r.lon);
      }).catch(function () { stato('Verifica non riuscita: riprova.', 'errore'); });
    }
    c('indirizzo').addEventListener('blur', function () {
      var p = separa(c('indirizzo').value);
      if (p.civico && !c('civico').value.trim()) { c('indirizzo').value = p.strada; c('civico').value = p.civico; }
    });
    c('civico').addEventListener('blur', function () { var t = c('civico').value.trim(); if (t) c('civico').value = separa('x ' + t).civico || t; });
    ['indirizzo', 'civico', 'comune', 'stato'].forEach(function (n) {
      c(n).addEventListener('input', function () { clearTimeout(verificaTimer); verificaTimer = setTimeout(verifica, 900); });
    });
    ['cap', 'provincia'].forEach(function (n) { c(n).addEventListener('input', aggiornaScheda); });

    // ---- mappa subito visibile: sul punto salvato o sulla zona di riferimento
    if (!(lat.value && lon.value)) { var r0 = riferimento(); apriMappa(r0[0], r0[1], window.GETVINGO_CENTRO_INDIRIZZI ? 13 : 10); }
    // ---- stato iniziale: indirizzo già salvato → scheda e mappa; incompleto → campi aperti
    if (c('indirizzo').value.trim() || c('comune').value.trim()) {
      mostra('scelto');
      if (lat.value && lon.value) punto(lat.value, lon.value);
      if (!lat.value || !c('cap').value.trim() || !c('comune').value.trim()) {
        apriCampi();
        if (!lat.value) verifica();
      }
    }

    if (form) form.addEventListener('submit', function (e) {
      var vuoto = !c('indirizzo').value.trim() && !c('comune').value.trim();
      if (lat.value && (!obbligatorio || (c('indirizzo').value.trim() && c('civico').value.trim() && c('comune').value.trim()))) return;
      if (!obbligatorio && vuoto) return;
      e.preventDefault(); e.stopImmediatePropagation();
      if (vuoto) { mostra('ricerca'); stato('Cerca l’indirizzo e scegli un suggerimento.', 'errore'); campo.focus(); }
      else if (!lat.value) { mostra('scelto'); apriCampi(); stato('Indirizzo da verificare: controlla via e comune, oppure sposta il segnaposto sul punto.', 'errore'); }
      else { mostra('scelto'); apriCampi(c('civico').value.trim() ? 'comune' : 'civico'); stato('Completa l’indirizzo: via, civico (snc se non c’è) e comune.', 'errore'); }
      box.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }, true);
  });
})();

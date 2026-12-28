// Lettura del VIN da foto: prima codice a barre (nativo o ZXing), poi l'assistente (Claude) se attivo, poi OCR (Tesseract).
// 22/11/2026 (pagina Nuova auto a passi): la pagina segue la lettura con l'evento "vin-fase"
// ({fase: 'foto', url} · 'caratteri' · 'controllo' · 'letto' {vin, metodo} · 'errore'); ZXing e Tesseract
// si scaricano solo quando si scatta la foto (prima si scaricavano all'apertura, anche per chi scrive a mano).
(function () {
  var input = document.getElementById('foto-vin');
  var campo = document.getElementById('vin');
  var conta = document.getElementById('conta-vin');
  var VIN_RE = /[A-HJ-NPR-Z0-9]{17}/;
  var LIBRERIE = { ZXing: 'https://cdn.jsdelivr.net/npm/@zxing/library@0.21.3/umd/index.min.js',
                   Tesseract: 'https://cdn.jsdelivr.net/npm/tesseract.js@5.1.1/dist/tesseract.min.js' };
  function fase(nome, dati) { document.dispatchEvent(new CustomEvent('vin-fase', { detail: Object.assign({ fase: nome }, dati || {}) })); }
  // jsQR sta tra i file di Getvingo (static/jsqr.js), accanto a questo
  LIBRERIE.jsQR = document.currentScript && document.currentScript.src ? document.currentScript.src.replace('vin.js', 'jsqr.js') : '/static/jsqr.js';
  function carica(nome) {
    if (window[nome]) return Promise.resolve();
    return new Promise(function (ok) {
      var s = document.createElement('script'); s.src = LIBRERIE[nome];
      s.onload = s.onerror = function () { ok(); };
      document.head.appendChild(s);
    });
  }

  function normalizza(t) {
    return (t || '').toUpperCase().replace(/[\s\-\.]/g, '')
      .replace(/O/g, '0').replace(/I/g, '1').replace(/Q/g, '0');
  }
  // Cifra di controllo ISO 3779 (posizione 9): obbligatoria in Nord America, spesso presente anche in Europa.
  var VALORI = { A: 1, B: 2, C: 3, D: 4, E: 5, F: 6, G: 7, H: 8, J: 1, K: 2, L: 3, M: 4, N: 5, P: 7, R: 9,
                 S: 2, T: 3, U: 4, V: 5, W: 6, X: 7, Y: 8, Z: 9 };
  var PESI = [8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2];
  function controlloOk(v) {
    var somma = 0;
    for (var i = 0; i < 17; i++) somma += (/[0-9]/.test(v[i]) ? +v[i] : VALORI[v[i]]) * PESI[i];
    var resto = somma % 11;
    return v[8] === (resto === 10 ? 'X' : String(resto));
  }
  function estrai(testo) {
    // L'OCR legge anche ciò che sta intorno ("VIN", "FIN/VIN:", "Telaio"): prima si tolgono le etichette,
    // poi si valutano tutti i candidati da 17 caratteri e si sceglie il più credibile.
    var migliore = null;
    function proponi(vin, punti) {
      if (!VIN_RE.test(vin) || vin.length !== 17) return;
      if (controlloOk(vin)) punti += 3;
      if (/^[A-Z]/.test(vin)) punti += 1;           // il costruttore (WMI) inizia quasi sempre con una lettera
      if (!migliore || punti > migliore.punti) migliore = { vin: vin, punti: punti };
    }
    (testo || '').toUpperCase().split(/\n/).forEach(function (riga) {
      var pulita = riga.replace(/\b(F\.?I\.?N|V\.?I\.?N|N\.?\s*TELAIO|TELAIO|CHASSIS)\.?\s*[:#\/]?/g, ' ');
      var pezzi = pulita.split(/[\s:;,\/|]+/).map(normalizza).filter(Boolean);
      pezzi.forEach(function (t, k) {
        if (t.length === 17) proponi(t, 5);
        // pezzo troppo lungo: ogni finestra da 17 è un candidato debole
        for (var i = 0; t.length > 17 && i + 17 <= t.length; i++) proponi(t.substr(i, 17), 1);
        // l'OCR a volte spezza il telaio in due o tre parti
        if (k + 1 < pezzi.length && (t + pezzi[k + 1]).length === 17) proponi(t + pezzi[k + 1], 3);
        if (k + 2 < pezzi.length && (t + pezzi[k + 1] + pezzi[k + 2]).length === 17) proponi(t + pezzi[k + 1] + pezzi[k + 2], 3);
      });
    });
    return migliore;
  }
  function aggiornaConta() {
    if (!conta) return;
    var n = normalizza(campo.value).length;
    conta.textContent = n + '/17 caratteri' + (n === 17 ? ' ✓' : '');
    conta.classList.toggle('ok', n === 17);
  }
  function trovato(vin, metodo, extra) {
    campo.value = vin;
    aggiornaConta();
    fase('letto', { vin: vin, metodo: metodo });
    precompila(vin, extra);
  }
  // dati scritti nella foto (libretto, etichetta) letti dall'assistente: riempiono solo i campi ancora vuoti
  function completaDallaFoto(extra) {
    if (!extra) return;
    ['marca', 'modello', 'colore', 'targa'].forEach(function (k) {
      var el = document.querySelector('[name=' + k + ']');
      if (el && !el.value && extra[k]) el.value = extra[k];
    });
    var anno = document.querySelector('select[name=anno]');
    if (anno && !anno.value && extra.anno && anno.querySelector('option[value="' + extra.anno + '"]')) anno.value = String(extra.anno);
  }
  function precompila(vin, extra) {
    // dati del gestionale (se l'auto è stata importata) e, per ciò che manca, quelli che il VIN dice con
    // certezza (marca, tipo, modello per le marche che lo codificano): vedi vin.decodifica sul server
    fetch('/api/veicolo?vin=' + encodeURIComponent(vin)).then(function (r) {
      return r.ok ? r.json() : null;
    }).then(function (d) {
      if (!d) { completaDallaFoto(extra); setTimeout(function () { document.dispatchEvent(new CustomEvent('vin-precompilato', { detail: { vin: vin } })); }); return; }
      setTimeout(function () { document.dispatchEvent(new CustomEvent('vin-precompilato', { detail: d })); });
      ['marca', 'modello', 'versione', 'colore'].forEach(function (k) {
        var el = document.querySelector('[name=' + k + ']');
        if (el && !el.value && d[k]) { el.value = d[k]; el.dataset.corretto = '1'; }  // nome ufficiale: non si riformatta
      });
      var targa = document.querySelector('[name=targa]');
      if (targa && !targa.value && d.targa) targa.value = d.targa;
      var anno = document.querySelector('select[name=anno]');
      if (anno && !anno.value && d.anno) anno.value = String(d.anno);  // anno modello dal VIN o dal gestionale
      var alim = document.querySelector('select[name=alimentazione]');
      if (alim && !alim.value && d.alimentazione) alim.value = d.alimentazione;
      var tipo = d.tipologia && document.querySelector('[name=tipologia][value=' + d.tipologia + ']');
      if (tipo) tipo.checked = true;
      completaDallaFoto(extra);
    }).catch(function () { document.dispatchEvent(new CustomEvent('vin-precompilato', { detail: { vin: vin } })); });
  }

  // 21/12/2026: QR dell'adesivo stampato Getvingo (…/q/SIGLA-0042-K7Q4M2): vale più del telaio
  var ADESIVO = 'adesivo';
  var delleChiavi = false;  // letto il QR della bindella (/b/), che sullo stesso foglio sta accanto all'etichetta
  function adesivo(testo) {
    if (/\/b\/[A-Za-z0-9-]{8,30}/.test(testo || '')) delleChiavi = true;
    var m = (testo || '').match(/\/q\/([A-Za-z0-9-]{8,30})/);
    if (!m) return false;
    fase('adesivo', { link: '/q/' + m[1] });
    return true;
  }
  async function barcodeNativo(img) {
    if (!('BarcodeDetector' in window)) return null;
    var det = new BarcodeDetector({ formats: ['code_39', 'code_128', 'data_matrix', 'qr_code', 'pdf417'] });
    var codici = await det.detect(img);
    for (var i = 0; i < codici.length; i++) {
      if (adesivo(codici[i].rawValue)) return ADESIVO;
      var v = estrai(codici[i].rawValue);
      if (v) return v.vin;
    }
    return null;
  }
  // 28/12/2026, segnalazione di Enrico: su iPhone (senza BarcodeDetector) il QR fotografato da vicino non si leggeva, perché
  // ZXing prova una volta sola a piena grandezza. Qui si riprova a più grandezze, su tutta la foto e poi sul centro.
  var PROVE_QR = [[1, 1000], [1, 600], [1, 1600], [.6, 900], [.6, 500], [1, 2400], [.35, 800], [1, 350]];
  async function qrAdesivo(img) {
    await carica('jsQR');
    if (!window.jsQR) return false;
    var c = document.createElement('canvas'), ctx = c.getContext('2d', { willReadFrequently: true });
    for (var k = 0; k < PROVE_QR.length; k++) {
      var w = img.naturalWidth * PROVE_QR[k][0], h = img.naturalHeight * PROVE_QR[k][0];
      var scala = Math.min(1, PROVE_QR[k][1] / Math.max(w, h));
      c.width = Math.round(w * scala); c.height = Math.round(h * scala);
      ctx.drawImage(img, (img.naturalWidth - w) / 2, (img.naturalHeight - h) / 2, w, h, 0, 0, c.width, c.height);
      var letto = window.jsQR(ctx.getImageData(0, 0, c.width, c.height).data, c.width, c.height);
      if (letto && adesivo(letto.data)) return true;
      await new Promise(function (ok) { setTimeout(ok); });  // la pagina resta viva tra un tentativo e l'altro
    }
    return false;
  }
  async function barcodeZxing(url) {
    if (!window.ZXing) return null;
    try {
      var r = await new ZXing.BrowserMultiFormatReader().decodeFromImageUrl(url);
      if (adesivo(r.getText())) return ADESIVO;
      var v = estrai(r.getText());
      return v && v.vin;
    } catch (e) { return null; }
  }
  // Foto migliorata per l'OCR: ingrandita se piccola, ridotta se enorme, in scala di grigi e con più contrasto.
  function preparaPerOcr(img) {
    var scala = Math.min(2.5, Math.max(1, 1800 / img.naturalWidth), 2400 / img.naturalWidth);
    var c = document.createElement('canvas');
    c.width = Math.round(img.naturalWidth * scala); c.height = Math.round(img.naturalHeight * scala);
    var ctx = c.getContext('2d');
    ctx.drawImage(img, 0, 0, c.width, c.height);
    var dati = ctx.getImageData(0, 0, c.width, c.height), px = dati.data, min = 255, max = 0, i, g;
    for (i = 0; i < px.length; i += 4) {
      g = 0.299 * px[i] + 0.587 * px[i + 1] + 0.114 * px[i + 2];
      px[i] = g; if (g < min) min = g; if (g > max) max = g;
    }
    var ampiezza = Math.max(1, max - min);
    for (i = 0; i < px.length; i += 4) {
      g = Math.max(0, Math.min(255, (px[i] - min) * 255 / ampiezza));
      px[i] = px[i + 1] = px[i + 2] = g;
    }
    ctx.putImageData(dati, 0, 0);
    return c;
  }
  async function ocr(img, file) {
    if (!window.Tesseract) return null;
    var worker = await Tesseract.createWorker('eng');
    var voti = {};  // ogni tentativo vota il suo telaio: vince il più credibile e più letto
    try {
      // I, O e Q non esistono nei VIN ma servono a leggere bene le etichette ("VIN", "FIN")
      await worker.setParameters({ tessedit_char_whitelist: 'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789:/-. ' });
      var pronta = preparaPerOcr(img);
      var tentativi = [[pronta, '6'], [file, '6'], [pronta, '11'], [file, '11']];
      for (var k = 0; k < tentativi.length; k++) {
        await worker.setParameters({ tessedit_pageseg_mode: tentativi[k][1] });
        var r = await worker.recognize(tentativi[k][0]);
        var v = estrai(r.data.text);
        if (!v) continue;
        if (v.punti >= 8) return v.vin;  // telaio isolato con cifra di controllo giusta: basta così
        var voto = voti[v.vin] || (voti[v.vin] = { punti: 0, volte: 0 });
        voto.punti = Math.max(voto.punti, v.punti); voto.volte++;
      }
    } finally {
      await worker.terminate();
    }
    // prima la qualità del candidato (telaio isolato batte un pezzo di testo), poi quante volte è stato letto
    var scelto = null;
    Object.keys(voti).forEach(function (vin) {
      var a = voti[vin], b = scelto && voti[scelto];
      if (!b || a.punti > b.punti || (a.punti === b.punti && a.volte > b.volte)) scelto = vin;
    });
    return scelto;
  }

  // 03/12/2026 sera: lettura con l'assistente (Claude, account Getvingo) quando sul server c'è la chiave.
  // La foto si riduce a 1600 px in JPEG: basta per i caratteri e parte in un attimo anche col 4G.
  function riduci(img) {
    var scala = Math.min(1, 1600 / Math.max(img.naturalWidth, img.naturalHeight));
    var c = document.createElement('canvas');
    c.width = Math.round(img.naturalWidth * scala); c.height = Math.round(img.naturalHeight * scala);
    c.getContext('2d').drawImage(img, 0, 0, c.width, c.height);
    return new Promise(function (ok) { c.toBlob(ok, 'image/jpeg', 0.88); });
  }
  async function assistente(img) {
    if (!input.dataset.ia) return null;
    try {
      var dati = new FormData();
      dati.append('foto', await riduci(img), 'vin.jpg');
      var r = await fetch('/api/vin/leggi-foto', { method: 'POST', body: dati,
                                                   headers: { 'X-CSRF': window.DOVIN_CSRF || '' } });
      if (!r.ok) return null;  // assistente spento o non raggiungibile: si prova l'OCR sul telefono
      var d = await r.json();
      if (d.vin_da_targa) return { vin: d.vin_da_targa, sicuro: true };  // foto della targa di un veicolo in stock
      if (!d.vin) return d.nota ? { nota: d.nota } : null;
      return d;
    } catch (e) { return null; }
  }

  if (input) input.addEventListener('change', async function () {
    var file = input.files[0];
    if (!file) return;
    var url = URL.createObjectURL(file);
    delleChiavi = false;
    fase('foto', { url: url });
    var img = new Image();
    img.src = url;
    try {
      await img.decode();
      var vin = await barcodeNativo(img);
      if (vin === ADESIVO) return;
      if (vin && !input.dataset.soloAdesivo) return trovato(vin, 'codice a barre');
      if (await qrAdesivo(img)) return;
      await carica('ZXing');
      vin = await barcodeZxing(url);
      if (vin === ADESIVO) return;
      if (input.dataset.soloAdesivo) return fase('errore', delleChiavi ? { nota: 'Questo è il QR delle chiavi: inquadra quello dell\'etichetta sul veicolo.' } : {});  // il telaio qui non vale
      if (vin) return trovato(vin, 'codice a barre');
      fase('caratteri');
      var ai = await assistente(img);
      if (ai && ai.vin) {
        fase('controllo');
        return trovato(ai.vin, ai.sicuro && ai.controllo !== false ? 'assistente' : 'assistente (da ricontrollare)', ai.dati);
      }
      await carica('Tesseract');
      vin = await ocr(img, file);
      if (vin) { fase('controllo'); return trovato(vin, 'foto'); }
      fase('errore', ai && ai.nota ? { nota: ai.nota } : {});
    } catch (e) {
      fase('errore');
    } finally {
      input.value = '';  // la stessa foto si può riscegliere
    }
  });
  // 28/12/2026, richiesta di Enrico: il QR si legge dal vivo, come nell'app Fotocamera, senza scattare. Solo dove serve
  // l'adesivo (data-solo-adesivo). Se il video non parte o il permesso è negato, il riquadro torna a fare la foto.
  function qrDalVivo() {
    var mirino = input && input.dataset.soloAdesivo && input.closest('.na-mirino');
    if (!mirino || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) return;
    var aperto = null, spento = false;
    function chiudi() {
      if (!aperto) return;
      var a = aperto; aperto = null;
      clearTimeout(a.giro);
      if (a.flusso) a.flusso.getTracks().forEach(function (t) { t.stop(); });
      a.box.remove(); mirino.hidden = false;
    }
    async function leggi(a, det, tela, ctx, giro) {
      var v = a.video;
      if (aperto !== a) return;
      if (v.readyState >= 2 && v.videoWidth) {
        var testi = [];
        try {
          if (det) testi = (await det.detect(v)).map(function (c) { return c.rawValue; });
          else if (window.jsQR) {
            // un giro su tutta l'inquadratura, uno sul centro: così si legge sia da vicino sia da lontano
            var parte = giro % 2 ? .55 : 1, w = v.videoWidth * parte, h = v.videoHeight * parte, s = Math.min(1, 800 / Math.max(w, h));
            tela.width = Math.round(w * s); tela.height = Math.round(h * s);
            ctx.drawImage(v, (v.videoWidth - w) / 2, (v.videoHeight - h) / 2, w, h, 0, 0, tela.width, tela.height);
            var r = window.jsQR(ctx.getImageData(0, 0, tela.width, tela.height).data, tela.width, tela.height);
            if (r) testi = [r.data];
          }
        } catch (e) { if (det) { det = null; await carica('jsQR'); } }
        if (aperto !== a) return;  // chiuso mentre leggeva
        delleChiavi = false;
        for (var k = 0; k < testi.length; k++) if (adesivo(testi[k])) return chiudi();
        if (delleChiavi) a.dice("Questo è il QR delle chiavi: inquadra quello dell'etichetta sul veicolo.");
        else if (testi.length) a.dice("Questo QR non è un'etichetta Getvingo.");
      }
      var passati = Date.now() - a.inizio;
      if (passati > 90000) { chiudi(); return fase('errore'); }  // non lascia la fotocamera accesa da sola
      if (passati > 12000 && !a.detto) a.dice('Non lo legge? Avvicinati piano ed evita i riflessi, oppure scrivi il codice qui sotto.');
      a.giro = setTimeout(function () { leggi(a, det, tela, ctx, giro + 1); }, 120);
    }
    async function apri() {
      var box = document.createElement('div'); box.className = 'qr-vivo';
      box.innerHTML = '<div class="qr-vivo-quadro"><video playsinline muted autoplay aria-label="Fotocamera"></video><span class="qr-vivo-angoli" aria-hidden="true"></span></div>' +
        '<p class="qr-vivo-testo" aria-live="polite">Apro la fotocamera…</p>' +
        '<div class="qr-vivo-azioni"><button type="button" class="btn" data-chiudi>Chiudi</button><button type="button" class="btn" data-scatta>Fai una foto</button></div>';
      var a = aperto = { box: box, video: box.querySelector('video'), inizio: Date.now(), detto: false,
        dice: function (t) { a.detto = true; var p = box.querySelector('p'); if (p.textContent !== t) p.textContent = t; } };
      a.video.muted = true;
      box.querySelector('[data-chiudi]').onclick = chiudi;
      box.querySelector('[data-scatta]').onclick = function () { chiudi(); input.click(); };
      mirino.hidden = true; mirino.after(box);
      fase('vivo');
      try {
        var flusso = await navigator.mediaDevices.getUserMedia({ audio: false, video: { facingMode: { ideal: 'environment' }, width: { ideal: 1920 }, height: { ideal: 1080 } } });
        if (aperto !== a) return flusso.getTracks().forEach(function (t) { t.stop(); });  // chiuso mentre si apriva
        a.flusso = flusso; a.video.srcObject = flusso;
        await a.video.play();
        var det = null;
        if ('BarcodeDetector' in window) try { if ((await BarcodeDetector.getSupportedFormats()).indexOf('qr_code') >= 0) det = new BarcodeDetector({ formats: ['qr_code'] }); } catch (e) { det = null; }
        if (!det) { await carica('jsQR'); if (!window.jsQR) throw new Error('lettore'); }
      } catch (e) {
        if (aperto !== a) return;
        chiudi(); spento = true;
        return fase('errore', { nota: e && e.name === 'NotAllowedError' ? 'La fotocamera non ha il permesso. Tocca di nuovo il riquadro per fare una foto al QR, oppure scrivi il codice qui sotto.'
          : 'Il video non parte. Tocca di nuovo il riquadro per fare una foto al QR, oppure scrivi il codice qui sotto.' });
      }
      if (aperto !== a) return;
      a.inizio = Date.now();
      box.querySelector('p').textContent = 'Punta il QR: lo leggo da solo.';
      var tela = document.createElement('canvas');
      leggi(a, det, tela, tela.getContext('2d', { willReadFrequently: true }), 0);
    }
    mirino.addEventListener('click', function (e) {
      if (e.target === input || spento) return;  // la foto resta com'era
      e.preventDefault();
      if (!aperto) apri();
    });
    document.addEventListener('visibilitychange', function () { if (document.hidden) chiudi(); });
    window.addEventListener('pagehide', chiudi);
  }
  qrDalVivo();
  campo.addEventListener('input', function () {
    var pulito = normalizza(campo.value).replace(/[^A-Z0-9]/g, '').slice(0, 17);
    if (pulito !== campo.value) { var fine = campo.selectionEnd === campo.value.length; campo.value = pulito;
      if (fine) campo.setSelectionRange(pulito.length, pulito.length); }
    aggiornaConta();
    if (pulito.length === 17) precompila(pulito);
  });
  campo.addEventListener('change', function () {
    var v = normalizza(campo.value);
    if (v.length === 17) precompila(v);
  });
  aggiornaConta();
})();

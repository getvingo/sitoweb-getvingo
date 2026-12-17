// 17/12/2026, demo nuove idee: Cornice VIN (lettura con foto e QR) e scansione del DDT d'ingresso.
(function () {
  var demo = document.body.hasAttribute('data-demo');

  // foto ridotta a 1600 px in JPEG (l'assistente accetta fino a 5 MB), più il QR letto dalla foto se il telefono sa farlo
  function riduci(file, lato) {
    return createImageBitmap(file).then(function (img) {
      var k = Math.min(1, (lato || 1600) / Math.max(img.width, img.height));
      var cv = document.createElement('canvas');
      cv.width = Math.round(img.width * k); cv.height = Math.round(img.height * k);
      cv.getContext('2d').drawImage(img, 0, 0, cv.width, cv.height);
      return new Promise(function (ok) { cv.toBlob(function (b) { ok({ blob: b, img: img }); }, 'image/jpeg', 0.85); });
    });
  }
  function leggiQr(img) {
    if (!('BarcodeDetector' in window)) return Promise.resolve('');
    try {
      return new window.BarcodeDetector({ formats: ['qr_code'] }).detect(img)
        .then(function (r) { var x = r.find(function (c) { return /\/cv\/GV-/i.test(c.rawValue); }); return x ? x.rawValue : ''; })
        .catch(function () { return ''; });
    } catch (e) { return Promise.resolve(''); }
  }
  function invia(url, dati) {
    return fetch(url, { method: 'POST', headers: { 'X-CSRF': window.DOVIN_CSRF || '' }, body: dati, credentials: 'same-origin' })
      .then(function (r) { return r.json().then(function (j) { if (!r.ok && !j.url) throw new Error(j.errore || 'Errore ' + r.status); return j; }); });
  }

  // ---------------------------------------------------------------- QR dal vivo (17/12/2026)
  // Nella demo nuove idee la Cornice VIN prende il posto dell'adesivo NFC: si inquadra il QR con la fotocamera.
  // BarcodeDetector dove c'è (Chrome su Android), altrimenti ZXing (iPhone e il resto), scaricato solo quando serve.
  var ZXING = 'https://cdn.jsdelivr.net/npm/@zxing/library@0.21.3/umd/index.min.js';
  function caricaZxing() {
    if (window.ZXing) return Promise.resolve();
    return new Promise(function (ok, no) {
      var s = document.createElement('script'); s.src = ZXING;
      s.onload = function () { ok(); }; s.onerror = function () { no(new Error('Lettore del QR non scaricato: controlla la rete.')); };
      document.head.appendChild(s);
    });
  }
  window.getvingoScansionaQr = function (video, trovato, errore) {
    var flusso = null, fermo = false, tela = document.createElement('canvas');
    var rileva = null;
    var ferma = function () {
      fermo = true;
      if (flusso) flusso.getTracks().forEach(function (t) { t.stop(); });
      video.srcObject = null;
    };
    var pronto = ('BarcodeDetector' in window) ? Promise.resolve().then(function () {
      var det = new window.BarcodeDetector({ formats: ['qr_code'] });
      rileva = function () { return det.detect(video).then(function (r) { return r.length ? r[0].rawValue : ''; }); };
    }) : caricaZxing().then(function () {
      var lettore = new window.ZXing.QRCodeReader();
      rileva = function () {
        var w = video.videoWidth, h = video.videoHeight;
        if (!w) return Promise.resolve('');
        var k = Math.min(1, 800 / Math.max(w, h));
        tela.width = Math.round(w * k); tela.height = Math.round(h * k);
        tela.getContext('2d').drawImage(video, 0, 0, tela.width, tela.height);
        try {
          var bmp = new window.ZXing.BinaryBitmap(new window.ZXing.HybridBinarizer(
            new window.ZXing.HTMLCanvasElementLuminanceSource(tela)));
          return Promise.resolve(lettore.decode(bmp).getText());
        } catch (e) { return Promise.resolve(''); }
      };
    });
    var giro = function () {
      if (fermo) return;
      rileva().catch(function () { return ''; }).then(function (testo) {
        if (fermo) return;
        if (testo && trovato(testo) === false) { setTimeout(giro, 250); return; }
        if (testo) return;
        setTimeout(giro, 200);
      });
    };
    pronto.then(function () {
      return navigator.mediaDevices.getUserMedia({ video: { facingMode: 'environment' }, audio: false });
    }).then(function (s) {
      if (fermo) { s.getTracks().forEach(function (t) { t.stop(); }); return; }
      flusso = s; video.srcObject = s; video.setAttribute('playsinline', ''); video.muted = true;
      return video.play().then(giro);
    }).catch(function (e) {
      ferma();
      if (errore) errore(e && e.name === 'NotAllowedError' ? 'Permesso della fotocamera negato: consentilo nelle impostazioni del browser.'
        : (e && e.message) || 'Fotocamera non disponibile.');
    });
    return ferma;
  };
  var CV_RE = /\/cv\/GV-[0-9A-Z]{4}-[0-9A-Z]{2}/i;
  window.getvingoQrCornice = function (testo) { return CV_RE.test(testo || ''); };

  // pagina Leggi senza cornice: si inquadra il QR e si va alla sua lettura (subito = registra senza foto)
  var sc = document.querySelector('[data-cv-scan]');
  if (sc) {
    var vid = sc.querySelector('video'), scSt = sc.querySelector('[data-cv-scan-stato]');
    var avvia = sc.querySelector('[data-cv-scan-avvia]');
    var parti = function () {
      avvia.hidden = true; sc.classList.add('attivo');
      scSt.textContent = 'Inquadra il QR dell’adesivo sul parabrezza…';
      var stop = window.getvingoScansionaQr(vid, function (testo) {
        if (!window.getvingoQrCornice(testo)) { scSt.textContent = 'Questo QR non è di una Cornice VIN.'; return false; }
        stop(); if (navigator.vibrate) navigator.vibrate(40);
        scSt.textContent = 'Letto: apro il veicolo…';
        var u = new URL(testo, location.href);
        u.searchParams.set('subito', '1');
        location.href = u.pathname + u.search;
      }, function (msg) { scSt.textContent = msg; avvia.hidden = false; sc.classList.remove('attivo'); });
    };
    avvia.addEventListener('click', parti);
    if (sc.hasAttribute('data-cv-scan-subito')) parti();
  }

  // ---------------------------------------------------------------- lettura della Cornice VIN
  var f = document.querySelector('form[data-cv-leggi]');
  if (f) {
    var stato = f.querySelector('[data-cv-stato]'), anteprima = f.querySelector('[data-cv-anteprima]');
    var bottone = f.querySelector('[data-cv-invia]'), senza = f.querySelector('[data-cv-senza-foto]');
    var riprova = f.querySelector('[data-cv-riprova]'), qr = f.querySelector('input[name=qr]');
    var serveFoto = f.hasAttribute('data-serve-foto');
    var foto = null, posizione = null, gpsFinito = false;
    var scrivi = function (t, errore) { stato.textContent = t; stato.classList.toggle('errore', !!errore); };
    var pronto = function () {
      var ok = (foto || (!serveFoto && qr.value)) && (posizione || demo);
      bottone.disabled = !ok;
      if (senza) senza.disabled = !(posizione || demo);
    };
    // il GPS parte subito, mentre si inquadra: quando si preme Invia la posizione di solito è già pronta
    var gps = function () {
      if (demo) { gpsFinito = true; pronto(); return; }
      if (riprova) riprova.hidden = true;
      scrivi('Rilevo la posizione…');
      window.getvingoPosizioneEsatta(function (p) {
        posizione = p; gpsFinito = true;
        scrivi('Posizione ±' + Math.round(p.coords.accuracy) + ' m' + (foto || qr.value ? ' · pronto' : ' · ora scatta la foto'));
        pronto();
      }, function (e) {
        gpsFinito = true;
        scrivi(window.getvingoMotivoPosizione(e, 'registrare la lettura'), true);
        if (riprova) riprova.hidden = false;
        pronto();
      }, function (acc) { scrivi(window.getvingoTestoAvanza(acc)); });
    };
    // arrivati dal lettore del QR con una cornice già certificata: si registra da sola appena c'è la posizione
    var subito = f.hasAttribute('data-cv-subito') && senza;
    var provaSubito = function () { if (subito && (posizione || demo)) { subito = false; spedisci(false); } };
    gps();
    if (riprova) riprova.addEventListener('click', gps);
    f.querySelector('[data-cv-foto]').addEventListener('change', function (e) {
      var file = e.target.files && e.target.files[0];
      if (!file) return;
      scrivi('Preparo la foto…');
      riduci(file).then(function (r) {
        foto = r.blob;
        anteprima.src = URL.createObjectURL(r.blob); anteprima.hidden = false;
        return qr.value ? '' : leggiQr(r.img);
      }).then(function (letto) {
        if (letto) qr.value = letto;
        scrivi(posizione || demo ? 'Foto pronta' + (letto ? ' · QR letto' : '') + ': invia' : 'Foto pronta · aspetto la posizione…');
        pronto();
      }).catch(function () { scrivi('Non riesco ad aprire la foto: riprova.', true); });
    });
    var spedisci = function (conFoto) {
      var dati = new FormData(f);
      dati.delete('foto');
      if (conFoto && foto) dati.append('foto', foto, 'cornice.jpg');
      if (posizione) {
        dati.set('lat', posizione.coords.latitude); dati.set('lon', posizione.coords.longitude);
        dati.set('acc', Math.round(posizione.coords.accuracy));
      }
      bottone.disabled = true; if (senza) senza.disabled = true;
      bottone.classList.add('in-corso');
      scrivi(conFoto && foto ? 'Controllo l’adesivo e la targhetta…' : 'Registro la lettura…');
      invia(f.action, dati).then(function (j) { location.href = j.url; }).catch(function (err) {
        bottone.classList.remove('in-corso');
        scrivi(err.message || 'Non riesco a inviare: controlla la rete e riprova.', true);
        pronto();
      });
    };
    f.addEventListener('submit', function (e) { e.preventDefault(); spedisci(true); });
    var conta = 0, attesa = setInterval(function () {
      if (!subito || ++conta > 150) { clearInterval(attesa); return; }
      provaSubito();
    }, 200);
    if (senza) senza.addEventListener('click', function () { spedisci(false); });
  }

  // ---------------------------------------------------------------- scansione del DDT d'ingresso
  var d = document.querySelector('form[data-cv-ingresso]');
  if (d) {
    var file = [], elenco = d.querySelector('[data-cv-file]'), st = d.querySelector('[data-cv-stato]');
    var go = d.querySelector('[data-cv-invia]');
    var mostra = function () {
      elenco.innerHTML = '';
      file.forEach(function (x, k) {
        var li = document.createElement('li');
        li.textContent = (x.type === 'application/pdf' ? 'PDF · ' : 'Foto · ') + (x.name || 'pagina ' + (k + 1));
        var tg = document.createElement('button'); tg.type = 'button'; tg.textContent = 'Togli'; tg.className = 'pz-btn-chiaro';
        tg.addEventListener('click', function () { file.splice(k, 1); mostra(); });
        li.appendChild(tg); elenco.appendChild(li);
      });
      go.disabled = !file.length;
    };
    d.querySelectorAll('input[type=file]').forEach(function (inp) {
      inp.addEventListener('change', function () {
        var nuovi = Array.prototype.slice.call(inp.files || []);
        inp.value = '';
        Promise.all(nuovi.map(function (x) {
          if (x.type === 'application/pdf') return Promise.resolve(x);
          return riduci(x, 2000).then(function (r) { var b = r.blob; b.name = x.name || 'pagina.jpg'; return b; });
        })).then(function (pronti) { file = file.concat(pronti).slice(0, 10); mostra(); });
      });
    });
    // 18/12/2026: senza assistente le foto le legge il telefono (Tesseract, come il lettore del VIN) e al server
    // arriva il testo; i PDF vanno al server, che legge il loro testo
    var senzaIa = d.hasAttribute('data-cv-senza-ia');
    var TESSERACT = 'https://cdn.jsdelivr.net/npm/tesseract.js@5.1.1/dist/tesseract.min.js';
    var caricaOcr = function () {
      if (window.Tesseract) return Promise.resolve();
      return new Promise(function (ok, no) {
        var sc = document.createElement('script'); sc.src = TESSERACT; sc.onload = ok;
        sc.onerror = function () { no(new Error('Lettore del testo non scaricato: controlla la rete e riprova.')); };
        document.head.appendChild(sc);
      });
    };
    var leggiFoto = function (foto) {
      if (!senzaIa || !foto.length) return Promise.resolve('');
      return caricaOcr().then(function () { return Tesseract.createWorker('eng'); }).then(function (w) {
        return w.setParameters({ tessedit_char_whitelist: 'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789/-.: ' }).then(function () {
          var testi = [];
          return foto.reduce(function (p, x, k) {
            return p.then(function () {
              st.textContent = 'Leggo la pagina ' + (k + 1) + ' di ' + foto.length + ' sul telefono…';
              return w.recognize(x).then(function (r) { testi.push(r.data.text || ''); });
            });
          }, Promise.resolve()).then(function () { w.terminate(); return testi.join('\n'); });
        });
      });
    };
    d.addEventListener('submit', function (e) {
      e.preventDefault();
      var dati = new FormData();
      dati.append('sede_id', d.querySelector('[name=sede_id]').value);
      var foto = file.filter(function (x) { return x.type !== 'application/pdf'; });
      file.forEach(function (x, k) {
        if (senzaIa && x.type !== 'application/pdf') return;  // la foto resta sul telefono: va solo il testo letto
        dati.append('file', x, x.name || (x.type === 'application/pdf' ? 'ddt.pdf' : 'pagina-' + (k + 1) + '.jpg'));
      });
      go.disabled = true; go.classList.add('in-corso');
      st.classList.remove('errore');
      st.textContent = senzaIa ? 'Leggo il DDT…' : 'Leggo il DDT: di solito servono 10–30 secondi…';
      leggiFoto(foto).then(function (testo) {
        if (senzaIa) { dati.append('testo', testo); dati.append('senza_ia', '1'); st.textContent = 'Cerco i telai…'; }
        return invia(d.action, dati);
      }).then(function (j) { location.href = j.url; }).catch(function (err) {
        go.disabled = false; go.classList.remove('in-corso');
        st.textContent = err.message; st.classList.add('errore');
      });
    });
  }

  // tabella di controllo dei telai: la riga tolta si spegne
  document.querySelectorAll('[data-cv-riga] input[type=checkbox]').forEach(function (c) {
    var riga = c.closest('[data-cv-riga]');
    var su = function () { riga.classList.toggle('spenta', !c.checked); };
    c.addEventListener('change', su); su();
  });
})();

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
    d.addEventListener('submit', function (e) {
      e.preventDefault();
      var dati = new FormData();
      dati.append('sede_id', d.querySelector('[name=sede_id]').value);
      file.forEach(function (x, k) { dati.append('file', x, x.name || (x.type === 'application/pdf' ? 'ddt.pdf' : 'pagina-' + (k + 1) + '.jpg')); });
      go.disabled = true; go.classList.add('in-corso');
      st.classList.remove('errore');
      st.textContent = 'Leggo il DDT: di solito servono 10–30 secondi…';
      invia(d.action, dati).then(function (j) { location.href = j.url; }).catch(function (err) {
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

// 13/12/2026, richiesta dell'utente: per proseguire serve la posizione ESATTA, non quella approssimativa
// (iPhone con "Posizione esatta" spenta, Android con la sola rete: errori di chilometri). Poi, stesso giorno:
// "la posizione con la precisione maggiore possibile, altrimenti la localizzazione nel piazzale non serve".
// Si ascolta il GPS e si tiene la lettura migliore: a GETVINGO_PRECISIONE_OTTIMA m (o meno) si chiude subito;
// sotto GETVINGO_PRECISIONE_MAX m (stesso valore di servizi.PRECISIONE_MAX_M, che il server ricontrolla) si
// aspetta ancora qualche secondo perché il GPS affina; dopo 30 secondi senza, errore con codice 4.
window.GETVINGO_PRECISIONE_MAX = 20;
window.GETVINGO_PRECISIONE_OTTIMA = 5;
// 17/12/2026, richiesta dell'utente: "mantieni la precisione GPS ma rendi più veloce il tracciamento". Stesse soglie
// (entro GETVINGO_PRECISIONE_MAX m, meglio GETVINGO_PRECISIONE_OTTIMA), ma: un solo ascolto del GPS per pagina, acceso
// appena si apre una pagina che ne avrà bisogno (getvingoGpsAvvia); una lettura precisa degli ultimi 15 secondi si
// riusa subito (anche dalla pagina prima, sessionStorage); per affinare si aspetta 1 s sotto i 10 m e 2 s fino ai 20.
window.GETVINGO_GPS_FRESCA_MS = 15000;
(function () {
  var id = null, ultima = null, ascolti = [], spegni = null, caldo = false, CHIAVE = 'getvingo-gps';
  var copia = function (lat, lon, acc, at) { return { coords: { latitude: lat, longitude: lon, accuracy: acc }, timestamp: at }; };
  var salva = function (p) {
    if (!ultima || p.coords.accuracy <= ultima.coords.accuracy || Date.now() - ultima.timestamp > 5000) {
      ultima = copia(p.coords.latitude, p.coords.longitude, p.coords.accuracy, Date.now());
      if (ultima.coords.accuracy <= window.GETVINGO_PRECISIONE_MAX) {
        try { sessionStorage.setItem(CHIAVE, JSON.stringify([ultima.coords.latitude, ultima.coords.longitude, ultima.coords.accuracy, ultima.timestamp])); } catch (e) {}
      }
    }
  };
  var ferma = function () {
    if (id !== null && !ascolti.length && !caldo) { navigator.geolocation.clearWatch(id); id = null; }
  };
  var accendi = function () {
    if (id !== null || !navigator.geolocation) return;
    id = navigator.geolocation.watchPosition(function (p) {
      salva(p);
      ascolti.slice().forEach(function (a) { a.lettura(p); });
    }, function (e) {
      ascolti.slice().forEach(function (a) { a.errore(e); });
      if (e.code === 1) { id = null; }
    }, { enableHighAccuracy: true, maximumAge: 0, timeout: 30000 });
  };
  // la lettura precisa più recente (questa pagina o la precedente), se ha meno di maxEta ms
  window.getvingoGpsRecente = function (maxEta) {
    var r = ultima;
    if (!r) { try { var x = JSON.parse(sessionStorage.getItem(CHIAVE) || 'null'); if (x) r = copia(x[0], x[1], x[2], x[3]); } catch (e) {} }
    return r && r.coords.accuracy <= window.GETVINGO_PRECISIONE_MAX && Date.now() - r.timestamp <= (maxEta || window.GETVINGO_GPS_FRESCA_MS) ? r : null;
  };
  // GPS acceso in anticipo per durata ms (si spegne prima se la pagina va in secondo piano)
  window.getvingoGpsAvvia = function (durata) {
    caldo = true;
    accendi();
    clearTimeout(spegni);
    spegni = setTimeout(function () { caldo = false; ferma(); }, durata || 120000);
  };
  document.addEventListener('visibilitychange', function () { if (document.hidden) { clearTimeout(spegni); caldo = false; ferma(); } });
  window._getvingoGpsAscolta = function (a) { ascolti.push(a); accendi(); return function () { ascolti = ascolti.filter(function (x) { return x !== a; }); ferma(); }; };
})();
window.getvingoPosizioneEsatta = function (ok, ko, avanza) {
  if (!navigator.geolocation) { ko({ code: 2 }); return; }
  var recente = window.getvingoGpsRecente();
  if (recente && recente.coords.accuracy <= 10) { setTimeout(function () { ok(recente); }, 0); return; }
  var migliore = recente, finito = false, togli = null, timer = null, affina = null, attesa = null;
  var fine = function (esito, dato) {
    if (finito) return;
    finito = true;
    if (togli) togli();
    clearTimeout(timer); clearTimeout(affina);
    esito(dato);
  };
  var valuta = function () {
    var acc = migliore.coords.accuracy;
    if (acc <= window.GETVINGO_PRECISIONE_OTTIMA) return fine(ok, migliore);
    var serve = acc <= 10 ? 1000 : (acc <= window.GETVINGO_PRECISIONE_MAX ? 2000 : null);
    if (serve !== null && (attesa === null || serve < attesa)) {  // buona: ancora un attimo per affinarla
      clearTimeout(affina); attesa = serve;
      affina = setTimeout(function () { fine(ok, migliore); }, serve);
    }
    if (avanza) avanza(Math.round(acc), acc <= window.GETVINGO_PRECISIONE_MAX);
  };
  togli = window._getvingoGpsAscolta({
    lettura: function (p) { if (!migliore || p.coords.accuracy <= migliore.coords.accuracy) migliore = p; valuta(); },
    errore: function (e) { if (e.code === 1 || !migliore) fine(ko, e); }  // negata (o nessuna lettura): inutile aspettare
  });
  if (migliore) valuta();
  timer = setTimeout(function () {
    if (migliore && migliore.coords.accuracy <= window.GETVINGO_PRECISIONE_MAX) return fine(ok, migliore);
    fine(ko, migliore ? { code: 4, precisione: Math.round(migliore.coords.accuracy) } : { code: 3 });
  }, 30000);
};
window.getvingoMotivoPosizione = function (e, verbo) {
  verbo = verbo || 'proseguire';
  if (e && e.code === 4) {
    return 'Posizione approssimativa (±' + e.precisione + ' m): per ' + verbo + ' serve quella esatta. ' +
      'iPhone: Impostazioni → Privacy e sicurezza → Localizzazione → Safari (o Getvingo) → attiva “Posizione esatta”. ' +
      'Android: Impostazioni → Posizione → attiva “Precisione della posizione”. Poi riprova, meglio all’aperto.';
  }
  return { 1: 'Hai negato l’accesso alla posizione: senza non si può ' + verbo + '. Consentila nelle impostazioni del browser e riprova.',
           2: 'Posizione non disponibile: attiva il GPS / la localizzazione del telefono.',
           3: 'Il GPS non ha risposto in tempo: spostati all’aperto e riprova.' }[e && e.code] ||
         'Posizione non disponibile: attiva il GPS / la localizzazione del telefono.';
};
window.getvingoTestoAvanza = function (acc) {
  return acc <= window.GETVINGO_PRECISIONE_MAX ? 'Posizione ±' + acc + ' m: la affino ancora un momento…'
    : 'Posizione ancora approssimativa (±' + acc + ' m): aspetto il GPS preciso (entro ' + window.GETVINGO_PRECISIONE_MAX + ' m)…';
};
window.getvingoScriviPrecisione = function (form, p) {
  var acc = form.querySelector('input[name=acc]');
  if (!acc) { acc = document.createElement('input'); acc.type = 'hidden'; acc.name = 'acc'; form.appendChild(acc); }
  acc.value = Math.round(p.coords.accuracy);
};

// GPS acceso in anticipo dove servirà la posizione: conferma d'arrivo, tocco, DDT multiplo
// (chiede il permesso se manca); home e Cerca del telefono solo se il permesso c'è già (niente richieste a sorpresa)
(function () {
  if (!navigator.geolocation || document.body.hasAttribute('data-demo')) return;
  var serve = document.querySelector('form[data-gps-obbligatorio], #form-tocco, [data-gps-presto]');
  if (!serve) return;
  if (!serve.hasAttribute('data-gps-presto')) { window.getvingoGpsAvvia(120000); return; }
  if (!navigator.permissions || serve.offsetParent === null) return;  // nascosto (es. home da computer)
  navigator.permissions.query({ name: 'geolocation' }).then(function (st) {
    if (st.state === 'granted') window.getvingoGpsAvvia(60000);
  }).catch(function () {});
})();

(function () {
  // Posizione: si chiede solo al tocco NFC (tocco.html) e alla conferma d'arrivo. Gli altri moduli
  // non la chiedono: il server usa quella rilevata all'ultimo tocco (routes._coord).
  var demo = document.body.hasAttribute('data-demo');

  // Dati fiscali che seguono il tipo di luogo: sede della concessionaria = niente; cliente = P. IVA facoltativa
  document.querySelectorAll('[data-fiscali-per-tipo]').forEach(function (box) {
    var form = box.closest('form');
    var aggiorna = function () {
      var t = form.querySelector('[name=tipo]:checked, select[name=tipo]');
      var tipo = t ? t.value : '';
      box.hidden = tipo === 'propria';
      box.querySelector('[data-piva-facoltativa]').hidden = tipo !== 'cliente';
    };
    form.querySelectorAll('[name=tipo]').forEach(function (el) { el.addEventListener('change', aggiorna); });
    aggiorna();
  });

  // 13/12/2026 sera, richiesta dell'utente: sede secondaria di un partner → solo partner, nome e indirizzo.
  // Tipo, dati fiscali e firma (data-solo-principale) spariscono e non si inviano; il tipo segue il partner scelto
  document.querySelectorAll('[data-struttura]').forEach(function (box) {
    var form = box.closest('form'), scelta = box.querySelector('select[name=principale_id]');
    var aggiorna = function () {
      var r = box.querySelector('[name=struttura]:checked'), sec = !!r && r.value === 'secondaria';
      form.querySelectorAll('[data-solo-principale]').forEach(function (el) {
        el.hidden = sec;
        el.querySelectorAll('input, select, textarea').forEach(function (c) { if (c.name !== 'tipo') c.disabled = sec; });
      });
      form.querySelectorAll('[data-solo-secondaria]').forEach(function (el) {
        el.hidden = !sec;
        el.querySelectorAll('input, select, textarea').forEach(function (c) { c.disabled = !sec; });
      });
      scelta.required = sec;
      var opz = scelta.options[scelta.selectedIndex];
      if (sec && opz && opz.dataset.tipo) {
        var t = form.querySelector('[name=tipo][value="' + opz.dataset.tipo + '"]');
        if (t) { t.checked = true; t.dispatchEvent(new Event('change', { bubbles: true })); }
      }
    };
    box.querySelectorAll('[name=struttura]').forEach(function (el) { el.addEventListener('change', aggiorna); });
    scelta.addEventListener('change', aggiorna);
    aggiorna();
  });

  // Marca e modello: "volkswagen golf" → "Volkswagen", "Golf". Si propone una volta; se poi lo si corregge
  // (es. BMW, e-tron) resta come scritto
  document.querySelectorAll('input[data-formato=nome]').forEach(function (el) {
    var formatta = function (t) {
      return t.trim().replace(/\s+/g, ' ').toLowerCase().replace(/(^|[\s\-\/])(\S)/g, function (m, p, c) { return p + c.toUpperCase(); });
    };
    el.addEventListener('blur', function () {
      if (el.dataset.corretto || !el.value.trim()) return;
      var f = formatta(el.value);
      if (f !== el.value) { el.value = f; el.dataset.formattato = f; }
    });
    el.addEventListener('input', function () {
      if (el.dataset.formattato && el.value !== el.dataset.formattato) el.dataset.corretto = '1';
    });
  });

  // Conferma tattile dopo un'azione riuscita
  if (document.querySelector('[data-vibra=ok]') && navigator.vibrate) navigator.vibrate(60);

  // Causale suggerita dal tipo di destinazione (solo finché l'utente non la cambia a mano)
  var dest = document.getElementById('destinazione');
  var causale = document.getElementById('causale');
  var riepilogo = document.querySelector('[data-riepilogo]');
  var toccata = false;
  var SUGGERITE = { propria: 'Trasferimento interno', carrozzeria: 'Invio lavorazione', officina: 'Invio lavorazione',
                    altro: 'Invio lavorazione', allestitore: 'Invio lavorazione', esposizione: 'Conto esposizione',
                    concessionario: 'Conto visione', rivenditore: 'Conto visione', cliente: 'Consegna a cliente' };
  if (causale) causale.addEventListener('change', function () { toccata = true; });
  function aggiorna(suggerisci) {
    if (!dest) return;
    var opt = dest.options[dest.selectedIndex];
    var tipo = opt && opt.dataset.tipo;
    if (suggerisci === true && !toccata && causale && SUGGERITE[tipo]) causale.value = SUGGERITE[tipo];
    if (riepilogo) {
      riepilogo.textContent = opt && opt.value ? 'verso ' + opt.text : 'scegli prima la destinazione';
    }
  }
  if (dest) { dest.addEventListener('change', function () { aggiorna(true); interno(); }); aggiorna(false); }

  // 11/12/2026: DDT da ritirare, "Assegna il ritiro a": oltre ai dipendenti solo le persone del fornitore da cui
  // parte l'auto e di quello di destinazione (che può venire a prendersela)
  function soloPersoneDeiLuoghi() {
    if (!dest) return;
    var form = dest.closest('form'), sel = form && form.querySelector('select[name=assegnato_id]');
    if (!sel) return;
    var ok = [form.dataset.partenzaSede || '', dest.value];
    sel.querySelectorAll('optgroup[data-sede]').forEach(function (g) {
      // 15/12/2026: il partner va bene anche se la partenza o la destinazione è una sua sede secondaria
      var sedi = (g.dataset.sedi || g.dataset.sede).split(' ');
      var si = sedi.some(function (s) { return ok.indexOf(s) >= 0; });
      g.hidden = !si; g.disabled = !si;
    });
    var scelta = sel.options[sel.selectedIndex];
    if (scelta && scelta.parentNode.disabled) sel.value = '';
  }
  if (dest) { dest.addEventListener('change', soloPersoneDeiLuoghi); soloPersoneDeiLuoghi(); }

  // 23/11/2026: tra sedi e piazzali della concessionaria è un trasferimento interno: la lavorazione non si chiede
  // (il server mette comunque causale "Trasferimento interno" e lavorazione "Nessuna")
  function interno() {
    var lavSel = document.getElementById('lavorazione'); if (!dest || !lavSel) return;
    var form = dest.closest('form'), opt = dest.options[dest.selectedIndex];
    var si = !!(form && form.dataset.partenzaPropria && opt && opt.dataset.tipo === 'propria');
    var noteC = document.getElementById('lavorazione-note');
    [lavSel.closest('label'), noteC && noteC.closest('label')].forEach(function (l) { if (l) l.hidden = si; });
    if (si) { lavSel.value = 'Nessuna (solo trasferimento)'; if (causale) causale.value = 'Trasferimento interno'; if (noteC) { noteC.value = ''; noteC.required = false; } }
  }
  interno();

  // dettagli della lavorazione: obbligatori, tranne per il solo trasferimento
  var lav = document.getElementById('lavorazione'), note = document.getElementById('lavorazione-note');
  function obbligoNote() {
    var nessuna = lav.value === 'Nessuna (solo trasferimento)';
    note.required = !nessuna;
    document.querySelectorAll('[data-se-nessuna]').forEach(function (s) { s.textContent = nessuna ? '(non serve per il solo trasferimento)' : '(obbligatori)'; });
  }
  if (lav && note) { lav.addEventListener('change', obbligoNote); obbligoNote(); }

  // Panoramica: elementi in entrata uno dopo l'altro e numeri che contano fino al valore
  var panoramica = document.querySelector('.panoramica');
  if (panoramica) {
    ['.riquadri a', '.oggi-voce', '.titolo-gruppo, .da-fare .voce'].forEach(function (sel) {
      panoramica.querySelectorAll(sel).forEach(function (el, n) {
        el.style.setProperty('--ritardo', Math.min(n * 0.06, 0.9) + 's');
        var barra = el.querySelector('.barra-stato');
        if (barra) barra.style.setProperty('--ritardo', (0.2 + n * 0.06) + 's');
      });
    });
    if (!window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      panoramica.querySelectorAll('[data-conta]').forEach(function (el) {
        var fine = parseInt(el.dataset.conta, 10), inizio = null, durata = 700;
        if (!fine) return;
        el.textContent = '0';
        function passo(t) {
          if (inizio === null) inizio = t;
          var k = Math.min((t - inizio) / durata, 1);
          el.textContent = Math.round(fine * (1 - Math.pow(1 - k, 3)));
          if (k < 1) requestAnimationFrame(passo);
        }
        requestAnimationFrame(passo);
      });
    }
  }

  // Riquadri apribili (es. Preparazione): un tocco sullo sfondo apre la scheda; pulsanti, campi e link restano i loro
  document.querySelectorAll('[data-apri-url]').forEach(function (r) {
    r.addEventListener('click', function (e) {
      if (e.target.closest('a, button, input, select, textarea, label, summary, details, form')) return;
      if (window.getSelection && String(window.getSelection())) return;  // sta selezionando del testo
      location.href = r.dataset.apriUrl;
    });
  });

  // Niente zoom della pagina dal telefono (03/12/2026, richiesta dell'utente): iPhone ignora user-scalable=no del
  // viewport, quindi si ferma qui il pizzico; dentro una mappa lo zoom resta (lo fa la mappa, non la pagina)
  ['gesturestart', 'gesturechange'].forEach(function (tipo) {
    document.addEventListener(tipo, function (e) { e.preventDefault(); }, { passive: false });
  });
  document.addEventListener('touchmove', function (e) {
    if (e.touches && e.touches.length > 1 && !(e.target.closest && e.target.closest('.leaflet-container:not(.mappa-bloccata)'))) e.preventDefault();
  }, { passive: false });

  // Barra mini (14/12/2026, rifacimento Liquid Glass fase 1): dal telefono, scorrendo verso il basso la capsula delle
  // schede si restringe alle sole icone (html.barra-mini), tornando su o in cima si riapre. Soglie per non tremolare.
  (function () {
    if (!document.querySelector('.nav-basso')) return;
    var ultimo = window.scrollY, attesa = false, radice = document.documentElement;
    window.addEventListener('scroll', function () {
      if (attesa) return;
      attesa = true;
      requestAnimationFrame(function () {
        var y = window.scrollY, d = y - ultimo;
        if (y < 80 || d < -12) radice.classList.remove('barra-mini');
        else if (d > 12) radice.classList.add('barra-mini');
        if (Math.abs(d) > 12 || y < 80) ultimo = y;
        attesa = false;
      });
    }, { passive: true });
  })();

  // Mappe bloccate: si zooma con + e −; per trascinare o zoomare con rotella/dita si tocca prima la mappa.
  // Toccando fuori dalla mappa torna bloccata (la pagina scorre senza spostarla per sbaglio).
  window.bloccaMappa = function (mappa) {
    var el = mappa.getContainer(), comandi = ['dragging', 'touchZoom', 'doubleClickZoom', 'scrollWheelZoom', 'boxZoom', 'keyboard'];
    function imposta(attiva) {
      comandi.forEach(function (c) { if (mappa[c]) mappa[c][attiva ? 'enable' : 'disable'](); });
      el.classList.toggle('mappa-bloccata', !attiva);
    }
    imposta(false);
    mappa.on('click', function () { if (el.classList.contains('mappa-bloccata')) imposta(true); });
    document.addEventListener('pointerdown', function (e) { if (!el.contains(e.target)) imposta(false); });
  };

  // "Arrivato a destinazione": prima di inviare serve una posizione fresca del telefono
  // (il server chiude il DDT solo entro il raggio della destinazione)
  document.querySelectorAll('form[data-gps-obbligatorio]').forEach(function (f) {
    var errore = f.querySelector('[data-gps-errore]');
    f.addEventListener('submit', function (e) {
      if (e.defaultPrevented) return;  // conferma annullata (es. "Consegnata al cliente")
      if (f.dataset.posizione || demo) return;
      if (!navigator.geolocation) {  // telefono senza posizione: non si conferma
        e.preventDefault();
        if (errore) { errore.textContent = window.getvingoMotivoPosizione({ code: 2 }, 'confermare'); errore.hidden = false; }
        return;
      }
      e.preventDefault();
      e.stopImmediatePropagation();
      var bottone = e.submitter;
      if (bottone) bottone.classList.add('in-corso');
      if (errore) errore.hidden = true;
      // 13/12/2026: solo la posizione esatta (entro GETVINGO_PRECISIONE_MAX m), mai quella approssimativa
      window.getvingoPosizioneEsatta(function (p) {
        f.lat.value = p.coords.latitude; f.lon.value = p.coords.longitude;
        window.getvingoScriviPrecisione(f, p);
        f.dataset.posizione = '1';
        if (f.requestSubmit) f.requestSubmit(bottone); else f.submit();
      }, function (err) {
        if (bottone) bottone.classList.remove('in-corso');
        if (errore) { errore.textContent = window.getvingoMotivoPosizione(err, 'confermare'); errore.hidden = false; }
      }, function (acc) {
        if (errore) { errore.textContent = window.getvingoTestoAvanza(acc); errore.hidden = false; }
      });
    });
  });

  // Condividi il PDF del DDT: sul telefono si condivide il file (scaricato prima, perché la
  // condivisione deve partire subito dal tocco); altrimenti il link, oppure lo si copia
  document.querySelectorAll('[data-condividi-pdf]').forEach(function (b) {
    var url = new URL(b.dataset.condividiPdf, location.href).href, titolo = b.dataset.titolo, file = null;
    if (navigator.canShare && window.File) {
      fetch(url, { credentials: 'same-origin' }).then(function (r) { return r.ok ? r.blob() : null; }).then(function (blob) {
        var f = blob && new File([blob], b.dataset.nome, { type: 'application/pdf' });
        if (f && navigator.canShare({ files: [f] })) file = f;
      }).catch(function () {});
    }
    b.addEventListener('click', function () {
      if (file) { navigator.share({ files: [file], title: titolo }).catch(function () {}); return; }
      if (navigator.share) { navigator.share({ title: titolo, url: url }).catch(function () {}); return; }
      if (navigator.clipboard) navigator.clipboard.writeText(url).then(function () {
        var prima = b.innerHTML; b.textContent = 'Link copiato';
        setTimeout(function () { b.innerHTML = prima; }, 1800);
      });
    });
  });

  // Scarica PDF dall'app installata sul telefono (schermo intero, senza barra del browser): aprire il file
  // porterebbe in un visore senza via d'uscita. Lì si scarica in memoria e si apre la scheda di sistema
  // (Salva su File / Condividi); nel browser normale resta il download classico.
  var installata = (window.matchMedia && matchMedia('(display-mode: standalone)').matches) || navigator.standalone === true;
  document.querySelectorAll('[data-scarica-pdf]').forEach(function (a) {
    if (!installata || !(navigator.canShare && window.File)) return;
    var file = null;
    fetch(a.href, { credentials: 'same-origin' }).then(function (r) { return r.ok ? r.blob() : null; }).then(function (blob) {
      var f = blob && new File([blob], a.dataset.nome, { type: 'application/pdf' });
      if (f && navigator.canShare({ files: [f] })) file = f;
    }).catch(function () {});
    a.addEventListener('click', function (e) {
      e.preventDefault();
      if (file) { navigator.share({ files: [file] }).catch(function () {}); return; }
      var prima = a.innerHTML; a.textContent = 'Preparo il PDF…';
      setTimeout(function () { a.innerHTML = prima; }, 1500);
    });
  });
  // DDT appena chiuso: nel browser il PDF firmato si scarica da solo (nell'app installata resta il pulsante,
  // perché lì serve un tocco per aprire Salva su File)
  var subito = document.querySelector('[data-scarica-subito]');
  if (subito && !installata) {
    var copia = document.createElement('a');
    copia.href = subito.href; copia.download = subito.dataset.nome; copia.hidden = true;
    document.body.appendChild(copia); copia.click(); copia.remove();
  }
  // Esc chiude le pagine-riquadro (anteprima del DDT) come i pannelli
  var chiudiEsc = document.querySelector('[data-chiudi-esc]');
  if (chiudiEsc) document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && !/INPUT|TEXTAREA|SELECT/.test((document.activeElement || {}).tagName)) chiudiEsc.click();
  });

  // "In viaggio da …": parte dai secondi calcolati dal server e avanza da solo
  var contatori = document.querySelectorAll('[data-in-viaggio]');
  if (contatori.length) {
    var caricata = Date.now();
    var scrivi = function () {
      contatori.forEach(function (el) {
        var m = Math.floor((parseInt(el.dataset.inViaggio, 10) + (Date.now() - caricata) / 1000) / 60);
        el.textContent = m < 1 ? 'meno di un minuto' : m < 60 ? m + ' min'
          : m < 1440 ? Math.floor(m / 60) + ' h' + (m % 60 ? ' ' + (m % 60) + ' min' : '')
          : Math.floor(m / 1440) + ' g' + (Math.floor(m % 1440 / 60) ? ' ' + Math.floor(m % 1440 / 60) + ' h' : '');
      });
    };
    scrivi();
    setInterval(scrivi, 20000);
  }

  // Anello dell'avanzamento della preparazione: si riempie dal valore di prima a quello attuale
  document.querySelectorAll('[data-anello]').forEach(function (el) {
    var cerchio = el.querySelector('.anello-pieno'), testo = el.querySelector('[data-percento]');
    var da = parseInt(el.dataset.da, 10) || 0, a = parseInt(el.dataset.a, 10) || 0, giro = 326.73;
    var fermo = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    cerchio.style.transition = 'none';
    cerchio.style.strokeDashoffset = giro * (1 - da / 100);
    cerchio.getBoundingClientRect();  // applica subito il punto di partenza
    cerchio.style.transition = '';
    requestAnimationFrame(function () { cerchio.style.strokeDashoffset = giro * (1 - a / 100); });
    if (fermo || da === a) { testo.textContent = a + '%'; return; }
    var inizio = null;
    (function conta(t) {
      if (inizio === null) inizio = t;
      var k = Math.min((t - inizio) / 1100, 1);
      testo.textContent = Math.round(da + (a - da) * (1 - Math.pow(1 - k, 3))) + '%';
      if (k < 1) requestAnimationFrame(conta);
    })(performance.now());
    if (a === 100 && navigator.vibrate) navigator.vibrate([60, 60, 120]);
  });

  // Barre di avanzamento (lavorazioni esterne): partono vuote e si riempiono
  if (!window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
    var barre = document.querySelectorAll('[data-riempi]');
    barre.forEach(function (b) { b.style.width = '0%'; });
    requestAnimationFrame(function () { requestAnimationFrame(function () {
      barre.forEach(function (b) { b.style.width = b.dataset.riempi + '%'; });
    }); });
  }

  // "Scorri per confermare" (_macro.scorri): si trascina il pomello fino in fondo; un tocco secco non invia
  // (il pomello fa vedere che va trascinato). Con la tastiera, Invio sul pomello conferma.
  document.querySelectorAll('[data-scorri]').forEach(function (box) {
    var pomo = box.querySelector('.scorri-pomo'), riempi = box.querySelector('.scorri-riempi'), form = pomo.form;
    var x0 = null, max = 0, fatto = false;
    // computer col mouse: niente da trascinare, è un pulsante normale
    var mouse = window.matchMedia && matchMedia('(hover: hover) and (pointer: fine)').matches;
    if (mouse) { box.classList.add('come-pulsante'); box.querySelector('.scorri-testo span').textContent = box.dataset.pulsante; }
    function posa(dx) { pomo.style.transform = 'translateX(' + dx + 'px)'; riempi.style.width = (dx + pomo.offsetWidth + 8) + 'px'; }
    function indietro() { box.classList.add('torna'); posa(0); setTimeout(function () { box.classList.remove('torna'); }, 220); }
    function conferma() {
      if (fatto || !form) return;
      if (!form.checkValidity()) { form.reportValidity(); indietro(); return; }  // manca un campo obbligatorio
      fatto = true; max = box.clientWidth - pomo.offsetWidth - 12; box.classList.add('fatto'); posa(max);
      if (navigator.vibrate) navigator.vibrate(30);
      if (form.requestSubmit) form.requestSubmit(pomo); else form.submit();
      // posizione negata o errore prima dell'invio: il pomello torna indietro e si può riprovare
      var errore = form.querySelector('[data-gps-errore]');
      (function controlla() {
        if (errore && !errore.hidden) { fatto = false; box.classList.remove('fatto'); indietro(); return; }
        // firma col dito annullata (firma.js): il pomello torna indietro e si può riprovare
        if (form.dataset.firmaAnnullata) { delete form.dataset.firmaAnnullata; fatto = false; box.classList.remove('fatto'); indietro(); return; }
        if (fatto) setTimeout(controlla, 400);
      })();
    }
    pomo.addEventListener('pointerdown', function (e) {
      if (fatto || mouse) return;
      x0 = e.clientX; max = box.clientWidth - pomo.offsetWidth - 12;
      pomo.setPointerCapture(e.pointerId); box.classList.add('trascina');
    });
    pomo.addEventListener('pointermove', function (e) { if (x0 !== null) posa(Math.max(0, Math.min(max, e.clientX - x0))); });
    pomo.addEventListener('pointerup', function (e) {
      if (x0 === null) return;
      var dx = e.clientX - x0; x0 = null; box.classList.remove('trascina');
      if (dx >= max * 0.85) conferma(); else indietro();
    });
    pomo.addEventListener('pointercancel', function () { x0 = null; box.classList.remove('trascina'); indietro(); });
    pomo.addEventListener('click', function (e) {
      e.preventDefault();
      if (mouse || (e.detail === 0 && document.activeElement === pomo)) { conferma(); return; }  // mouse o tastiera
      if (!fatto) { box.classList.remove('suggerisci'); void box.offsetWidth; box.classList.add('suggerisci'); }
    });
  });

  // "Annulla" subito dopo un'azione dal telefono: sparisce allo scadere del tempo
  var annulla = document.querySelector('[data-annulla-subito]');
  if (annulla) setTimeout(function () { annulla.remove(); }, parseInt(annulla.dataset.annullaSubito, 10) * 1000);

  // Microfono accanto a un campo (_macro.detta)
  document.querySelectorAll('[data-detta]').forEach(function (b) {
    var campo = document.getElementById(b.dataset.detta);
    if (!campo || !window.DovinVoce) return;
    b.addEventListener('click', function () { DovinVoce.ascolta(b, function (testo) { campo.value = testo; campo.dispatchEvent(new Event('input')); }); });
  });

  // Nota a voce (_macro.nota_voce): si detta; senza dettatura compare il campo per scrivere
  document.querySelectorAll('[data-detta-mostra]').forEach(function (b) {
    var campo = document.getElementById(b.dataset.dettaMostra);
    b.addEventListener('click', function () {
      campo.hidden = false;
      if (window.DovinVoce && DovinVoce.supportato()) {
        DovinVoce.ascolta(b, function (testo) { campo.value = testo; });
      } else { campo.focus(); }
    });
  });

  // Campo obbligatorio dentro un riquadro chiuso: il riquadro si apre da solo per mostrarlo
  document.addEventListener('invalid', function (e) {
    var d = e.target.closest && e.target.closest('details');
    if (d && !d.open) d.open = true;
  }, true);

  // Tocca l'adesivo dalla home: su Android (Chrome) il telefono legge l'adesivo restando nell'app;
  // su iPhone basta avvicinarlo all'adesivo con lo schermo acceso (si apre il link da solo)
  // 20/11/2026: ogni tocco apre il foglio "Avvicina il telefono" a tutto schermo. Android/Chrome legge da qui;
  // iPhone non permette ai siti di leggere l'NFC (solo app native, Core NFC): il foglio spiega la lettura
  // dell'iPhone (notifica → Safari). App iPhone con lettura nativa: da fare (vedi CLAUDE.md)
  var IPHONE = /iP(hone|ad|od)/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  // 09/12/2026: dentro l'app iPhone (Capacitor) la lettura e la scrittura degli adesivi sono native (Core NFC,
  // GetvingoNfc in app-iphone/). Fuori dall'app è null e tutto resta come prima.
  var CAP = window.Capacitor;
  window.getvingoNfcApp = CAP && CAP.isNativePlatform && CAP.isNativePlatform() && CAP.getPlatform() === 'ios' && CAP.nativePromise
    ? function (metodo, opzioni) { return CAP.nativePromise('GetvingoNfc', metodo, opzioni || {}); } : null;
  // dove porta un adesivo letto: /t/<codice> oppure il link unico col numero di serie (scritto o letto dal telefono)
  function vaiAdesivo(link, seriale) {
    var m = (link || '').match(/\/t\/([A-Za-z0-9-]+)/);
    if (m) return '/t/' + m[1];
    var u = ((link || '').match(/[?&]uid=([0-9A-Fa-f]{8,20})/) || [])[1] || (seriale || '').replace(/:/g, '');
    return u ? '/t?uid=' + encodeURIComponent(u) : null;
  }
  function foglioNfc() {
    var f = document.createElement('div');
    f.className = 'foglio-nfc'; f.setAttribute('role', 'dialog'); f.setAttribute('aria-modal', 'true');
    f.innerHTML = '<div class="foglio-nfc-carta">' +
      '<span class="onde-nfc grande" aria-hidden="true"><i></i><i></i><i></i><svg class="icona"><use href="#i-nfc"/></svg></span>' +
      '<b class="foglio-nfc-titolo"></b><p class="foglio-nfc-testo"></p><p class="foglio-nfc-nota tenue piccolo" hidden></p>' +
      '<button type="button" class="btn secondario foglio-nfc-chiudi">Annulla</button></div>';
    document.body.appendChild(f);
    return f;
  }
  document.querySelectorAll('[data-leggi-nfc]').forEach(function (b) {
    b.addEventListener('click', function () {
      if (window.getvingoNfcApp) {  // app iPhone: la finestra "Pronto per la scansione" è quella di sistema
        window.getvingoNfcApp('leggi').then(function (r) {
          var vai = vaiAdesivo(r.link, r.uid);
          if (vai) location.href = vai;
          else if (window.getvingoAvviso) window.getvingoAvviso('Questo adesivo non è di Getvingo.', 'errore');
        }, function (err) {
          if (err && err.code !== 'ANNULLATO' && window.getvingoAvviso) window.getvingoAvviso(err.message || 'Adesivo non letto', 'errore');
        });
        return;
      }
      var f = foglioNfc(), titolo = f.querySelector('.foglio-nfc-titolo'), testo = f.querySelector('.foglio-nfc-testo'),
          nota = f.querySelector('.foglio-nfc-nota'), ferma = window.AbortController ? new AbortController() : null;
      function chiudi() { if (ferma) ferma.abort(); f.remove(); document.removeEventListener('keydown', esc); }
      function esc(e) { if (e.key === 'Escape') chiudi(); }
      f.querySelector('.foglio-nfc-chiudi').addEventListener('click', chiudi);
      f.addEventListener('click', function (e) { if (e.target === f) chiudi(); });  // tocco fuori dalla carta
      document.addEventListener('keydown', esc);
      titolo.textContent = 'Avvicina il telefono all’adesivo';
      if ('NDEFReader' in window) {
        testo.textContent = 'Appoggia il retro del telefono sull’adesivo.';
        var lettore = new NDEFReader();
        lettore.scan(ferma ? { signal: ferma.signal } : {}).then(function () {
          lettore.onreading = function (e) {
            var vai = null;
            e.message.records.forEach(function (r) {
              if (vai || (r.recordType !== 'url' && r.recordType !== 'absolute-url')) return;
              var link = new TextDecoder().decode(r.data);
              // link unico (20/11/2026): numero di serie scritto dall'adesivo o, se manca, letto dal telefono
              if (/\/t\//.test(link) || /\/t\/?(\?|$)/.test(link)) vai = vaiAdesivo(link, e.serialNumber);
            });
            if (vai) { if (navigator.vibrate) navigator.vibrate(60); titolo.textContent = 'Adesivo letto'; location.href = vai; }
          };
        }).catch(function (err) {
          if (err && err.name === 'AbortError') return;
          titolo.textContent = 'NFC non attivo';
          testo.textContent = err && err.name === 'NotAllowedError'
            ? 'Consenti a Getvingo di usare l’NFC (lucchetto accanto all’indirizzo → Autorizzazioni) e riprova.'
            : 'Attiva l’NFC nelle impostazioni del telefono (Connessioni → NFC) e riprova.';
        });
      } else if (IPHONE) {
        testo.textContent = 'Sblocca l’iPhone e avvicina la parte alta all’adesivo, poi tocca la notifica che compare in alto.';
        if (navigator.standalone) { nota.hidden = false; nota.textContent = 'La pagina dell’auto si apre in Safari: la prima volta accedi anche lì.'; }
      } else {
        testo.textContent = 'Con l’NFC acceso, avvicina il telefono all’adesivo e tocca la notifica.';
        nota.hidden = false; nota.textContent = 'Per leggere l’adesivo da qui apri Getvingo con Chrome.';
      }
    });
  });

  // Finestra di conferma unica: [data-conferma="Domanda? Cosa succede."] su un modulo, un pulsante o un collegamento.
  // Il pulsante della finestra porta il nome dell'azione; rosso se cancella, toglie o sospende qualcosa.
  (function () {
    function chiedi(testo, nome, poi) {
      if (!window.HTMLDialogElement || !document.createElement('dialog').showModal) { if (window.confirm(testo)) poi(); return; }
      var taglio = testo.indexOf('? '), d = document.createElement('dialog');
      d.className = 'foglio conferma'; d.setAttribute('aria-labelledby', 'conferma-t');
      d.innerHTML = '<h2 id="conferma-t"></h2><p></p><div class="conferma-azioni"><button type="button" class="btn" value="no">Annulla</button><button type="button" class="btn" value="si"></button></div>';
      d.querySelector('h2').textContent = taglio < 0 ? testo : testo.slice(0, taglio + 1);
      var p = d.querySelector('p'); p.textContent = taglio < 0 ? '' : testo.slice(taglio + 2); p.hidden = taglio < 0;
      var si = d.querySelector('[value=si]'), no = d.querySelector('[value=no]');
      si.textContent = nome || 'Conferma';
      si.classList.add(/^(elimin|togli|svuot|cancell|sospend|spegn|annull)/i.test(testo) ? 'pericolo' : 'primario');
      no.textContent = /^annulla/i.test(si.textContent) ? 'Indietro' : 'Annulla';
      si.addEventListener('click', function () { d.close(); poi(); });
      no.addEventListener('click', function () { d.close(); });
      d.addEventListener('close', function () { d.remove(); });
      document.body.appendChild(d); d.showModal(); no.focus();
    }
    function nomeDi(el) {
      var t = el ? (el.textContent || '').replace(/\s+/g, ' ').trim() : '';
      return t.length > 1 && t.length < 34 ? t : (el && el.getAttribute('aria-label')) || '';
    }
    document.addEventListener('submit', function (e) {
      var f = e.target, b = e.submitter, chi = b && b.dataset.conferma ? b : f;
      if (f.dataset.confermato) { delete f.dataset.confermato; return; }
      if (!chi.dataset.conferma || (chi.dataset.confermaSalvo && f.dataset[chi.dataset.confermaSalvo])) return;
      e.preventDefault(); e.stopImmediatePropagation();
      chiedi(chi.dataset.conferma, nomeDi(b), function () {
        f.dataset.confermato = '1';
        if (f.requestSubmit) f.requestSubmit(b || undefined); else if (b) b.click(); else f.submit();
      });
    }, true);
    document.addEventListener('click', function (e) {
      var a = e.target.closest && e.target.closest('a[data-conferma]');
      if (!a) return;
      e.preventDefault(); e.stopImmediatePropagation();
      chiedi(a.dataset.conferma, nomeDi(a), function () { location.href = a.href; });
    }, true);
  })();

  // Evita doppio invio (doppio DDT) se si tocca due volte il bottone
  // (non si disabilita il bottone: il suo name/value, es. "predisponi", deve arrivare al server)
  document.querySelectorAll('form[data-una-volta]').forEach(function (f) {
    f.addEventListener('submit', function (e) {
      if (f.dataset.inviato) { e.preventDefault(); return; }
      f.dataset.inviato = '1';
      if (e.submitter) e.submitter.classList.add('in-corso');
    });
  });

  // Filtri ripiegati solo su telefono: da schermo largo restano sempre aperti
  if (window.matchMedia('(min-width: 560px)').matches) {
    document.querySelectorAll('details.filtri-ripiegabili').forEach(function (d) { d.open = true; });
  }

  // Ogni riquadro apribile ha il suo "✕ Chiudi" in alto a destra; Esc chiude l'ultimo aperto
  var APRIBILI = 'details.ripiega, details.sezione-azione, details.apri-con-pulsante, details.dettagli-auto, details.filtri-ripiegabili';
  document.querySelectorAll(APRIBILI).forEach(function (d) {
    var b = document.createElement('button');
    b.type = 'button'; b.className = 'chiudi-pannello'; b.setAttribute('aria-label', 'Chiudi');
    b.innerHTML = '<svg class="icona s" aria-hidden="true"><use href="#i-freccia-su"/></svg> Chiudi';
    b.addEventListener('click', function () {
      d.open = false;
      var s = d.querySelector('summary'); if (s) s.focus({ preventScroll: true });
    });
    d.insertBefore(b, d.querySelector('summary').nextSibling);
  });
  // pannelli aperti da un pulsante in alto (es. "Metti in preparazione"): si chiudono con la freccia
  document.querySelectorAll('[data-apri]').forEach(function (b) {
    var pannello = document.getElementById(b.dataset.apri);
    b.addEventListener('click', function () {
      pannello.hidden = !pannello.hidden;
      b.setAttribute('aria-expanded', String(!pannello.hidden));
      if (!pannello.hidden) pannello.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    });
  });
  document.querySelectorAll('[data-chiudi]').forEach(function (b) {
    b.addEventListener('click', function () {
      document.getElementById(b.dataset.chiudi).hidden = true;
      var apri = document.querySelector('[data-apri="' + b.dataset.chiudi + '"]');
      if (apri) { apri.setAttribute('aria-expanded', 'false'); apri.focus(); }
    });
  });
  // 12/12/2026, richiesta dell'utente: dopo un salvataggio, "indietro" (pulsante del portale o del browser/telefono)
  // non riporta nella pagina di modifica appena usata ma alla pagina da cui ci si era arrivati. Una pagina da cui è
  // partito un modulo e che ha portato altrove si salta quando ci si torna con la cronologia.
  (function () {
    var qui = location.pathname + location.search;
    var leggi = function (k) { try { return JSON.parse(sessionStorage.getItem(k) || 'null'); } catch (e) { return null; } };
    var salta = leggi('getvingo-salta') || [];
    var inviato = leggi('getvingo-invio');
    sessionStorage.removeItem('getvingo-invio');
    var nav = (performance.getEntriesByType && performance.getEntriesByType('navigation')[0] || {}).type;
    var ultima = sessionStorage.getItem('getvingo-ultima');
    var anche = sessionStorage.getItem('getvingo-salta-anche');
    sessionStorage.removeItem('getvingo-salta-anche');
    sessionStorage.setItem('getvingo-ultima', qui);
    // es. scheda auto → Modifica → scheda auto: tornando indietro si salta la modifica e anche la stessa scheda di prima
    if (nav === 'back_forward' && anche === qui && history.length > 2) {
      document.documentElement.style.visibility = 'hidden';
      setTimeout(function () { document.documentElement.style.visibility = ''; }, 1500);
      history.back();
      return;
    }
    if (inviato && inviato.da && inviato.da !== qui && Date.now() - inviato.t < 60000) {
      if (salta.indexOf(inviato.da) < 0) salta.push(inviato.da);
    } else if (nav === 'back_forward' && salta.indexOf(qui) >= 0 && history.length > 1) {
      document.documentElement.style.visibility = 'hidden';
      setTimeout(function () { document.documentElement.style.visibility = ''; }, 1500);
      if (ultima) sessionStorage.setItem('getvingo-salta-anche', ultima);
      history.back();
      return;
    } else if (nav === 'navigate' || nav === 'reload') {
      salta = salta.filter(function (u) { return u !== qui; });
    }
    sessionStorage.setItem('getvingo-salta', JSON.stringify(salta.slice(-30)));
    document.addEventListener('submit', function (e) {
      var f = e.target;
      if ((f.method || '').toLowerCase() !== 'post') return;
      setTimeout(function () {
        if (!e.defaultPrevented) sessionStorage.setItem('getvingo-invio', JSON.stringify({ da: qui, t: Date.now() }));
      }, 0);
    });
  })();
  // 14/12/2026, richiesta dell'utente: "Indietro" porta sempre alla pagina superiore del menu (il suo link),
  // non alla pagina da cui si è arrivati: niente più history.back()
  var menu = document.querySelector('details.menu-utente');
  document.addEventListener('click', function (e) {  // il menu utente si chiude toccando fuori
    if (menu && menu.open && !menu.contains(e.target)) menu.open = false;
    // anche il pannello dei Filtri (Stock, DDT, Lavorazioni) è un menu: toccando fuori si chiude
    document.querySelectorAll('details.filtri-stock[open]').forEach(function (d) { if (!d.contains(e.target)) d.open = false; });
  });
  document.addEventListener('keydown', function (e) {
    if (e.key !== 'Escape') return;
    if (menu && menu.open) { menu.open = false; return; }
    var aperti = [].filter.call(document.querySelectorAll(APRIBILI), function (d) { return d.open && d.querySelector('.chiudi-pannello'); });
    if (aperti.length) aperti[aperti.length - 1].open = false;
  });

  // Scelta dell'orario a slot: giorno -> orario libero. Gli slot presi (per la sede scelta) non si toccano.
  var GIORNI = ['dom', 'lun', 'mar', 'mer', 'gio', 'ven', 'sab'];
  // Orario della preparazione: automatico o scelto a mano (14/11/2026)
  document.querySelectorAll('[data-scelta-orario]').forEach(function (box) {
    var scelgo = box.querySelector('[data-se-scelgo]');
    box.querySelectorAll('input[name=modo_orario]').forEach(function (r) {
      r.addEventListener('change', function () {
        scelgo.hidden = r.value !== 'scelgo' || !r.checked;
        if (r.value === 'auto' && r.checked) { var h = scelgo.querySelector('input[type=hidden]'); if (h) h.value = ''; }
      });
    });
  });
  document.querySelectorAll('[data-scegli-slot]').forEach(function (box) {
    var campo = box.querySelector('input[type=hidden]'), testo = box.querySelector('[data-slot-testo]');
    var togli = box.querySelector('[data-slot-togli]'), form = box.closest('form');
    var sede = box.dataset.perSede && form ? form.querySelector('[name="' + box.dataset.perSede + '"]') : null;
    var giorni = [].slice.call(box.querySelectorAll('.slot-giorno')), pannelli = [].slice.call(box.querySelectorAll('.slot-ore'));
    function occupatoDa(b) {
      var o = JSON.parse(b.dataset.occupato || 'null');
      if (o && typeof o === 'object') o = sede ? o[sede.value] : null;
      return o || '';
    }
    function etichetta(at) {
      var d = new Date(at), fine = new Date(d.getTime() + 30 * 60000);
      var due = function (n) { return (n < 10 ? '0' : '') + n; };
      return GIORNI[d.getDay()] + ' ' + due(d.getDate()) + '/' + due(d.getMonth() + 1) + ' · ' +
             due(d.getHours()) + ':' + due(d.getMinutes()) + '–' + due(fine.getHours()) + ':' + due(fine.getMinutes());
    }
    function aggiorna() {
      pannelli.forEach(function (p, n) {
        var liberi = 0;
        p.querySelectorAll('.slot-ora').forEach(function (b) {
          var chi = occupatoDa(b), scelto = b.dataset.at === campo.value;
          if (chi && scelto) { campo.value = ''; scelto = false; }
          b.disabled = !!chi;
          b.classList.toggle('occupato', !!chi);
          b.classList.toggle('scelto', scelto);
          b.querySelector('small').textContent = chi;
          b.title = chi ? 'Già preso: ' + chi : '';
          if (!chi) liberi++;
        });
        giorni[n].querySelector('.slot-liberi').textContent = liberi ? liberi + ' liberi' : 'pieno';
        giorni[n].classList.toggle('pieno', !liberi);
        giorni[n].classList.toggle('con-scelta', !!p.querySelector('.slot-ora.scelto'));
      });
      testo.textContent = campo.value ? etichetta(campo.value) : box.dataset.vuoto;
      togli.hidden = !campo.value;
    }
    function apri(n) {
      giorni.forEach(function (g, k) { g.classList.toggle('attivo', k === n); g.setAttribute('aria-pressed', k === n); });
      pannelli.forEach(function (p, k) { p.hidden = k !== n; });
    }
    giorni.forEach(function (g, n) { g.addEventListener('click', function () { apri(n); }); });
    box.querySelectorAll('.slot-ora').forEach(function (b) {
      b.addEventListener('click', function () { campo.value = b.dataset.at; aggiorna(); });
    });
    togli.addEventListener('click', function () { campo.value = ''; aggiorna(); });
    if (sede) sede.addEventListener('change', aggiorna);
    aggiorna();
    // si apre il giorno già scelto, altrimenti il primo con slot liberi
    var iniziale = pannelli.findIndex(function (p) { return p.querySelector('.slot-ora.scelto'); });
    if (iniziale < 0) iniziale = giorni.findIndex(function (g) { return !g.classList.contains('pieno'); });
    apri(Math.max(iniziale, 0));
  });

  // Targa: se non ha il formato italiano (AA123AA) compare un avviso con la spunta "È giusta così",
  // obbligatoria per salvare (targa estera o di vecchio formato). Una volta salvata non si cambia.
  var TARGA_IT = /^[A-HJ-NPR-TV-Z]{2}[0-9]{3}[A-HJ-NPR-TV-Z]{2}$/;
  document.querySelectorAll('input[name=targa]').forEach(function (campo) {
    var avviso = document.createElement('label');
    avviso.className = 'spunta avviso-targa';
    avviso.hidden = true;
    avviso.innerHTML = '<input type="checkbox" name="targa_ok" value="1"><span><b>Formato insolito:</b> le targhe italiane sono come GH123AB. ' +
                       'Controllala, oppure spunta se è giusta così (targa estera o di vecchio formato).</span>';
    var spunta = avviso.querySelector('input');
    (campo.closest('label') || campo).insertAdjacentElement('afterend', avviso);
    function controlla() {
      var t = campo.value.toUpperCase().replace(/[^A-Z0-9]/g, '');
      var insolita = t.length > 0 && !TARGA_IT.test(t);
      avviso.hidden = !insolita;
      spunta.required = insolita;
      if (!insolita) spunta.checked = false;
    }
    campo.addEventListener('input', controlla);
    controlla();
  });

  // Pulsanti su una riga (sedi dello Stock, tipi di lavorazione): se i nomi non ci stanno prima si compatta
  // (niente icone, "Tutte"), se ancora non bastano va a capo in colonne uguali invece di tagliare i nomi
  document.querySelectorAll('.filtro-gruppo.in-riga').forEach(function (riga) {
    var nomi = [].slice.call(riga.querySelectorAll('.nome'));
    nomi.forEach(function (n) { n.dataset.lungo = n.textContent; });
    function tagliati() { return nomi.some(function (n) { return n.scrollWidth > n.clientWidth + 1; }); }
    function adatta() {
      riga.classList.remove('stretta', 'a-capo');
      nomi.forEach(function (n) { n.textContent = n.dataset.lungo; });
      if (!tagliati()) return;
      riga.classList.add('stretta');
      nomi.forEach(function (n) { if (n.dataset.corto) n.textContent = n.dataset.corto; });
      if (tagliati()) riga.classList.add('a-capo');
    }
    var attesa;
    window.addEventListener('resize', function () { clearTimeout(attesa); attesa = setTimeout(adatta, 120); });
    adatta();
  });

  // Descrizione della pagina: sul telefono 2 righe, toccandola si legge tutta (solo se è davvero tagliata)
  document.querySelectorAll('.descrizione-pagina').forEach(function (p) {
    if (p.scrollHeight <= p.clientHeight + 2) return;
    p.classList.add('tagliata');
    p.setAttribute('role', 'button');
    p.setAttribute('tabindex', '0');
    p.setAttribute('aria-expanded', 'false');
    function apri() { var a = p.classList.toggle('aperta'); p.setAttribute('aria-expanded', a ? 'true' : 'false'); }
    p.addEventListener('click', apri);
    p.addEventListener('keydown', function (e) { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); apri(); } });
  });
  // Interruttori a segmenti (Solo le mie · Tutte, Oggi · Domani…): la pagina si ricarica ma resta dov'era,
  // senza tornare in cima. Vale anche per i link con data-resta-qui
  (function () {
    var CHIAVE = 'getvingo-resta-qui';
    try {
      var salvato = JSON.parse(sessionStorage.getItem(CHIAVE) || 'null');
      sessionStorage.removeItem(CHIAVE);
      if (salvato && salvato.percorso === location.pathname && Date.now() - salvato.quando < 15000) {
        if ('scrollRestoration' in history) history.scrollRestoration = 'manual';
        window.scrollTo(0, salvato.y);
        requestAnimationFrame(function () { window.scrollTo(0, salvato.y); });
      }
    } catch (e) { /* senza sessionStorage la pagina riparte dall'alto */ }
    document.addEventListener('click', function (e) {
      var a = e.target.closest && e.target.closest('.y-segmenti a[href], a[data-resta-qui]');
      if (!a || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      var dest = new URL(a.href, location.href);
      if (dest.pathname !== location.pathname) return;
      try { sessionStorage.setItem(CHIAVE, JSON.stringify({ percorso: dest.pathname, y: window.scrollY, quando: Date.now() })); } catch (err) { /* niente */ }
    });
  })();
})();

// ---------------------------------------------------------------------------------------------------
// Design system iOS (02/12/2026): tema, notifiche a comparsa, interruttori che salvano subito,
// barra di caricamento tra le pagine. Tutto senza dipendenze; rispetta "riduci movimento".
// ---------------------------------------------------------------------------------------------------
(function () {
  var html = document.documentElement;

  // Notifica a comparsa in basso (come i banner di iOS): window.getvingoAvviso('testo', 'ok'|'errore')
  var pila = null;
  window.getvingoAvviso = function (testo, tipo) {
    if (!pila) {
      pila = document.createElement('div');
      pila.className = 'ios-toast-pila';
      pila.setAttribute('role', 'status');
      pila.setAttribute('aria-live', 'polite');
      document.body.appendChild(pila);
    }
    var t = document.createElement('div');
    t.className = 'ios-toast ' + (tipo || 'ok');
    t.textContent = testo;
    pila.appendChild(t);
    requestAnimationFrame(function () { t.classList.add('dentro'); });
    setTimeout(function () {
      t.classList.remove('dentro');
      setTimeout(function () { t.remove(); }, 350);
    }, 3200);
  };

  // Tema: Automatico · Chiaro · Scuro (la scelta vive su questo dispositivo, vedi base.html)
  function segnaTema() {
    var scelto = html.getAttribute('data-tema-scelto') || 'auto';
    document.querySelectorAll('[data-tema-scegli]').forEach(function (b) {
      var si = b.getAttribute('data-tema-scegli') === scelto;
      b.setAttribute('aria-checked', si ? 'true' : 'false');
      b.classList.toggle('attivo', si);
    });
  }
  document.addEventListener('click', function (e) {
    var b = e.target.closest && e.target.closest('[data-tema-scegli]');
    if (!b || !window.getvingoTema) return;
    html.classList.add('tema-in-cambio');
    window.getvingoTema(b.getAttribute('data-tema-scegli'));
    segnaTema();
    setTimeout(function () { html.classList.remove('tema-in-cambio'); }, 400);
  });
  segnaTema();

  // Funzioni per concessionaria (Pannello Getvingo): ogni interruttore salva subito
  document.querySelectorAll('form[data-funzioni]').forEach(function (form) {
    form.classList.add('con-js');
    var orgId = form.getAttribute('data-funzioni');
    form.addEventListener('change', function (e) {
      var sw = e.target;
      if (!sw.matches('[data-funzione]')) return;
      var dati = new FormData();
      dati.append('csrf', window.DOVIN_CSRF || '');
      dati.append('chiave', sw.getAttribute('data-funzione'));
      dati.append('attiva', sw.checked ? '1' : '0');
      sw.disabled = true;
      fetch(form.action, { method: 'POST', body: dati, credentials: 'same-origin',
                           headers: { 'X-Richiesta': 'fetch', 'X-CSRF': window.DOVIN_CSRF || '' } })
        .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
        .then(function (j) {
          document.querySelectorAll('[data-conta="' + orgId + '"] b').forEach(function (b) { b.textContent = j.attive; });
          document.querySelectorAll('[data-conta-org="' + orgId + '"]').forEach(function (b) { b.textContent = j.attive; });
          window.getvingoAvviso(sw.getAttribute('data-nome') + (sw.checked ? ' · accesa' : ' · spenta'), 'ok');
        })
        .catch(function () {
          sw.checked = !sw.checked;
          window.getvingoAvviso('Non salvato: controlla la connessione e riprova.', 'errore');
        })
        .then(function () { sw.disabled = false; });
    });
  });

  // 12/12/2026: funzioni e autorizzazioni di una mansione del dealer (dashboard amministratore), salvate subito
  document.querySelectorAll('form[data-voci]').forEach(function (form) {
    // 18/12/2026: Pagine dal computer della mansione (console/_macro.pagine_mansione). La pagina d'ingresso è un
    // menu a tendina (tipo=ingresso, chiave = la pagina scelta); la sua pagina non si può nascondere finché è l'ingresso
    var ingresso = form.querySelector('select[data-tipo="ingresso"]');
    if (ingresso) ingresso.setAttribute('data-prima', ingresso.value);
    function aggiornaPagine(scelta) {
      form.querySelectorAll('[data-pagina]').forEach(function (riga) {
        var c = riga.querySelector('input[data-chiave]'), nota = riga.querySelector('[data-nota-pagina]');
        if (!c || c.hasAttribute('data-bloccata')) return;
        var eIngresso = riga.getAttribute('data-pagina') === scelta;
        c.disabled = eIngresso;
        if (nota) nota.textContent = eIngresso ? "Pagina d'ingresso: scegline un'altra per nasconderla" : '';
        var o = ingresso && ingresso.querySelector('option[value="' + riga.getAttribute('data-pagina') + '"]');
        if (o) o.disabled = !c.checked;
      });
    }
    form.addEventListener('change', function (e) {
      var sw = e.target;
      var scelta = sw.matches('select[data-tipo="ingresso"]');
      if (!sw.matches('[data-chiave]') && !scelta) return;
      var dati = new FormData();
      dati.append('csrf', window.DOVIN_CSRF || '');
      dati.append('tipo', sw.getAttribute('data-tipo'));
      dati.append('chiave', scelta ? sw.value : sw.getAttribute('data-chiave'));
      dati.append('attiva', scelta || sw.checked ? '1' : '0');
      sw.disabled = true;
      fetch(form.action, { method: 'POST', body: dati, credentials: 'same-origin',
                           headers: { 'X-Richiesta': 'fetch', 'X-CSRF': window.DOVIN_CSRF || '' } })
        .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
        .then(function (j) {
          if (ingresso) {
            if (scelta) ingresso.setAttribute('data-prima', ingresso.value);
            else if (j && j.ingresso) { ingresso.value = j.ingresso; ingresso.setAttribute('data-prima', j.ingresso); }
            aggiornaPagine(ingresso.value);
          }
          if (scelta) {
            var o = sw.options[sw.selectedIndex];
            window.getvingoAvviso("Pagina d'ingresso · " + (o ? o.textContent : sw.value), 'ok');
            return;
          }
          window.getvingoAvviso(sw.getAttribute('data-nome') + (sw.checked ? ' · sì' : ' · no'), 'ok');
          // 16/12/2026: per un singolo account la riga dice se è diversa dalla sua tipologia
          if (sw.hasAttribute('data-tipologia')) {
            var riga = sw.closest('.ios-riga');
            if (riga) riga.classList.toggle('su-misura', sw.checked !== (sw.getAttribute('data-tipologia') === '1'));
          }
        })
        .catch(function () {
          if (scelta) sw.value = sw.getAttribute('data-prima') || sw.value;
          else sw.checked = !sw.checked;
          window.getvingoAvviso('Non salvato: controlla la connessione e riprova.', 'errore');
        })
        .then(function () { sw.disabled = false; });
    });
  });
  // 12/12/2026: fogli a comparsa generici (dashboard amministratore): [data-apri-dialogo="id"] apre, [data-chiudi-foglio] chiude
  document.querySelectorAll('[data-apri-dialogo]').forEach(function (b) {
    var d = document.getElementById(b.getAttribute('data-apri-dialogo'));
    if (!d) return;
    b.addEventListener('click', function () { d.showModal ? d.showModal() : d.setAttribute('open', ''); });
  });
  document.querySelectorAll('dialog.foglio').forEach(function (d) {
    d.querySelectorAll('[data-chiudi-foglio]').forEach(function (c) {
      c.addEventListener('click', function () { d.close ? d.close() : d.removeAttribute('open'); });
    });
    if (d.hasAttribute('data-apri-subito') && d.showModal) d.showModal();
  });
  // 12/12/2026, richiesta dell'utente: ogni finestra aperta si chiude toccando fuori dal suo contorno.
  // Finestre (dialog), menu a comparsa (details con il contenuto sopra la pagina) e pannelli aperti da un pulsante.
  document.addEventListener('click', function (e) {
    var t = e.target;
    document.querySelectorAll('dialog[open]').forEach(function (d) {
      if (t !== d || !d.close) return;
      var r = d.getBoundingClientRect();
      if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) d.close();
    });
    document.querySelectorAll('details[open]').forEach(function (d) {
      if (d.contains(t)) return;
      var dentro = Array.prototype.find.call(d.children, function (c) { return c.tagName !== 'SUMMARY' && !c.classList.contains('chiudi-pannello'); });
      if (!dentro) return;
      var pos = getComputedStyle(dentro).position;
      if (pos === 'absolute' || pos === 'fixed') d.open = false;
    });
    document.querySelectorAll('[data-apri]').forEach(function (b) {
      var p = document.getElementById(b.dataset.apri);
      if (!p || p.hidden || p.contains(t) || b.contains(t) || !document.body.contains(t)) return;
      p.hidden = true; b.setAttribute('aria-expanded', 'false');
    });
  });
  // Nuovo account: il partner si sceglie solo per la tipologia Partner lavorazioni
  document.querySelectorAll('[data-account-partner]').forEach(function (campo) {
    var form = campo.closest('form');
    function aggiorna() { var r = form.querySelector('[name=ruolo]:checked'); campo.hidden = !r || r.value !== 'fornitore'; }
    form.addEventListener('change', function (e) { if (e.target.name === 'ruolo') aggiorna(); });
    aggiorna();
  });

  // Barra di caricamento sottile in cima quando si cambia pagina (solo se l'attesa supera 200 ms)
  var barra = document.createElement('div');
  barra.className = 'ios-progresso';
  barra.setAttribute('aria-hidden', 'true');
  document.body.appendChild(barra);
  var attesa = null;
  function avvia() {
    clearTimeout(attesa);
    attesa = setTimeout(function () { barra.classList.add('attiva'); }, 200);
    setTimeout(ferma, 10000); // download o pagine che non cambiano: la barra non resta appesa
  }
  function ferma() { clearTimeout(attesa); barra.classList.remove('attiva'); }
  document.addEventListener('click', function (e) {
    var a = e.target.closest && e.target.closest('a[href]');
    if (!a || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    if (a.target === '_blank' || a.hasAttribute('download') || a.hasAttribute('data-scarica-pdf')) return;
    var dest = new URL(a.href, location.href);
    if (dest.origin !== location.origin || (dest.pathname === location.pathname && dest.hash)) return;
    if (/\.pdf$/.test(dest.pathname)) return;
    avvia();
  });
  document.addEventListener('submit', function (e) {
    setTimeout(function () { if (!e.defaultPrevented) avvia(); }, 0);
  });
  window.addEventListener('pageshow', ferma);
})();

// Comunicazioni di Getvingo ai clienti (02/12/2026): si chiudono con la ✕ e restano chiuse su questo dispositivo
(function () {
  document.querySelectorAll('[data-comunicazione]').forEach(function (box) {
    var chiave = 'getvingo-com-' + box.getAttribute('data-comunicazione');
    var chiusa = false;
    try { chiusa = localStorage.getItem(chiave) === '1'; } catch (e) { /* niente */ }
    if (!chiusa) box.hidden = false;
    var x = box.querySelector('[data-chiudi-comunicazione]');
    if (x) x.addEventListener('click', function () {
      box.hidden = true;
      try { localStorage.setItem(chiave, '1'); } catch (e) { /* niente */ }
    });
  });
})();

// ---------------------------------------------------------------------------------------------------
// 03/12/2026, richiesta dell'utente: ritoccando il pulsante già selezionato di un filtro, il filtro si toglie.
// Vale per tutti i gruppi di filtri a link (pillole, segmenti, filtri di stato, filtri della console): dall'indirizzo
// si tolgono i parametri che quel pulsante mette e che sono già attivi. Le schede e i modi (Elenco · Calendario) no.
// ---------------------------------------------------------------------------------------------------
(function () {
  var GRUPPI = '.schede-filtro, .filtro-tipologia, .pillole-tipi, .pillole-sedi, .stato-filtri, .cs-filtri, .y-segmenti, [data-deseleziona]';
  document.addEventListener('click', function (e) {
    var a = e.target.closest && e.target.closest('a[href]');
    if (!a || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    if (!a.closest(GRUPPI) || a.closest('[data-no-deseleziona]')) return;
    var attivo = a.classList.contains('attivo') || a.getAttribute('aria-current') === 'true' || a.getAttribute('aria-pressed') === 'true';
    if (!attivo) return;
    var qui = new URL(location.href), dest = new URL(a.href, location.href);
    if (dest.pathname !== qui.pathname) return;
    var tolto = false;
    dest.searchParams.forEach(function (v, k) {
      if (v !== '' && qui.searchParams.get(k) === v) { qui.searchParams.delete(k); tolto = true; }
    });
    if (!tolto) return;
    e.preventDefault();
    qui.searchParams.delete('pagina');
    location.href = qui.pathname + qui.search + qui.hash;
  }, true);
})();

// 04/12/2026: domande al dealer nella console (macro `domanda`): mentre si scrive, per i numeri al giorno "= N al mese"
// (21 giorni lavorativi) e l'avviso se il numero è oltre il massimo credibile.
(function () {
  function num(t) { return parseFloat(String(t || '').replace(/\./g, '').replace(',', '.')); }
  function aggiorna(box) {
    var campo = box.querySelector('input'), esito = box.querySelector('[data-esito]');
    if (!campo || !esito) return;
    var v = num(campo.value), max = num(box.dataset.max), min = num(box.dataset.min) || 0;
    var testo = '', fuori = false;
    if (!isNaN(v) && campo.value.trim() !== '') {
      if (box.hasAttribute('data-giorno')) testo = '= ' + Math.round(v * 21).toLocaleString('it-IT') + ' al mese (21 giorni lavorativi)';
      if ((max && v > max) || v < min) {
        fuori = true;
        testo = (testo ? testo + ' · ' : '') + (v > max ? 'Sembra troppo: oltre ' + max.toLocaleString('it-IT') + '. Controlla periodo e cosa si conta.' : 'Sembra troppo poco.');
      }
    }
    esito.textContent = testo;
    box.classList.toggle('fuori-scala', fuori);
  }
  document.querySelectorAll('[data-domanda]').forEach(function (box) {
    aggiorna(box);
    box.addEventListener('input', function () { aggiorna(box); });
  });
})();

/* ---------------------------------------------------------------- Spiegazioni dietro il "?"
   09/12/2026, richiesta dell'utente: le spiegazioni delle sezioni e dei grafici non restano sempre visibili, compaiono
   solo passando sopra (o toccando) un pulsante "?" accanto al titolo. Sono spiegazioni: la descrizione sotto il titolo
   della pagina (.descrizione-pagina), il sottotitolo delle sezioni (.y-box-testa span) e ogni elemento .spiega.
   html.con-info (messo in testa a base.html) le nasconde prima del disegno, così non lampeggiano. */
(function () {
  var fumetto = null, aperto = null, chiudiTimer = null;
  function crea() {
    fumetto = document.createElement('div');
    fumetto.className = 'info-fumetto'; fumetto.setAttribute('role', 'tooltip'); fumetto.id = 'info-fumetto'; fumetto.hidden = true;
    fumetto.addEventListener('mouseenter', function () { clearTimeout(chiudiTimer); });
    fumetto.addEventListener('mouseleave', function () { chiudiPresto(); });
    document.body.appendChild(fumetto);
  }
  function posiziona(btn) {
    var r = btn.getBoundingClientRect(), w = Math.min(380, window.innerWidth - 24);
    fumetto.style.maxWidth = w + 'px';
    var x = Math.max(12, Math.min(r.left + r.width / 2 - w / 2, window.innerWidth - w - 12));
    fumetto.style.left = (x + window.scrollX) + 'px';
    fumetto.hidden = false;
    var h = fumetto.offsetHeight, sotto = r.bottom + 8;
    var y = (sotto + h > window.innerHeight - 8 && r.top - h - 8 > 0) ? r.top - h - 8 : sotto;
    fumetto.style.top = (y + window.scrollY) + 'px';
  }
  function apri(btn) {
    if (!fumetto) crea();
    clearTimeout(chiudiTimer);
    if (aperto && aperto !== btn) aperto.setAttribute('aria-expanded', 'false');
    aperto = btn; btn.setAttribute('aria-expanded', 'true');
    fumetto.innerHTML = btn._testo;
    posiziona(btn);
  }
  function chiudi() {
    clearTimeout(chiudiTimer);
    if (fumetto) fumetto.hidden = true;
    if (aperto) aperto.setAttribute('aria-expanded', 'false');
    aperto = null;
  }
  function chiudiPresto() { clearTimeout(chiudiTimer); chiudiTimer = setTimeout(chiudi, 180); }
  function pulsante(html, etichetta) {
    var b = document.createElement('button');
    b.type = 'button'; b.className = 'info-btn'; b.textContent = '?';
    b.setAttribute('aria-label', etichetta ? 'Spiegazione: ' + etichetta : 'Spiegazione');
    b.setAttribute('aria-describedby', 'info-fumetto'); b.setAttribute('aria-expanded', 'false');
    b._testo = html;
    b.addEventListener('mouseenter', function () { apri(b); });
    b.addEventListener('mouseleave', chiudiPresto);
    b.addEventListener('focus', function () { apri(b); });
    b.addEventListener('blur', chiudiPresto);
    b.addEventListener('click', function (e) { e.preventDefault(); e.stopPropagation(); aperto === b && !fumetto.hidden ? chiudi() : apri(b); });
    return b;
  }
  function titoloVicino(el) {
    // 12/12/2026: il "?" va sempre accanto a un titolo, mai in mezzo all'area. Si cerca, salendo di contenitore in
    // contenitore: un titolo tra i fratelli prima, poi il titolo del contenitore; in fondo il titolo della pagina.
    var riquadro = el.closest('.y-num'); if (riquadro && riquadro.querySelector('.y-num-t')) return riquadro.querySelector('.y-num-t');
    function tra(n) { return n && (/^H[1-4]$/.test(n.tagName) ? n : (n.tagName === 'SUMMARY' && n.querySelector('h1, h2, h3, h4')) || null); }
    for (var nodo = el, giri = 0; nodo && nodo !== document.body && giri < 6; nodo = nodo.parentElement, giri++) {
      for (var s = nodo.previousElementSibling; s; s = s.previousElementSibling) {
        if (tra(s)) return tra(s);
        if (s.tagName === 'SUMMARY') return s.querySelector('h1, h2, h3, h4') || s;
        var h = s.matches && s.matches('.cs-testa-sez, .y-box-testa, .titolo-pagina, header, .ff-testa') && s.querySelector('h1, h2, h3, h4');
        if (h) return h;
      }
      var c = nodo.parentElement && nodo.parentElement.closest('section, .scheda, .y-box, .cs-sez, .titolo-pagina, details');
      if (c && nodo.parentElement === c) {
        var t = c.querySelector('h1, h2, h3, h4') || c.querySelector('summary');
        if (t && !t.contains(el) && !(t.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_PRECEDING)) return tra(t) || t;
      }
    }
    return document.querySelector('main h1, h1');
  }
  function metti(t, b) {
    // il "?" si attacca all'ultima parola del testo principale del titolo (non alle righe piccole sotto, non
    // spinto a destra dai titoli larghi): ultima parola e "?" vanno a capo insieme
    var testo = null;
    for (var n = t.firstChild; n; n = n.nextSibling) {
      if (n.nodeType === 3 && n.textContent.trim()) { testo = n; break; }
      if (n.nodeType === 1 && !n.matches('small, .info-btn, .badge, .ios-badge, br') && n.textContent.trim()
          && getComputedStyle(n).display.indexOf('inline') === 0 && !n.children.length) { testo = n.firstChild; break; }
    }
    if (!testo || testo.nodeType !== 3) { t.appendChild(b); return; }
    var v = testo.textContent, fine = v.replace(/\s+$/, '').length;
    var dopo = testo.splitText(fine);
    if (getComputedStyle(testo.parentNode).display.indexOf('flex') >= 0) {
      // nei titoli flex il testo sta in un solo pezzo che può andare a capo (mai oltre il bordo dal telefono)
      var blocco = document.createElement('span'); blocco.className = 'info-testo';
      testo.parentNode.insertBefore(blocco, testo); blocco.appendChild(testo);
    }
    var inizio = v.lastIndexOf(' ', fine - 1) + 1, parola = testo.splitText(inizio);
    var unito = document.createElement('span'); unito.className = 'info-unito';
    parola.parentNode.insertBefore(unito, parola); unito.appendChild(parola); unito.appendChild(b);
    if (!dopo.textContent) dopo.remove();
  }
  function converti(el) {
    if (el.dataset.infoFatto) return;
    el.dataset.infoFatto = '1';
    var html = el.innerHTML.trim();
    if (!html) return;
    var t = titoloVicino(el);
    if (t) {
      var esistente = t.querySelector('.info-btn');
      if (esistente) { esistente._testo += '<br><br>' + html; return; }
      metti(t, pulsante(html, t.textContent.trim().slice(0, 60)));
    } else {
      // pagina senza titoli: il "?" resta al posto della spiegazione, con "Come si legge"
      var riga = document.createElement('div'); riga.className = 'info-riga';
      var b2 = pulsante(html, 'come si legge'); riga.appendChild(b2);
      var sp = document.createElement('span'); sp.textContent = 'Come si legge'; riga.appendChild(sp);
      el.parentNode.insertBefore(riga, el);
    }
  }
  function tutte(radice) {
    (radice || document).querySelectorAll('.descrizione-pagina, .y-box-testa > div > span:not(.dato), .spiega').forEach(converti);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', function () { tutte(); });
  else tutte();
  window.getvingoSpiegazioni = tutte;
  document.addEventListener('click', function (e) { if (aperto && fumetto && !fumetto.contains(e.target)) chiudi(); });
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape') chiudi(); });
  window.addEventListener('scroll', function () { if (aperto && !fumetto.hidden) posiziona(aperto); }, { passive: true });
  window.addEventListener('resize', chiudi);
})();

/* ---------------------------------------------------------------- Barra laterale dal telefono (12/12/2026)
   Richiesta dell'utente: la barra laterale anche dal telefono. Sotto 1024 px si apre come cassetto dal pulsante ☰
   della testata; si chiude con la ✕, toccando il velo, con Esc, scorrendo verso sinistra o scegliendo una voce. */
(function () {
  var html = document.documentElement;
  var btn = document.querySelector('[data-apri-barra]');
  var barra = document.getElementById('barra-laterale');
  if (!btn || !barra) return;
  var computer = window.matchMedia('(min-width: 1024px)');
  function apri(si) {
    html.classList.toggle('barra-aperta', si);
    btn.setAttribute('aria-expanded', si ? 'true' : 'false');
    if (si) {
      var primo = barra.querySelector('.bl-menu a.attivo') || barra.querySelector('[data-chiudi-barra]');
      if (primo) setTimeout(function () { primo.focus({ preventScroll: true }); }, 50);
    }
  }
  btn.addEventListener('click', function () { apri(!html.classList.contains('barra-aperta')); });
  document.querySelectorAll('[data-chiudi-barra]').forEach(function (el) {
    el.addEventListener('click', function () { apri(false); btn.focus(); });
  });
  barra.querySelectorAll('.bl-menu a').forEach(function (a) { a.addEventListener('click', function () { apri(false); }); });
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && html.classList.contains('barra-aperta')) { apri(false); btn.focus(); }
  });
  var x0 = null, y0 = null;
  barra.addEventListener('touchstart', function (e) { x0 = e.touches[0].clientX; y0 = e.touches[0].clientY; }, { passive: true });
  barra.addEventListener('touchend', function (e) {
    if (x0 === null) return;
    var dx = e.changedTouches[0].clientX - x0, dy = e.changedTouches[0].clientY - y0;
    if (dx < -60 && Math.abs(dx) > Math.abs(dy)) apri(false);
    x0 = y0 = null;
  }, { passive: true });
  var cambia = function (m) { if (m.matches) apri(false); };
  if (computer.addEventListener) computer.addEventListener('change', cambia);
  window.addEventListener('pageshow', function () { apri(false); });
})();

// 12/12/2026 notte, richiesta dell'utente: nel foglio "Nuovo account" due strade distinte, dipendente della
// concessionaria o partner lavorazioni: si vedono (e si mandano) solo i campi della strada scelta
(function () {
  document.querySelectorAll('form[data-scelta-account]').forEach(function (f) {
    function aggiorna() {
      var scelto = (f.querySelector('input[name="tipo_account"]:checked') || {}).value || 'dipendente';
      f.querySelectorAll('[data-per]').forEach(function (el) {
        var mio = el.getAttribute('data-per') === scelto;
        el.hidden = !mio;
        el.querySelectorAll('input, select, textarea').forEach(function (c) { c.disabled = !mio || c.hasAttribute('data-sempre-spento'); });
      });
      var q = f.querySelector('input[name="qualifica"]');
      if (q) q.placeholder = scelto === 'partner' ? 'Es. Carrozziere' : 'Es. Addetto al lavaggio';
    }
    // i radio "pieni" restano spenti anche quando la loro strada è scelta
    f.querySelectorAll('[data-per] input:disabled').forEach(function (c) { c.setAttribute('data-sempre-spento', ''); });
    f.addEventListener('change', function (e) { if (e.target.name === 'tipo_account') aggiorna(); });
    aggiorna();
  });
})();

// 12/12/2026 notte, richiesta dell'utente: da computer la barra laterale si riduce a una colonna di icone per avere
// più spazio; la scelta resta su questo dispositivo (classe messa in testa a base.html prima del disegno)
(function () {
  var b = document.querySelector('[data-riduci-barra]');
  if (!b) return;
  var d = document.documentElement;
  // 13/12/2026, richiesta dell'utente: passando sopra una voce compare subito il suo nome in un fumetto a destra
  var fumetto = document.createElement('div');
  fumetto.className = 'bl-fumetto'; fumetto.hidden = true; fumetto.setAttribute('role', 'tooltip');
  document.body.appendChild(fumetto);
  function nomeDi(a) {
    if (a.matches('[data-riduci-barra]')) return d.classList.contains('barra-ridotta') ? 'Allarga la barra' : 'Riduci la barra';
    if (a.matches('.bl-utente summary')) return (a.querySelector('.bl-chi b') || {}).textContent || 'Profilo';
    var t = a.querySelector('span:not(.nav-conta):not(.bl-conta)');
    return t ? t.textContent.trim() : '';
  }
  function mostra(a) {
    if (window.innerWidth < 1024) return;
    var nome = nomeDi(a), testo = a.querySelector('span:not(.nav-conta):not(.bl-conta)');
    // con la barra larga il nome si legge già: il fumetto serve solo se il testo è nascosto o tagliato
    if (!nome || (!d.classList.contains('barra-ridotta') && testo && testo.offsetWidth && testo.scrollWidth <= testo.clientWidth
        && !a.matches('[data-riduci-barra]'))) return;
    var r = a.getBoundingClientRect();
    fumetto.textContent = nome;
    // 13/12/2026, richiesta dell'utente: il fumetto è attaccato alla voce (stesso colore, parte dal suo bordo destro);
    // il pulsante per ridurre, a cavallo del bordo, ha ancora il fumetto staccato
    nascondi();
    if (a.matches('[data-riduci-barra]')) {
      var barra = document.getElementById('barra-laterale').getBoundingClientRect();
      fumetto.className = 'bl-fumetto';
      fumetto.style.left = (Math.max(barra.right, r.right) + 8) + 'px';
      fumetto.style.top = (r.top + r.height / 2) + 'px';
      fumetto.style.height = '';
    } else {
      fumetto.className = 'bl-fumetto attaccato';
      fumetto.style.left = r.right + 'px';
      fumetto.style.top = r.top + 'px';
      fumetto.style.height = r.height + 'px';
      a.classList.add('bl-con-fumetto');
      voceAttaccata = a;
    }
    fumetto.hidden = false;
  }
  var voceAttaccata = null;
  function nascondi() {
    fumetto.hidden = true;
    if (voceAttaccata) { voceAttaccata.classList.remove('bl-con-fumetto'); voceAttaccata = null; }
  }
  // 15/12/2026, richiesta dell'utente: niente fumetto "Home" passando sul logo
  document.querySelectorAll('.barra-laterale .bl-menu a, .barra-laterale .bl-voce-btn, [data-riduci-barra], .barra-laterale .bl-utente summary, .barra-laterale .bl-cerca, .barra-laterale .bl-nuovo > summary').forEach(function (a) {
    var n = nomeDi(a);
    if (n && !a.getAttribute('aria-label')) a.setAttribute('aria-label', n);
    a.removeAttribute('title');
    // 14/12/2026: con la barra ridotta il profilo apre il suo menu passandoci sopra: niente fumetto col nome
    var profilo = a.matches('.bl-utente summary');
    a.addEventListener('mouseenter', function () { if (!(profilo && d.classList.contains('barra-ridotta'))) mostra(a); });
    a.addEventListener('mouseleave', nascondi);
    a.addEventListener('focus', function () { mostra(a); });
    a.addEventListener('blur', nascondi);
    a.addEventListener('click', nascondi);
  });
  function segna() {
    var r = d.classList.contains('barra-ridotta');
    b.setAttribute('aria-pressed', r ? 'true' : 'false');
    b.setAttribute('aria-label', r ? 'Allarga la barra' : 'Riduci la barra');
  }
  b.addEventListener('click', function () {
    var r = d.classList.toggle('barra-ridotta');
    try { localStorage.setItem('getvingo-barra', r ? 'ridotta' : 'larga'); } catch (e) {}
    segna();
    window.dispatchEvent(new Event('resize'));  // mappe e grafici si ridisegnano sulla larghezza nuova
  });
  segna();
})();

/* 12/12/2026, richiesta dell'utente: auto spostata senza DDT. Al posto dell'indirizzo del luogo si scrive quello
   dell'ultima posizione rilevata: si legge una volta dalla mappa (OpenStreetMap) e si salva sull'auto. */
(function () {
  var campi = Array.prototype.slice.call(document.querySelectorAll('[data-indirizzo-posizione]'));
  if (!campi.length) return;
  var perUrl = {};
  campi.forEach(function (c) { (perUrl[c.dataset.indirizzoPosizione] = perUrl[c.dataset.indirizzoPosizione] || []).push(c); });
  var urls = Object.keys(perUrl).slice(0, 8);  // al massimo 8 per pagina, uno al secondo (regole di OpenStreetMap)
  function testo(a) {
    var via = [a.road || a.pedestrian || a.square || a.hamlet, a.house_number].filter(Boolean).join(' ');
    var comune = a.municipality || a.city || a.town || a.village || '';
    var prov = (a['ISO3166-2-lvl6'] || '').replace(/^IT-/, '');
    return [via, (comune + (prov ? ' (' + prov + ')' : '')).trim()].filter(Boolean).join(', ');
  }
  function prossimo(i) {
    if (i >= urls.length) return;
    var u = urls[i], c0 = perUrl[u][0], lat = c0.dataset.lat, lon = c0.dataset.lon;
    fetch('https://nominatim.openstreetmap.org/reverse?format=jsonv2&addressdetails=1&zoom=18&accept-language=it&lat=' + lat + '&lon=' + lon)
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        var t = d && d.address ? testo(d.address) : '';
        if (!t) throw 0;
        perUrl[u].forEach(function (c) { c.textContent = t; c.removeAttribute('data-indirizzo-posizione'); });
        return fetch(u, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRF': window.DOVIN_CSRF || '' },
                          body: JSON.stringify({ indirizzo: t, lat: Number(lat), lon: Number(lon) }) });
      })
      .catch(function () { perUrl[u].forEach(function (c) { c.textContent = 'indirizzo non letto: vedi la mappa'; }); })
      .then(function () { setTimeout(function () { prossimo(i + 1); }, 1100); });
  }
  prossimo(0);
})();

/* 15/12/2026, richiesta dell'utente: con la barra ridotta il menu "+ Nuovo" restava tagliato dalla colonna stretta:
   come il menu del profilo si apre fuori dalla barra, accanto al pulsante. */
(function () {
  var d = document.querySelector('details.bl-nuovo'); if (!d) return;
  var t = d.querySelector('.bl-nuovo-menu'); if (!t) return;
  function rimetti() { if (t.parentNode !== d) { d.appendChild(t); t.classList.remove('bl-nuovo-fuori'); t.removeAttribute('style'); } }
  d.addEventListener('toggle', function () {
    if (!d.open) { rimetti(); return; }
    if (!document.documentElement.classList.contains('barra-ridotta') || window.innerWidth < 1024) return;
    var r = d.querySelector('summary').getBoundingClientRect();
    document.body.appendChild(t);
    t.classList.add('bl-nuovo-fuori');
    t.style.left = (r.right + 8) + 'px';
    t.style.top = r.top + 'px';
  });
  document.addEventListener('click', function (e) {
    if (d.open && t.parentNode !== d && !t.contains(e.target) && !d.contains(e.target)) d.open = false;
  });
  t.addEventListener('click', function (e) { if (e.target.closest('a')) d.open = false; });
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && d.open) d.open = false; });
})();

/* 12/12/2026, richiesta dell'utente: con la barra ridotta il menu dell'utente (Impostazioni, profilo, esci) non resta
   chiuso nella colonna stretta: si apre fuori dalla barra, con la sua larghezza piena. */
(function () {
  var d = document.querySelector('details.bl-utente'); if (!d) return;
  var t = d.querySelector('.bl-tendina'); if (!t) return;
  function rimetti() { if (t.parentNode !== d) { d.appendChild(t); t.classList.remove('bl-tendina-fuori'); t.removeAttribute('style'); } }
  d.addEventListener('toggle', function () {
    if (!d.open) { rimetti(); return; }
    if (!document.documentElement.classList.contains('barra-ridotta') || window.innerWidth < 1024) return;
    var r = d.querySelector('summary').getBoundingClientRect();
    document.body.appendChild(t);
    t.classList.add('bl-tendina-fuori');
    t.style.left = (r.right + 8) + 'px';
    t.style.bottom = Math.max(8, window.innerHeight - r.bottom) + 'px';
  });
  document.addEventListener('click', function (e) {  // il menu portato fuori: si chiude toccando fuori
    if (d.open && t.parentNode !== d && !t.contains(e.target) && !d.contains(e.target)) d.open = false;
  });
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && d.open) d.open = false; });

  // 14/12/2026, richiesta dell'utente: con la barra ridotta, passando sopra il profilo si aprono le sue voci come
  // toccandolo; si richiudono poco dopo che il mouse è uscito sia dal profilo sia dal menu
  var chiudi = null;
  function ridotta() { return document.documentElement.classList.contains('barra-ridotta') && window.innerWidth >= 1024; }
  function resta() { clearTimeout(chiudi); }
  function esci() { if (!ridotta()) return; clearTimeout(chiudi); chiudi = setTimeout(function () { d.open = false; }, 350); }
  d.addEventListener('mouseenter', function () { if (!ridotta()) return; resta(); if (!d.open) d.open = true; });
  d.addEventListener('mouseleave', esci);
  t.addEventListener('mouseenter', resta);
  t.addEventListener('mouseleave', esci);
})();

/* 13/12/2026, richiesta dell'utente: dashboard amministratore più chiara dal telefono. I filtri dei dealer partono
   ripiegati (aperti se ce n'è uno attivo) e le tabelle della console diventano carte con l'etichetta di ogni dato. */
(function () {
  if (window.innerWidth >= 1024) return;
  document.querySelectorAll('details[data-chiudi-al-telefono]').forEach(function (d) {
    if (!d.closest('.cs-filtri-chiusi') && !d.querySelector('.cs-filtro.attivo')) d.open = false;
  });
  document.querySelectorAll('table.cs-tabella:not(.ap-carte):not(.cs-tabella-mansioni)').forEach(function (t) {
    var nomi = [].map.call(t.querySelectorAll('thead th'), function (th) { return th.textContent.trim(); });
    if (!nomi.length) return;
    t.classList.add('cs-carte-tel');
    t.querySelectorAll('tbody tr').forEach(function (tr) {
      var col = 0;
      [].forEach.call(tr.children, function (td) {
        if (!td.hasAttribute('data-e') && nomi[col]) td.setAttribute('data-e', nomi[col]);
        col += td.colSpan || 1;
      });
    });
  });
})();

/* 13/12/2026: nelle strisce che scorrono di lato (schede del dealer, periodo) la voce scelta si vede subito */
(function () {
  document.querySelectorAll('.cs-schede, .periodo-segmenti').forEach(function (n) {
    var a = n.querySelector('.attivo');
    if (!a || n.scrollWidth <= n.clientWidth) return;
    n.scrollLeft = Math.max(0, a.offsetLeft - (n.clientWidth - a.offsetWidth) / 2);
  });
})();

/* 14/12/2026, richiesta dell'utente: "Portami qui" / "Trova l'auto" dal telefono. Prima si guarda quanto è lontana:
   oltre 500 m si apre l'app delle mappe con il percorso in auto (Mappe su iPhone, Google Maps sugli altri); entro 500 m
   si apre Trova l'auto, con freccia e distanza come «Dov'è» di Apple. Senza posizione si apre Trova l'auto. */
(function () {
  var LIMITE_M = 500;
  function metri(a, b, c, d) {
    var r = Math.PI / 180, x = Math.sin((c - a) * r / 2), y = Math.sin((d - b) * r / 2);
    return 2 * 6371000 * Math.asin(Math.sqrt(x * x + Math.cos(a * r) * Math.cos(c * r) * y * y));
  }
  function iphone() { return /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1); }
  function percorso(lat, lon) {
    return iphone() ? 'https://maps.apple.com/?daddr=' + lat + ',' + lon + '&dirflg=d'
                    : 'https://www.google.com/maps/dir/?api=1&destination=' + lat + ',' + lon + '&travelmode=driving';
  }
  document.addEventListener('click', function (e) {
    var a = e.target.closest && e.target.closest('a[data-portami]');
    if (!a || window.innerWidth >= 1024) return;
    var lat = parseFloat(a.dataset.lat), lon = parseFloat(a.dataset.lon);
    var trova = a.dataset.trova !== undefined ? a.dataset.trova : a.getAttribute('href');
    if (isNaN(lat) || isNaN(lon) || !navigator.geolocation) return;
    e.preventDefault();
    if (a.dataset.cerco) return;
    a.dataset.cerco = '1';
    var testo = a.innerHTML;
    a.classList.add('portami-cerco');
    function vai(url, fuori) {
      delete a.dataset.cerco; a.classList.remove('portami-cerco'); a.innerHTML = testo;
      if (fuori) window.location.href = url; else window.location.assign(url);
    }
    navigator.geolocation.getCurrentPosition(function (p) {
      var d = metri(p.coords.latitude, p.coords.longitude, lat, lon);
      if (d > LIMITE_M || !trova) vai(percorso(lat, lon), true); else vai(trova);
    }, function () { vai(trova || percorso(lat, lon), !trova); },
    { enableHighAccuracy: false, timeout: 8000, maximumAge: 60000 });
  });
})();

// Palette ⌘K (14/12/2026, rifacimento fase 2): una ricerca da ogni pagina per oggetti (veicoli, DDT, adesivi; dealer e
// proposte nella console), pagine (voci della barra laterale) e azioni (_palette.html). ⌘K / Ctrl+K o "/" la aprono,
// frecce e Invio scelgono, Esc chiude. "?" mostra le scorciatoie; "g" poi una lettera porta alle pagine principali.
(function () {
  var dlg = document.getElementById('palette');
  if (!dlg || typeof dlg.showModal !== 'function') return;
  var campo = document.getElementById('palette-q'), lista = document.getElementById('palette-ris');
  var api = dlg.getAttribute('data-api'), azioni = [];
  try { azioni = JSON.parse(document.getElementById('palette-azioni').textContent) || []; } catch (e) { azioni = []; }
  var mac = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);
  document.querySelectorAll('[data-tasto-cmd]').forEach(function (k) { k.textContent = mac ? '⌘K' : 'Ctrl K'; });
  function pagine() {
    var visti = {}, out = [];
    document.querySelectorAll('.barra-laterale .bl-menu a[href], .barra-laterale .bl-tendina a[href]').forEach(function (a) {
      var t = (a.textContent || '').replace(/\s+/g, ' ').replace(/\d+$/, '').trim(), u = a.getAttribute('href');
      // 18/12/2026: le copie per il cassetto del telefono di voci che dal computer stanno nel menu della mansione
      if (a.hasAttribute('data-fuori-palette') && window.matchMedia('(min-width: 1024px)').matches) return;
      if (!t || !u || u === '#' || visti[u]) return;
      visti[u] = 1; out.push({ titolo: t, url: u, sotto: 'Pagina' });
    });
    return out;
  }
  var sezioni = [], scelto = 0, timer = null, ultima = '';
  function norm(t) { return (t || '').toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g, ''); }
  function filtra(voci, q) {
    if (!q) return voci.slice(0, 6);
    var p = norm(q).split(/\s+/).filter(Boolean);
    return voci.filter(function (v) { var t = norm(v.titolo + ' ' + (v.sotto || '')); return p.every(function (x) { return t.indexOf(x) >= 0; }); }).slice(0, 8);
  }
  function esc(t) { var d = document.createElement('div'); d.textContent = t == null ? '' : String(t); return d.innerHTML; }
  var CHIAVE_RECENTI = 'getvingo-recenti-' + (location.pathname.indexOf('/piattaforma') === 0 ? 'console' : 'portale');
  function recenti() {
    try { return (JSON.parse(localStorage.getItem(CHIAVE_RECENTI) || '[]') || []).filter(function (v) { return v.url !== location.pathname + location.search; }).slice(0, 5); }
    catch (e) { return []; }
  }
  (function ricorda() {
    var h1 = document.querySelector('main h1');
    if (!h1 || document.querySelector('form.accesso')) return;
    var sopra = document.querySelector('main .sotto-titolo');
    var voce = { titolo: h1.textContent.replace(/\s+/g, ' ').trim(), url: location.pathname + location.search,
                 sotto: sopra ? sopra.textContent.replace(/\s+/g, ' ').trim() : '' };
    try {
      var tutte = (JSON.parse(localStorage.getItem(CHIAVE_RECENTI) || '[]') || []).filter(function (v) { return v.url !== voce.url; });
      tutte.unshift(voce);
      localStorage.setItem(CHIAVE_RECENTI, JSON.stringify(tutte.slice(0, 8)));
    } catch (e) {}
  })();
  function disegna(caricando) {
    var html = '', n = 0;
    sezioni.forEach(function (s) {
      if (!s.voci.length) return;
      html += '<div class="palette-gruppo">' + esc(s.nome) + '</div>';
      s.voci.forEach(function (v) {
        html += '<a role="option" class="palette-voce' + (n === scelto ? ' scelta' : '') + '" data-n="' + n + '" href="' + esc(v.url) + '"' +
          (n === scelto ? ' aria-selected="true"' : '') + '><b>' + esc(v.titolo) + '</b>' + (v.sotto ? '<small>' + esc(v.sotto) + '</small>' : '') + '</a>';
        n++;
      });
    });
    if (caricando) html += '<div class="palette-scheletro" aria-hidden="true"><i></i><i></i></div>';
    if (!n && !caricando) html = '<p class="palette-vuoto">Nessun risultato per “' + esc(campo.value) + '”.</p>';
    lista.innerHTML = html;
    var s = lista.querySelector('.scelta'); if (s && s.scrollIntoView) s.scrollIntoView({ block: 'nearest' });
  }
  function aggiorna() {
    var q = campo.value.trim();
    scelto = 0;
    // 16/12/2026: senza testo prima le pagine aperte di recente (ricordate sul dispositivo)
    sezioni = (q ? [] : [{ nome: 'Recenti', voci: recenti() }]).concat(
      [{ nome: 'Azioni', voci: filtra(azioni, q) }, { nome: 'Pagine', voci: filtra(pagine(), q) }]);
    disegna(api && q.length >= 2);
    clearTimeout(timer);
    if (!api || q.length < 2) return;
    timer = setTimeout(function () {
      ultima = q;
      fetch(api + '?q=' + encodeURIComponent(q), { credentials: 'same-origin', headers: { 'Accept': 'application/json' } })
        .then(function (r) { return r.ok ? r.json() : {}; }).then(function (d) {
          if (ultima !== campo.value.trim()) return;
          var nomi = { auto: 'Veicoli', ddt: 'DDT', adesivi: 'Adesivi NFC', dealer: 'Dealer', schede: 'Schede del dealer',
                       account: 'Account', partner: 'Partner lavorazioni', proposte: 'Trattative', pacchetti: 'Pacchetti' };
          var oggetti = [];
          Object.keys(nomi).forEach(function (k) {
            if (d[k] && d[k].length) oggetti.push({ nome: nomi[k], voci: d[k].filter(function (v) { return v.url; }).map(function (v) {
              return { titolo: v.titolo, url: v.url, sotto: [v.targa, v.vin ? '…' + v.vin.slice(-8) : '', v.sotto].filter(Boolean).join(' · ') };
            }) });
          });
          sezioni = oggetti.concat(sezioni);
          disegna(false);
        }).catch(function () { disegna(false); });
    }, 160);
  }
  function apri() { if (dlg.open) return; campo.value = ''; dlg.showModal(); aggiorna(); campo.focus(); }
  window.getvingoApriRicerca = apri;
  function totale() { return lista.querySelectorAll('.palette-voce').length; }
  campo.addEventListener('input', aggiorna);
  campo.addEventListener('keydown', function (e) {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      var t = totale(); if (!t) return;
      scelto = (scelto + (e.key === 'ArrowDown' ? 1 : -1) + t) % t; disegna(false);
    } else if (e.key === 'Enter') {
      var a = lista.querySelector('.palette-voce.scelta'); if (a) { e.preventDefault(); location.href = a.getAttribute('href'); }
    }
  });
  lista.addEventListener('mousemove', function (e) {
    var a = e.target.closest && e.target.closest('.palette-voce');
    if (a && +a.dataset.n !== scelto) { scelto = +a.dataset.n; lista.querySelectorAll('.palette-voce').forEach(function (x) { x.classList.toggle('scelta', x === a); }); }
  });
  dlg.addEventListener('click', function (e) { if (e.target === dlg) dlg.close(); });
  document.addEventListener('click', function (e) { if (e.target.closest && e.target.closest('[data-apri-palette]')) { e.preventDefault(); apri(); } });
  function scrive(el) { return el && (el.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName)); }
  var attesaG = 0;
  var vai = { h: '/', s: '/stock', l: '/lavorazioni', p: '/preparazione', d: '/ddt', c: '/consegne' };
  document.addEventListener('keydown', function (e) {
    if ((e.metaKey || e.ctrlKey) && (e.key === 'k' || e.key === 'K')) { e.preventDefault(); dlg.open ? dlg.close() : apri(); return; }
    if (e.metaKey || e.ctrlKey || e.altKey || scrive(e.target) || document.querySelector('dialog[open]')) return;
    if (e.key === '/') { e.preventDefault(); apri(); return; }
    if (e.key === '?') { e.preventDefault(); var sc = document.getElementById('scorciatoie'); if (sc && sc.showModal) sc.showModal(); return; }
    if (e.key === 'g') { attesaG = Date.now(); return; }
    if (attesaG && Date.now() - attesaG < 1200 && vai[e.key] && !location.pathname.startsWith('/piattaforma')) {
      attesaG = 0; location.href = vai[e.key];
    }
  });
})();

// "Mostra tutte" (14/12/2026, rifacimento fase 3): negli elenchi lunghi si vedono le prime righe, le altre ([data-oltre])
// compaiono toccando il pulsante della stessa sezione, che poi sparisce.
document.addEventListener('click', function (e) {
  var b = e.target.closest && e.target.closest('[data-mostra-oltre]');
  if (!b) return;
  var box = b.closest('section, .y-box, .scheda') || document;
  box.querySelectorAll('[data-oltre]').forEach(function (r) { r.hidden = false; r.removeAttribute('data-oltre'); });
  b.remove();
});

/* Rifacimento fase 3: un indirizzo con #ancora apre il riquadro ripiegato che la contiene */
(function () {
  function apri() {
    if (!location.hash || location.hash.length < 2) return;
    var el; try { el = document.querySelector(location.hash); } catch (e) { return; }
    for (var n = el; n; n = n.parentElement) if (n.tagName === 'DETAILS') n.open = true;
  }
  document.addEventListener('DOMContentLoaded', apri);
  window.addEventListener('hashchange', apri);
})();

/* Rifacimento fase 4: modalità Esterno (piazzale al sole, guanti), ricordata sul dispositivo */
(function () {
  document.addEventListener('DOMContentLoaded', function () {
    document.querySelectorAll('[data-esterno]').forEach(function (c) {
      c.checked = document.documentElement.classList.contains('esterno');
      c.addEventListener('change', function () {
        var on = c.checked, d = document.documentElement;
        d.classList.toggle('esterno', on); d.classList.toggle('no-vetro', on);
        try { on ? localStorage.setItem('getvingo-esterno', '1') : localStorage.removeItem('getvingo-esterno'); } catch (e) {}
        if (navigator.vibrate) navigator.vibrate(20);
        if (window.getvingoAvviso) window.getvingoAvviso(on ? 'Modalità Esterno accesa' : 'Modalità Esterno spenta', 'ok');
      });
    });
  });
})();

/* Rifacimento fase 7: viste salvate (filtri e ricerca di una pagina), ricordate su questo dispositivo */
(function () {
  function leggi(k) { try { return JSON.parse(localStorage.getItem(k) || '[]'); } catch (e) { return []; } }
  function scrivi(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) {} }
  function disegna(nav) {
    var k = nav.getAttribute('data-viste'), viste = leggi(k);
    nav.textContent = '';
    nav.hidden = !viste.length;
    viste.forEach(function (v, n) {
      var a = document.createElement('a');
      a.className = 'chip vista-salvata' + (location.pathname + location.search === v.url ? ' attivo' : '');
      a.href = v.url; a.textContent = v.nome;
      var x = document.createElement('button');
      x.type = 'button'; x.className = 'vista-x'; x.setAttribute('aria-label', 'Togli la vista ' + v.nome); x.textContent = '✕';
      x.addEventListener('click', function (e) {
        e.preventDefault(); e.stopPropagation();
        var tutte = leggi(k); tutte.splice(n, 1); scrivi(k, tutte); disegna(nav);
      });
      a.appendChild(x); nav.appendChild(a);
    });
  }
  document.addEventListener('DOMContentLoaded', function () {
    document.querySelectorAll('nav[data-viste]').forEach(disegna);
    document.querySelectorAll('[data-salva-vista]').forEach(function (b) {
      b.addEventListener('click', function () {
        var k = b.getAttribute('data-salva-vista');
        var nome = (window.prompt('Nome della vista (es. "Usate in sede")') || '').trim().slice(0, 40);
        if (!nome) return;
        var viste = leggi(k).filter(function (v) { return v.nome !== nome; });
        viste.push({ nome: nome, url: location.pathname + location.search });
        scrivi(k, viste.slice(-8));
        document.querySelectorAll('nav[data-viste="' + k + '"]').forEach(disegna);
        if (window.getvingoAvviso) window.getvingoAvviso('Vista "' + nome + '" salvata', 'ok');
      });
    });
  });
})();

/* Rifacimento fase 7: benvenuto al primo accesso (solo sulla pagina iniziale, una volta per persona su questo
   dispositivo; mai nei programmi di prova automatici). Si riapre con [data-apri-benvenuto] da Il mio profilo. */
(function () {
  document.addEventListener('DOMContentLoaded', function () {
    var d = document.getElementById('benvenuto');
    if (!d || typeof d.showModal !== 'function') return;
    var k = d.getAttribute('data-benvenuto');
    function visto() { try { localStorage.setItem(k, '1'); } catch (e) {} }
    d.querySelector('[data-chiudi-benvenuto]').addEventListener('click', function () { visto(); d.close(); });
    d.addEventListener('close', visto);
    document.querySelectorAll('[data-apri-benvenuto]').forEach(function (b) {
      b.addEventListener('click', function (e) { e.preventDefault(); d.showModal(); });
    });
    var gia = true; try { gia = localStorage.getItem(k) === '1'; } catch (e) {}
    if (!gia && d.hasAttribute('data-benvenuto-auto') && !navigator.webdriver) setTimeout(function () { d.showModal(); }, 600);
  });
})();

// 17/12/2026, segnalazione dell'utente ("attenzione alle finestre secondarie nella pagina nuovi clienti"): il menu •••
// delle carte di Nuovi clienti sta dentro una bacheca che scorre di lato e ne veniva tagliato. Aperto, esce sopra la
// pagina (position: fixed) sotto il suo pulsante, o sopra se in basso non c'è spazio, sempre dentro lo schermo;
// si rimette a posto quando la pagina o la bacheca scorrono e quando si apre "Chiudi la trattativa" al suo interno.
(function () {
  var MARGINE = 8;
  function metti(d) {
    var m = d.querySelector('.cs-altro-menu'), s = d.querySelector('summary');
    if (!m || !s || !d.open) return;
    m.classList.add('cs-altro-fuori');
    m.style.maxHeight = '';
    var r = s.getBoundingClientRect(), w = m.offsetWidth, h = m.offsetHeight;
    var vw = document.documentElement.clientWidth, vh = window.innerHeight;
    var left = Math.min(Math.max(MARGINE, r.right - w), vw - w - MARGINE);
    var sotto = vh - r.bottom - MARGINE - 4, sopra = r.top - MARGINE - 4, top;
    if (h <= sotto || sotto >= sopra) { top = r.bottom + 4; if (h > sotto) m.style.maxHeight = sotto + 'px'; }
    else { top = Math.max(MARGINE, r.top - 4 - h); if (h > sopra) m.style.maxHeight = sopra + 'px'; }
    m.style.left = left + 'px'; m.style.top = top + 'px';
  }
  function togli(d) {
    var m = d.querySelector('.cs-altro-menu');
    if (m) { m.classList.remove('cs-altro-fuori'); m.removeAttribute('style'); }
  }
  document.querySelectorAll('details.cs-altro').forEach(function (d) {
    d.addEventListener('toggle', function () {
      if (d.open) {
        document.querySelectorAll('details.cs-altro[open]').forEach(function (x) { if (x !== d) x.open = false; });
        metti(d);
      } else togli(d);
    });
    d.querySelectorAll('details').forEach(function (dentro) { dentro.addEventListener('toggle', function () { metti(d); }); });
  });
  var tutti = function () { document.querySelectorAll('details.cs-altro[open]').forEach(metti); };
  window.addEventListener('resize', tutti);
  document.addEventListener('scroll', tutti, true);  // anche lo scorrimento della bacheca
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') document.querySelectorAll('details.cs-altro[open]').forEach(function (x) { x.open = false; });
  });
})();

// 18/12/2026, design definitivo v2: "copia" accanto ai contatti della scheda persona (_macro.scheda_persona)
document.addEventListener('click', function (e) {
  var b = e.target.closest && e.target.closest('[data-copia]');
  if (!b) return;
  var testo = b.getAttribute('data-copia');
  function fatto() { if (window.getvingoAvviso) window.getvingoAvviso('Copiato: ' + testo, 'ok'); }
  if (navigator.clipboard) navigator.clipboard.writeText(testo).then(fatto).catch(function () {});
});

/* Mostra la password (22/12/2026, pagina di accesso): l'occhio accanto al campo la mostra e la nasconde */
document.addEventListener('click', function (e) {
  var b = e.target.closest && e.target.closest('[data-mostra-password]');
  if (!b) return;
  var campo = b.parentNode.querySelector('input');
  if (!campo) return;
  var mostra = campo.type === 'password';
  campo.type = mostra ? 'text' : 'password';
  b.setAttribute('aria-pressed', mostra ? 'true' : 'false');
  b.setAttribute('aria-label', mostra ? 'Nascondi la password' : 'Mostra la password');
  campo.focus();
});

/* Regole delle password nuove (22/12/2026): la lista sotto il campo (_macro.regole_password) si spunta mentre si scrive.
   Stesse regole di accessi.regole_mancanti; il server ricontrolla sempre. */
(function () {
  function prova(campo) {
    var modulo = campo.form, lista = modulo && modulo.querySelector('.regole-password');
    if (!lista) return;
    var p = campo.value || '', basso = p.toLowerCase(), pezzi = [];
    var email = modulo.querySelector('input[name="email"]'), nomi = modulo.querySelectorAll('input[name="nome"], input[name="cognome"]');
    if (email && email.value) pezzi.push(email.value.split('@')[0].toLowerCase());
    nomi.forEach(function (n) { (n.value || '').toLowerCase().split(/\s+/).forEach(function (x) { pezzi.push(x); }); });
    var esito = {
      lunga: p.length >= 10, maiuscola: /[A-ZÀ-Ý]/.test(p), minuscola: /[a-zß-ÿ]/.test(p), numero: /\d/.test(p),
      speciale: /[^A-Za-zÀ-ÿ0-9\s]/.test(p),
      personale: !pezzi.some(function (x) { return x.length >= 3 && basso.indexOf(x) !== -1; })
    };
    lista.classList.toggle('iniziata', p.length > 0);
    lista.querySelectorAll('[data-regola]').forEach(function (li) { li.classList.toggle('ok', !!esito[li.dataset.regola]); });
  }
  document.addEventListener('input', function (e) {
    var t = e.target;
    if (!t.form) return;
    var campo = t.matches && t.matches('[data-password-sicura]') ? t : t.form.querySelector('[data-password-sicura]');
    if (campo) prova(campo);
  });
})();

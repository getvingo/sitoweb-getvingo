// Chiedi a Getvingo (22/12/2026): barra della Home. Mentre si scrive i risultati veloci (/api/trova); Invio fa la
// domanda all'assistente (/api/assistente/chat) e la risposta resta sotto la barra con le carte dei veicoli e dei DDT.
// Le domande successive continuano la stessa conversazione finché non si tocca "Nuova domanda".
(function () {
  'use strict';
  function el(tag, cls, testo) { var e = document.createElement(tag); if (cls) e.className = cls; if (testo != null) e.textContent = testo; return e; }
  function csrf() { return window.DOVIN_CSRF || ''; }
  function pagine() {
    var visti = {}, out = [];
    document.querySelectorAll('.barra-laterale .bl-menu a[href], .barra-laterale .bl-tendina a[href]').forEach(function (a) {
      var t = (a.textContent || '').replace(/\s+/g, ' ').replace(/\d+$/, '').trim(), u = a.getAttribute('href');
      if (a.hasAttribute('data-fuori-palette') && window.matchMedia('(min-width: 1024px)').matches) return;
      if (!t || !u || u === '#' || visti[u]) return;
      visti[u] = 1; out.push({ titolo: t, url: u });
    });
    return out;
  }

  // BETA 23/12/2026: pannello "Chiedi a Getvingo" del Cerca in cima alla barra. ⌘G / Ctrl+G da ogni pagina (anche
  // ⌘K e "/", che prima aprivano la ricerca); si apre col cursore già nel campo.
  var foglio = document.getElementById('foglio-chiedi');
  if (foglio && foglio.showModal) {
    var mac = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);
    document.querySelectorAll('[data-tasto-g]').forEach(function (k) { k.textContent = mac ? '⌘G' : 'Ctrl G'; });
    var tasto = foglio.querySelector('.foglio-chiedi-tasto'); if (tasto && !mac) tasto.textContent = 'Ctrl+G da ogni pagina';
    var apriFoglio = function () {
      if (!foglio.open) foglio.showModal();
      setTimeout(function () { var c = foglio.querySelector('[data-chiedi-testo]'); if (c) c.focus(); }, 30);
    };
    document.querySelectorAll('[data-apri-dialogo="foglio-chiedi"]').forEach(function (b) { b.addEventListener('click', function () { setTimeout(apriFoglio, 0); }); });
    document.addEventListener('keydown', function (e) {
      var k = (e.key || '').toLowerCase();
      var scrive = e.target && (e.target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName));
      if ((e.metaKey || e.ctrlKey) && !e.altKey && (k === 'g' || k === 'k')) {
        e.preventDefault(); e.stopImmediatePropagation();
        if (foglio.open) foglio.close(); else apriFoglio();
      } else if (k === '/' && !scrive && !document.querySelector('dialog[open]')) {
        e.preventDefault(); e.stopImmediatePropagation(); apriFoglio();
      }
    }, true);
  }

  document.querySelectorAll('[data-chiedi]').forEach(function (box) {
    var ia = box.dataset.ia === '1';
    var form = box.querySelector('form'), campo = box.querySelector('[data-chiedi-testo]');
    var veloci = box.querySelector('[data-chiedi-veloci]'), esempi = box.querySelector('[data-chiedi-esempi]');
    var dialogo = box.querySelector('[data-chiedi-dialogo]'), messaggi = box.querySelector('[data-chiedi-messaggi]');
    var mic = box.querySelector('[data-chiedi-mic]');
    var storia = [], link = [], scelto = -1, timer = null, ultima = '', richiesta = 0, occupato = false;

    function apriVeloci(si) { veloci.hidden = !si; campo.setAttribute('aria-expanded', si ? 'true' : 'false'); box.classList.toggle('con-veloci', si); }
    function evidenzia(n) {
      link.forEach(function (a, k) { a.classList.toggle('scelto', k === n); a.setAttribute('aria-selected', k === n ? 'true' : 'false'); });
      scelto = n; if (link[n]) link[n].scrollIntoView({ block: 'nearest' });
    }
    function mostraVeloci(dati, q) {
      veloci.replaceChildren(); link = []; scelto = -1;
      if (ia) {
        var chiedi = el('button', 'chiedi-voce chiedi-domanda'); chiedi.type = 'button';
        chiedi.append(el('b', null, 'Chiedi a Getvingo: «' + q + '»'), el('small', null, 'Invio · risponde con i dati del portale'));
        chiedi.addEventListener('click', function () { domanda(q); });
        veloci.appendChild(chiedi); link.push(chiedi);
      }
      // BETA 23/12/2026: anche le pagine della barra laterale (al posto della ricerca ⌘K)
      if (box.hasAttribute('data-pagine')) {
        var ql = q.toLowerCase(), pag = pagine().filter(function (p) { return p.titolo.toLowerCase().indexOf(ql) !== -1; }).slice(0, 4);
        if (pag.length) {
          veloci.appendChild(el('div', 'chiedi-gruppo', 'Pagine'));
          pag.forEach(function (p) { var a = el('a', 'chiedi-voce'); a.href = p.url; a.setAttribute('role', 'option'); a.append(el('b', null, p.titolo), el('small', null, 'Pagina')); veloci.appendChild(a); link.push(a); });
        }
      }
      [['auto', 'Veicoli'], ['ddt', 'DDT'], ['adesivi', 'Adesivi']].forEach(function (gr) {
        var voci = dati[gr[0]] || [];
        if (!voci.length) return;
        veloci.appendChild(el('div', 'chiedi-gruppo', gr[1]));
        voci.forEach(function (v) {
          var a = el(v.url ? 'a' : 'div', 'chiedi-voce' + (v.fase ? ' fase-' + v.fase : ''));
          a.setAttribute('role', 'option');
          if (v.url) { a.href = v.url; link.push(a); }
          var t = el('b', null, v.titolo);
          if (v.vin) t.appendChild(el('span', 'chiedi-vin', '…' + v.vin.slice(-8)));
          a.append(t, el('small', null, v.sotto || ''));
          veloci.appendChild(a);
        });
      });
      if (!ia && link.length === 0) veloci.appendChild(el('div', 'chiedi-niente', 'Niente con «' + q + '». Prova le ultime cifre del telaio, la targa o il numero del DDT.'));
      apriVeloci(true);
    }
    function cercaVeloce() {
      var q = campo.value.trim();
      if (q === ultima) return;
      ultima = q;
      if (q.length < 2) { apriVeloci(false); return; }
      var n = ++richiesta;
      fetch('/api/trova?q=' + encodeURIComponent(q), { credentials: 'same-origin' })
        .then(function (r) { return r.json(); })
        .then(function (d) { if (n === richiesta && campo.value.trim() === q) mostraVeloci(d, q); })
        .catch(function () {});
    }

    // ------- risposta dell'assistente
    function testoRisposta(t) {
      // righe che iniziano con "• " diventano un elenco; il resto paragrafi
      var frag = document.createDocumentFragment(), lista = null;
      t.split(/\n+/).forEach(function (riga) {
        riga = riga.trim(); if (!riga) return;
        if (/^[•\-*]\s+/.test(riga)) {
          if (!lista) { lista = el('ul'); frag.appendChild(lista); }
          lista.appendChild(el('li', null, riga.replace(/^[•\-*]\s+/, '')));
        } else { lista = null; frag.appendChild(el('p', null, riga)); }
      });
      return frag;
    }
    function carte(dati) {
      var c = el('div', 'chiedi-carte');
      // BETA 23/12/2026: azioni preparate dall'assistente, si confermano nella pagina che si apre
      (dati.azioni || []).forEach(function (z) {
        var a = el('a', 'chiedi-carta chiedi-azione'); a.href = z.url;
        a.append(el('b', null, z.titolo));
        if (z.sotto) a.appendChild(el('span', null, z.sotto));
        c.appendChild(a);
      });
      (dati.veicoli || []).forEach(function (v) {
        var a = el('a', 'chiedi-carta'); a.href = v.url;
        a.append(el('b', null, v.descrizione), el('span', 'chiedi-vin', '…' + v.vin));
        c.appendChild(a);
        if (v.mappa) { var m = el('a', 'chiedi-carta chiedi-portami'); m.href = v.mappa; m.target = '_blank'; m.rel = 'noopener'; m.textContent = 'Portami qui'; c.appendChild(m); }
      });
      (dati.ddt || []).forEach(function (d) {
        var a = el('a', 'chiedi-carta chiedi-carta-ddt'); a.href = d.url;
        a.append(el('b', null, 'DDT ' + d.numero), el('span', null, d.veicolo + ' · ' + d.tratta));
        c.appendChild(a);
      });
      return c.children.length ? c : null;
    }
    function domanda(q) {
      q = (q || '').trim();
      if (!q || occupato) return;
      occupato = true; apriVeloci(false); box.classList.add('attivo');
      if (esempi) esempi.hidden = true;
      dialogo.hidden = false;
      messaggi.appendChild(el('div', 'chiedi-m chiedi-tu', q));
      var attesa = el('div', 'chiedi-m chiedi-lui chiedi-attesa'); attesa.append(el('i'), el('i'), el('i'), el('span', null, 'Cerco nei dati del portale…'));
      messaggi.appendChild(attesa); attesa.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
      storia.push({ ruolo: 'utente', testo: q });
      campo.value = ''; ultima = '';
      fetch('/api/assistente/chat', { method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-CSRF': csrf() },
        body: JSON.stringify({ messaggi: storia }) })
        .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
        .then(function (x) {
          attesa.remove();
          var m = el('div', 'chiedi-m chiedi-lui');
          if (!x.ok || x.d.errore) { m.classList.add('errore'); m.textContent = x.d.errore || 'Non riesco a rispondere adesso. Riprova.'; storia.pop(); }
          else { m.appendChild(testoRisposta(x.d.risposta)); var c = carte(x.d); if (c) m.appendChild(c); storia.push({ ruolo: 'assistente', testo: x.d.risposta }); }
          messaggi.appendChild(m); m.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
        })
        .catch(function () { attesa.remove(); storia.pop(); messaggi.appendChild(el('div', 'chiedi-m chiedi-lui errore', 'Connessione assente: riprova.')); })
        .finally(function () { occupato = false; campo.placeholder = 'Chiedi ancora, oppure tocca Nuova domanda'; campo.focus(); });
    }
    function nuova() {
      storia = []; messaggi.replaceChildren(); dialogo.hidden = true; box.classList.remove('attivo');
      if (esempi) esempi.hidden = false; campo.value = ''; campo.focus();
    }

    campo.addEventListener('input', function () { clearTimeout(timer); timer = setTimeout(cercaVeloce, 160); });
    campo.addEventListener('focus', function () { if (campo.value.trim().length >= 2 && veloci.childNodes.length) apriVeloci(true); });
    campo.addEventListener('keydown', function (e) {
      if (e.key === 'ArrowDown' && link.length) { e.preventDefault(); evidenzia(Math.min(scelto + 1, link.length - 1)); }
      else if (e.key === 'ArrowUp' && link.length) { e.preventDefault(); evidenzia(Math.max(scelto - 1, 0)); }
      else if (e.key === 'Escape') { apriVeloci(false); }
    });
    form.addEventListener('submit', function (e) {
      e.preventDefault();
      var q = campo.value.trim(); if (!q) return;
      var vai = !veloci.hidden && link[scelto];
      if (vai) { vai.click(); return; }
      if (ia) domanda(q); else location.href = box.dataset.cerca + '?q=' + encodeURIComponent(q);
    });
    box.querySelectorAll('[data-chiedi-esempio]').forEach(function (b) { b.addEventListener('click', function () { domanda(b.textContent); }); });
    var bNuova = box.querySelector('[data-chiedi-nuova]'); if (bNuova) bNuova.addEventListener('click', nuova);
    document.addEventListener('pointerdown', function (e) { if (!box.contains(e.target)) apriVeloci(false); });
    if (mic && window.DovinVoce && DovinVoce.supportato && DovinVoce.supportato()) {
      mic.hidden = false;
      mic.addEventListener('click', function () {
        DovinVoce.ascolta(mic, function (testo, finale) { campo.value = testo; if (finale) { if (ia) domanda(testo); else cercaVeloce(); } });
      });
    }
  });
})();

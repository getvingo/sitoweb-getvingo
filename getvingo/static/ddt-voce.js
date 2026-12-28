// "Dillo a Getvingo" nella schermata delle destinazioni (28/12/2026, solo Beta): da una frase l'assistente sceglie
// destinazione e lavorazione e apre il foglio della partenza già compilato. Firma e conferma restano alla persona.
(function () {
  var box = document.querySelector('[data-ddt-voce]'), foglio = document.getElementById('foglio-partenza');
  if (!box || !foglio) return;
  var campo = box.querySelector('input'), mic = box.querySelector('[data-voce-mic]'), vai = box.querySelector('[data-voce-vai]'),
      esito = box.querySelector('[data-voce-esito]');
  function scrivi(t) { esito.hidden = !t; esito.textContent = t || ''; }
  function scegli(nome, valore) {
    foglio.querySelectorAll('[name=' + nome + ']').forEach(function (r) { r.checked = !!valore && (r.value === valore || r.dataset.causale === valore); });
  }
  function compila() {
    var testo = campo.value.trim();
    if (!testo) { campo.focus(); return; }
    if (vai.disabled) return;
    vai.disabled = true; scrivi('Preparo il DDT…');
    fetch('/api/assistente/ddt', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRF': window.DOVIN_CSRF || '' },
                                   body: JSON.stringify({ veicolo_id: +box.dataset.ddtVoce, testo: testo }) })
      .then(function (r) { return r.json(); }).then(function (r) {
        if (r.errore) return scrivi(r.errore);
        var c = r.campi, b = c.a_sede_id && document.querySelector('[data-destinazione="' + c.a_sede_id + '"]');
        if (!b) return scrivi('Non ho capito dove la porti: scegli la destinazione qui sotto.');
        b.click();  // apre il foglio con la destinazione, come toccandola
        scegli('lavorazione', c.lavorazione); scegli('a_sede_causale', c.causale);
        foglio.querySelector('[name=lavorazione_note]').value = c.lavorazione_note || '';
        scrivi(c.dubbi ? 'Da controllare: ' + c.dubbi : c.riepilogo);
      }).catch(function () { scrivi('Assistente non raggiungibile: scegli la destinazione qui sotto.'); })
      .then(function () { vai.disabled = false; });
  }
  vai.addEventListener('click', compila);
  campo.addEventListener('keydown', function (e) { if (e.key === 'Enter') { e.preventDefault(); compila(); } });
  if (window.DovinVoce && window.DovinVoce.supportato()) mic.addEventListener('click', function () {
    window.DovinVoce.ascolta(mic, function (testo, finale) { campo.value = testo; if (finale) compila(); });
  }); else mic.hidden = true;
})();

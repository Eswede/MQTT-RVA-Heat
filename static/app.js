/* MQTT RVA Heat v0.20 - tyst live-uppdatering av dashboarden.
 * Pollar /api/state var 15:e sekund och skriver om hero-värden och
 * statusrutor på plats: ingen sidomladdning, ingen blink, scrollen står kvar.
 * Registrerar även service workern (fungerar bara över HTTPS/localhost;
 * på HTTP i LAN misslyckas det tyst och gränssnittet kör som vanlig sida). */
(function () {
  'use strict';

  try {
    if ('serviceWorker' in navigator &&
        (location.protocol === 'https:' || ['localhost', '127.0.0.1']
          .indexOf(location.hostname) >= 0)) {
      navigator.serviceWorker.register('/static/sw.js').catch(function () {});
    }
  } catch (e) { /* ignoreera: SW är en förbättring, inget krav */ }

  function set(id, text) {
    var el = document.getElementById(id);
    if (el && text !== undefined && text !== null) el.textContent = text;
  }

  function tick() {
    fetch('/api/state', {cache: 'no-store'})
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d) return;
        set('v-ar', d.ar);
        set('v-ute', d.ute);
        set('v-inject', d.inject + ' \u00b0C');
        set('v-influence', d.influence + ' \u00b0C');
        var dot = document.getElementById('d-mqtt');
        if (dot) dot.className = 'dot ' + (d.mqtt_ok ? 'ok' : 'warn');
        // v0.26: ESP32-injektorns chip (granskningspunkt #5)
        var chip = document.getElementById('chip-esp32');
        if (chip && d.esp32) {
          var e = d.esp32, lbl = 'ESP32: -', cls = '';
          var age = (d.esp32_age_s !== null && d.esp32_age_s !== undefined)
                    ? d.esp32_age_s : null;
          if (age === null) { lbl = 'ESP32: -'; }
          else if (d.injector_stale) {
            lbl = 'ESP32: offline/stale' + (e.lwt ? ' (' + e.lwt + ')' : '');
            cls = 'warn';
          } else if (e.relay) {
            lbl = 'ESP32: P\u00c5 ' + Number(e.temp_applied_c).toFixed(1) +
                  ' \u00b0C' + (e.code !== undefined ? ' kod ' + e.code : '');
            cls = 'ok';
          } else {
            lbl = 'ESP32: AV (' + (e.reason || 'AV') + ')';
            cls = 'warn';
          }
          chip.textContent = lbl;
          chip.className = 'chip ' + cls;
        }
      })
      .catch(function () { /* nätverk borta: behåll gamla värden */ });
  }

  setInterval(tick, 15000);
  tick();

  // v1.7.8: swajpa horisontellt for att byta flik. VANSTER = tillbaka
  // (foregaende flik), HOGER = framat. Pa forsta/sista fliken gor svepet
  // ingenting (blockar samtidigt Chromes eget kantsvep sa appen inte
  // stangs). app.js laddas nu pa alla sidor, sa svepet finns overallt.
  var PAGES = ['/', '/tuning', '/topics', '/setup'];
  var tx0 = null, ty0 = null, swiping = false;
  document.addEventListener('touchstart', function (e) {
    if (e.touches.length !== 1) { tx0 = null; return; }
    var t = e.target;
    if (t && (t.tagName === 'INPUT' || t.tagName === 'SELECT' ||
              t.tagName === 'TEXTAREA' || t.tagName === 'BUTTON' ||
              t.tagName === 'A')) { tx0 = null; return; }
    tx0 = e.touches[0].clientX;
    ty0 = e.touches[0].clientY;
    swiping = false;
  }, {passive: true});
  document.addEventListener('touchmove', function (e) {
    if (tx0 === null) return;
    var dx = e.touches[0].clientX - tx0;
    var dy = e.touches[0].clientY - ty0;
    if (!swiping && Math.abs(dx) > 12 && Math.abs(dx) > Math.abs(dy) * 1.5) {
      swiping = true;   // tydligt horisontellt svep: stoppa webblasarens
      e.preventDefault(); // eget kantsvep (t.ex. stanga appen pa forsta sidan)
    }
    if (swiping) e.preventDefault();
  }, {passive: false});
  document.addEventListener('touchend', function (e) {
    if (tx0 === null) return;
    var dx = e.changedTouches[0].clientX - tx0;
    var dy = e.changedTouches[0].clientY - ty0;
    tx0 = null;
    if (Math.abs(dx) < 60 || Math.abs(dx) < Math.abs(dy) * 1.5) return;
    var cur = PAGES.indexOf(location.pathname);
    if (cur < 0) return;
    var next = dx < 0 ? cur - 1 : cur + 1;   // vänster = tillbaka, höger = framåt
    if (next >= 0 && next < PAGES.length) location.href = PAGES[next];
  }, {passive: true});
})();

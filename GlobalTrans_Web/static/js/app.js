/* GlobalTrans portal - shared behaviour (theme, toasts, filters, cancel dialog, live price estimate). */
(function () {
  'use strict';
  var $ = function (s, r) { return (r || document).querySelector(s); };
  var $$ = function (s, r) { return Array.prototype.slice.call((r || document).querySelectorAll(s)); };
  var store = {
    get: function (k) { try { return localStorage.getItem(k); } catch (e) { return null; } },
    set: function (k, v) { try { localStorage.setItem(k, v); } catch (e) { /* private mode */ } }
  };

  /* theme */
  $$('[data-theme-toggle]').forEach(function (b) {
    b.addEventListener('click', function () {
      var root = document.documentElement;
      var next = root.dataset.theme === 'dark' ? 'light' : 'dark';
      root.dataset.theme = next;
      store.set('gt-theme', next);
    });
  });

  /* toasts: success fades out, errors stay until dismissed */
  $$('.toast').forEach(function (t) {
    function close() { t.classList.add('leaving'); setTimeout(function () { t.remove(); }, 260); }
    var x = $('button', t);
    if (x) x.addEventListener('click', close);
    if (!t.classList.contains('error')) setTimeout(close, 6500);
  });

  /* signing out forgets the chat history kept in this tab */
  $$('[data-logout]').forEach(function (a) {
    a.addEventListener('click', function () {
      try { Object.keys(sessionStorage).forEach(function (k) { if (k.indexOf('gt-chat') === 0) sessionStorage.removeItem(k); }); } catch (e) { /* ignore */ }
    });
  });

  /* sign-in: picking a portal fills the demo credentials */
  $$('input[name=role][data-user]').forEach(function (r) {
    r.addEventListener('change', function () {
      $('#uname').value = r.dataset.user;
      $('#pwd').value = r.dataset.pwd;
    });
  });

  /* sign-up: contractors also get the vehicle box */
  var su = $('#signup-form');
  if (su) {
    var sync = function () {
      var contr = $('#r-contractor').checked;
      $('#fleet-box').hidden = !contr;
      $('#contr-note').hidden = !contr;
    };
    $$('input[name=role]', su).forEach(function (r) { r.addEventListener('change', sync); });
    sync();
  }

  /* split cargo: tick vehicles, loads share out by capacity until you type your own */
  $$('[data-picker]').forEach(function (p) {
    var weight = parseFloat(p.dataset.weight) || 0;
    var sum = $('[data-sum]', p);
    var rows = $$('li', p).map(function (li) {
      return { box: $('input[type=checkbox]', li), load: $('[data-load]', li), wrap: $('.veh-load', li), cap: parseFloat($('input[type=checkbox]', li).dataset.cap) || 0, typed: false };
    });
    var r1 = function (n) { return Math.round(n * 10) / 10; };
    var share = function () {
      var on = rows.filter(function (r) { return r.box.checked; });
      var total = on.reduce(function (a, r) { return a + r.cap; }, 0);
      if (!on.length) return;
      if (on.some(function (r) { return r.typed; })) return;
      if (total < weight) { on.forEach(function (r) { r.load.value = r.cap; }); return; }
      var big = on.reduce(function (a, r) { return r.cap > a.cap ? r : a; }, on[0]);
      var used = 0;
      on.forEach(function (r) { if (r !== big) { var v = on.length === 1 ? weight : r1(weight * r.cap / total); r.load.value = v; used += v; } });
      big.load.value = r1(weight - used);
    };
    var paint = function () {
      var got = 0, bad = null, n = 0;
      rows.forEach(function (r) {
        r.wrap.classList.toggle('is-off', !r.box.checked);
        r.load.disabled = !r.box.checked;
        if (r.box.checked) {
          n++;
          var v = parseFloat(r.load.value) || 0; got += v;
          if (v > r.cap + 0.001) bad = r;
        }
      });
      var diff = Math.round((weight - got) * 10) / 10;
      sum.className = 'veh-sum small';
      if (!n) { sum.textContent = 'Tick at least one vehicle.'; sum.classList.add('bad'); }
      else if (bad) { sum.textContent = 'One vehicle is loaded above its capacity.'; sum.classList.add('bad'); }
      else if (Math.abs(diff) > 0.05) { sum.textContent = 'Assigned ' + (Math.round(got * 10) / 10) + ' of ' + weight + ' kg. ' + (diff > 0 ? diff + ' kg still to place.' : (-diff) + ' kg too much.'); sum.classList.add('bad'); }
      else { sum.textContent = 'All ' + weight + ' kg placed on ' + n + ' vehicle' + (n === 1 ? '' : 's') + '.'; sum.classList.add('ok'); }
    };
    rows.forEach(function (r) {
      r.box.addEventListener('change', function () { r.typed = false; rows.forEach(function (x) { x.typed = false; }); rows.forEach(function (x) { if (!x.box.checked) x.load.value = ''; }); share(); paint(); });
      r.load.addEventListener('input', function () { r.typed = true; paint(); });
    });
    share(); paint();
  });

  /* never double-submit a form (setTimeout keeps the clicked button's value in the request) */
  $$('form[method=post]').forEach(function (f) {
    f.addEventListener('submit', function () {
      setTimeout(function () { $$('button[type=submit]', f).forEach(function (b) { b.disabled = true; }); }, 0);
    });
  });

  /* rail: highlight the section on screen */
  var spy = $$('[data-spy]');
  if (spy.length && 'IntersectionObserver' in window) {
    var byId = {};
    spy.forEach(function (a) { byId[a.dataset.spy] = a; });
    var setActive = function (id) { spy.forEach(function (a) { a.classList.toggle('is-active', a.dataset.spy === id); }); };
    setActive(spy[0].dataset.spy);
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (e) { if (e.isIntersecting) setActive(e.target.id); });
    }, { rootMargin: '-25% 0px -65% 0px' });
    Object.keys(byId).forEach(function (id) { var s = document.getElementById(id); if (s) io.observe(s); });
  }

  /* customer shipment list: filter chips + search */
  var list = $('#ship-list');
  if (list) {
    var group = $('[data-filter-group]');
    var input = $('[data-search-input]');
    var none = $('[data-no-match]');
    var filter = 'all';
    var apply = function () {
      var q = (input ? input.value : '').trim().toLowerCase();
      var shown = 0;
      $$('.waybill', list).forEach(function (w) {
        var ok = (filter === 'all' || w.dataset.group === filter) && (!q || w.dataset.search.indexOf(q) !== -1);
        w.hidden = !ok;
        if (ok) shown++;
      });
      if (none) none.hidden = shown !== 0;
    };
    if (group) group.addEventListener('click', function (e) {
      var b = e.target.closest('[data-filter]');
      if (!b) return;
      filter = b.dataset.filter;
      $$('[data-filter]', group).forEach(function (c) { c.setAttribute('aria-pressed', c === b ? 'true' : 'false'); });
      apply();
    });
    if (input) input.addEventListener('input', apply);
  }

  /* admin ledger: search + status filter */
  $$('[data-table-search]').forEach(function (box) {
    var table = $(box.dataset.tableSearch);
    var sel = $('[data-table-status="' + box.dataset.tableSearch + '"]');
    var empty = $('[data-table-empty]');
    var apply = function () {
      var q = box.value.trim().toLowerCase();
      var st = sel ? sel.value : '';
      var shown = 0;
      $$('tbody tr', table).forEach(function (tr) {
        var ok = (!st || tr.dataset.status === st) && (!q || tr.textContent.toLowerCase().indexOf(q) !== -1);
        tr.hidden = !ok;
        if (ok) shown++;
      });
      if (empty) empty.hidden = shown !== 0;
    };
    box.addEventListener('input', apply);
    if (sel) sel.addEventListener('change', apply);
  });

  /* cancel confirmation (shows the fee before anything is cancelled) */
  var dlg = $('#cancel-dialog');
  if (dlg && dlg.showModal) {
    $$('[data-cancel]').forEach(function (b) {
      b.addEventListener('click', function () {
        $('#cancel-id').value = b.dataset.cancel;
        $('#cancel-title').textContent = 'Cancel ' + b.dataset.cancel + '?';
        $('#cancel-fee').textContent = b.dataset.fee;
        dlg.showModal();
      });
    });
    $$('[data-close]', dlg).forEach(function (b) { b.addEventListener('click', function () { dlg.close(); }); });
    dlg.addEventListener('click', function (e) { if (e.target === dlg) dlg.close(); });
  }

  /* bidding countdowns: reload once at zero so the server can close the bidding */
  var timers = $$('[data-countdown]');
  if (timers.length) {
    var left = timers.map(function (t) { return parseInt(t.dataset.countdown, 10) || 0; });
    var fmt = function (s) { return Math.floor(s / 60) + ':' + ('0' + (s % 60)).slice(-2); };
    var paint = function () { timers.forEach(function (t, i) { t.textContent = left[i] > 0 ? fmt(left[i]) : 'a moment'; }); };
    paint();
    setInterval(function () {
      var done = false;
      left = left.map(function (s) { if (s <= 1) { done = true; return 0; } return s - 1; });
      paint();
      if (done) {
        var last = parseInt(store.get('gt-bid-reload') || '0', 10);
        if (Date.now() - last > 6000) { store.set('gt-bid-reload', String(Date.now())); setTimeout(function () { location.reload(); }, 1200); }
      }
    }, 1000);
  }

  /* booking: live price estimate from the server (same formula as the booking itself) */
  var form = $('#book-form');
  if (form) {
    var est = $('#estimate');
    var emptyEl = $('[data-est-empty]', est);
    var result = $('[data-est-result]', est);
    var timer = null, seq = 0;
    var val = function (name) {
      var els = $$('[data-quote="' + name + '"]', form);
      if (name === 'service') { var on = els.filter(function (e) { return e.checked; })[0]; return on ? on.value : 'GENERAL'; }
      return els[0] ? els[0].value : '';
    };
    var update = function () {
      var mine = ++seq;
      var qs = new URLSearchParams({ pickup: val('pickup'), delivery: val('delivery'), weight: val('weight'), service: val('service'), goods: val('goods') });
      est.classList.add('is-loading');
      fetch('/api/quote?' + qs.toString(), { headers: { Accept: 'application/json' }, credentials: 'same-origin' })
        .then(function (r) { return r.json(); })
        .then(function (j) {
          if (mine !== seq) return;
          est.classList.remove('is-loading');
          if (j && j.ok) {
            $('[data-est-total]', est).textContent = j.cost_text;
            $('[data-est-zone]', est).textContent = j.zone_name.charAt(0).toUpperCase() + j.zone_name.slice(1);
            $('[data-est-fee]', est).textContent = j.fee_text;
            result.hidden = false; emptyEl.hidden = true;
          } else { result.hidden = true; emptyEl.hidden = false; }
        })
        .catch(function () { if (mine === seq) { est.classList.remove('is-loading'); result.hidden = true; emptyEl.hidden = false; } });
    };
    form.addEventListener('input', function () { clearTimeout(timer); timer = setTimeout(update, 250); });
    form.addEventListener('change', function () { clearTimeout(timer); timer = setTimeout(update, 50); });
    update();
  }
})();

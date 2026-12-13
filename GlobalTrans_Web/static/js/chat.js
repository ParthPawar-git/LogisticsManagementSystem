/* GlobalTrans assistant (customer portal). Talks to POST /api/chat; the answers come from chatbot.py. */
(function () {
  'use strict';
  var boot = {};
  try { boot = JSON.parse(document.getElementById('chat-boot').textContent); } catch (e) { return; }

  var $ = function (s) { return document.querySelector(s); };
  var panel = $('#chat'), launch = $('#chat-open'), log = $('#chat-log'), chipsEl = $('#chat-chips');
  var form = $('#chat-form'), input = $('#chat-input');
  if (!panel || !launch) return;

  var KEY = 'gt-chat-' + boot.uid;
  var history = [];           // [{r: 'u' | 'b', t: text}]
  var chips = boot.chips || [];
  var busy = false;

  function save() {
    try { sessionStorage.setItem(KEY, JSON.stringify({ h: history.slice(-60), c: chips })); } catch (e) { /* ignore */ }
  }
  function load() {
    try {
      var d = JSON.parse(sessionStorage.getItem(KEY) || 'null');
      if (d && d.h && d.h.length) { history = d.h; chips = d.c || chips; return true; }
    } catch (e) { /* ignore */ }
    return false;
  }

  /* ---------- turning the bot's plain text into tidy blocks ---------- */
  var RE_KV = /^\s{2,}([A-Za-z][A-Za-z ]{0,20}?)\s*:\s+(.+)$/;
  var RE_ROW = /^\s{2}(SHP-[A-Z]+-\d{5})\s+(\S+)\s+(.+?)\s+->\s+(.+)$/;
  var RE_BUL = /^\s{2,}-\s+(.+)$/;
  var RE_SVC = /^\s{2}([A-Z]{3,12})\s+-\s+(.+)$/;
  var RE_TIP = /^Tip:\s*(.+)$/;
  var RE_TOTAL = /^Estimated cost:\s+(Rs\.\s[\d,]+\.\d{2})\s*$/;
  var RE_ID = /(SHP-[A-Z]+-\d{5})/;

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function arrows(s) { return s.replace(/\s+->\s+/g, ' → '); }

  function withLinks(parent, text) {
    text = arrows(text);
    text.split(RE_ID).forEach(function (part) {
      if (RE_ID.test(part) && /^SHP-/.test(part)) {
        var b = el('button', 'id-link', part);
        b.type = 'button'; b.dataset.send = 'Status of ' + part;
        parent.appendChild(b);
      } else if (part) { parent.appendChild(document.createTextNode(part)); }
    });
    return parent;
  }

  function statusBadge(token) {
    var tone = (boot.tones || {})[token] || 'neutral';
    var label = (boot.labels || {})[token] || token.replace(/_/g, ' ');
    return el('span', 'badge tone-' + tone, label);
  }

  function renderBot(text) {
    var wrap = el('div', 'msg bot');
    var lines = text.split('\n');
    var i = 0;
    while (i < lines.length) {
      var line = lines[i], m;
      if (!line.trim()) { i++; continue; }

      if ((m = RE_TIP.exec(line))) {
        var tip = el('div', 'tip');
        tip.appendChild(el('b', null, 'Tip: '));
        withLinks(tip, m[1]);
        wrap.appendChild(tip); i++; continue;
      }
      if ((m = RE_TOTAL.exec(line))) { wrap.appendChild(el('div', 'quote-total', m[1])); i++; continue; }

      if (RE_ROW.test(line)) {
        var rows = el('div', 'rows');
        while (i < lines.length && (m = RE_ROW.exec(lines[i]))) {
          var b = el('button', 'row-btn'); b.type = 'button'; b.dataset.send = 'Status of ' + m[1];
          var idEl = el('span', 'id', m[1]);
          var meta = el('span', 'rt');
          meta.appendChild(el('span', null, m[3] + ' → ' + m[4]));
          meta.appendChild(statusBadge(m[2]));
          b.appendChild(idEl); b.appendChild(meta);
          rows.appendChild(b); i++;
        }
        wrap.appendChild(rows); continue;
      }
      if (RE_BUL.test(line)) {
        var ul = el('ul');
        while (i < lines.length && (m = RE_BUL.exec(lines[i]))) { withLinks(ul.appendChild(el('li')), m[1]); i++; }
        wrap.appendChild(ul); continue;
      }
      if (RE_SVC.test(line) || RE_KV.test(line)) {
        var dl = el('dl');
        while (i < lines.length && ((m = RE_SVC.exec(lines[i])) || (m = RE_KV.exec(lines[i])))) {
          var row = el('div');
          row.appendChild(el('dt', null, m[1]));
          var dd = el('dd');
          var sm = /^(\[?[A-Z_]+\]?) - (.+)$/.exec(m[2]);
          if (m[1] === 'Status' && sm) {
            dd.appendChild(statusBadge(sm[1]));
            dd.appendChild(el('div', 'small muted', sm[2]));
          } else { withLinks(dd, m[2]); }
          row.appendChild(dd); dl.appendChild(row); i++;
        }
        wrap.appendChild(dl); continue;
      }
      // a short line that introduces indented details becomes a heading
      var next = lines[i + 1] || '';
      if (!/[.:]\s*$/.test(line) && (RE_KV.test(next) || RE_BUL.test(next))) {
        wrap.appendChild(el('h4', null, line.trim())); i++; continue;
      }
      var p = el('p');
      withLinks(p, line.trim());
      wrap.appendChild(p); i++;
    }
    return wrap;
  }

  /* ---------- log ---------- */
  function scrollDown() { log.scrollTop = log.scrollHeight; }
  function addUser(text) { var d = el('div', 'msg user', text); log.appendChild(d); scrollDown(); }
  function addBot(text) { log.appendChild(renderBot(text)); scrollDown(); }
  function setChips(list) {
    chips = list || [];
    chipsEl.textContent = '';
    chips.forEach(function (c) {
      var b = el('button', null, c); b.type = 'button'; b.dataset.send = c; chipsEl.appendChild(b);
    });
  }
  function typing(on) {
    var t = log.querySelector('.typing');
    if (on && !t) {
      t = el('div', 'typing'); t.setAttribute('aria-label', 'Assistant is typing');
      t.appendChild(el('i')); t.appendChild(el('i')); t.appendChild(el('i'));
      log.appendChild(t); scrollDown();
    } else if (!on && t) { t.remove(); }
  }

  function greet() {
    var t = 'Hi ' + boot.name + '! I can look up your shipments, work out a price, or check your credit. What do you need?';
    history = [{ r: 'b', t: t }];
    log.textContent = '';
    addBot(t);
    setChips(boot.chips);
    save();
  }

  function send(text) {
    text = (text || '').trim();
    if (!text || busy) return;
    busy = true;
    addUser(text); history.push({ r: 'u', t: text });
    typing(true);
    var started = Date.now();
    var done = function (reply, nextChips) {
      var wait = Math.max(0, 420 - (Date.now() - started));   // a beat, so the answer doesn't jump in
      setTimeout(function () {
        typing(false);
        addBot(reply); history.push({ r: 'b', t: reply });
        if (nextChips) setChips(nextChips);
        save(); busy = false; input.focus();
      }, wait);
    };
    fetch('/api/chat', {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify({ message: text })
    }).then(function (r) {
      return r.json().then(function (j) { return { ok: r.ok, status: r.status, j: j }; });
    }).then(function (res) {
      if (res.ok) done(res.j.reply, res.j.chips);
      else if (res.status === 401) done('Your session has ended. Please sign in again to keep chatting.');
      else done(res.j.error || 'Something went wrong. Please try again.');
    }).catch(function () { done("I can't reach the portal right now. Check your connection and try again."); });
  }

  /* ---------- open / close ---------- */
  function open() {
    panel.classList.add('is-open'); launch.hidden = true; launch.setAttribute('aria-expanded', 'true');
    scrollDown(); setTimeout(function () { input.focus(); }, 30);
  }
  function close() {
    panel.classList.remove('is-open'); launch.hidden = false; launch.setAttribute('aria-expanded', 'false'); launch.focus();
  }
  launch.addEventListener('click', open);
  $('#chat-close').addEventListener('click', close);
  panel.addEventListener('keydown', function (e) { if (e.key === 'Escape') close(); });
  $('#chat-reset').addEventListener('click', function () {
    fetch('/api/chat/reset', { method: 'POST', credentials: 'same-origin' }).catch(function () {});
    try { sessionStorage.removeItem(KEY); } catch (e) { /* ignore */ }
    greet();
  });

  form.addEventListener('submit', function (e) { e.preventDefault(); var t = input.value; input.value = ''; send(t); });
  panel.addEventListener('click', function (e) {
    var b = e.target.closest('[data-send]');
    if (b) send(b.dataset.send);
  });
  /* "Ask assistant" buttons on shipment tickets */
  document.addEventListener('click', function (e) {
    var b = e.target.closest('[data-ask]');
    if (b) { open(); send(b.dataset.ask); }
  });

  /* ---------- start ---------- */
  if (load()) {
    history.forEach(function (m) { if (m.r === 'u') addUser(m.t); else addBot(m.t); });
    setChips(chips);
  } else { greet(); }
})();

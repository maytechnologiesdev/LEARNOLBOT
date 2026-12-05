/* Live updates for the admin website. No framework. Polls a small JSON endpoint and swaps server-rendered fragments. */
(function () {
  "use strict";
  var body = document.body;
  if (body.dataset.authed !== "1") return;
  var csrf = body.dataset.csrf, seen = null, busy = false;

  function $(s, r) { return (r || document).querySelector(s); }
  function all(s) { return Array.prototype.slice.call(document.querySelectorAll(s)); }

  // confirm dialogs for sensitive buttons
  document.addEventListener("click", function (e) {
    var b = e.target.closest("[data-confirm]");
    if (b && !window.confirm(b.getAttribute("data-confirm"))) { e.preventDefault(); }
    var c = e.target.closest("[data-copy]");
    if (c) {
      var t = $(c.getAttribute("data-copy")).textContent.trim();
      (navigator.clipboard ? navigator.clipboard.writeText(t) : Promise.reject()).then(function () { c.textContent = "Copied"; }, function () {
        var r = document.createRange(); r.selectNodeContents($(c.getAttribute("data-copy"))); var s = getSelection(); s.removeAllRanges(); s.addRange(r);
      });
    }
  });

  function toast(msg) { var t = $("#toast"); t.textContent = msg; t.hidden = false; setTimeout(function () { t.hidden = true; }, 6000); }

  function paint(data) {
    var s = data.stats;
    all("[data-stat]").forEach(function (el) {
      var v = s[el.dataset.stat];
      if (v === undefined) return;
      el.textContent = v;
      if (el.classList.contains("pill")) el.hidden = !v;
    });
    var unread = s.unread || 0, bc = $("#bell-count");
    bc.textContent = unread; bc.hidden = !unread;
    var list = $("#bell-list");
    list.textContent = "";
    data.notifications.forEach(function (n) {
      var d = document.createElement("div");
      d.className = "notes"; d.style.padding = "6px 0"; if (n.unread) d.style.fontWeight = "600";
      d.textContent = n.title + " (" + n.at + ")";
      list.appendChild(d);
    });
    var ids = data.notifications.filter(function (n) { return n.unread; }).map(function (n) { return n.id; });
    if (seen !== null) {
      var fresh = ids.filter(function (i) { return seen.indexOf(i) < 0; });
      if (fresh.length) { toast("New alert: " + data.notifications.filter(function (n) { return n.id === fresh[0]; })[0].title); refreshFragments(); }
    }
    seen = ids;
  }

  function typing() { var a = document.activeElement; return a && /^(INPUT|TEXTAREA)$/.test(a.tagName) && a.closest("[data-fragment]"); }

  function refreshFragments() {
    if (typing()) return;   // never wipe what the admin is typing
    all("[data-fragment]").forEach(function (el) {
      fetch("/admin/fragments/" + el.dataset.fragment, { credentials: "same-origin" })
        .then(function (r) { return r.ok ? r.text() : null; })
        .then(function (html) { if (html !== null && !typing() && html !== el.dataset.last) { el.innerHTML = html; el.dataset.last = html; } });
    });
  }

  function poll() {
    if (busy || document.hidden) return;
    busy = true;
    fetch("/admin/api/summary", { credentials: "same-origin" })
      .then(function (r) { if (r.status === 401) { location.href = "/admin/login"; return null; } return r.json(); })
      .then(function (d) { if (d) paint(d); })
      .catch(function () {})
      .then(function () { busy = false; });
  }

  $("#bell").addEventListener("click", function () { var p = $("#bell-panel"); p.hidden = !p.hidden; });
  $("#bell-read").addEventListener("click", function () {
    var f = new URLSearchParams(); f.set("csrf", csrf);
    fetch("/admin/api/notifications/read", { method: "POST", body: f, credentials: "same-origin" }).then(poll);
  });

  poll(); setInterval(poll, 15000); setInterval(refreshFragments, 20000);
  document.addEventListener("visibilitychange", function () { if (!document.hidden) poll(); });
})();

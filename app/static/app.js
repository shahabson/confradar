/* ConfRadar client behavior: live countdowns, table filters. No dependencies. */
(function () {
  "use strict";

  /* ---------- countdowns ----------
     Deadlines are calendar dates in a named timezone; the real instant is
     23:59:59 in that zone. AoE = UTC-12 (so the instant is next day 11:59:59Z). */
  var TZ_OFFSET_HOURS = { AoE: -12, Honolulu: -10 };

  function deadlineInstant(iso, tz) {
    var p = iso.split("-").map(Number);
    var off = TZ_OFFSET_HOURS[tz] !== undefined ? TZ_OFFSET_HOURS[tz] : -12;
    return Date.UTC(p[0], p[1] - 1, p[2], 23, 59, 59) - off * 3600e3;
  }

  function fmtLeft(ms) {
    if (ms <= 0) return "now!";
    var d = Math.floor(ms / 86400e3);
    var h = Math.floor((ms % 86400e3) / 3600e3);
    if (d >= 10) return "in " + d + "d";
    if (d >= 1) return "in " + d + "d " + h + "h";
    var m = Math.floor((ms % 3600e3) / 60e3);
    return "in " + h + "h " + m + "m";
  }

  function updateCountdowns() {
    var now = Date.now();
    document.querySelectorAll("[data-deadline]").forEach(function (el) {
      var t = deadlineInstant(el.dataset.deadline, el.dataset.tz || "AoE");
      var ms = t - now;
      if (el.classList.contains("next-chip")) {
        var days = Math.max(0, Math.floor(ms / 86400e3));
        el.textContent = ms <= 0 ? "CLOSING NOW" : "NEXT · IN " + days + "D";
      } else {
        el.textContent = fmtLeft(ms);
      }
      var local = new Date(t);
      el.title = "Your local time: " + local.toLocaleString(undefined, {
        weekday: "short", year: "numeric", month: "short", day: "numeric",
        hour: "2-digit", minute: "2-digit",
      });
    });
  }
  updateCountdowns();
  setInterval(updateCountdowns, 60e3);

  /* ---------- home table filters ---------- */
  var table = document.getElementById("conf-table");
  if (!table) return;

  var state = { field: "", astar: false, within: "", q: "" };
  var rows = Array.prototype.slice.call(table.querySelectorAll(".row"));
  var countline = document.getElementById("countline");
  var norow = document.getElementById("norow");
  var total = rows.length;

  /* ---------- column sorting ----------
     Missing values (no deadline, no published rate, unranked, …) always sink
     to the bottom, whatever the direction. `first` is the direction a fresh
     click starts with: A→Z for text/dates, biggest/best first for metrics. */
  rows.forEach(function (row, i) { row.dataset.oi = String(i); });
  var RANK_ORD = { "A*": 2, "A": 1 };
  var SORTS = {
    name:     { label: "conference", first: 1, val: function (r) { return r.dataset.name || null; } },
    field:    { label: "field", first: 1, val: function (r) { return (r.dataset.fields || "").toLowerCase() || null; } },
    deadline: { label: "next deadline", first: 1, val: function (r) { return r.dataset.days === "" ? null : Number(r.dataset.days); } },
    event:    { label: "event date", first: 1, val: function (r) { return r.dataset.event || null; } },
    rank:     { label: "CORE rank", first: -1, val: function (r) { return RANK_ORD[r.dataset.rank] || null; } },
    rate:     { label: "acceptance rate", first: -1, val: function (r) { return r.dataset.rate === "" ? null : Number(r.dataset.rate); } },
    subs:     { label: "submissions", first: -1, val: function (r) { return r.dataset.subs === "" ? null : Number(r.dataset.subs); } },
  };
  var sort = { key: "deadline", dir: 1 };

  function sortRows() {
    var s = SORTS[sort.key];
    var dir = sort.dir;
    rows.slice().sort(function (a, b) {
      var va = s.val(a), vb = s.val(b);
      var ma = va === null || va !== va, mb = vb === null || vb !== vb;
      if (ma && mb) return Number(a.dataset.oi) - Number(b.dataset.oi);
      if (ma) return 1;
      if (mb) return -1;
      if (va < vb) return -dir;
      if (va > vb) return dir;
      return a.dataset.name < b.dataset.name ? -1 : a.dataset.name > b.dataset.name ? 1 : 0;
    }).forEach(function (row) { table.insertBefore(row, norow); });
  }

  function apply() {
    var shown = 0;
    rows.forEach(function (row) {
      var ok = true;
      if (state.field) {
        ok = (row.dataset.fields || "").split(",").indexOf(state.field) !== -1;
      }
      if (ok && state.astar) ok = row.dataset.rank === "A*";
      if (ok && state.within) {
        var days = row.dataset.days;
        ok = days !== "" && Number(days) <= Number(state.within);
      }
      if (ok && state.q) ok = (row.dataset.search || "").indexOf(state.q) !== -1;
      row.hidden = !ok;
      if (ok) shown++;
    });
    if (countline) {
      countline.textContent = "Showing " + shown + " of " + total + " venues · sorted by " +
        SORTS[sort.key].label + (sort.dir === 1 ? " ↑" : " ↓");
    }
    if (norow) norow.hidden = shown !== 0;
  }

  document.querySelectorAll(".thead .th").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var key = btn.dataset.sort;
      if (sort.key === key) {
        sort.dir = -sort.dir;
      } else {
        sort.key = key;
        sort.dir = SORTS[key].first;
      }
      document.querySelectorAll(".thead .th").forEach(function (b) {
        b.classList.toggle("sorted", b === btn);
        b.classList.toggle("desc", b === btn && sort.dir === -1);
      });
      sortRows();
      apply();
    });
  });

  document.querySelectorAll("#field-chips .chip").forEach(function (chip) {
    chip.addEventListener("click", function () {
      document.querySelectorAll("#field-chips .chip").forEach(function (c) { c.classList.remove("active"); });
      chip.classList.add("active");
      state.field = chip.dataset.field;
      apply();
    });
  });

  var toggle = document.getElementById("astar-toggle");
  toggle.addEventListener("click", function () {
    state.astar = !state.astar;
    toggle.setAttribute("aria-pressed", String(state.astar));
    apply();
  });

  document.getElementById("within").addEventListener("change", function (e) {
    state.within = e.target.value;
    apply();
  });

  document.getElementById("search").addEventListener("input", function (e) {
    state.q = e.target.value.trim().toLowerCase();
    apply();
  });

  var clear = document.getElementById("clear-filters");
  if (clear) {
    clear.addEventListener("click", function () {
      state = { field: "", astar: false, within: "", q: "" };
      document.querySelectorAll("#field-chips .chip").forEach(function (c) {
        c.classList.toggle("active", c.dataset.field === "");
      });
      toggle.setAttribute("aria-pressed", "false");
      document.getElementById("within").value = "";
      document.getElementById("search").value = "";
      apply();
    });
  }
})();

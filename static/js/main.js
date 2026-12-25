// Pulsar BYOC page: live updates, job filters, copy buttons, folding and scrollspy.
// All decisions (what to show, wording, levels) are made server-side; this file only
// swaps in the HTML that api/live renders. URLs stay relative (the proxy strips a prefix).
(function () {
  "use strict";
  const body = document.body;
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const icon = (name) => `<svg class="i"><use href="#i-${name}"/></svg>`;

  // ------------------------------------------------------------ live updates
  const liveUrl = body.dataset.liveUrl;
  let pollMs = Math.max(5, Number(body.dataset.poll) || 15) * 1000;
  let paused = false;
  let lastOk = Date.now();
  let failing = false;
  let timer = null;

  function updateAgo() {
    const el = $("#ago");
    if (!el) return;
    if (paused) { el.textContent = "Paused"; return; }
    if (failing) { el.textContent = "Offline · retrying"; return; }
    const s = Math.round((Date.now() - lastOk) / 1000);
    el.textContent = s < 2 ? "Live · just now" : `Live · ${s}s ago`;
  }

  async function poll() {
    if (paused) return;
    try {
      const res = await fetch(liveUrl, { cache: "no-store", headers: { Accept: "application/json" } });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      // A changed service state or data availability changes the page's structure: reload it.
      if (data.service_state !== body.dataset.state || (data.has_data ? "yes" : "no") !== body.dataset.hasData) {
        window.location.reload();
        return;
      }
      for (const [name, html] of Object.entries(data.html)) {
        const el = document.getElementById(name);
        if (el) el.innerHTML = html;
      }
      const strip = $("#strip");
      if (strip) strip.className = `in verdict-${data.verdict_level}`;
      pollMs = Math.max(5, Number(data.poll_seconds) || 15) * 1000;
      lastOk = Date.now();
      failing = false;
      afterRender();
    } catch (err) {
      failing = true;
    }
    updateAgo();
  }

  function schedule() {
    clearTimeout(timer);
    timer = setTimeout(async () => { await poll(); schedule(); }, pollMs);
  }

  $("#pause")?.addEventListener("click", (e) => {
    paused = !paused;
    $("#live").classList.toggle("paused", paused);
    e.currentTarget.innerHTML = icon(paused ? "play" : "pause");
    e.currentTarget.setAttribute("aria-label", paused ? "Resume live updates" : "Pause live updates");
    if (!paused) poll();
    updateAgo();
  });

  // ------------------------------------------------------------ job list filters
  const filters = { group: "all", kind: "all", q: "" };

  function applyFilters() {
    const rows = $$("#joblist tbody tr[data-group]");
    let shown = 0;
    for (const tr of rows) {
      const ok = (filters.group === "all" || tr.dataset.group === filters.group) &&
        (filters.kind === "all" || tr.dataset.kind === filters.kind) &&
        (!filters.q || tr.dataset.search.includes(filters.q));
      tr.classList.toggle("hide", !ok);
      if (ok) shown += 1;
    }
    $("#joblist tr.nomatch")?.classList.toggle("hide", !(rows.length && !shown));
    const count = $("#jcount");
    if (count) count.textContent = rows.length ? `${shown} of ${rows.length}` : "";
  }

  for (const [id, key] of [["fgroup", "group"], ["fkind", "kind"]]) {
    $(`#${id}`)?.addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-f]");
      if (!btn) return;
      $$(`#${id} button`).forEach((b) => b.classList.toggle("on", b === btn));
      filters[key] = btn.dataset.f;
      applyFilters();
    });
  }
  $("#q")?.addEventListener("input", (e) => { filters.q = e.target.value.trim().toLowerCase(); applyFilters(); });

  // ------------------------------------------------------------ history: local time labels
  function relabelHistory() {
    const hh = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
    $$(".hlabels span[data-start]").forEach((s) => { if (s.textContent.trim()) s.textContent = hh(Number(s.dataset.start)); });
    $$(".hbar[data-start]").forEach((b) => {
      const start = Number(b.dataset.start);
      b.title = `${hh(start)}–${hh(start + 3600)}: ${b.dataset.ok} finished OK · ${b.dataset.failed} failed`;
    });
  }

  // ------------------------------------------------------------ scroll hints (fade while more below)
  function markScroll() {
    $$(".card.fixed > .cb").forEach((el) => {
      const update = () => el.classList.toggle("more", el.scrollHeight - el.scrollTop - el.clientHeight > 4);
      update();
      if (!el.dataset.watch) { el.dataset.watch = "1"; el.addEventListener("scroll", update, { passive: true }); }
    });
  }

  // ------------------------------------------------------------ times: viewer's local time
  // The server writes UTC (it cannot know the viewer's zone); show local time, keep UTC in the tooltip.
  function localizeTimes() {
    const two = (n) => String(n).padStart(2, "0");
    $$("time[datetime]").forEach((el) => {
      const d = new Date(el.getAttribute("datetime"));
      if (Number.isNaN(d.getTime())) return;
      const hm = `${two(d.getHours())}:${two(d.getMinutes())}`;
      if (!el.title) el.title = el.textContent;
      el.textContent = el.dataset.fmt === "dt" ? `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())} ${hm}` : hm;
    });
  }

  function afterRender() { applyFilters(); relabelHistory(); localizeTimes(); markScroll(); }

  // ------------------------------------------------------------ Galaxy card: fold, copy, reveal
  $("#collapse")?.addEventListener("click", (e) => {
    const card = $("#connect");
    const collapsed = card.classList.toggle("collapsed");
    e.currentTarget.setAttribute("aria-expanded", String(!collapsed));
    $("span", e.currentTarget).textContent = collapsed ? "Show details" : "Hide";
  });

  async function copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (err) {
      // Not a secure context or no permission: fall back to a hidden textarea.
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      let ok = false;
      try { ok = document.execCommand("copy"); } catch (e2) { ok = false; }
      ta.remove();
      return ok;
    }
  }

  function flash(btn, ok) {
    const html = btn.innerHTML;
    btn.innerHTML = ok ? icon("check") + (btn.id === "copy-all" ? "Copied" : "") : "!";
    btn.classList.add(ok ? "ok" : "bad");
    setTimeout(() => { btn.innerHTML = html; btn.classList.remove("ok", "bad"); }, 1300);
  }

  document.addEventListener("click", async (e) => {
    const copy = e.target.closest("[data-copy]");
    if (copy) { flash(copy, await copyText(copy.closest(".val").dataset.value)); return; }
    const reveal = e.target.closest("[data-reveal]");
    if (reveal) {
      const row = reveal.closest(".val");
      const v = $("[data-secret]", row);
      const hidden = v.textContent.startsWith("•");
      v.textContent = hidden ? row.dataset.value : "••••••••••••••••";
      reveal.setAttribute("aria-label", hidden ? "Hide password" : "Show password");
      return;
    }
    const all = e.target.closest("#copy-all");
    if (all) {
      const text = $$("#connect .val").map((r) => `${r.dataset.label}: ${r.dataset.value}`).join("\n");
      flash(all, await copyText(text));
    }
  });

  // ------------------------------------------------------------ sticky header: compact + scrollspy
  const sections = ["connect", "cluster", "jobs", "history-card"];
  function spy() {
    const bar = $("#appbar");
    bar.classList.toggle("scrolled", window.scrollY > 40);
    const offset = bar.getBoundingClientRect().bottom + 24;
    let current = sections[0];
    for (const id of sections) {
      const el = document.getElementById(id);
      if (el && el.getBoundingClientRect().top <= offset) current = id;
    }
    if (window.innerHeight + window.scrollY >= document.body.scrollHeight - 4) {
      current = sections.filter((id) => document.getElementById(id)).pop();
    }
    $$("#nav a").forEach((a) => a.classList.toggle("on", a.getAttribute("href") === `#${current}`));
  }
  window.addEventListener("scroll", spy, { passive: true });

  // ------------------------------------------------------------ start
  afterRender();
  spy();
  updateAgo();
  setInterval(updateAgo, 1000);
  schedule();
})();

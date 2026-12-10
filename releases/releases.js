/* Ship Log: renders window.RELEASES (data.js, built from CHANGELOG.md) as an interactive timeline. */
(() => {
  "use strict";
  const releases = window.RELEASES || [];
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
  const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;

  const KINDS = {
    added: { emoji: "✨", label: "Added" },
    changed: { emoji: "🔧", label: "Changed" },
    fixed: { emoji: "🐛", label: "Fixed" },
    perf: { emoji: "⚡", label: "Faster" },
    tests: { emoji: "🧪", label: "Tests" },
  };
  const QUIPS = [
    "we shipped stuff! good dogs get treats 🦴",
    "every release, a little less broken. a little more fluffy.",
    "changelog > vibes. here are the receipts ✨",
    "built by artists who got tired of waiting 🎨",
    "PRs merged. coffee consumed. pixels referenced ☕",
    "psst… the newest one is at the top 👇",
  ];
  const DOT_QUIPS = [
    "🎉 confetti deployed",
    "🔥 hot off the build server",
    "🫡 respect the release",
    "🍾 pop that tag",
    "🤖 CI said green. we believe CI.",
    "👾 achievement unlocked: clicked an emoji",
    "🌸 so shiny. so new.",
    "🐾 the poodles approve this release",
  ];
  const WOOFS = [
    "🐩 woof! (that means “ship it”)",
    "🦴 *happy tail wags*",
    "🔍 brown poodle is inspecting the changelog…",
    "🎨 black poodle adjusts beret, unimpressed",
    "🐾 boop received. morale +10",
    "💛 they like you. go try a feature.",
  ];

  const cap = (s) => (s ? s.charAt(0).toUpperCase() + s.slice(1) : s);
  const plain = (html) => {
    const d = document.createElement("div");
    d.innerHTML = html;
    return d.textContent || "";
  };
  const counts = (r) => {
    const c = {};
    r.groups.forEach((g) => (c[g.kind] = (c[g.kind] || 0) + g.items.length));
    return c;
  };
  const fmtDate = (s) => {
    if (!s) return "";
    const d = new Date(s + "T00:00:00");
    return isNaN(d) ? s : d.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
  };

  /* ---------- render ---------- */
  const timeline = $("#timeline");
  const rail = $("#rail");
  const maxItems = Math.max(...releases.map((r) => r.groups.reduce((n, g) => n + g.items.length, 0)));

  releases.forEach((r, i) => {
    const id = "v" + r.version.replace(/[^\w]+/g, "-");
    const c = counts(r);
    const total = Object.values(c).reduce((a, b) => a + b, 0);
    const li = document.createElement("li");
    li.className = "rel" + (i === 0 ? " latest" : "");
    li.id = id;
    li.dataset.index = i;

    const tagLink = r.tag
      ? `<a class="rel-tag" href="https://github.com/AnhTuWally/pixelRef/releases/tag/${r.tag}" target="_blank" rel="noopener" title="See it on GitHub">${fmtDate(r.date)} ↗</a>`
      : fmtDate(r.date);
    const heads = (r.headlines || []).map((h) => `<span>${cap(h)}</span>`).join("");
    const bar = Object.keys(KINDS)
      .filter((k) => c[k])
      .map((k) => `<i class="${k}" style="width:${((c[k] / maxItems) * 100).toFixed(1)}%" title="${c[k]} ${KINDS[k].label.toLowerCase()}"></i>`)
      .join("");
    const groups = r.groups
      .map((g) => {
        const k = KINDS[g.kind] || KINDS.changed;
        return `<section class="grp" data-kind="${g.kind}">
          <h3><span class="kind k-${g.kind}">${k.emoji} ${k.label}</span>${g.title ? cap(g.title) : ""}</h3>
          <ul>${g.items.map((it) => `<li>${it}</li>`).join("")}</ul>
        </section>`;
      })
      .join("");

    li.innerHTML = `
      <button class="rel-dot" type="button" aria-label="Celebrate ${r.version}">${r.emoji}</button>
      <article class="rel-card">
        <div class="rel-sticker">
          <div class="rel-top">
            <span class="rel-ver">v${r.version}</span>
            ${i === 0 ? '<span class="rel-badge">NEW!</span>' : ""}
            <span class="rel-date">${tagLink}</span>
          </div>
          <div class="rel-name">${r.codename}</div>
          <p class="rel-tagline">${r.tagline}</p>
          ${heads ? `<div class="rel-heads">${heads}</div>` : ""}
          <div class="hype"><span>hype</span><div class="hype-bar">${bar}</div><span>${total} change${total === 1 ? "" : "s"}</span></div>
        </div>
        <div class="rel-foot">
          <button class="rel-more" type="button" aria-expanded="false">🧾 Show the receipts</button>
          <div class="rel-body"><div>${groups}</div></div>
        </div>
      </article>`;
    timeline.appendChild(li);

    const a = document.createElement("a");
    a.href = "#" + id;
    a.textContent = `${r.emoji} ${r.version.split(" ")[0]}`;
    a.dataset.target = id;
    rail.appendChild(a);
  });

  // Keep each item's original HTML so search highlighting can be undone.
  $$(".grp li").forEach((li) => {
    li.dataset.html = li.innerHTML;
    li.dataset.text = li.textContent.toLowerCase();
  });

  /* ---------- stats + typed subtitle ---------- */
  const allItems = releases.flatMap((r) => r.groups.flatMap((g) => g.items.map(() => g.kind)));
  const first = releases[releases.length - 1];
  const days = first && first.date ? Math.max(1, Math.round((Date.now() - new Date(first.date + "T00:00:00")) / 864e5)) : 0;
  const stats = [
    [releases.length, "releases shipped 🚀"],
    [allItems.filter((k) => k === "added").length, "things added ✨"],
    [allItems.filter((k) => k === "fixed").length, "bugs squashed 🐛"],
    [days, "days since v1.0 📅"],
  ];
  $("#stats").innerHTML = stats.map(([n, label]) => `<div class="stat"><b data-n="${n}">0</b><span>${label}</span></div>`).join("");
  $$("#stats b").forEach((b) => {
    const n = +b.dataset.n;
    if (reduced) return void (b.textContent = n);
    const t0 = performance.now();
    const tick = (t) => {
      const p = Math.min(1, (t - t0) / 1400);
      b.textContent = Math.round(n * (1 - Math.pow(1 - p, 3)));
      if (p < 1) requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  });

  (function typed() {
    const el = $("#typed");
    const quip = QUIPS[Math.floor(Math.random() * QUIPS.length)];
    if (reduced) return void (el.textContent = quip);
    let i = 0;
    const step = () => {
      el.textContent = quip.slice(0, ++i);
      if (i < quip.length) setTimeout(step, 28 + Math.random() * 50);
    };
    setTimeout(step, 400);
  })();

  /* ---------- reveal on scroll + scroll spy ---------- */
  const reveal = new IntersectionObserver(
    (entries) =>
      entries.forEach((e) => {
        if (!e.isIntersecting) return;
        e.target.classList.add("in");
        reveal.unobserve(e.target);
      }),
    { threshold: 0.12 }
  );
  // Cards fade in as they scroll into view: only once that is known to work (content shows without it).
  if (!reduced) {
    document.body.classList.add("reveal");
    $$(".rel").forEach((el) => reveal.observe(el));
  }

  let current = 0;
  const spy = new IntersectionObserver(
    (entries) =>
      entries.forEach((e) => {
        if (!e.isIntersecting) return;
        current = +e.target.dataset.index;
        $$("#rail a").forEach((a) => a.classList.toggle("on", a.dataset.target === e.target.id));
      }),
    { rootMargin: "-40% 0px -55% 0px" }
  );
  $$(".rel").forEach((el) => spy.observe(el));

  const meter = $(".scroll-meter span");
  addEventListener(
    "scroll",
    () => {
      const h = document.documentElement;
      meter.style.width = (h.scrollTop / Math.max(1, h.scrollHeight - h.clientHeight)) * 100 + "%";
    },
    { passive: true }
  );

  /* ---------- expand / collapse ---------- */
  const setOpen = (rel, open) => {
    rel.classList.toggle("open", open);
    const btn = $(".rel-more", rel);
    btn.setAttribute("aria-expanded", open);
    btn.textContent = open ? "🙈 Hide the receipts" : "🧾 Show the receipts";
  };
  timeline.addEventListener("click", (e) => {
    const more = e.target.closest(".rel-more");
    if (more) {
      const rel = more.closest(".rel");
      setOpen(rel, !rel.classList.contains("open"));
    }
    const dot = e.target.closest(".rel-dot");
    if (dot) {
      const r = dot.getBoundingClientRect();
      confetti(r.left + r.width / 2, r.top + r.height / 2, dot.textContent);
      toast(DOT_QUIPS[Math.floor(Math.random() * DOT_QUIPS.length)]);
      clicks++;
      if (clicks === 10) toast("🛑 ok you can stop clicking now");
      if (clicks === 25) toast("🏆 Certified Release Enjoyer. Go file a feature request.");
    }
  });
  let clicks = 0;
  const toggleAll = $("#toggleAll");
  let allOpen = false;
  const expandAll = () => {
    allOpen = !allOpen;
    $$(".rel").forEach((r) => setOpen(r, allOpen));
    toggleAll.textContent = allOpen ? "⤡ Collapse all" : "⤢ Expand all";
  };
  toggleAll.addEventListener("click", expandAll);

  /* ---------- filters + search ---------- */
  const active = new Set(Object.keys(KINDS));
  const kindTotals = {};
  allItems.forEach((k) => (kindTotals[k] = (kindTotals[k] || 0) + 1));
  $("#chips").innerHTML = Object.entries(KINDS)
    .filter(([k]) => kindTotals[k])
    .map(([k, v]) => `<button class="chip k-${k}" type="button" data-kind="${k}" aria-pressed="true">${v.emoji} ${v.label} <small>${kindTotals[k]}</small></button>`)
    .join("");
  $("#chips").addEventListener("click", (e) => {
    const chip = e.target.closest(".chip");
    if (!chip) return;
    const k = chip.dataset.kind;
    active.has(k) ? active.delete(k) : active.add(k);
    if (!active.size) {
      toast("🙃 filtering out everything? bold strategy");
    }
    chip.setAttribute("aria-pressed", active.has(k));
    apply();
  });

  const q = $("#q");
  let timer;
  q.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(apply, 120);
  });

  const escapeRe = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  function highlight(li, term) {
    li.innerHTML = li.dataset.html;
    if (!term) return;
    const re = new RegExp(escapeRe(term), "gi");
    const walker = document.createTreeWalker(li, NodeFilter.SHOW_TEXT);
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    nodes.forEach((n) => {
      if (!re.test(n.nodeValue)) return;
      re.lastIndex = 0;
      const span = document.createElement("span");
      span.innerHTML = n.nodeValue
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(new RegExp(escapeRe(term.replace(/&/g, "&amp;").replace(/</g, "&lt;")), "gi"), (m) => `<mark>${m}</mark>`);
      n.replaceWith(...span.childNodes);
    });
  }

  function apply() {
    const term = q.value.trim().toLowerCase();
    let shown = 0;
    $$(".rel").forEach((rel) => {
      const r = releases[+rel.dataset.index];
      const meta = (r.version + " " + r.codename + " " + r.tagline).toLowerCase();
      const metaHit = term && meta.includes(term);
      let any = false;
      $$(".grp", rel).forEach((g) => {
        const kindOn = active.has(g.dataset.kind);
        const titleHit = term && g.querySelector("h3").textContent.toLowerCase().includes(term);
        let inGroup = false;
        $$("li", g).forEach((li) => {
          const hit = kindOn && (!term || metaHit || titleHit || li.dataset.text.includes(term));
          li.hidden = !hit;
          highlight(li, hit && term && li.dataset.text.includes(term) ? term : "");
          inGroup = inGroup || hit;
        });
        g.hidden = !inGroup;
        any = any || inGroup;
      });
      rel.hidden = !any;
      if (any) shown++;
      if (term && any) setOpen(rel, true);
      $(`#rail a[data-target="${rel.id}"]`).classList.toggle("dim", !any);
    });
    $("#empty").hidden = shown > 0;
    // Clearing a search folds back what it opened (unless Expand all is on).
    if (!term && lastTerm && !allOpen) $$(".rel").forEach((r) => setOpen(r, false));
    lastTerm = term;
  }
  let lastTerm = "";

  /* ---------- surprise me ---------- */
  function roll() {
    const items = $$(".rel:not([hidden]) .grp:not([hidden]) li:not([hidden])");
    if (!items.length) return toast("🫥 nothing to roll. loosen those filters.");
    const li = items[Math.floor(Math.random() * items.length)];
    const rel = li.closest(".rel");
    setOpen(rel, true);
    rel.classList.add("in");
    setTimeout(() => {
      li.scrollIntoView({ behavior: reduced ? "auto" : "smooth", block: "center" });
      li.classList.remove("flash");
      void li.offsetWidth;
      li.classList.add("flash");
      const r = releases[+rel.dataset.index];
      toast(`🎲 from v${r.version} “${r.codename}”`);
    }, 380);
  }
  $("#roll").addEventListener("click", roll);

  /* ---------- keyboard ---------- */
  const visible = () => $$(".rel:not([hidden])");
  function go(delta) {
    const list = visible();
    if (!list.length) return;
    let idx = list.findIndex((r) => +r.dataset.index === current);
    idx = Math.max(0, Math.min(list.length - 1, (idx < 0 ? 0 : idx) + delta));
    const target = list[idx];
    current = +target.dataset.index;
    $$(".rel.focus").forEach((r) => r.classList.remove("focus"));
    target.classList.add("focus", "in");
    target.scrollIntoView({ behavior: reduced ? "auto" : "smooth", block: "start" });
  }
  const KONAMI = ["ArrowUp", "ArrowUp", "ArrowDown", "ArrowDown", "ArrowLeft", "ArrowRight", "ArrowLeft", "ArrowRight", "b", "a"];
  let konami = 0;
  addEventListener("keydown", (e) => {
    konami = e.key === KONAMI[konami] ? konami + 1 : e.key === KONAMI[0] ? 1 : 0;
    if (konami === KONAMI.length) {
      konami = 0;
      document.body.classList.toggle("chaos");
      const on = document.body.classList.contains("chaos");
      toast(on ? "🐩🐩 POODLE PARTY. this is how the code feels at 2am." : "😴 the poodles are napping again");
      if (on) for (let i = 0; i < 4; i++) setTimeout(() => confetti(innerWidth * Math.random(), innerHeight * 0.3, "🐩"), i * 180);
      return;
    }
    const typing = e.target instanceof Element && e.target.matches("input, textarea");
    if (typing || e.metaKey || e.ctrlKey || e.altKey) {
      if (e.key === "Escape") e.target.blur();
      return;
    }
    if (e.key === "/") {
      e.preventDefault();
      q.focus();
    } else if (e.key === "j") go(1);
    else if (e.key === "k") go(-1);
    else if (e.key === "e") expandAll();
    else if (e.key === "r") roll();
  });

  /* ---------- toast ---------- */
  let toastTimer;
  function toast(msg) {
    const t = $("#toast");
    t.textContent = msg;
    t.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => t.classList.remove("show"), 2200);
  }

  /* ---------- confetti ---------- */
  const canvas = $("#confetti");
  const ctx = canvas.getContext("2d");
  let bits = [];
  let running = false;
  const COLORS = ["#ff8fb7", "#7ee0c3", "#ffd970", "#c5f08a", "#a5b8ff", "#d4b0ff", "#fdf3e6"];
  function resize() {
    canvas.width = innerWidth * devicePixelRatio;
    canvas.height = innerHeight * devicePixelRatio;
    ctx.setTransform(devicePixelRatio, 0, 0, devicePixelRatio, 0, 0);
  }
  addEventListener("resize", resize);
  resize();
  function confetti(x, y, emoji) {
    if (reduced) return;
    for (let i = 0; i < 70; i++) {
      const a = Math.random() * Math.PI * 2;
      const v = 3 + Math.random() * 7;
      bits.push({
        x, y,
        vx: Math.cos(a) * v,
        vy: Math.sin(a) * v - 4,
        r: Math.random() * Math.PI,
        vr: (Math.random() - 0.5) * 0.3,
        s: 4 + Math.random() * 6,
        c: COLORS[i % COLORS.length],
        e: i % 9 === 0 ? emoji : null,
        life: 90 + Math.random() * 40,
      });
    }
    if (!running) {
      running = true;
      requestAnimationFrame(frame);
    }
  }
  function frame() {
    ctx.clearRect(0, 0, innerWidth, innerHeight);
    bits = bits.filter((b) => b.life-- > 0 && b.y < innerHeight + 40);
    bits.forEach((b) => {
      b.vy += 0.25;
      b.vx *= 0.985;
      b.x += b.vx;
      b.y += b.vy;
      b.r += b.vr;
      ctx.save();
      ctx.translate(b.x, b.y);
      ctx.rotate(b.r);
      ctx.globalAlpha = Math.min(1, b.life / 30);
      if (b.e) {
        ctx.font = "18px serif";
        ctx.fillText(b.e, -9, 6);
      } else {
        ctx.fillStyle = b.c;
        ctx.fillRect(-b.s / 2, -b.s / 4, b.s, b.s / 2);
      }
      ctx.restore();
    });
    if (bits.length) requestAnimationFrame(frame);
    else {
      running = false;
      ctx.clearRect(0, 0, innerWidth, innerHeight);
    }
  }

  /* ---------- the crew ---------- */
  const crew = $("#crew");
  let pats = 0;
  crew.addEventListener("click", () => {
    const r = crew.getBoundingClientRect();
    confetti(r.left + r.width / 2, r.top + r.height / 3, ++pats % 2 ? "🐾" : "🦴");
    crew.classList.remove("boop");
    void crew.offsetWidth;
    crew.classList.add("boop");
    toast(pats === 12 ? "🏆 Certified Good Human. the poodles will remember this." : WOOFS[(pats - 1) % WOOFS.length]);
  });

  // A deep link (#v1-5-5) opens that release.
  if (location.hash) {
    const rel = document.getElementById(location.hash.slice(1));
    if (rel && rel.classList.contains("rel")) {
      setOpen(rel, true);
      rel.classList.add("in", "focus");
      setTimeout(() => rel.scrollIntoView({ block: "start" }), 300);  // after fonts and layout settle
    }
  }
})();

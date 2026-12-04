/* Tycho Brahe's observation notebooks — page behaviour (no dependencies). */
(function () {
  "use strict";
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => Array.from(el.querySelectorAll(s));
  const store = {
    get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : v; } catch (e) { return d; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* private mode */ } },
  };

  /* ---- light / dark ---------------------------------------------------- */
  const toggle = $(".theme-toggle");
  if (toggle) {
    toggle.addEventListener("click", () => {
      const root = document.documentElement;
      const dark = root.dataset.theme ? root.dataset.theme === "dark"
        : window.matchMedia("(prefers-color-scheme: dark)").matches;
      root.dataset.theme = dark ? "light" : "dark";
      store.set("theme", root.dataset.theme);
    });
  }

  /* ---- reading: transcriber's notes ------------------------------------ */
  const notesBox = $("#show-notes");
  if (notesBox) {
    const article = $(".doc");
    const apply = () => { article.classList.toggle("show-notes", notesBox.checked); store.set("notes", notesBox.checked ? "1" : "0"); };
    notesBox.checked = store.get("notes", "0") === "1";
    notesBox.addEventListener("change", apply);
    apply();
  }

  /* ---- reading: the scan beside the text ------------------------------- */
  const viewer = $(".viewer");
  const markers = $$(".pb");
  if (viewer && markers.length) {
    const layout = $(".read-layout");
    const body = $(".viewer-body", viewer);
    const img = $("img", body);
    const full = $(".viewer-open", viewer);
    const label = $(".viewer-label", viewer);
    const ext = $(".viewer-ia", viewer);
    img.addEventListener("click", e => {
      const r = img.getBoundingClientRect();
      const fx = (e.clientX - r.left) / r.width, fy = (e.clientY - r.top) / r.height;
      body.classList.toggle("zoomed");
      if (body.classList.contains("zoomed")) {
        body.scrollLeft = fx * img.offsetWidth - body.clientWidth / 2;
        body.scrollTop = fy * img.offsetHeight - body.clientHeight / 2;
      }
    });
    const modeButtons = $$(".seg button", viewer);
    const mobile = window.matchMedia("(max-width: 900px)");
    let mode = store.get("viewer-mode", "scan");
    let current = null;

    if (mobile.matches) {
      const close = document.createElement("button");
      close.type = "button"; close.className = "btn viewer-close"; close.textContent = "Close";
      close.addEventListener("click", () => viewer.classList.remove("open"));
      $(".viewer-bar", viewer).appendChild(close);
    }

    function show(m, user) {
      if (!m) return;
      if (current) current.classList.remove("current");
      current = m; m.classList.add("current");
      const useTypeset = mode === "typeset" && m.dataset.typeset;
      const src = useTypeset ? m.dataset.typeset : m.dataset.scan;
      if (img.getAttribute("src") !== src) {
        img.classList.add("loading");
        img.onload = () => img.classList.remove("loading");
        img.src = src;
        img.alt = (useTypeset ? "Typeset: " : "Scan: ") + m.dataset.label;
      }
      full.href = src;
      label.textContent = m.dataset.label + (useTypeset ? " — typeset" : "");
      ext.href = m.dataset.archive;
      modeButtons.forEach(b => {
        b.setAttribute("aria-pressed", String(b.dataset.mode === (useTypeset ? "typeset" : "scan")));
        if (b.dataset.mode === "typeset") b.disabled = !m.dataset.typeset;
      });
      if (user && mobile.matches) viewer.classList.add("open");
      if (user) { body.classList.remove("zoomed"); body.scrollTop = 0; }
    }

    modeButtons.forEach(b => b.addEventListener("click", () => {
      mode = b.dataset.mode; store.set("viewer-mode", mode); show(current, false);
    }));
    markers.forEach(m => $(".pb-label", m).addEventListener("click", () => show(m, true)));

    // The current page is the last marker above a line a third of the way down the window.
    let ticking = false;
    function onScroll() {
      if (ticking) return;
      ticking = true;
      requestAnimationFrame(() => {
        ticking = false;
        if (mobile.matches && !viewer.classList.contains("open")) return;
        const y = window.innerHeight * 0.33;
        let best = markers[0];
        for (const m of markers) { if (m.getBoundingClientRect().top <= y) best = m; else break; }
        if (best !== current) show(best, false);
      });
    }
    window.addEventListener("scroll", onScroll, { passive: true });

    const sw = $("#show-viewer");
    if (sw) {
      const apply = () => { layout.classList.toggle("no-viewer", !sw.checked); store.set("viewer", sw.checked ? "1" : "0"); };
      sw.checked = store.get("viewer", "1") === "1";
      sw.addEventListener("change", apply);
      apply();
    }
    const fromHash = location.hash && document.getElementById(location.hash.slice(1));
    show(fromHash && fromHash.classList.contains("pb") ? fromHash : markers[0], false);
    onScroll();
  }

  /* ---- reading and prose: contents follows the scroll ------------------ */
  const tocLinks = $$(".toc a");
  if (tocLinks.length) {
    const targets = tocLinks.map(a => document.getElementById(decodeURIComponent(a.hash.slice(1)))).filter(Boolean);
    let ticking = false;
    const update = () => {
      ticking = false;
      const y = window.innerHeight * 0.25;
      let idx = 0;
      for (let i = 0; i < targets.length; i++) { if (targets[i].getBoundingClientRect().top <= y) idx = i; else break; }
      tocLinks.forEach((a, i) => a.classList.toggle("active", i === idx));
      const act = tocLinks[idx];
      const box = act && act.closest(".toc");
      if (box && box.scrollHeight > box.clientHeight) {
        const r = act.getBoundingClientRect(), br = box.getBoundingClientRect();
        if (r.top < br.top + 40 || r.bottom > br.bottom - 40) box.scrollTop += r.top - br.top - br.height / 3;
      }
    };
    window.addEventListener("scroll", () => { if (!ticking) { ticking = true; requestAnimationFrame(update); } }, { passive: true });
    update();
  }

  /* ---- comparing -------------------------------------------------------- */
  const pairs = $(".pairs");
  if (pairs) {
    const jump = $("#jump");
    const zoom = $("#zoom");
    const showButtons = $$(".compare-tools .seg button");
    const setShow = v => {
      pairs.dataset.show = v; store.set("compare-show", v);
      showButtons.forEach(b => b.setAttribute("aria-pressed", String(b.dataset.show === v)));
    };
    showButtons.forEach(b => b.addEventListener("click", () => setShow(b.dataset.show)));
    setShow(store.get("compare-show", "both"));
    zoom.value = store.get("compare-zoom", "100");
    const setZoom = () => { pairs.style.setProperty("--zoom", zoom.value); store.set("compare-zoom", zoom.value); };
    zoom.addEventListener("input", setZoom);
    setZoom();
    jump.addEventListener("change", () => {
      const el = document.getElementById(jump.value);
      if (el) { el.scrollIntoView({ behavior: "smooth" }); history.replaceState(null, "", "#" + jump.value); }
    });
    const sections = $$(".pair");
    let ticking = false;
    window.addEventListener("scroll", () => {
      if (ticking) return;
      ticking = true;
      requestAnimationFrame(() => {
        ticking = false;
        const y = window.innerHeight * 0.3;
        let best = sections[0];
        for (const s of sections) { if (s.getBoundingClientRect().top <= y) best = s; else break; }
        if (best && jump.value !== best.id) jump.value = best.id;
      });
    }, { passive: true });
    document.addEventListener("keydown", e => {
      if (e.target.closest("input, select, textarea") || e.metaKey || e.ctrlKey || e.altKey) return;
      const i = sections.findIndex(s => s.id === jump.value);
      const go = k => { const s = sections[k]; if (s) { s.scrollIntoView(); jump.value = s.id; } };
      if (e.key === "j" || e.key === "ArrowRight") { go(i + 1); e.preventDefault(); }
      if (e.key === "k" || e.key === "ArrowLeft") { go(i - 1); e.preventDefault(); }
    });
  }
})();

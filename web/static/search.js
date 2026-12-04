/* Search over window.TYCHO_INDEX (written by tools/build.py). */
(function () {
  "use strict";
  const input = document.getElementById("q");
  const status = document.getElementById("search-status");
  const list = document.getElementById("results");
  const data = window.TYCHO_INDEX;
  if (!input || !data) { if (status) status.textContent = "The search index did not load."; return; }

  // The same folding as mdhtml.search_normalize: case, ſ, æ/œ, j/i, v/u, accents.
  // Each character maps to one or two characters, so offsets can be mapped back.
  function fold(s) {
    let out = "", map = [];
    for (let i = 0; i < s.length; i++) {
      let c = s[i].toLowerCase();
      if (c === "ſ") c = "s";
      else if (c === "æ") c = "ae";
      else if (c === "œ") c = "oe";
      else if (c === "ß") c = "ss";
      else if (c === "j") c = "i";
      else if (c === "v") c = "u";
      else c = c.normalize("NFKD").replace(/[\u0300-\u036f]/g, "");
      for (const ch of c) { out += ch; map.push(i); }
    }
    return { text: out, map };
  }
  const sections = data.s.map(([doc, anchor, heading, text]) => ({ doc, anchor, heading, text, f: fold(text).text, hf: fold(heading).text }));
  status.textContent = `${sections.length.toLocaleString()} sections of ${data.docs.length} documents indexed.`;

  function terms(q) {
    const out = [];
    const re = /"([^"]+)"|(\S+)/g;
    let m;
    while ((m = re.exec(q))) out.push(fold(m[1] || m[2]).text);
    return out.filter(t => t.length);
  }
  const escapeHtml = s => s.replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

  function snippet(sec, ts) {
    const fo = fold(sec.text);
    const hits = [];
    for (const t of ts) {
      let k = fo.text.indexOf(t);
      while (k >= 0 && hits.length < 40) { hits.push([fo.map[k], fo.map[k + t.length - 1] + 1]); k = fo.text.indexOf(t, k + t.length); }
    }
    hits.sort((a, b) => a[0] - b[0]);
    const first = hits.length ? hits[0][0] : 0;
    const start = Math.max(0, first - 90), end = Math.min(sec.text.length, first + 230);
    let html = "", pos = start;
    for (const [a, b] of hits) {
      if (a < pos || b > end) continue;
      html += escapeHtml(sec.text.slice(pos, a)) + "<mark>" + escapeHtml(sec.text.slice(a, b)) + "</mark>";
      pos = b;
    }
    html += escapeHtml(sec.text.slice(pos, end));
    return (start > 0 ? "… " : "") + html + (end < sec.text.length ? " …" : "");
  }

  let timer = null;
  function run() {
    const q = input.value.trim();
    const url = new URL(location.href);
    if (q) url.searchParams.set("q", q); else url.searchParams.delete("q");
    history.replaceState(null, "", url);
    list.innerHTML = "";
    const ts = terms(q);
    if (!ts.length) { status.textContent = `${sections.length.toLocaleString()} sections of ${data.docs.length} documents indexed.`; return; }
    const found = [];
    for (const s of sections) {
      if (ts.every(t => s.f.includes(t) || s.hf.includes(t))) {
        let score = 0;
        for (const t of ts) { score += (s.hf.includes(t) ? 5 : 0) + Math.min(5, s.f.split(t).length - 1); }
        found.push([score, s]);
      }
    }
    found.sort((a, b) => b[0] - a[0] || data.docs[a[1].doc].y - data.docs[b[1].doc].y);
    const shown = found.slice(0, 200);
    status.textContent = found.length ? `${found.length.toLocaleString()} section${found.length === 1 ? "" : "s"}${found.length > 200 ? " (the first 200 shown)" : ""}.` : "Nothing found.";
    const frag = document.createDocumentFragment();
    for (const [, s] of shown) {
      const d = data.docs[s.doc];
      const li = document.createElement("li");
      li.innerHTML = `<div class="res-h"><a href="${d.u}#${encodeURIComponent(s.anchor)}">${escapeHtml(d.t)}</a>` +
        `<span>${escapeHtml(s.heading || "")}</span></div><p class="res-snip" lang="la">${snippet(s, ts)}</p>`;
      frag.appendChild(li);
    }
    list.appendChild(frag);
  }
  input.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(run, 160); });
  const q0 = new URL(location.href).searchParams.get("q");
  if (q0) { input.value = q0; run(); }
})();

// Shared by the workbench (index.html) and the supplier portal (supplier.html)
function esc(s) {
  return String(s ?? "").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;").replace(/'/g,"&#39;");
}
const withUnit = (v, u) => `${v}${u === "%" ? "%" : u ? " " + u : ""}`;
const rank = { OOS: 0, MISSING: 1, REVIEW: 2, OOT: 3, PASS: 4 };
const byRank = (a, b) => (rank[a.status] ?? 2) - (rank[b.status] ?? 2);

// The engine's wording, in plain sentences
function plain(reason) {
  return String(reason || "")
    .replace(/OUT OF SPEC \((High|Low)\)/, "Out of specification")
    .replace(/LOOSER VENDOR SPEC:/, "Looser vendor spec:")
    .replace(/internal max/g, "your maximum").replace(/internal min/g, "your minimum")
    .replace(/internal RMS/g, "your specification")
    .replace(/\s*VENDOR SPEC TRAP:.*$/, " The supplier passed it against a looser limit.")
    .replace(/OUT OF TREND \((Upward|Downward) Drift\)/, (_, d) => d === "Upward" ? "Rising trend" : "Falling trend")
    .replace(/^[A-Z][A-Z -]+(?=:)/, w => w[0] + w.slice(1).toLowerCase()).replace(/>= /g, "at least ")
    .replace(/Within internal Master Spec(ification)?/, "Within your limits").replace(/by \+/, "by ").replace(/(\d) %/g, "$1%");
}

// Limits printed by the vendor, in the finding's unit: "NMT 1.0%" -> [null, 1]
function parseVendorLimits(f) {
  const text = String(f.vendor_spec || "");
  const k = f.unit === "ppm" && text.includes("%") ? 10000 : 1;
  const n = (text.match(/\d+(\.\d+)?/g) || []).map(x => +(Number(x) * k).toPrecision(8));
  if (!n.length) return [null, null];
  if (n.length > 1) return [n[0], n[1]];
  return /NLT|≥|>=|min/i.test(text) ? [n[0], null] : [null, n[0]];
}

// Positions, in percent, of the result and both sets of limits. Null when the line has no number to place.
function scale(f, spec) {
  const p = (spec.params || []).find(x => x.key === f.key) || {}, v = f.normalized_value, mn = p.min_val ?? null, mx = p.max_val ?? null;
  if (v == null || (mn == null && mx == null)) return null;
  const [vLo, vHi] = parseVendorLimits(f), nums = [mn, mx, vLo, vHi, v].filter(x => x != null);
  const top = Math.max(...nums), low = mn == null ? 0 : Math.min(...nums), pad = (top - low) * 0.2 || 1;
  const lo = mn == null ? 0 : low - pad, hi = top + pad, pct = x => (x - lo) / (hi - lo) * 100;
  const okL = mn == null ? 0 : pct(mn), okR = mx == null ? 100 : pct(mx);
  const bar = (cls, a, b) => b > a ? `<i class="${cls}" style="left:${a}%;width:${b - a}%"></i>` : "";
  const bars = bar("ok", okL, okR) + (vHi != null && mx != null ? bar("gap", okR, pct(vHi)) : "") + (vLo != null && mn != null ? bar("gap", pct(vLo), okL) : "");
  return { v, mn, mx, vLo, vHi, pct, bars, at: pct(v), okL, okR };
}

function lineRow(f, spec) {
  const s = scale(f, spec), converted = s && f.unit === "ppm" && /%/.test(f.coa_result);
  const val = s ? `<div class="val">${esc(withUnit(s.v, f.unit))}${converted ? `<small>printed as ${esc(f.coa_result)}</small>` : ""}</div>` : `<div class="val txt">${esc(f.coa_result || "Not on the certificate")}</div>`;
  const where = s
    ? `<div class="gauge ${esc(f.status)}" role="img" aria-label="Result ${esc(withUnit(s.v, f.unit))}, your limit ${esc(f.internal_spec)}, supplier's limit ${esc(f.vendor_spec)}">${s.bars}<i class="dot" style="left:${s.at}%"></i></div>` : "";
  const badgeLabel = f.status === "REVIEW" && f.looser_vendor_spec ? "LOOSER SPEC" : f.status;
  return `<div class="line ${esc(f.status)}"><div class="name"><h4>${esc(f.parameter)}</h4><p>${esc(plain(f.reason))}</p></div>${val}
    <div class="where">${where}<div class="lims"><span><b>Yours</b> ${esc(f.internal_spec)}</span><span>Theirs ${esc(f.vendor_spec || "not stated")}</span></div></div>
    <div class="st"><span class="badge ${esc(f.status)}">${esc(badgeLabel)}</span></div></div>`;
}

function docRow(c) {
  const ok = c.status === "PASS", col = ok ? "#0b7a4b" : c.status === "OOS" ? "#c8201e" : "#b86700";
  const mark = ok ? '<path d="M10 17.5l5 4.6 9.5-10"/>' : c.status === "OOS" ? '<path d="M11.5 11.5l11 11M22.5 11.5l-11 11"/>' : '<path d="M17 9v10M17 24.4v.2"/>';
  return `<div class="doc ${esc(c.status)}"><svg viewBox="0 0 34 34" role="img" aria-label="${ok ? "Pass" : c.status === "OOS" ? "Fail" : "Needs review"}"><circle cx="17" cy="17" r="17" fill="${col}"/><g fill="none" stroke="#fff" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round">${mark}</g></svg>
    <div><h4>${esc(c.check)}</h4><p>${esc(c.observed)}</p>${ok ? "" : `<p class="why">${esc(plain(c.note))}</p>`}</div></div>`;
}

// One sentence that adds up: lines first, then documents
function tally(rep) {
  const f = rep.findings || [], d = rep.iqc_checks || [], n = (a, s) => a.filter(x => x.status === s).length;
  const looser = f.filter(x => x.status === "REVIEW" && x.looser_vendor_spec).length;
  const otherRev = n(f, "REVIEW") - looser;
  const bits = [
    [n(f, "OOS"), "out of specification"],
    [n(f, "OOT"), "drifting"],
    [looser, looser === 1 ? "looser vendor spec" : "looser vendor specs"],
    [n(f, "MISSING"), "missing"],
    [otherRev, "to review"],
  ].filter(b => b[0]).map(b => b.join(" "));
  const bad = d.filter(x => x.status !== "PASS").length;
  return `${n(f, "PASS")} of ${f.length} lines pass${bits.length ? `: ${bits.join(", ")}` : ""}.` + (d.length ? (bad ? ` ${bad} of ${d.length} document checks ${bad > 1 ? "need" : "needs"} attention.` : ` All ${d.length} document checks pass.`) : "");
}

// The dark stage: the one line that decides the lot, on a scale big enough to read across a room
function stageHtml(rep, spec) {
  const placed = (rep.findings || []).map(f => ({ f, s: scale(f, spec) })).filter(x => x.s).sort((a, b) => byRank(a.f, b.f));
  let pick = placed[0];
  if (!pick) return "";
  const ok = pick.f.status === "PASS", others = [...(rep.findings || []).filter(f => f !== pick.f), ...(rep.iqc_checks || [])].filter(x => x.status !== "PASS").sort(byRank);
  if (ok) {
    if (others.length) return ""; // nothing numeric went wrong, so the list below tells the story
    const near = x => x.s.mx != null && x.s.mx ? x.s.v / x.s.mx : 0;
    pick = placed.filter(x => x.s.mn == null).sort((a, b) => near(b) - near(a))[0] || pick;
  }
  const { f, s } = pick, u = x => withUnit(x, f.unit), high = s.mx != null && (s.mn == null || s.v > s.mx || s.v - s.mn > s.mx - s.v);
  const mine = high ? s.mx : s.mn, theirs = high ? s.vHi : s.vLo, looser = theirs != null && (high ? theirs > mine : theirs < mine);
  const lead = f.status === "OOS" && looser && (high ? s.v <= theirs : s.v >= theirs) ? `The supplier passed this lot against their own limit of ${u(theirs)}. Yours is ${u(mine)}.` : ok ? "The result closest to your limit in this lot." : plain(f.reason);
  const same = theirs === mine;
  // The clamp keeps both labels on screen and apart on a phone
  const label = (cls, x, name) => { const at = s.pct(x), left = cls === "mine" ? !(theirs != null && theirs < mine) : theirs < mine; const w = same ? "15em" : "8.2em"; return `<div class="${cls}" style="${left ? `right:clamp(${same ? "0em" : "8.2em"}, ${100 - at}%, calc(100% - ${w}));text-align:right` : `left:clamp(${same ? "0em" : "8.2em"}, ${at}%, calc(100% - ${w}))`}"><b>${esc(u(x))}</b>${name}</div>`; };
  const at = Math.max(14, Math.min(86, s.at));
  return `<h3>${esc(f.parameter)}</h3><p class="lead">${esc(lead)}</p>
    <div class="g-top"><div class="g-num" style="left:${at}%">${/%/.test(f.coa_result) && f.unit === "ppm" ? `<small>printed as ${esc(f.coa_result)}</small>` : ""}${esc(u(s.v))}
      ${f.vendor_claim && !ok ? `<span class="stamp they">${esc(f.vendor_claim)}</span>` : ""}<span class="stamp we ${ok ? "ok" : f.status === "OOS" ? "" : "warn"}">${ok ? "Passes" : f.status === "OOS" ? "Fails" : f.status === "OOT" ? "Drifting" : "Review"}</span></div></div>
    <div class="g-bar">${s.bars}<i class="pin" style="left:${s.at}%"></i></div>
    <div class="g-lims">${label("mine", mine, same ? "your limit and the supplier’s" : "your limit")}${theirs != null && !same ? label("theirs", theirs, "supplier’s limit") : ""}</div>
    ${others.length ? `<ul class="also">${others.map(x => `<li><b>Also: ${esc(x.parameter || x.check)}.</b> ${esc(plain(x.reason || x.note))}</li>`).join("")}</ul>` : ""}`;
}

function showStage(el, rep, spec, play) {
  const html = stageHtml(rep, spec);
  el.style.display = html ? "block" : "none";
  el.classList.toggle("play", false);
  el.firstElementChild.innerHTML = html;
  if (play) { void el.offsetWidth; el.classList.add("play"); }
}

// Drop areas: the native input covers the area, so click, keyboard and drag all keep working
document.querySelectorAll(".drop").forEach(d => {
  const inp = d.querySelector("input"), b = d.querySelector("b"), t = d.querySelector("span"), was = [b.textContent, t.textContent];
  ["dragenter", "dragover"].forEach(e => d.addEventListener(e, () => d.classList.add("over")));
  ["dragleave", "drop"].forEach(e => d.addEventListener(e, () => d.classList.remove("over")));
  inp.addEventListener("change", () => { const f = inp.files[0]; d.classList.toggle("has", !!f); b.textContent = f ? f.name : was[0]; t.textContent = f ? "Ready. Click to choose a different file." : was[1]; });
});
const readFile = f => new Promise((ok, no) => { const r = new FileReader(); r.onload = () => ok(r.result); r.onerror = no; r.readAsDataURL(f); });

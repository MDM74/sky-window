#!/usr/bin/env node
// Sky Window watch feed: small files a Garmin watch can download through a phone (obs.json is ~120 KB, far too big).
//   node watch.mjs live <out dir> [obs.json]   w/<lat>_<lon>.txt: station readings and today's/tomorrow's site scores (every 10 min, obs.yml)
//   node watch.mjs places <out dir>            land-<lat>_<lon>.json and air-<lat>_<lon>.json: landings and airspace (places.yml)
// One file per 1-degree square (named by its south-west corner), each with a margin so a pilot near an edge still sees across it.
// Scores and readings come from index.html's own functions, run here, so the watch can never disagree with the page.
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import crypto from "node:crypto";

const [mode, out, obsPath = "obs.json"] = process.argv.slice(2);
if (!["live", "places"].includes(mode) || !out) { console.error("usage: watch.mjs live|places <out dir> [obs.json]"); process.exit(2); }
const read = f => JSON.parse(fs.readFileSync(f, "utf8"));
const sites = read("sites.json");
const clean = (s, n = 40) => String(s ?? "").replace(/[–—]/g, "-").replace(/[‘’]/g, "'").replace(/[|\n\r]/g, " ").trim().slice(0, n).trimEnd();
const key = (a, b) => `${a}_${b}`;

// every square within ~55 km of a site
const cells = new Map();
for (const s of sites) for (const dy of [-.5, 0, .5]) for (const dx of [-.5, 0, .5]) {
  const a = Math.floor(s.lat + dy), b = Math.floor(s.lon + dx); cells.set(key(a, b), [a, b]);
}
const near = (lat, lon, [a, b], m) => lat >= a - m && lat <= a + 1 + m && lon >= b - m && lon <= b + 1 + m;
fs.mkdirSync(out, { recursive: true });

// Douglas-Peucker: drops outline points that move the edge by less than `tol` metres
function simplify(p, tol) {
  if (p.length < 4) return p;
  const k = Math.cos(p[0][0] * Math.PI / 180), P = p.map(([y, x]) => [y * 111320, x * 111320 * k]), keep = new Set([0, p.length - 1]), st = [[0, p.length - 1]];
  while (st.length) {
    const [a, b] = st.pop(), [ax, ay] = P[a], dx = P[b][0] - ax, dy = P[b][1] - ay, L = Math.hypot(dx, dy); let m = 0, mi = 0;
    for (let i = a + 1; i < b; i++) { const d = L > 1 ? Math.abs(dx * (ay - P[i][1]) - (ax - P[i][0]) * dy) / L : Math.hypot(P[i][0] - ax, P[i][1] - ay); if (d > m) { m = d; mi = i; } }
    if (m > tol) { keep.add(mi); st.push([a, mi], [mi, b]); }
  }
  return p.filter((_, i) => keep.has(i));
}
const e4 = x => Math.round(x * 1e4);
const stamp = body => ({ h: crypto.createHash("sha1").update(JSON.stringify(body)).digest("hex").slice(0, 8), i: body });

if (mode === "places") {
  const land = read("landings.json").items.filter(x => (x.k === "lz" || x.k === "elz") && x.c);
  const air = read("airspace.json").items.map(x => ({ ...x, p: simplify(x.p, 40) }));
  let biggest = 0;
  for (const [k, c] of cells) {
    const L = land.filter(x => near(x.c[0], x.c[1], c, .3)).map(x => [clean(x.n, 24), x.k === "elz" ? 1 : 0, e4(x.c[0]), e4(x.c[1]), x.e ?? null]);
    const A = air.filter(x => { const la = x.p.map(q => q[0]), lo = x.p.map(q => q[1]);
      return Math.max(...la) >= c[0] - .1 && Math.min(...la) <= c[0] + 1.1 && Math.max(...lo) >= c[1] - .1 && Math.min(...lo) <= c[1] + 1.1; })
      .map(x => { let py = 0, px = 0; const d = []; // first point absolute, the rest as steps, in 1/10,000 degree
        for (const [y, z] of x.p) { d.push(e4(y) - py, e4(z) - px); py = e4(y); px = e4(z); }
        return [clean(x.n.replace(/\s*\[[^\]]*\]\s*$/, ""), 24), x.c, x.lo ?? 0, x.hi ?? 99999, /\[NOTAM\]/.test(x.n) ? 1 : 0, d]; });
    fs.writeFileSync(path.join(out, `land-${k}.json`), JSON.stringify(stamp(L)));
    const t = JSON.stringify(stamp(A)); biggest = Math.max(biggest, t.length);
    fs.writeFileSync(path.join(out, `air-${k}.json`), t);
  }
  console.log(`watch places: ${cells.size} squares, ${land.length} landings, ${air.length} airspaces, biggest file ${biggest} bytes`);
  process.exit(0);
}

// ---- live: run the page's own scoring and station code
const html = fs.readFileSync("index.html", "utf8");
const cut = (from, to) => { const a = html.indexOf(from), b = html.indexOf(to, a); if (a < 0 || b < 0) throw new Error(`index.html changed: "${from}" … "${to}" not found`); return html.slice(a, b); };
const page = vm.runInNewContext(`(()=>{ const obsOn=()=>false, OBS={}; let LIVE=null;
${cut("const S={data:null", "const fmt=")}
${cut("function inArc(", "function renderObs(")}
${cut("// ---- Scoring", "function dayLabel(")}
${cut("function localToMs(", "const utcToMs=")}
${cut("const utcToMs=", "\n")}
${cut("const COMPI=", "function kmXY(")}
return { day:(site,date)=>dayCalcRaw(site,date), points:o=>{ LIVE=o; return lvPoints(); }, applySafety, setTz:z=>{ TZ=z; }, today:()=>todayStr(), kt:x=>x==null?null:Math.round(x/KT) }; })()`, { Intl, Date, Math, console });

const obs = read(obsPath), n = x => x == null || Number.isNaN(x) ? "" : Math.round(x), kt = x => n(page.kt(x));
const slug = p => p.link?.match(/freeflightwx\.com\/(.+)\/index/)?.[1], seen = new Set(); // two BOM ids can be the same station
const stations = page.points(obs).filter(p => p.at && Date.now() - p.at < 3 * 3600e3)
  .filter(p => { const k = `${p.name}|${p.lat}|${p.lon}`; return !seen.has(k) && seen.add(k); }).map(p => ({ lat: p.lat, lon: p.lon,
  line: ["S", clean(p.name.replace(" (launch)", ""), 28), p.lat.toFixed(4), p.lon.toFixed(4), Math.round(p.at / 1000), kt(p.kmh), kt(p.gust), p.calm ? "C" : n(p.dir),
    p.kind === "BOM" ? 0 : 1, (p.trend ?? obs.ff[slug(p)]?.tr ?? []).map(kt).join(",")].join("|") }));

const score = [];
let made = Infinity;
const regions = ["regions.json", "regions-west.json"].flatMap(f => { try { const d = read(f); return d.regions ?? d; } catch { return []; } });
for (const r of regions) {
  const f = read(`forecast-${r.slug ?? r}.json`); page.setTz(f.tz); page.applySafety(f.sites, sites);
  made = Math.min(made, new Date(f.generated).getTime());
  const today = page.today(), tomorrow = new Date(Date.parse(today + "T12:00:00Z") + 864e5).toISOString().slice(0, 10);
  for (const s of f.sites) {
    const t = s.t ?? f.t; s.t = t;
    const days = [today, tomorrow].map(d => { const c = page.day(s, d); if (!c) return "";
      const by = Object.fromEntries(c.hrs.map(h => [h.hr, h.score])); let bars = ""; // one digit per hour, 06 to 18: score / 10
      for (let h = 6; h <= 18; h++) bars += by[h] == null ? "-" : Math.min(9, Math.floor(by[h] / 10));
      return [d.slice(8, 10), s.bar ? "x" : c.best, c.start, c.end, n(c.peak.wd), kt(c.peak.ws), kt(c.peak.wg), bars, c.flags.some(x => x.startsWith("Storm")) ? 1 : 0].join(","); });
    score.push({ lat: s.lat, lon: s.lon, line: ["L", clean(s.name, 28), s.lat.toFixed(4), s.lon.toFixed(4), n(s.height ?? s.elev), s.dirs.map(d => `${d[0]}-${d[1]}`).join(","),
      kt(s.wind[3]), s.bar ? clean(s.bar[0], 24) : "", s.warn ? 1 : 0, ...days].join("|") });
  }
}
if (score.length < regions.reduce((n, r) => n + (r.sites ?? 0), 0) * .8 || score.length < 50 || stations.length < 50) throw new Error(`too little data: ${score.length} sites, ${stations.length} stations`);

let biggest = 0;
const hash = f => { try { return read(f).h; } catch { return ""; } };
for (const [k, c] of cells) {
  const t = [["V", 1, Math.round(Date.parse(obs.generated) / 1000), Math.round(made / 1000), hash(`watch/land-${k}.json`), hash(`watch/air-${k}.json`)].join("|"),
    ...stations.filter(x => near(x.lat, x.lon, c, .5)).map(x => x.line), ...score.filter(x => near(x.lat, x.lon, c, .3)).map(x => x.line)].join("\n") + "\n";
  biggest = Math.max(biggest, Buffer.byteLength(t)); fs.writeFileSync(path.join(out, `${k}.txt`), t);
}
console.log(`watch feed: ${cells.size} squares, ${stations.length} stations, ${score.length} sites, biggest file ${biggest} bytes`);

#!/usr/bin/env python3
"""Sky Window live observations (stdlib only).

Writes obs.json with the latest readings for
  - every BOM station in stations.json (used by site pages and "Live wind near me"), and
  - the FreeFlightWx launch stations the page links to (last ~5 minutes, averaged).
Run every ~10 minutes by .github/workflows/obs.yml, which publishes obs.json to the `live` branch;
the page reads it from raw.githubusercontent.com and re-reads it every few minutes while open.
BOM stations only update every 10-30 minutes, so they are re-fetched only when 25+ minutes old.

Run: python3 obs.py [previous obs.json] [out obs.json]
"""
import json, re, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

UA = {"User-Agent": "SkyWindow/1.0 (paragliding planning dashboard)"}  # BOM refuses agents with a URL in them
BOM_EVERY = 25 * 60
BEACON_POS = {"killarney": (-28.29515, 152.33855),      # on the SE launch, 8 km from the site's marker (N launch)
              "ladybay": (-35.475672, 138.2934087)}     # Lady Bay, between Cape Jervis and Sellicks Beach
ZONES = {"Queensland": "Australia/Brisbane", "Victoria": "Australia/Melbourne", "South Australia": "Australia/Adelaide",
         "WA ": "Australia/Perth", "Perth": "Australia/Perth", "Wheatbelt": "Australia/Perth"}   # found in the region's name; others are Sydney


def get(url, timeout=30):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def bom_stations():
    """Every station in stations.json: the page's "Live wind near me" can be used anywhere in the regions."""
    return json.load(open("stations.json"))


def ff_beacons():
    """FreeFlightWx slug -> (label, lat, lon, time zone), taking the position of the site that links to it."""
    html = open("index.html", encoding="utf-8").read()
    sites = {s["id"]: s for s in json.load(open("sites.json"))}
    body = html[html.index("const BEACON_LINKS={"):]
    body = body[:body.index("};")]
    out = {}
    for sid, entries in re.findall(r'"?([\w-]+)"?:\[((?:(?:FF|HF)\([^)]*\),?)+)\]', body):
        for slug, label in re.findall(r'FF\("([^"]+)","([^"]*)"\)', entries):
            s = sites.get(sid)
            if s and slug not in out:
                tz = next((z for k, z in ZONES.items() if k in s["region"]), "Australia/Sydney")
                lat, lon = BEACON_POS.get(slug, (s["lat"], s["lon"]))
                out[slug] = (label, lat, lon, tz)
    return out


def fetch_bom(s):
    pr = s.get("prod", "60801")
    try:
        d = json.loads(get(f"https://www.bom.gov.au/fwo/ID{s['st']}{pr}/ID{s['st']}{pr}.{s['wmo']}.json"))
        data = d["observations"]["data"][:6]
        return s["id"], [dict(t=o.get("aifstime_utc"), dir=o.get("wind_dir"), ws=o.get("wind_spd_kmh"),
                              wg=o.get("gust_kmh"), temp=o.get("air_temp"), rh=o.get("rel_hum")) for o in data]
    except Exception as e:  # noqa: BLE001
        print("bom failed", s["id"], e, file=sys.stderr)
        return s["id"], None


def ff_rows(html):
    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S):
        cells = [re.sub(r"<[^>]+>|&deg;", "", c).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)]
        if len(cells) < 6:
            continue
        m = re.search(r"\((\d+)", cells[5])
        try:
            rows.append((cells[1], float(cells[3].split()[0]), float(cells[4]), float(m.group(1)) if m else None))
        except (ValueError, IndexError):
            continue
    return rows


def fetch_ff(slug):
    import math
    try:
        allrows = ff_rows(get(f"https://www.freeflightwx.com/{slug}/table.php?h=1"))
        rows = allrows[:5]
        if not rows:
            return slug, None
        mph = 1.609344
        # last hour as six 10-row (~10 min) averages, oldest first, km/h
        tr = [round(sum(r[1] for r in allrows[i:i + 10]) / len(allrows[i:i + 10]) * mph, 1) for i in range(0, min(60, len(allrows)), 10)][::-1]
        avg = sum(r[1] for r in rows) / len(rows)
        mx = max(r[2] for r in rows)
        ds = [r[3] for r in rows if r[3] is not None]
        u = sum(math.sin(math.radians(d)) for d in ds)
        v = sum(math.cos(math.radians(d)) for d in ds)
        return slug, dict(t=rows[0][0], ws=round(avg * mph, 1), wg=round(mx * mph, 1), tr=tr,
                          wd=round((math.degrees(math.atan2(u, v)) + 360) % 360) if ds else None)
    except Exception as e:  # noqa: BLE001
        print("ff failed", slug, e, file=sys.stderr)
        return slug, None


def main():
    prev_path = sys.argv[1] if len(sys.argv) > 1 else "obs.json"
    out_path = sys.argv[2] if len(sys.argv) > 2 else "obs.json"
    try:
        prev = json.load(open(prev_path))
    except Exception:  # noqa: BLE001
        prev = {}
    now = time.time()
    stations = bom_stations()
    beacons = ff_beacons()
    ids = {s["id"] for s in stations}  # readings of stations taken out of stations.json are dropped
    out = dict(generated=datetime.now(timezone.utc).isoformat(timespec="seconds"),
               bom={k: v for k, v in prev.get("bom", {}).items() if k in ids}, bom_at=prev.get("bom_at", 0), ff={},
               meta={s["id"]: [s["name"], s["lat"], s["lon"]] for s in stations},
               ffmeta={k: list(v) for k, v in beacons.items()})
    if now - out["bom_at"] >= BOM_EVERY:
        with ThreadPoolExecutor(4) as ex:
            for i, o in ex.map(fetch_bom, stations):
                if o:
                    out["bom"][i] = o
        out["bom_at"] = int(now)
    with ThreadPoolExecutor(4) as ex:
        for slug, o in ex.map(fetch_ff, sorted(beacons)):
            out["ff"][slug] = o if o else (prev.get("ff") or {}).get(slug)
    json.dump(out, open(out_path, "w"), separators=(",", ":"))
    print("obs:", len(out["bom"]), "BOM stations,", sum(1 for v in out["ff"].values() if v), "FreeFlightWx stations")


if __name__ == "__main__":
    main()

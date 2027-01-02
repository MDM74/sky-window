#!/usr/bin/env python3
"""Build landings.json and airspace.json for Sky Window (Python stdlib only).

Source: the Australian National Site Guide (siteguide.org.au, SAFA), the same files pilots
load into XCTrack / SeeYou / XCSoar:
  * /Downloads/XCTrackJson          landings, emergency landings, no-landing and no-fly zones,
                                    powerlines and hazards around flying sites
  * /Downloads/OpenAir?...FL125     the same plus Australian airspace below FL125
Everything around Australia's mainland and Tasmania is kept (Sky Window covers every state but the NT and Tasmania). Landing elevations come from
AWS Terrain Tiles (terrarium, zoom 12), so the glide check can work out height above a landing.

Usage: python3 places.py [outdir]     (writes only if the content changed; exits 1 on bad data)
"""
import io, json, math, os, re, struct, sys, urllib.request, zlib

UA = "SkyWindow/1.0 (paragliding planning dashboard)"
SG = "https://siteguide.org.au"
BOX = (-44.5, -9.0, 112.5, 154.5)          # lat min, lat max, lon min, lon max
OUT = sys.argv[1] if len(sys.argv) > 1 else "."


def get(url, tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            err = e
    raise SystemExit(f"fetch failed {url}: {err}")


def inbox(pts):
    return any(BOX[0] <= a <= BOX[1] and BOX[2] <= o <= BOX[3] for a, o in pts)


# ---------- landings etc. from the XCTrack JSON ----------
KINDS = {"LZ": "lz", "EmgyLZ": "elz", "NoLZ": "nolz", "NoFly": "nofly", "Powerline": "power", "Haz": "haz"}


def landings():
    d = json.loads(get(SG + "/Downloads/XCTrackJson"))
    out = []
    for a in d["airspaces"]:
        k = KINDS.get(a.get("airclass"))
        pts = a.get("components") or []
        if not k or len(pts) < 2 or not inbox(pts):
            continue
        name = a.get("airname", "")
        name = name.split(":", 1)[1].strip() if ":" in name else ""
        out.append({"k": k, "n": name, "p": [[round(p[0], 5), round(p[1], 5)] for p in pts]})
    return out, str(d.get("oadescription") or d.get("oaname") or "")


# ---------- airspace from the OpenAir file ----------
def ll(s):
    m = re.match(r"\s*(\d+):(\d+):([\d.]+)\s*([NS])\s+(\d+):(\d+):([\d.]+)\s*([EW])", s)
    if not m:
        raise ValueError(s)
    la = int(m[1]) + int(m[2]) / 60 + float(m[3]) / 3600
    lo = int(m[5]) + int(m[6]) / 60 + float(m[7]) / 3600
    return (-la if m[4] == "S" else la, -lo if m[8] == "W" else lo)


def dest(c, brg, nm):
    R = 3440.065
    la1, lo1, b, d = math.radians(c[0]), math.radians(c[1]), math.radians(brg), nm / R
    la2 = math.asin(math.sin(la1) * math.cos(d) + math.cos(la1) * math.sin(d) * math.cos(b))
    lo2 = lo1 + math.atan2(math.sin(b) * math.sin(d) * math.cos(la1), math.cos(d) - math.sin(la1) * math.sin(la2))
    return (math.degrees(la2), math.degrees(lo2))


def brg_dist(c, p):
    la1, lo1, la2, lo2 = map(math.radians, (c[0], c[1], p[0], p[1]))
    d = 2 * math.asin(math.sqrt(math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2))
    b = math.degrees(math.atan2(math.sin(lo2 - lo1) * math.cos(la2),
                                math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(lo2 - lo1)))
    return b % 360, d * 3440.065


def arc(c, a1, a2, nm, cw):
    pts = []
    if cw:
        span = (a2 - a1) % 360 or 360
    else:
        span = -((a1 - a2) % 360 or 360)
    n = max(4, int(abs(span) / 5))
    for i in range(n + 1):
        pts.append(dest(c, a1 + span * i / n, nm))
    return pts


AIRCLS = {"C": "C", "CTR": "CTR", "D": "D", "E": "E", "R": "R", "Q": "Q", "P": "P"}
SITEGUIDE_NAMES = ("Powerline", "Landing", "Emergency Landing", "No Landing", "No Fly", "Hazard", "Feature")


def feet(s):
    s = s.strip().upper()
    if s in ("SFC", "GND", "0"):
        return 0, "SFC"
    if s.startswith("FL"):
        return int(re.sub(r"\D", "", s) or 0) * 100, s
    m = re.match(r"(\d+)\s*FT?\s*(AGL|AMSL|MSL)?", s.replace("FT", " FT"))
    if m:
        v = int(m[1])
        return v, f"{v:,} ft" + (" AGL" if m[2] == "AGL" else "")
    return None, s.title()      # NOTAM, UNL...


def airspace():
    txt = get(SG + "/Downloads/OpenAir?type=Default&includeAirspaceBelowFl=125").decode("utf-8", "replace")
    out = []
    for blk in re.split(r"\n\s*\n", txt):
        lines = [x.strip() for x in blk.splitlines() if x.strip() and not x.startswith("*")]
        rec = {"pts": []}
        centre, cw = None, True
        try:
            for ln in lines:
                cmd, _, arg = ln.partition(" ")
                if cmd == "AC":
                    rec["c"] = arg.strip()
                elif cmd == "AN":
                    rec["n"] = arg.strip()
                elif cmd == "AL":
                    rec["lo"] = arg.strip()
                elif cmd == "AH":
                    rec["hi"] = arg.strip()
                elif cmd == "DP":
                    rec["pts"].append(ll(arg))
                elif cmd == "V":
                    k, _, v = arg.partition("=")
                    if k.strip() == "X":
                        centre = ll(v)
                    elif k.strip() == "D":
                        cw = v.strip() != "-"
                elif cmd == "DC":
                    rec["pts"] += arc(centre, 0, 360, float(arg), True)
                elif cmd == "DB":
                    a, b = arg.split(",")
                    p1, p2 = ll(a), ll(b)
                    b1, r1 = brg_dist(centre, p1)
                    b2, _ = brg_dist(centre, p2)
                    rec["pts"] += arc(centre, b1, b2, r1, cw)
        except (ValueError, TypeError):
            continue
        c, n = rec.get("c"), rec.get("n", "")
        if c not in AIRCLS or len(rec["pts"]) < 3 or n.startswith(SITEGUIDE_NAMES):
            continue
        if c == "Q" and not re.match(r"[DM]\d", n):     # danger / military areas only
            continue
        if not inbox(rec["pts"]):
            continue
        lo, lot = feet(rec.get("lo", "SFC"))
        hi, hit = feet(rec.get("hi", "UNL"))
        cls = {"Q": "Danger", "P": "Prohibited", "R": "Restricted", "CTR": "Control zone"}.get(c, "Class " + c)
        out.append({"c": c, "t": cls, "n": n, "lo": lo, "lot": lot, "hi": hi, "hit": hit,
                    "p": [[round(a, 4), round(o, 4)] for a, o in rec["pts"]]})
    ver = re.search(r"Version (\d+) published ([\d-]+)", txt)
    return out, (f"v{ver[1]} ({ver[2]})" if ver else "")


# ---------- landing elevations ----------
_tiles = {}


def png_rgb(data):
    pos, chunks, w = 8, [], 0
    while pos < len(data):
        ln, typ = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + ln]
        if typ == b"IHDR":
            w, h, depth, ctype = struct.unpack(">IIBB", body[:10])
            bpp = 3 if ctype == 2 else 4
        elif typ == b"IDAT":
            chunks.append(body)
        pos += 12 + ln
    raw = zlib.decompress(b"".join(chunks))
    stride, rows, prev = w * bpp, [], bytearray(w * bpp)
    for y in range(h):
        f, line = raw[y * (stride + 1)], bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        for i in range(stride):
            a = line[i - bpp] if i >= bpp else 0
            b, c = prev[i], (prev[i - bpp] if i >= bpp else 0)
            if f == 1: line[i] = (line[i] + a) & 255
            elif f == 2: line[i] = (line[i] + b) & 255
            elif f == 3: line[i] = (line[i] + (a + b) // 2) & 255
            elif f == 4:
                p = a + b - c; pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        rows.append(line); prev = line
    return rows, bpp


def elev(lat, lon, z=12):
    n = 2 ** z
    x = (lon + 180) / 360 * n
    y = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
    tx, ty = int(x), int(y)
    if (tx, ty) not in _tiles:
        _tiles[(tx, ty)] = png_rgb(get(f"https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{tx}/{ty}.png"))
    rows, bpp = _tiles[(tx, ty)]
    px, py = min(255, int((x - tx) * 256)), min(255, int((y - ty) * 256))
    r, g, b = rows[py][px * bpp:px * bpp + 3]
    return round(r * 256 + g + b / 256 - 32768)


def main():
    land, lver = landings()
    air, aver = airspace()
    if len([x for x in land if x["k"] == "lz"]) < 40 or len(air) < 50:
        raise SystemExit(f"too little data: {len(land)} landings, {len(air)} airspaces; keeping the old files")
    for x in land:
        if x["k"] in ("lz", "elz"):
            la = sum(p[0] for p in x["p"]) / len(x["p"]); lo = sum(p[1] for p in x["p"]) / len(x["p"])
            x["c"] = [round(la, 5), round(lo, 5)]
            x["e"] = elev(la, lo)
    src = "Australian National Site Guide (siteguide.org.au)"
    files = {"landings.json": {"src": src, "ver": lver, "items": land},
             "airspace.json": {"src": src, "ver": aver, "items": air}}
    for name, obj in files.items():
        path = os.path.join(OUT, name)
        new = json.dumps(obj, separators=(",", ":"), ensure_ascii=False)
        old = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
        if new != old:
            open(path, "w", encoding="utf-8").write(new)
            print("wrote", name, len(new) // 1024, "KB")
        else:
            print("unchanged", name)
    print(len(land), "landing/hazard items,", len(air), "airspaces")


if __name__ == "__main__":
    main()

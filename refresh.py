#!/usr/bin/env python3
"""Sky Window regional data refresh.

Reads sites.json (sites with launch arcs and wind ranges) and stations.json
(BOM automatic weather stations near the sites), pulls 7-day hourly forecasts
from four models via Open-Meteo (ECMWF, GFS, ICON, UK Met Office), tides from
Open-Meteo Marine and the latest BOM observations, and writes one file per
region: forecast-<region>.json, plus the region lists: regions.json (eastern states)
and regions-west.json (South and Western Australia). They are separate files because
phone app 1.0.8 and older reads regions.json and only knows the eastern time zones.

Run: python3 refresh.py [out_dir]     Stdlib only.
Needs network access to api.open-meteo.com, marine-api.open-meteo.com and
www.bom.gov.au.
"""
import hashlib
import json, math, os, re, sys, time, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

TZ = "Australia/Brisbane"          # default; each region uses its own local time (REGION_TZ)
AEST = timezone(timedelta(hours=10))
DAY_START, DAY_END, DAYS = 6, 19, 7
UA = {"User-Agent": "SkyWindow/1.0 (paragliding planning dashboard)"}
MODELS = [("ecmwf_ifs", "ec", "ECMWF IFS 9 km"), ("gfs_global", "gfs", "NOAA GFS"),
          ("icon_global", "icon", "DWD ICON"), ("ukmo_global_deterministic_10km", "uk", "UK Met Office 10 km")]
VARS = ["wind_speed_10m", "wind_direction_10m", "wind_gusts_10m", "wind_speed_100m", "wind_direction_100m",
        "temperature_2m", "dew_point_2m", "cloud_cover_low", "cloud_cover", "precipitation",
        "precipitation_probability", "cape", "boundary_layer_height", "shortwave_radiation",
        "wind_speed_850hPa", "wind_direction_850hPa", "temperature_850hPa", "temperature_700hPa",
        "geopotential_height_850hPa", "geopotential_height_700hPa"]
SHORT = dict(wind_speed_10m="ws", wind_direction_10m="wd", wind_gusts_10m="wg", wind_speed_100m="ws100",
             wind_direction_100m="wd100", temperature_2m="t", dew_point_2m="td", cloud_cover_low="lcc",
             cloud_cover="cc", precipitation="pr", precipitation_probability="pp", cape="cape",
             boundary_layer_height="blh", shortwave_radiation="sw", wind_speed_850hPa="w850",
             wind_direction_850hPa="d850", temperature_850hPa="t850", temperature_700hPa="t700",
             geopotential_height_850hPa="z850", geopotential_height_700hPa="z700")
DIRSPEED = {"wd": "wind_speed_10m", "wd100": "wind_speed_100m", "d850": "wind_speed_850hPa"}
MVARS = ("ws", "wd", "wg", "ws100", "wd100", "pr")   # per-model values the page uses
DROP = {"cc"}                                      # fetched but not shown
INT0 = {"cape", "blh", "sw", "z850", "z700", "lcc", "cc", "pp"}
REGIONS = [("seq", "South-East Queensland"), ("nq", "North Queensland"), ("nnsw", "Northern NSW"),
           ("syd", "Sydney & central NSW"), ("snsw", "Southern NSW & ACT"),
           ("vicc", "Victoria coast"), ("vici", "Victoria inland")]
WEST = [("sa", "South Australia"), ("per", "Perth region"), ("whb", "Wheatbelt & Goldfields"),
        ("sww", "WA South West"), ("swc", "WA South Coast"), ("mwa", "WA Mid West"), ("nwa", "WA North")]
CHUNK = 20
REGION_TZ = dict(seq="Australia/Brisbane", nq="Australia/Brisbane", nnsw="Australia/Sydney", syd="Australia/Sydney",
                 snsw="Australia/Sydney", vicc="Australia/Melbourne", vici="Australia/Melbourne",
                 sa="Australia/Adelaide", **{k: "Australia/Perth" for k in ("per", "whb", "sww", "swc", "mwa", "nwa")})


def get_json(url, tries=5):
    """Fetch JSON, backing off on errors; Open-Meteo answers 429 when called too fast, so wait it out."""
    err = None
    for i in range(tries):
        try:
            if "open-meteo.com" in url:
                time.sleep(4.5)  # a full request counts as ~40 calls: stay under Open-Meteo's free 600 a minute
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            err = e
            if i < tries - 1:
                time.sleep(65 if "429" in str(e) else 3 + 4 * i)
    raise RuntimeError(f"fetch failed: {url[:100]}… {err}")


def r1(x, nd=1):
    return None if x is None else round(x, nd)


def vec_mean(dirs, speeds):
    u = v = 0.0
    n = 0
    for d, s in zip(dirs, speeds):
        if d is None:
            continue
        w = s if s else 1.0
        u += w * math.sin(math.radians(d))
        v += w * math.cos(math.radians(d))
        n += 1
    return None if not n else round((math.degrees(math.atan2(u, v)) + 360) % 360)


def half_hour(tz):
    """True for a time zone that is half an hour off the whole hours (Adelaide)."""
    return datetime.now(ZoneInfo(tz)).utcoffset().total_seconds() % 3600 == 1800


def on_the_hour(hourly):
    """Open-Meteo's hours are whole UTC hours, so for Adelaide its "12:00" row really is 12:30 local time.
    Average each row with the one before, so that every value belongs to the hour on its label."""
    out = dict(hourly)
    for v in VARS:
        x = hourly.get(v)
        if not x:
            continue
        sp = hourly.get(v.replace("direction", "speed")) if "direction" in v else None
        new = [x[0]]
        for i in range(1, len(x)):
            a, b = x[i - 1], x[i]
            if a is None or b is None:
                new.append(b if a is None else a)
            elif sp:
                new.append(vec_mean([a, b], sp[i - 1:i + 1]))
            else:
                new.append((a + b) / 2)
        out[v] = new
    return out


def fetch_models(sites, tz=TZ):
    out = {}
    for mid, key, _ in MODELS:
        rows = []
        try:
            for k in range(0, len(sites), CHUNK):
                part = sites[k:k + CHUNK]
                q = urllib.parse.urlencode(dict(latitude=",".join(str(s["lat"]) for s in part),
                                                longitude=",".join(str(s["lon"]) for s in part),
                                                hourly=",".join(VARS), models=mid, timezone=tz,
                                                forecast_days=DAYS, wind_speed_unit="kmh"))
                d = get_json("https://api.open-meteo.com/v1/forecast?" + q)
                rows += d if isinstance(d, list) else [d]
            if half_hour(tz):
                for r in rows:
                    r["hourly"] = on_the_hour(r["hourly"])
            out[key] = rows
        except Exception as e:  # noqa: BLE001
            print("model failed", key, e, file=sys.stderr)
    return out


def sea_point(s):
    """A point about 3 km out to sea: east of the launch in the eastern states, the way the launch faces elsewhere."""
    if s["region"] not in {n for _, n in WEST} or not s["dirs"]:
        return s["lat"], round(s["lon"] + 0.03, 4)
    a, b = s["dirs"][0][:2]
    m = math.radians(a + (b - a) % 360 / 2)
    return round(s["lat"] + 0.03 * math.cos(m), 4), round(s["lon"] + 0.03 * math.sin(m) / math.cos(math.radians(s["lat"])), 4)


def turning_points(ext):
    """Highs and lows must take turns: where the sea level only pauses on its way, keep the higher high or the lower low."""
    out = []
    for e in ext:
        if out and out[-1][1] == e[1]:
            if (e[2] > out[-1][2]) == (e[1] == "H") and e[2] != out[-1][2]:
                out[-1] = e
        else:
            out.append(e)
    return out


def fetch_tides(sites, tz=TZ):
    pts = [s for s in sites if s.get("mode") == "ridge"]
    res = {}
    for k in range(0, len(pts), CHUNK):
        part = pts[k:k + CHUNK]
        q = urllib.parse.urlencode(dict(latitude=",".join(str(sea_point(s)[0]) for s in part),
                                        longitude=",".join(str(sea_point(s)[1]) for s in part),
                                        hourly="sea_level_height_msl", timezone=tz, forecast_days=DAYS))
        try:
            d = get_json("https://marine-api.open-meteo.com/v1/marine?" + q)
            d = d if isinstance(d, list) else [d]
        except Exception as e:  # noqa: BLE001
            print("tides failed", e, file=sys.stderr)
            continue
        for s, x in zip(part, d):
            t, h = x["hourly"]["time"], x["hourly"]["sea_level_height_msl"]
            if half_hour(tz):  # the "12:00" row is the level at 12:30 (see on_the_hour)
                t = [(datetime.fromisoformat(v) + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M") for v in t]
            if not any(v is not None for v in h):
                continue
            ext = []
            for i in range(1, len(h) - 1):
                if None in (h[i - 1], h[i], h[i + 1]):
                    continue
                if h[i] >= h[i - 1] and h[i] > h[i + 1]:
                    ext.append([t[i], "H", round(h[i], 2)])
                elif h[i] <= h[i - 1] and h[i] < h[i + 1]:
                    ext.append([t[i], "L", round(h[i], 2)])
            res[s["id"]] = dict(ext=turning_points(ext))
    return res


def fetch_obs(stations):
    def one(s):
        try:
            pr = s.get("prod", "60801")
            d = get_json(f"https://www.bom.gov.au/fwo/ID{s['st']}{pr}/ID{s['st']}{pr}.{s['wmo']}.json", tries=2)
            data = d["observations"]["data"][:8]
            return s["id"], [dict(t=o.get("local_date_time_full"), dir=o.get("wind_dir"), ws=o.get("wind_spd_kmh"),
                                  wg=o.get("gust_kmh"), temp=o.get("air_temp"), rh=o.get("rel_hum")) for o in data]
        except Exception:  # noqa: BLE001
            return s["id"], s.get("obs", [])
    with ThreadPoolExecutor(4) as ex:
        return dict(ex.map(one, stations))


def build_region(sites, stations, obs, tz=TZ):
    models = fetch_models(sites, tz)
    tides = fetch_tides(sites, tz)
    keys = [k for _, k, _ in MODELS if k in models]
    out_sites = []
    for idx, s in enumerate(sites):
        per = {k: models[k][idx] for k in keys}
        ref = per[keys[0]]
        times = ref["hourly"]["time"]
        t_out, cons, mod = [], {SHORT[v]: [] for v in VARS if SHORT[v] not in DROP}, {k: {m: [] for m in MVARS} for k in keys}
        for i, t in enumerate(times):
            if not DAY_START <= int(t[11:13]) < DAY_END:
                continue
            t_out.append(t)
            for v in VARS:
                sk = SHORT[v]
                if sk in DROP:
                    continue
                vals = [(k, per[k]["hourly"].get(v, [None] * len(times))[i]) for k in keys]
                good = [(k, x) for k, x in vals if x is not None]
                if sk in DIRSPEED:
                    sp = {k: per[k]["hourly"].get(DIRSPEED[sk], [None] * len(times))[i] for k in keys}
                    cons[sk].append(vec_mean([x for _, x in good], [sp[k] for k, _ in good]))
                else:
                    cons[sk].append(r1(sum(x for _, x in good) / len(good), 0 if sk in INT0 else 1) if good else None)
                if sk in MVARS:
                    for k, x in vals:
                        mod[k][sk].append(None if x is None else (round(x) if sk in ("wd", "wd100", "blh", "cape", "lcc") else r1(x)))
        near = nearest_station(s, stations, tz)
        o = {k: s.get(k) for k in ("id", "name", "sub", "region", "lat", "lon", "height", "mode", "dirs", "wind",
                                    "rating", "club", "url", "cta", "note", "holfuy", "tide_note", "cond", "tow", "bar", "warn")}
        o.update(elev=ref.get("elevation"), c=cons, m=mod, tide=tides.get(s["id"]),
                 bom=dict(id=near["id"] if near else None, name=near["name"] if near else "–",
                          km=near["km"] if near else None))  # its readings are in the region's station list
        out_sites.append(o)
    return dict(models=[dict(key=k, id=m, label=l, ok=k in models) for m, k, l in MODELS], sites=out_sites, t=t_out, tz=tz)


INTS = ("ws", "wg", "ws100", "w850")  # wind speeds: whole km/h is finer than the knots shown


def slim(data):
    for site in data["sites"]:
        for block in [site["c"], *site["m"].values()]:
            for k in INTS:
                if k in block:
                    block[k] = [None if v is None else round(v) for v in block[k]]
    return data


def dist(a, b):
    p = math.pi / 180
    return 2 * 6371 * math.asin(math.sqrt(math.sin((b[0] - a[0]) * p / 2) ** 2 + math.cos(a[0] * p) * math.cos(b[0] * p) * math.sin((b[1] - a[1]) * p / 2) ** 2))


def reporting_wind(st, tz, hours=6):
    """True when the station's latest reading is under `hours` old and its recent readings include wind.
    Some BOM stations only read at 9 am / 3 pm, have no wind sensor, or have a broken one."""
    o = st.get("obs") or []
    if not o or not o[0].get("t") or not any(x.get("ws") is not None for x in o):
        return False
    try:
        t = datetime.strptime(o[0]["t"], "%Y%m%d%H%M%S").replace(tzinfo=ZoneInfo(tz))
    except ValueError:
        return False
    return datetime.now(timezone.utc) - t < timedelta(hours=hours)


def nearest_station(site, stations, tz=TZ):
    """Nearest station that is reporting wind now; the nearest of all if none is (e.g. BOM unreachable)."""
    pool = [st for st in stations if reporting_wind(st, tz)] or stations
    best = None
    for st in pool:
        d = dist((site["lat"], site["lon"]), (st["lat"], st["lon"]))
        if best is None or d < best["km"]:
            best = dict(id=st["id"], name=st["name"], km=round(d))
    return best


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    out_dir = sys.argv[1] if len(sys.argv) > 1 else here
    only = sys.argv[2].split(",") if len(sys.argv) > 2 else None
    if os.path.exists(os.path.join(here, "sites.json")):
        sites = json.load(open(os.path.join(here, "sites.json")))
        stations = json.load(open(os.path.join(here, "stations.json")))
    else:  # self-contained copy (refresh-py.txt): site and station lists are embedded below
        kit = json.loads(KIT)
        got = hashlib.sha256(json.dumps(kit, separators=(",", ":"), ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        if got != KIT_SHA256:
            sys.exit(f"embedded site/station list is damaged (sha256 {got}, expected {KIT_SHA256}); copy refresh-py.txt again exactly")
        sites, stations = kit["sites"], kit["stations"]
    obs = fetch_obs(stations)
    gen = datetime.now(AEST).isoformat(timespec="seconds")
    listing = {}
    for slug, name in REGIONS + WEST:
        rs = [s for s in sites if s["region"] == name]
        rst = [dict(id=s["id"], name=s["name"], lat=s["lat"], lon=s["lon"], wmo=s["wmo"], st=s["st"], prod=s.get("prod", "60801"), obs=obs.get(s["id"], [])[:6])
               for s in stations if name in s["regions"]]
        listing[slug] = dict(slug=slug, name=name, sites=len(rs), stations=len(rst))
        if only and slug not in only:
            continue
        data = build_region(rs, rst, obs, REGION_TZ[slug])
        data.update(generated=gen, region=name, slug=slug, stations=rst)
        slim(data)
        path = os.path.join(out_dir, f"forecast-{slug}.json")
        with open(path, "w") as f:
            json.dump(data, f, separators=(",", ":"))
        print(f"{slug}: {len(rs)} sites, {len(rst)} stations, models {[m['key'] for m in data['models'] if m['ok']]}, {os.path.getsize(path)//1024} KB", file=sys.stderr)
    for fname, regs in (("regions.json", REGIONS), ("regions-west.json", WEST)):
        with open(os.path.join(out_dir, fname), "w") as f:
            json.dump(dict(generated=gen, regions=[listing[slug] for slug, _ in regs]), f)





# Embedded site and station lists (SAFA National Site Guide, BOM). One entry per line.
KIT_SHA256 = "ed23f4cdf3c90d2656ae3a3e153b00e915530feb75848968148b54d572f7ebe6"
KIT = r'''{"sites":[
{"id":"honeysuckle","name":"Honeysuckle","sub":"Australian Capital Territory - Canberra and NSW surrounds","region":"Southern NSW & ACT","lat":-35.13037,"lon":148.31832,"height":685,"mode":"both","dirs":[[202.5,270.0,"SSW–W"]],"wind":[10,14,24,28],"rating":"HG4 and PG3","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Honeysuckle","cond":"W-SSW, Thermic","type":"Inland","tow":false},
{"id":"lake-george-collector","name":"Lake George (Collector)","sub":"Australian Capital Territory - Canberra and NSW surrounds","region":"Southern NSW & ACT","lat":-34.96992,"lon":149.37478,"height":910,"mode":"both","dirs":[[67.5,112.5,"ENE–ESE"]],"wind":[10,14,24,28],"rating":"PG2 / HG Supervised","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Lake%20George%20(Collector)","cond":"E","type":"Inland Ridge","tow":false},
{"id":"lake-george-south-launch","name":"Lake George (South Launch)","sub":"Australian Capital Territory - Canberra and NSW surrounds","region":"Southern NSW & ACT","lat":-35.1036,"lon":149.3752,"height":730,"mode":"both","dirs":[[67.5,112.5,"ENE–ESE"]],"wind":[10,14,24,28],"rating":"PG2 / HG Supervised","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Lake%20George%20(South%20Launch)","cond":"E","type":"Inland Ridge","tow":false},
{"id":"lanyon","name":"Lanyon","sub":"Australian Capital Territory - Canberra and NSW surrounds","region":"Southern NSW & ACT","lat":-35.48388,"lon":149.10754,"height":900,"mode":"both","dirs":[[247.5,292.5,"WSW–WNW"]],"wind":[10,14,24,28],"rating":"PG2 / HG Supervised","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Lanyon","cond":"W","type":"Inland Hill","tow":false},
{"id":"one-tree-hill-gungahlin","name":"One Tree Hill, Gungahlin","sub":"Australian Capital Territory - Canberra and NSW surrounds","region":"Southern NSW & ACT","lat":-35.14214,"lon":149.09166,"height":876,"mode":"both","dirs":[[45.0,90.0,"NE–E"]],"wind":[10,14,24,28],"rating":"PG4 (provisional)","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/One%20Tree%20Hill,%20Gungahlin","cond":"NE-E","type":"Inland Hill","tow":false},
{"id":"spring-hill","name":"Spring Hill","sub":"Australian Capital Territory - Canberra and NSW surrounds","region":"Southern NSW & ACT","lat":-35.09479,"lon":149.08336,"height":870,"mode":"both","dirs":[[225.0,315.0,"SW–NW"]],"wind":[10,14,24,28],"rating":"PG4 / HG Intermediate","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Spring%20Hill","cond":"SW-NW","type":"Inland Hill","tow":false},
{"id":"mount-ovens","name":"Mount Ovens","sub":"Blue Mountains","region":"Sydney & central NSW","lat":-33.41652,"lon":149.77762,"height":450,"mode":"both","dirs":[[247.5,292.5,"WSW–WNW"]],"wind":[10,14,15,19],"rating":"HG Restricted: Conditions: 5 - 10 knots with SO supervision ","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Mount%20Ovens","cond":"West; HG < 15 knots, PG < 10 knots","type":"Inland ridge and thermic","tow":false},
{"id":"mount-rankin","name":"Mount Rankin","sub":"Blue Mountains","region":"Sydney & central NSW","lat":-33.32232,"lon":149.50957,"height":null,"mode":"both","dirs":[[90.0,135.0,"E–SE"]],"wind":[10,14,24,28],"rating":"HG Restricted: Conditions: 5 - 10 knots with strict SO super","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Mount%20Rankin","cond":"ESE, Strength: HG < 15 knots, PG < 15 knots","type":"","tow":false},
{"id":"mt-blackheath","name":"Mt Blackheath","sub":"Blue Mountains","region":"Sydney & central NSW","lat":-33.64373,"lon":150.24487,"height":1040,"mode":"both","dirs":[[247.5,292.5,"WSW–WNW"]],"wind":[10,14,24,28],"rating":"Main launch: HG Restricted: Conditions: 5 - 10 knots with SO","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Mt%20Blackheath","cond":"Main launch: WSW - WNW, HG < 15 knots, PG < 15 knots.","type":"Inland Mountain","tow":false},
{"id":"sofala","name":"Sofala","sub":"Blue Mountains","region":"Sydney & central NSW","lat":-33.1,"lon":149.8,"height":null,"mode":"both","dirs":[[157.5,202.5,"SSE–SSW"]],"wind":[10,14,24,28],"rating":"HG Restricted: Conditions: < 10 knots with SO supervision. H","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Sofala","cond":"South, HG & PG < 15 knots","type":"","tow":false},
{"id":"crackneck-lookout","name":"Crackneck Lookout","sub":"Central Coast","region":"Sydney & central NSW","lat":-33.3944,"lon":151.483,"height":105,"mode":"ridge","dirs":[[90.0,135.0,"E–SE"]],"wind":[14,17,28,32],"rating":"PG4 / HG Intermediate","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Crackneck%20Lookout","cond":"E-SE","type":"Coastal","tow":false},
{"id":"broadwater-national-park","name":"Broadwater National Park","sub":"Far North Coast","region":"Northern NSW","lat":-29.03389,"lon":153.45477,"height":10,"mode":"ridge","dirs":[[90.0,135.0,"E–SE"]],"wind":[30,32,41,43],"rating":"PG4 / HG4","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Broadwater%20National%20Park","cond":"-ESE 12-16 knots (PG) 16-23 knots (HG)","type":"Coastal Dunes","tow":false},
{"id":"montes","name":"Montes","sub":"Far North Coast","region":"Northern NSW","lat":-28.59113,"lon":153.46441,"height":250,"mode":"both","dirs":[[67.5,135.0,"ENE–SE"],[67.5,112.5,"ENE–ESE"]],"wind":[9,13,25,28],"rating":"PG4 / HG4","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Montes","cond":"PG SE to ENE 5-15kt / HG: ESE through to ENE 4-20kt.","type":"Inland Ridge","tow":false},
{"id":"possums","name":"Possums","sub":"Far North Coast","region":"Northern NSW","lat":-28.6296,"lon":153.50683,"height":160,"mode":"ridge","dirs":[[22.5,90.0,"NNE–E"]],"wind":[14,17,28,32],"rating":"PG4 - PG Only","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Possums","cond":"NNE-E.","type":"Inland Ridge - Thermic Flying and Coastal Winds.","tow":false},
{"id":"glennies-ridge-lake-st-clair-little-euro","name":"Glennies Ridge - Lake St Clair (Little Europe)","sub":"Hunter Valley","region":"Sydney & central NSW","lat":-32.3544,"lon":151.312,"height":596,"mode":"both","dirs":[[225.0,315.0,"SW–NW"]],"wind":[10,14,24,28],"rating":"PG3 / HG Intermediate","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Glennies%20Ridge%20-%20Lake%20St%20Clair%20(Little%20Europe)","cond":"SW-NW","type":"Inland ridge","tow":false},
{"id":"hunter-lookout","name":"Hunter Lookout","sub":"Hunter Valley","region":"Sydney & central NSW","lat":-32.96111,"lon":151.41417,"height":450,"mode":"both","dirs":[[289,349,"WNW–N"]],"wind":[10,14,24,28],"rating":"PG 5 • HG Intermediate","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Hunter%20Lookout","cond":"Launch faces NW at 319°, 8kn ideal","type":"","tow":false},
{"id":"nne-heaton-lookout","name":"NNE Heaton Lookout","sub":"Hunter Valley","region":"Sydney & central NSW","lat":-32.95299,"lon":151.45953,"height":null,"mode":"both","dirs":[[13,73,"NNE–ENE"]],"wind":[10,14,24,28],"rating":"PG 5 rating (This will change as new landing areas are organ","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/NNE%20Heaton%20Lookout","cond":"NNE at 43° • 4-5 knots ideal","type":"Hill launch, Inland Site","tow":false},
{"id":"se-heaton-lookout","name":"SE Heaton Lookout","sub":"Hunter Valley","region":"Sydney & central NSW","lat":-32.96772,"lon":151.46913,"height":407,"mode":"both","dirs":[[120,180,"ESE–S"]],"wind":[10,14,24,28],"rating":"PG 5 rating • (There is no view of landing area) • HG Interm","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/SE%20Heaton%20Lookout","cond":"SE at 150° • Can take SSE • 4-6 knots is ideal","type":"Hill launch, Inland Site","tow":false},
{"id":"west-heaton-lookout","name":"West Heaton Lookout","sub":"Hunter Valley","region":"Sydney & central NSW","lat":-32.95357,"lon":151.45706,"height":430,"mode":"both","dirs":[[240,300,"WSW–WNW"]],"wind":[10,14,24,28],"rating":"PG5, HG Int. As there is no views of Landing area. Rating wi","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/West%20Heaton%20Lookout","cond":"W at 270° • Ideal is W but can take NW • 4-7 knots","type":"Hill launch, Inland Site","tow":false},
{"id":"bartletts-reserve-ne-bonnys","name":"Bartletts Reserve - NE Bonnys","sub":"Mid North Coast","region":"Northern NSW","lat":-31.5948,"lon":152.8423,"height":18,"mode":"ridge","dirs":[],"wind":[14,17,28,32],"rating":"PG4 / HG Advanced","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Bartletts%20Reserve%20-%20NE%20Bonnys","cond":"","type":"Small Coastal Ridge","tow":false},
{"id":"crescent-head","name":"Crescent Head","sub":"Mid North Coast","region":"Northern NSW","lat":-31.1931,"lon":152.97858,"height":null,"mode":"ridge","dirs":[[90.0,180.0,"E–S"]],"wind":[14,17,28,32],"rating":"See site guide","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Crescent%20Head","cond":"E-S","type":"Coastal","tow":false},
{"id":"grants-headland-se-bonnys","name":"Grants Headland - SE Bonnys","sub":"Mid North Coast","region":"Northern NSW","lat":-31.6077,"lon":152.8394,"height":35,"mode":"ridge","dirs":[[90.0,135.0,"E–SE"]],"wind":[14,17,28,32],"rating":"PG3 / HG Supervised","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Grants%20Headland%20-%20SE%20Bonnys","cond":"E-SE","type":"Coastal Dune","tow":false},
{"id":"harrys-lookout","name":"Harrys Lookout","sub":"Mid North Coast","region":"Northern NSW","lat":-31.456,"lon":152.931,"height":35,"mode":"ridge","dirs":[[67.5,112.5,"ENE–ESE"]],"wind":[14,17,28,32],"rating":"PG3 / HG Supervised","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Harrys%20Lookout","cond":"ENE-ESE","type":"Coastal Ridge","tow":false},
{"id":"indian-head","name":"Indian Head","sub":"Mid North Coast","region":"Northern NSW","lat":-31.7316,"lon":152.7978,"height":35,"mode":"ridge","dirs":[[112.5,157.5,"ESE–SSE"]],"wind":[14,17,28,32],"rating":"See site guide","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Indian%20Head","cond":"SSE-ESE","type":"Coastal Ridge","tow":false},
{"id":"middle-brother","name":"Middle brother","sub":"Mid North Coast","region":"Northern NSW","lat":-31.70462,"lon":152.67544,"height":548,"mode":"both","dirs":[[202.5,247.5,"SSW–WSW"],[112.5,157.5,"ESE–SSE"]],"wind":[10,14,24,28],"rating":"PG4, HG intermediate","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Middle%20brother","cond":"SW, SE","type":"","tow":false},
{"id":"nellies","name":"Nellies","sub":"Mid North Coast","region":"Northern NSW","lat":-31.7108,"lon":152.5067,"height":515,"mode":"both","dirs":[[225.0,292.5,"SW–WNW"]],"wind":[10,14,24,28],"rating":"See site guide","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Nellies","cond":"WNW-SW","type":"","tow":false},
{"id":"north-brother-lookout","name":"North Brother Lookout","sub":"Mid North Coast","region":"Northern NSW","lat":-31.6572,"lon":152.7779,"height":465,"mode":"ridge","dirs":[[22.5,90.0,"NNE–E"]],"wind":[14,17,28,32],"rating":"PG4, under PG4 please contact local CFI / HG Supervised","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/North%20Brother%20Lookout","cond":"NNE-E","type":"Mountain near coast","tow":false},
{"id":"rocky-beach","name":"Rocky Beach","sub":"Mid North Coast","region":"Northern NSW","lat":-31.43933,"lon":152.92494,"height":null,"mode":"ridge","dirs":[[67.5,112.5,"ENE–ESE"]],"wind":[14,17,28,32],"rating":"PG4. Not suitable for HG.","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Rocky%20Beach","cond":"ENE-ESE","type":"Small Coastal Ridge","tow":false},
{"id":"catherine-hill-bay-catho-s","name":"Catherine Hill Bay (Catho's)","sub":"Newcastle","region":"Sydney & central NSW","lat":-33.15134,"lon":151.62991,"height":37,"mode":"ridge","dirs":[[67.5,112.5,"ENE–ESE"]],"wind":[14,17,28,32],"rating":"PG2 / HG Intermediate. Great beginner site.","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Catherine%20Hill%20Bay%20(Catho%27s)","cond":"ESE to ENE, soarable over 10 knots","type":"Coastal","tow":false},
{"id":"merewether-hickson-street-lookout","name":"Merewether - Hickson Street Lookout","sub":"Newcastle","region":"Sydney & central NSW","lat":-32.95328,"lon":151.74642,"height":null,"mode":"ridge","dirs":[[145,205,"SE–SSW"],[105,165,"ESE–SSE"]],"wind":[14,17,28,32],"rating":"South facing PG2 • East face PG3 with supervision • PG5 rati","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/%20Merewether%20-%20Hickson%20Street%20Lookout","cond":"S - SSE (175° – 135° True), soarable over 10 knots","type":"Coastal ridge","tow":false},
{"id":"moonee-moonee","name":"Moonee Moonee","sub":"Newcastle","region":"Sydney & central NSW","lat":-33.17155,"lon":151.62991,"height":52,"mode":"ridge","dirs":[[67.5,90.0,"ENE–E"],[45.0,90.0,"NE–E"]],"wind":[14,17,28,32],"rating":"PG3 / HG Intermediate","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Moonee%20Moonee","cond":"E to ENE (Ideally ENE 10 knots) • Soarable over 10 knots","type":"Coastal Ridge","tow":false},
{"id":"strzelecki-lookout","name":"Strzelecki lookout","sub":"Newcastle","region":"Sydney & central NSW","lat":-32.9368,"lon":151.777,"height":75,"mode":"ridge","dirs":[[112.5,180.0,"ESE–S"]],"wind":[14,17,28,32],"rating":"HG Intermediate, PG3","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Strzelecki%20lookout","cond":"S- ESE","type":"Coastal cliff","tow":false},
{"id":"manilla-mt-borah","name":"Manilla - Mt Borah","sub":"New England","region":"Northern NSW","lat":-30.67635,"lon":150.6121,"height":880,"mode":"both","dirs":[],"wind":[10,14,24,28],"rating":"PG2, HG Intermediate","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Manilla%20-%20Mt%20Borah","cond":"All","type":"Inland Hill","tow":false},
{"id":"bungan","name":"Bungan","sub":"Northern Beaches","region":"Sydney & central NSW","lat":-33.67137,"lon":151.31837,"height":30,"mode":"ridge","dirs":[[45.0,90.0,"NE–E"]],"wind":[14,17,28,32],"rating":"Strictly PG5 (not recommended for HG)","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Bungan","cond":"Best in ENE as it allows flights along ridge above beach without turbulence from Bungan Headland.","type":"Coastal Cliff with grass slope above. Grass area slopes away","tow":false},
{"id":"cooks-terrace","name":"Cooks Terrace","sub":"Northern Beaches","region":"Sydney & central NSW","lat":-33.68745,"lon":151.30904,"height":25,"mode":"ridge","dirs":[[45.0,90.0,"NE–E"],[67.5,112.5,"ENE–ESE"],[22.5,67.5,"NNE–ENE"]],"wind":[14,17,28,32],"rating":"PG4 with the following exceptions: * PG3 but only after appr","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Cooks%20Terrace","cond":"HG: NE-E, PG: East. Site will accommodate ENE to ESE for PG2. PG4 rated pilots may fly NE ridge in NE wind direction.","type":"Coastal Cliff","tow":false},
{"id":"long-reef-ne","name":"Long Reef NE","sub":"Northern Beaches","region":"Sydney & central NSW","lat":-33.74134,"lon":151.31485,"height":30,"mode":"ridge","dirs":[[22.5,67.5,"NNE–ENE"]],"wind":[14,17,28,32],"rating":"PG2 (as per SAFA requirements) / HG Supervised","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Long%20Reef%20NE","cond":"North East","type":"Moderately steep coastal hill.","tow":false},
{"id":"long-reef-se","name":"Long Reef SE","sub":"Northern Beaches","region":"Sydney & central NSW","lat":-33.74232,"lon":151.31297,"height":30,"mode":"ridge","dirs":[[135.0,180.0,"SE–S"]],"wind":[14,17,28,32],"rating":"PG2/3 under the supervision of an SPHGC Safety Officer or SP","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Long%20Reef%20SE","cond":"South to South East","type":"Steep coastal hill, covered in grass, scrub and shale.","tow":false},
{"id":"mona-vale","name":"Mona Vale","sub":"Northern Beaches","region":"Sydney & central NSW","lat":-33.67176,"lon":151.31783,"height":20,"mode":"ridge","dirs":[[135.0,180.0,"SE–S"],[157.5,180.0,"SSE–S"],[180.0,225.0,"S–SW"]],"wind":[14,17,28,32],"rating":"PG4 (not recommended for HG)","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Mona%20Vale","cond":"South to South East. Flight characteristics change with slight wind direction variation. Best in S-SSE. Do not launch in SSW due to rotor from upwind headlands ","type":"Coastal Cliff with grass slope above. Narrow chute launch be","tow":false},
{"id":"newport","name":"Newport","sub":"Northern Beaches","region":"Sydney & central NSW","lat":-33.649,"lon":151.3248,"height":25,"mode":"ridge","dirs":[[135.0,180.0,"SE–S"]],"wind":[14,17,28,32],"rating":"PG4 in front of the road. Otherwise PG5. HG Intermediate.","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Newport","cond":"South to South East","type":"Small coastal cliff plus high coastal hill.","tow":false},
{"id":"turimetta","name":"Turimetta","sub":"Northern Beaches","region":"Sydney & central NSW","lat":-33.6965,"lon":151.3102,"height":20,"mode":"ridge","dirs":[[112.5,157.5,"ESE–SSE"],[90.0,135.0,"E–SE"]],"wind":[14,17,28,32],"rating":"PG4 / HG Intermediate","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Turimetta","cond":"South East but will tolerate ESE","type":"Mixture of coastal cliffs and steeply sloping faces with man","tow":false},
{"id":"warriewood","name":"Warriewood","sub":"Northern Beaches","region":"Sydney & central NSW","lat":-33.69355,"lon":151.3105,"height":40,"mode":"ridge","dirs":[[22.5,67.5,"NNE–ENE"]],"wind":[14,17,28,32],"rating":"PG4 / HG Intermediate","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Warriewood","cond":"North East. Does not tolerate too much deviation from straight on at launch before flying characteristics change.","type":"Coastal Cliff","tow":false},
{"id":"conargo-deniliquin","name":"Conargo (Deniliquin)","sub":"Riverina","region":"Southern NSW & ACT","lat":-35.31115,"lon":145.01105,"height":null,"mode":"thermal","dirs":[],"wind":[0,4,18,24],"rating":"See site guide","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Conargo%20(Deniliquin)","cond":"","type":"Tow paddocks","tow":true},
{"id":"cambewarra","name":"Cambewarra","sub":"South Coast","region":"Southern NSW & ACT","lat":-34.80042,"lon":150.57732,"height":680,"mode":"both","dirs":[[90.0,180.0,"E–S"]],"wind":[10,14,24,28],"rating":"HG Intermediate with inland experience / PG5","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Cambewarra","cond":"E-S","type":"Ridge soarable, thermals","tow":false},
{"id":"hill-60","name":"Hill 60","sub":"South Coast","region":"Southern NSW & ACT","lat":-34.4915,"lon":150.9173,"height":60,"mode":"ridge","dirs":[[22.5,67.5,"NNE–ENE"]],"wind":[14,17,28,32],"rating":"PG2 / HG Supervised","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Hill%2060","cond":"NE","type":"Coastal","tow":false},
{"id":"stanwell-park-bald-hill","name":"Stanwell Park - Bald Hill","sub":"South Coast","region":"Southern NSW & ACT","lat":-34.22336,"lon":150.99783,"height":180,"mode":"ridge","dirs":[[90.0,180.0,"E–S"]],"wind":[14,17,28,32],"rating":"PG4 / HG Intermediate","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Stanwell%20Park%20-%20Bald%20Hill","cond":"S-E","type":"Coastal","tow":false},
{"id":"tongarra","name":"Tongarra","sub":"South Coast","region":"Southern NSW & ACT","lat":-34.60026,"lon":150.67937,"height":620,"mode":"ridge","dirs":[[22.5,67.5,"NNE–ENE"]],"wind":[14,17,28,32],"rating":"See site guide","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Tongarra","cond":"NE","type":"Escarpment behind coast","tow":false},
{"id":"mamacreek","name":"Ma Ma Creek","sub":"Lockyer Valley","region":"South-East Queensland","lat":-27.63696,"lon":152.14366,"height":null,"mode":"both","dirs":[[22.5,112.5,"NE–E"]],"wind":[10,14,22,26],"rating":"PG2","club":"Wicked Wings","url":"https://siteguide.org.au/Sites/Details/Ma%20Ma%20Creek","cta":null,"note":"Military airspace limits on weekdays; contact Wicked Wings first.","holfuy":null,"tide_note":null,"guide_name":"Ma Ma Creek","url_guide":"https://siteguide.org.au/Sites/Details/Ma%20Ma%20Creek"},
{"id":"wilsons","name":"Wilson's","sub":"Toowoomba Range","region":"South-East Queensland","lat":-27.69168,"lon":151.99881,"height":718,"mode":"thermal","dirs":[[22.5,67.5,"NE"]],"wind":[3,6,18,24],"rating":"PG4","club":"Wicked Wings","url":"https://siteguide.org.au/Sites/Details/Wilson's","cta":null,"note":null,"holfuy":null,"tide_note":null,"guide_name":"Wilson's","url_guide":"https://siteguide.org.au/Sites/Details/Wilson%27s"},
{"id":"eungella","name":"Eungella","sub":"North Queensland","region":"North Queensland","lat":-21.13116,"lon":148.49395,"height":660,"mode":"both","dirs":[[67.5,135.0,"ENE–SE"]],"wind":[10,14,24,28],"rating":"See site guide","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Eungella","cond":"ENE-SE","type":"Inland","tow":false},
{"id":"gillies-lookout","name":"Gillies Lookout","sub":"Cairns","region":"North Queensland","lat":-17.2,"lon":145.7,"height":750,"mode":"both","dirs":[[45.0,135.0,"NE–SE"]],"wind":[10,14,24,28],"rating":"HG Advanced / PG5","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Gillies%20Lookout","cond":"SE-NE","type":"Inland mountain range","tow":false},
{"id":"rex-lookout","name":"Rex Lookout","sub":"Cairns","region":"North Queensland","lat":-16.64646,"lon":145.56545,"height":55,"mode":"ridge","dirs":[[90.0,135.0,"E–SE"]],"wind":[14,17,28,32],"rating":"HG Supervised, PG4","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Rex%20Lookout","cond":"E-SE","type":"Coastal","tow":false},
{"id":"killarney","name":"Killarney","sub":"Four launches","region":"South-East Queensland","lat":-28.22152,"lon":152.35104,"height":null,"mode":"both","dirs":[[337.5,45,"N launch (NNW–NE)"],[67.5,112.5,"E launch"],[112.5,157.5,"SE launch (ESE–SSE)"],[247.5,292.5,"W launch (WSW–WNW)"]],"wind":[10,14,25,30],"rating":"N PG2 · SE PG3 · E/W PG4","club":"Check site guide","url":"https://siteguide.org.au/Sites/Details/Killarney%20-%20N%20Launch","cta":null,"note":null,"holfuy":null,"tide_note":null,"guide_name":"Killarney","url_guide":"https://siteguide.org.au/Sites/Details/Killarney"},
{"id":"beechmont","name":"Beechmont","sub":"Rosin's Lookout","region":"South-East Queensland","lat":-28.117819,"lon":153.201971,"height":530,"mode":"both","dirs":[[45,157.5,"NE–SSE"]],"wind":[10,14,24,28],"rating":"PG2","club":"Canungra Hang Gliding Club","url":"https://siteguide.org.au/Sites/Details/Beechmont%20-%20Rosin's%20Lookout","cta":null,"note":null,"holfuy":"1342","tide_note":null,"guide_name":"Beechmont - Rosin's Lookout","url_guide":"https://siteguide.org.au/Sites/Details/Beechmont%20-%20Rosin%27s%20Lookout"},
{"id":"hinchies","name":"Hinchcliffe's","sub":"Flattop","region":"South-East Queensland","lat":-28.07125,"lon":153.14554,"height":527,"mode":"thermal","dirs":[[90,180,"E–S"]],"wind":[3,6,18,24],"rating":"PG3","club":"Canungra Hang Gliding Club","url":"https://siteguide.org.au/Sites/Details/Hinchcliffe's%20(Hart's,%20Flattop)","cta":6500,"note":null,"holfuy":null,"tide_note":null,"guide_name":"Hinchcliffe's (Hart's, Flattop)","url_guide":"https://siteguide.org.au/Sites/Details/Hinchcliffe%27s%20(Hart%27s,%20Flattop)"},
{"id":"tamborine","name":"Mt Tamborine","sub":"Tambo launch","region":"South-East Queensland","lat":-27.95028,"lon":153.18104,"height":548,"mode":"thermal","dirs":[[225,315,"SW–NW"]],"wind":[3,6,18,24],"rating":"PG4","club":"Canungra Hang Gliding Club","url":"https://siteguide.org.au/Sites/Details/Mt.%20Tamborine","cta":7500,"note":null,"holfuy":"1312","tide_note":null,"guide_name":"Mt. Tamborine","url_guide":"https://siteguide.org.au/Sites/Details/Mt.%20Tamborine"},
{"id":"buchys","name":"Buchy's","sub":"Gerrards Lookout","region":"South-East Queensland","lat":-26.731103,"lon":152.901987,"height":375,"mode":"both","dirs":[[67.5,112.5,"ENE–ESE"]],"wind":[10,14,24,28],"rating":"PG2","club":"Sunshine Coast Free Flyers","url":"https://freeflyers.com.au/buchys/","cta":null,"note":null,"holfuy":"1622","tide_note":null,"guide_name":"Buchy's, at Gerrards Lookout","url_guide":"https://siteguide.org.au/Sites/Details/Buchy%27s,%20at%20Gerrards%20Lookout%20"},
{"id":"widgee","name":"Mt Widgee","sub":"West of Gympie","region":"South-East Queensland","lat":-26.2476,"lon":152.361,"height":620,"mode":"both","dirs":[[90,157.5,"E–SSE"]],"wind":[10,14,24,28],"rating":"PG2","club":"Sunshine Coast Free Flyers","url":"https://freeflyers.com.au/widgee/","cta":null,"note":"Bombout owner needs 24 hours notice.","holfuy":null,"tide_note":null,"guide_name":"Mt. Widgee","url_guide":"https://siteguide.org.au/Sites/Details/Mt.%20Widgee"},
{"id":"cartwright","name":"Point Cartwright","sub":"Buddina","region":"South-East Queensland","lat":-26.68041,"lon":153.13835,"height":22,"mode":"ridge","dirs":[[112.5,157.5,"SSE–ESE"]],"wind":[14,17,28,32],"rating":"PG2 (controlled airspace)","club":"Sunshine Coast Free Flyers","url":"https://freeflyers.com.au/carties/","cta":null,"note":null,"holfuy":null,"tide_note":null,"guide_name":"Point Cartwright","url_guide":"https://siteguide.org.au/Sites/Details/Point%20Cartwright"},
{"id":"rainbow","name":"Rainbow Beach","sub":"Carlo Sand Blow","region":"South-East Queensland","lat":-25.9148,"lon":153.0996,"height":90,"mode":"ridge","dirs":[[22.5,67.5,"NNE–ENE"]],"wind":[12,15,26,32],"rating":"PG2","club":"Sunshine Coast Free Flyers","url":"https://freeflyers.com.au/rainbow-beach/","cta":null,"note":null,"holfuy":null,"tide":true,"tide_note":"Some high tides leave no safe beach landing below launch.","guide_name":"Rainbow Beach - Carlo Sand Blow","url_guide":"https://siteguide.org.au/Sites/Details/Rainbow%20Beach%20-%20Carlo%20Sand%20Blow"},
{"id":"sunrise","name":"Sunrise Beach","sub":"Noosa","region":"South-East Queensland","lat":-26.4152,"lon":153.1102,"height":23,"mode":"ridge","dirs":[[67.5,112.5,"E"]],"wind":[14,17,28,32],"rating":"All levels (induction required)","club":"Sunshine Coast Free Flyers","url":"https://freeflyers.com.au/sunrise/","cta":null,"note":null,"holfuy":null,"tide":true,"tide_note":null,"guide_name":"Sunrise Beach","url_guide":"https://siteguide.org.au/Sites/Details/Sunrise%20Beach"},
{"id":"teewah","name":"Teewah Beach","sub":"Coloured sands","region":"South-East Queensland","lat":-26.26887,"lon":153.06666,"height":30,"mode":"ridge","dirs":[[67.5,112.5,"E"]],"wind":[13,16,26,30],"rating":"PG2","club":"Sunshine Coast Free Flyers","url":"https://freeflyers.com.au/teewah-beach/","cta":null,"note":null,"holfuy":null,"tide":true,"tide_note":"4WD beach access: check tide before driving.","guide_name":"Teewah Beach","url_guide":"https://siteguide.org.au/Sites/Details/Teewah%20Beach"},
{"id":"cairns-bay","name":"Cairns Bay","sub":"East Coast","region":"Victoria coast","lat":-38.48583,"lon":144.96674,"height":30,"mode":"ridge","dirs":[[180.0,225.0,"S–SW"]],"wind":[14,17,28,32],"rating":"PG4 / HG Intermediate","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Cairns%20Bay","cond":"S - SSW - SW","type":"Coastal","tow":false},
{"id":"cape-liptrap","name":"Cape Liptrap","sub":"East Coast","region":"Victoria coast","lat":-38.90361,"lon":145.92032,"height":90,"mode":"ridge","dirs":[[247.5,292.5,"WSW–WNW"],[202.5,247.5,"SSW–WSW"]],"wind":[14,17,28,32],"rating":"PG4 / HG Intermediate","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Cape%20Liptrap","cond":"W,SW","type":"Coastal Cliffs","tow":false},
{"id":"craigie-rd-mt-martha","name":"Craigie Rd, Mt Martha","sub":"East Coast","region":"Victoria coast","lat":-38.25185,"lon":145.02719,"height":30,"mode":"ridge","dirs":[[247.5,292.5,"WSW–WNW"]],"wind":[14,17,28,32],"rating":"PG5, PG4 Endorsed (Other PG4 under supervision) / HG Advance","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Craigie%20Rd,%20Mt%20Martha","cond":"WSW-WNW","type":"Coastal Cliff","tow":false},
{"id":"eagles-nest","name":"Eagles Nest","sub":"East Coast","region":"Victoria coast","lat":-38.66797,"lon":145.67034,"height":35,"mode":"ridge","dirs":[[112.5,157.5,"ESE–SSE"]],"wind":[14,17,28,32],"rating":"PG4 / HG Intermediate (PG2 / HG Supervised?)","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Eagles%20Nest","cond":"SE","type":"Coastal Cliff","tow":false},
{"id":"flinders-golf-club","name":"Flinders Golf Club","sub":"East Coast","region":"Victoria coast","lat":-38.479,"lon":145.0127,"height":35,"mode":"ridge","dirs":[[157.5,202.5,"SSE–SSW"]],"wind":[14,17,28,32],"rating":"PG2 / HG Supervised","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Flinders%20Golf%20Club","cond":"SSW - SSE","type":"Coastal cliffs","tow":false},
{"id":"flinders-monument","name":"Flinders Monument","sub":"East Coast","region":"Victoria coast","lat":-38.47486,"lon":145.02413,"height":40,"mode":"ridge","dirs":[[67.5,112.5,"ENE–ESE"]],"wind":[14,17,28,32],"rating":"Advanced HG, PG5 - PG4 with the Supervision of SO/SSO","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Flinders%20Monument","cond":"E","type":"Coastal cliffs","tow":false},
{"id":"kilcunda","name":"Kilcunda","sub":"East Coast","region":"Victoria coast","lat":-38.5622,"lon":145.4921,"height":15,"mode":"ridge","dirs":[[180.0,225.0,"S–SW"]],"wind":[14,17,28,32],"rating":"PG2 / HG Supervised","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Kilcunda","cond":"S-SW","type":"Coastal Dunes","tow":false},
{"id":"portsea","name":"Portsea","sub":"East Coast","region":"Victoria coast","lat":-38.32981,"lon":144.6956,"height":20,"mode":"ridge","dirs":[[180.0,225.0,"S–SW"]],"wind":[14,17,28,32],"rating":"PG2 / HG Supervised","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Portsea","cond":"S-SW up to 20kts maximum","type":"Coastal dunes/cliffs","tow":false},
{"id":"red-bluff","name":"Red Bluff","sub":"East Coast","region":"Victoria coast","lat":-37.95658,"lon":145.00743,"height":20,"mode":"ridge","dirs":[[202.5,247.5,"SSW–WSW"]],"wind":[14,17,28,32],"rating":"PG5 with endorsement. PG4 with endorsement, and under the on","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Red%20Bluff","cond":"SSW-WSW 9-15kn","type":"Coastal","tow":false},
{"id":"shoreham","name":"Shoreham","sub":"East Coast","region":"Victoria coast","lat":-38.43975,"lon":145.04328,"height":24,"mode":"ridge","dirs":[[90.0,112.5,"E–ESE"]],"wind":[14,17,28,32],"rating":"PG4 / HG Intermediate","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Shoreham","cond":"E - ESE","type":"Coastal Cliff","tow":false},
{"id":"dunvegan-road-phillip-island","name":"Dunvegan Road, Phillip Island","sub":"Phillip Island","region":"Victoria coast","lat":-38.51104,"lon":145.29013,"height":null,"mode":"ridge","dirs":[[180.0,225.0,"S–SW"]],"wind":[14,17,28,32],"rating":"HG Int, PG4, PG3 under supervision of PG5","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Dunvegan%20Road,%20Phillip%20Island","cond":"SSW (214 deg true)","type":"Coastal cliff","tow":false},
{"id":"fisher-street-phillip-island","name":"Fisher Street, Phillip Island","sub":"Phillip Island","region":"Victoria coast","lat":-38.46007,"lon":145.18528,"height":12,"mode":"ridge","dirs":[[315.0,337.5,"NW–NNW"]],"wind":[14,17,28,32],"rating":"PG4","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Fisher%20Street,%20Phillip%20Island","cond":"NNW-NW","type":"Low coastal cliffs.","tow":false},
{"id":"grossard-point-phillip-island","name":"Grossard Point, Phillip Island","sub":"Phillip Island","region":"Victoria coast","lat":-38.46853,"lon":145.16542,"height":17,"mode":"ridge","dirs":[[292.5,337.5,"WNW–NNW"]],"wind":[14,17,28,32],"rating":"PG4 / HG Intermediate","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Grossard%20Point,%20Phillip%20Island","cond":"NW at 10-15kn","type":"Low coastal cliffs.","tow":false},
{"id":"phillip-island","name":"Phillip Island","sub":"Phillip Island","region":"Victoria coast","lat":-38.48,"lon":145.24,"height":null,"mode":"ridge","dirs":[],"wind":[14,17,28,32],"rating":"See site guide","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Phillip%20Island","cond":"","type":"Coastal","tow":false},
{"id":"rhyll-phillip-island","name":"Rhyll, Phillip Island","sub":"Phillip Island","region":"Victoria coast","lat":-38.45993,"lon":145.30912,"height":16,"mode":"ridge","dirs":[[337.5,90.0,"NNW–E"],[337.5,22.5,"NNW–NNE"]],"wind":[14,17,28,32],"rating":"PG5 / HG Advanced","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Rhyll,%20Phillip%20Island","cond":"East to NNW, North is best. 10 + Knots.","type":"Low coastal cliffs.","tow":false},
{"id":"eagle-rise","name":"Eagle Rise","sub":"East Inland","region":"Victoria inland","lat":-36.40973,"lon":146.65192,"height":365,"mode":"both","dirs":[[157.5,202.5,"SSE–SSW"],[112.5,157.5,"ESE–SSE"],[180.0,225.0,"S–SW"]],"wind":[10,14,24,28],"rating":"HG only - Intermediate","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Eagle%20Rise","cond":"S, SE, SSW","type":"Inland ridge","tow":false},
{"id":"great-missenden-previously-known-as-land","name":"Great Missenden (Previously known as Landscape)","sub":"East Inland","region":"Victoria inland","lat":-37.0973,"lon":145.17165,"height":425,"mode":"both","dirs":[[0.0,45.0,"N–NE"]],"wind":[10,14,24,28],"rating":"HG Advanced / PG4, PG3 supervised by PG5","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Great%20Missenden%20(Previously%20known%20as%20Landscape)","cond":"N-NE Launch","type":"Inland hill","tow":false},
{"id":"gundowring-savhill","name":"Gundowring (Savhill)","sub":"East Inland","region":"Victoria inland","lat":-36.39551,"lon":147.09023,"height":640,"mode":"both","dirs":[[315.0,0.0,"NW–N"],[180.0,225.0,"S–SW"]],"wind":[10,14,24,28],"rating":"PG4/HG Supervised, PG2 Require PG4 supervision, PG3 must be ","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Gundowring%20(Savhill)","cond":"NNW, SSW","type":"Inland ridge","tow":false},
{"id":"locksley-field","name":"Locksley Field","sub":"East Inland","region":"Victoria inland","lat":-36.814,"lon":145.348,"height":165,"mode":"thermal","dirs":[],"wind":[0,4,18,24],"rating":"See site guide","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Locksley%20Field","cond":"","type":"Air field","tow":true},
{"id":"manny-s","name":"Manny's","sub":"East Inland","region":"Victoria inland","lat":-36.41386,"lon":146.62358,"height":496,"mode":"both","dirs":[[180.0,202.5,"S–SSW"]],"wind":[10,14,24,28],"rating":"PG2 / HG Supervised. PG2 require PG4/SO supervision. HG Sup ","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Manny%27s","cond":"S-SSW","type":"Inland ridge","tow":false},
{"id":"mt-broughton-thistle-hill","name":"Mt Broughton (Thistle Hill)","sub":"East Inland","region":"Victoria inland","lat":-37.12269,"lon":145.41304,"height":630,"mode":"both","dirs":[[202.5,247.5,"SSW–WSW"]],"wind":[10,14,24,28],"rating":"PG2, HG Intermediate","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Mt%20Broughton%20(Thistle%20Hill)","cond":"SW","type":"Inland hills","tow":false},
{"id":"mt-buffalo-reed-s-lookout-paraglider-lau","name":"Mt Buffalo – Reed’s Lookout Paraglider launch","sub":"East Inland","region":"Victoria inland","lat":-36.715,"lon":146.822,"height":380,"mode":"both","dirs":[],"wind":[10,14,24,28],"rating":"PG5, PG4 under FI/SSO supervision. Unsuitable for Hang glide","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Mt%20Buffalo%20%E2%80%93%20Reed%E2%80%99s%20Lookout%20Paraglider%20launch","cond":"","type":"Inland mountain","tow":false},
{"id":"mt-buffalo-the-gorge-hg-ramp","name":"Mt Buffalo - The Gorge HG Ramp","sub":"East Inland","region":"Victoria inland","lat":-36.7216,"lon":146.8236,"height":380,"mode":"both","dirs":[[22.5,67.5,"NNE–ENE"]],"wind":[10,14,24,28],"rating":"The Gorge HG Launch - HG Advanced, HG Int under HG Adv super","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Mt%20Buffalo%20-%20The%20Gorge%20HG%20Ramp","cond":"NE","type":"Inland mountain","tow":false},
{"id":"mt-dandenong","name":"Mt Dandenong","sub":"East Inland","region":"Victoria inland","lat":-37.83493,"lon":145.34683,"height":445,"mode":"both","dirs":[[270.0,315.0,"W–NW"]],"wind":[10,14,24,28],"rating":"Advanced HG. PG5 (with advanced inland experience and ground","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Mt%20Dandenong","cond":"WNW","type":"Inland mountain","tow":false},
{"id":"mt-donna-buang","name":"Mt Donna Buang","sub":"East Inland","region":"Victoria inland","lat":-37.71028,"lon":145.65793,"height":945,"mode":"both","dirs":[[157.5,202.5,"SSE–SSW"],[337.5,22.5,"NNW–NNE"]],"wind":[10,14,24,28],"rating":"Advanced HG only","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Mt%20Donna%20Buang","cond":"Light to moderate S or light N","type":"Inland mountain range","tow":false},
{"id":"mt-elliot","name":"Mt Elliot","sub":"East Inland","region":"Victoria inland","lat":-36.18316,"lon":147.9791,"height":600,"mode":"both","dirs":[[292.5,337.5,"WNW–NNW"],[22.5,67.5,"NNE–ENE"]],"wind":[10,14,24,28],"rating":"PG4 / HG Intermediate. PG2 and PG3 require PG4 supervision. ","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Mt%20Elliot","cond":"NW, NE","type":"Inland mountain","tow":false},
{"id":"mt-emu","name":"Mt Emu","sub":"East Inland","region":"Victoria inland","lat":-36.66854,"lon":147.21193,"height":1360,"mode":"both","dirs":[[202.5,247.5,"SSW–WSW"],[292.5,337.5,"WNW–NNW"]],"wind":[10,14,24,28],"rating":"PG4 / HG Intermediate. PG2 require FI/SSO supervision. PG3 r","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Mt%20Emu","cond":"SW (Emu 2: NW)","type":"Inland Mountain","tow":false},
{"id":"mt-terrible","name":"Mt Terrible","sub":"East Inland","region":"Victoria inland","lat":-37.395,"lon":146.14028,"height":1297,"mode":"both","dirs":[[22.5,67.5,"NNE–ENE"]],"wind":[10,14,24,28],"rating":"PG5 / HG Advanced","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Mt%20Terrible","cond":"NE","type":"Inland Mountain","tow":false},
{"id":"murmungee","name":"Murmungee","sub":"East Inland","region":"Victoria inland","lat":-36.4187,"lon":146.7114,"height":365,"mode":"both","dirs":[[180.0,225.0,"S–SW"]],"wind":[10,14,24,28],"rating":"The site is rated PG5. PG4, PG3 and PG2 require FI/SSO super","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Murmungee","cond":"SSW","type":"Inland ridge","tow":false},
{"id":"mystic","name":"Mystic","sub":"East Inland","region":"Victoria inland","lat":-36.75855,"lon":146.96575,"height":797,"mode":"both","dirs":[[337.5,22.5,"NNW–NNE"]],"wind":[10,14,24,28],"rating":"PG4 / HG Intermediate. PG2 and PG3 require PG4 supervision. ","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Mystic","cond":"N (valley wind)","type":"Inland, Ridge, Mountain","tow":false},
{"id":"tawonga-gap","name":"Tawonga Gap","sub":"East Inland","region":"Victoria inland","lat":-36.71654,"lon":147.12252,"height":970,"mode":"both","dirs":[[22.5,67.5,"NNE–ENE"]],"wind":[10,14,24,28],"rating":"PG4 / HG Advanced. PG2 and PG3 require FI/SSO supervision. H","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Tawonga%20Gap","cond":"NE","type":"Inland mountain ridge","tow":false},
{"id":"the-paps","name":"The Paps","sub":"East Inland","region":"Victoria inland","lat":-37.0479,"lon":145.98832,"height":320,"mode":"both","dirs":[],"wind":[10,14,24,28],"rating":"PG4 / HG Intermediate","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/The%20Paps","cond":"Various launches face, N, W, E, SW, S &amp; SE","type":"Inland hill","tow":false},
{"id":"three-sisters-flowerdale","name":"Three Sisters (Flowerdale)","sub":"East Inland","region":"Victoria inland","lat":-37.29645,"lon":145.27962,"height":230,"mode":"both","dirs":[[337.5,22.5,"NNW–NNE"],[157.5,202.5,"SSE–SSW"]],"wind":[10,14,24,28],"rating":"PG2 / HG Supervised (North), PG4 / HG Intermediate (South).","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Three%20Sisters%20(Flowerdale)","cond":"Light to moderate N or S","type":"Inland hill","tow":false},
{"id":"yarragon","name":"Yarragon","sub":"East Inland","region":"Victoria inland","lat":-38.24669,"lon":146.04753,"height":275,"mode":"both","dirs":[[337.5,22.5,"NNW–NNE"]],"wind":[10,14,24,28],"rating":"PG2 / HG Supervised (PG4 / HG Intermediate?)","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Yarragon","cond":"N","type":"Inland Hill","tow":false},
{"id":"barwon-heads-13th-beach","name":"Barwon Heads (13th Beach)","sub":"West Coast","region":"Victoria coast","lat":-38.28492,"lon":144.46336,"height":null,"mode":"ridge","dirs":[[180.0,225.0,"S–SW"]],"wind":[14,17,28,32],"rating":"HG Supervised / PG2","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Barwon%20Heads%20(13th%20Beach)","cond":"S-SW","type":"Coastal dunes","tow":false},
{"id":"bells-beach","name":"Bells Beach","sub":"West Coast","region":"Victoria coast","lat":-38.37362,"lon":144.27388,"height":35,"mode":"ridge","dirs":[[90.0,180.0,"E–S"]],"wind":[14,17,28,32],"rating":"PG2 / HG Supervised","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Bells%20Beach","cond":"S - E","type":"Coastal Cliffs","tow":false},
{"id":"bells-beach-winkipop","name":"Bells Beach - Winkipop","sub":"West Coast","region":"Victoria coast","lat":-38.36535,"lon":144.28604,"height":30,"mode":"ridge","dirs":[[90.0,135.0,"E–SE"]],"wind":[14,17,28,32],"rating":"HG Adv / HG Int supervised by HG Adv / PG forbidden","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Bells%20Beach%20-%20Winkipop","cond":"SE - E","type":"Coastal Cliffs","tow":false},
{"id":"flaxmans-hill","name":"Flaxmans Hill","sub":"West Coast","region":"Victoria coast","lat":-38.5326,"lon":142.7372,"height":55,"mode":"ridge","dirs":[[202.5,247.5,"SSW–WSW"]],"wind":[14,17,28,32],"rating":"PG4 / PG2 supervised by PG4 / HG Int / HG Sup supervised by ","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Flaxmans%20Hill","cond":"SW","type":"Coastal Cliffs","tow":false},
{"id":"grannies-grave","name":"Grannies Grave","sub":"West Coast","region":"Victoria coast","lat":-38.40057,"lon":142.50799,"height":18,"mode":"ridge","dirs":[[157.5,202.5,"SSE–SSW"]],"wind":[14,17,28,32],"rating":"PG4 / PG2 supervised by PG4 / HG Int / HG Sup supervised by ","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Grannies%20Grave","cond":"S","type":"Coastal dunes","tow":false},
{"id":"johanna","name":"Johanna","sub":"West Coast","region":"Victoria coast","lat":-38.758,"lon":143.3675,"height":60,"mode":"ridge","dirs":[[180.0,202.5,"S–SSW"]],"wind":[14,17,28,32],"rating":"PG4 / PG2 supervised by PG4 / HG Int / HG Sup supervised by ","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Johanna","cond":"S-SSW","type":"Coastal Cliffs","tow":false},
{"id":"levy-s-point-beach","name":"Levy's Point Beach","sub":"West Coast","region":"Victoria coast","lat":-38.37118,"lon":142.42409,"height":null,"mode":"ridge","dirs":[[202.5,247.5,"SSW–WSW"]],"wind":[14,17,28,32],"rating":"See site guide","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Levy%27s%20Point%20Beach","cond":"SW","type":"Coastal dunes","tow":false},
{"id":"logans-beach","name":"Logans Beach","sub":"West Coast","region":"Victoria coast","lat":-38.40489,"lon":142.52596,"height":18,"mode":"ridge","dirs":[[202.5,225.0,"SSW–SW"]],"wind":[14,17,28,32],"rating":"PG2 / HG Sup supervised by Int","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Logans%20Beach","cond":"SSW-SW","type":"Coastal dunes","tow":false},
{"id":"marriners-lookout","name":"Marriners Lookout","sub":"West Coast","region":"Victoria coast","lat":-38.73696,"lon":143.66743,"height":230,"mode":"ridge","dirs":[[112.5,157.5,"ESE–SSE"]],"wind":[14,17,28,32],"rating":"PG2 / HG Supervised","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Marriners%20Lookout","cond":"SE","type":"Coastal Hill","tow":false},
{"id":"mt-meuron","name":"Mt Meuron","sub":"West Coast","region":"Victoria coast","lat":-38.67335,"lon":143.8558,"height":140,"mode":"ridge","dirs":[[157.5,202.5,"SSE–SSW"],[135.0,180.0,"SE–S"]],"wind":[14,17,28,32],"rating":"PG4 / HG Intermediate","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Mt%20Meuron","cond":"S, SSE","type":"Large Coastal Hill","tow":false},
{"id":"ocean-grove","name":"Ocean Grove","sub":"West Coast","region":"Victoria coast","lat":-38.27134,"lon":144.52243,"height":15,"mode":"ridge","dirs":[[180.0,202.5,"S–SSW"]],"wind":[14,17,28,32],"rating":"PG4 / PG3 supervised by PG4 / HG Intermediate","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Ocean%20Grove","cond":"S-SSW","type":"Coastal Dunes","tow":false},
{"id":"portland","name":"Portland","sub":"West Coast","region":"Victoria coast","lat":-38.34933,"lon":141.50874,"height":120,"mode":"ridge","dirs":[],"wind":[14,17,28,32],"rating":"Various - PG2 / HG Supervised to PG5 / HG Advanced","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Portland","cond":"Various - all except N","type":"Dunes &amp; cliffs","tow":false},
{"id":"spion-kop-fairhaven-aireys-moggs","name":"Spion Kop (Fairhaven, Aireys, Moggs)","sub":"West Coast","region":"Victoria coast","lat":-38.46822,"lon":144.0796,"height":45,"mode":"ridge","dirs":[[157.5,202.5,"SSE–SSW"]],"wind":[14,17,28,32],"rating":"PG2 / HG Supervised - Students prohibited","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Spion%20Kop%20(Fairhaven,%20Aireys,%20Moggs)","cond":"SSW to SSE","type":"Coastal Hill","tow":false},
{"id":"teddys-lookout","name":"Teddys Lookout","sub":"West Coast","region":"Victoria coast","lat":-38.5538,"lon":143.98,"height":110,"mode":"ridge","dirs":[[112.5,157.5,"ESE–SSE"]],"wind":[14,17,28,32],"rating":"PG5 / PG4 supervised by PG5 / HG Advanced - not recommended","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Teddys%20Lookout","cond":"SSE-ESE","type":"Coastal hills","tow":false},
{"id":"ben-more","name":"Ben More","sub":"West Inland","region":"Victoria inland","lat":-37.22799,"lon":143.43532,"height":300,"mode":"both","dirs":[[202.5,247.5,"SSW–WSW"]],"wind":[10,14,24,28],"rating":"PG2 / HG Supervised","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Ben%20More","cond":"SW","type":"Inland Ridge","tow":false},
{"id":"ben-nevis","name":"Ben Nevis","sub":"West Inland","region":"Victoria inland","lat":-37.22987,"lon":143.19479,"height":410,"mode":"both","dirs":[[247.5,292.5,"WSW–WNW"],[292.5,337.5,"WNW–NNW"]],"wind":[10,14,24,28],"rating":"PG4 / HG Intermediate","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Ben%20Nevis","cond":"W, NW","type":"Inland Mountain","tow":false},
{"id":"birchip-tow-paddock","name":"Birchip Tow Paddock","sub":"West Inland","region":"Victoria inland","lat":-35.81025,"lon":143.00312,"height":85,"mode":"thermal","dirs":[],"wind":[0,4,18,24],"rating":"-","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Birchip%20Tow%20Paddock","cond":"All","type":"Flatlands","tow":true},
{"id":"cave-hill","name":"Cave Hill","sub":"West Inland","region":"Victoria inland","lat":-37.32378,"lon":143.25566,"height":360,"mode":"both","dirs":[[247.5,292.5,"WSW–WNW"],[225.0,270.0,"SW–W"]],"wind":[10,14,24,28],"rating":"Experienced Intermediate - HG only","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Cave%20Hill","cond":"W, WSW","type":"Inland Mountain","tow":false},
{"id":"colliers-gap","name":"Colliers Gap","sub":"West Inland","region":"Victoria inland","lat":-37.21038,"lon":143.21873,"height":335,"mode":"both","dirs":[[0.0,45.0,"N–NE"]],"wind":[10,14,24,28],"rating":"Advanced - HG only","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Colliers%20Gap","cond":"N to NE","type":"Inland Mountain","tow":false},
{"id":"gordon","name":"Gordon","sub":"West Inland","region":"Victoria inland","lat":-37.58884,"lon":144.08157,"height":120,"mode":"both","dirs":[[157.5,202.5,"SSE–SSW"],[112.5,157.5,"ESE–SSE"],[90.0,135.0,"E–SE"],[180.0,225.0,"S–SW"]],"wind":[10,14,24,28],"rating":"PG2 / HG Supervised","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Gordon","cond":"S, SE (best), ESE (fair), SSW(difficult)","type":"Inland Hill","tow":false},
{"id":"mt-buangor","name":"Mt Buangor","sub":"West Inland","region":"Victoria inland","lat":-37.29549,"lon":143.22218,"height":560,"mode":"both","dirs":[[157.5,202.5,"SSE–SSW"],[180.0,225.0,"S–SW"]],"wind":[10,14,24,28],"rating":"Advanced, HG only","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Mt%20Buangor","cond":"S, SSW","type":"Inland Mountain","tow":false},
{"id":"mt-buninyong","name":"Mt Buninyong","sub":"West Inland","region":"Victoria inland","lat":-37.65315,"lon":143.92785,"height":180,"mode":"both","dirs":[[90.0,112.5,"E–ESE"]],"wind":[10,14,24,28],"rating":"PG5 / HG Advanced","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Mt%20Buninyong","cond":"E -ESE","type":"Inland hill","tow":false},
{"id":"mt-hollowback","name":"Mt Hollowback","sub":"West Inland","region":"Victoria inland","lat":-37.43984,"lon":143.81637,"height":90,"mode":"both","dirs":[[180.0,247.5,"S–WSW"],[247.5,292.5,"WSW–WNW"],[337.5,22.5,"NNW–NNE"]],"wind":[10,14,24,28],"rating":"PG2 / HG Supervised","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Mt%20Hollowback","cond":"S to WSW (West ok but avoid power line), N (caution rotor)","type":"Inland hill","tow":false},
{"id":"mt-lonarch","name":"Mt Lonarch","sub":"West Inland","region":"Victoria inland","lat":-37.25859,"lon":143.33936,"height":410,"mode":"both","dirs":[[67.5,112.5,"ENE–ESE"],[22.5,67.5,"NNE–ENE"]],"wind":[10,14,24,28],"rating":"PG4 / HG Intermediate with minimum Int. Glider","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Mt%20Lonarch","cond":"E or light NE","type":"Inland Mountain","tow":false},
{"id":"mt-sugarloaf","name":"Mt Sugarloaf","sub":"West Inland","region":"Victoria inland","lat":-37.23609,"lon":143.18332,"height":380,"mode":"both","dirs":[[337.5,22.5,"NNW–NNE"]],"wind":[10,14,24,28],"rating":"PG4 / HG Intermediate","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Mt%20Sugarloaf","cond":"N","type":"Inland Mountain","tow":false},
{"id":"mt-tarrengower","name":"Mt Tarrengower","sub":"West Inland","region":"Victoria inland","lat":-36.99556,"lon":144.04486,"height":250,"mode":"both","dirs":[[247.5,292.5,"WSW–WNW"]],"wind":[10,14,24,28],"rating":"HG Strict Intermediate; PG4","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Mt%20Tarrengower","cond":"WSW to WNW","type":"Inland hill","tow":false},
{"id":"werribee-gorge","name":"Werribee Gorge","sub":"West Inland","region":"Victoria inland","lat":-37.68894,"lon":144.37765,"height":150,"mode":"both","dirs":[[337.5,22.5,"NNW–NNE"],[22.5,67.5,"NNE–ENE"]],"wind":[10,14,24,28],"rating":"PG5 / HG Advanced","club":"See site guide","url":"https://siteguide.org.au/Sites/Details/Werribee%20Gorge","cond":"N, NE","type":"Inland - Side of Gorge","tow":false},
{"id":"towers","name":"Towers","sub":"Maleny plateau","region":"South-East Queensland","lat":-26.778957,"lon":152.915607,"height":463,"mode":"thermal","dirs":[[0,45,"N–NE"]],"wind":[3,6,18,24],"rating":"PG4","club":"Sunshine Coast Free Flyers","url":"https://freeflyers.com.au/towers/","cta":null,"note":null,"holfuy":null,"tide_note":null},
{"id":"moffats","name":"Moffat Beach","sub":"Caloundra headland","region":"South-East Queensland","lat":-26.790351,"lon":153.144828,"height":12,"mode":"ridge","dirs":[[0,22.5,"N–NNE"]],"wind":[16,19,28,32],"rating":"PG4","club":"Sunshine Coast Free Flyers","url":"https://freeflyers.com.au/moffats/","cta":null,"note":null,"holfuy":null,"tide_note":null},
{"id":"kings","name":"Kings Beach","sub":"Caloundra","region":"South-East Queensland","lat":-26.802527,"lon":153.14456,"height":15,"mode":"ridge","dirs":[[157.5,180,"S–SSE"]],"wind":[16,19,28,32],"rating":"Experienced pilots","club":"Sunshine Coast Free Flyers","url":"https://freeflyers.com.au/kings-beach/","cta":null,"note":null,"holfuy":null,"tide":true,"tide_note":"Do not fly at high tide: no contingency landing."},
{"id":"barney","name":"Mt Barney","sub":"Scenic Rim (launch unconfirmed)","region":"South-East Queensland","lat":-28.2833,"lon":152.7,"height":null,"mode":"thermal","dirs":[],"wind":[0,4,18,24],"rating":"Not in SAFA site guide","club":"Check with Felix's group","url":"https://en.wikipedia.org/wiki/Mount_Barney_(Queensland)","cta":null,"note":"Not a listed SAFA site; launch directions unknown, so wind direction is not scored.","holfuy":null,"tide_note":null}
],"stations":[
{"id":"N94123","st":"N","wmo":"94123","prod":"60801","name":"Singleton (Defence)","lat":-32.7,"lon":151.2,"regions":["Sydney & central NSW"]},
{"id":"N94136","st":"N","wmo":"94136","prod":"60801","name":"High Range (Wanganderry)","lat":-34.3,"lon":150.3,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N94149","st":"N","wmo":"94149","prod":"60801","name":"Western Sydney Airport","lat":-33.9,"lon":150.7,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N94158","st":"N","wmo":"94158","prod":"60801","name":"Bathurst Agricultural Station","lat":-33.4,"lon":149.6,"regions":["Sydney & central NSW"]},
{"id":"N94541","st":"N","wmo":"94541","prod":"60801","name":"Inverell RS","lat":-29.8,"lon":151.1,"regions":["Northern NSW"]},
{"id":"N94553","st":"N","wmo":"94553","prod":"60801","name":"Applethorpe","lat":-28.6,"lon":152.0,"regions":["South-East Queensland"]},
{"id":"N94556","st":"N","wmo":"94556","prod":"60801","name":"Tenterfield","lat":-29.0,"lon":152.0,"regions":["South-East Queensland"]},
{"id":"N94572","st":"N","wmo":"94572","prod":"60801","name":"Lismore Airport","lat":-28.8,"lon":153.3,"regions":["Northern NSW","South-East Queensland"]},
{"id":"N94573","st":"N","wmo":"94573","prod":"60801","name":"Casino","lat":-28.9,"lon":153.1,"regions":["Northern NSW","South-East Queensland"]},
{"id":"N94582","st":"N","wmo":"94582","prod":"60801","name":"Murwillumbah","lat":-28.3,"lon":153.4,"regions":["Northern NSW","South-East Queensland"]},
{"id":"N94589","st":"N","wmo":"94589","prod":"60801","name":"Yamba","lat":-29.4,"lon":153.4,"regions":["Northern NSW"]},
{"id":"N94592","st":"N","wmo":"94592","prod":"60801","name":"Coolangatta","lat":-28.2,"lon":153.5,"regions":["Northern NSW","South-East Queensland"]},
{"id":"N94596","st":"N","wmo":"94596","prod":"60801","name":"Ballina","lat":-28.8,"lon":153.6,"regions":["Northern NSW","South-East Queensland"]},
{"id":"N94598","st":"N","wmo":"94598","prod":"60801","name":"Evans Head","lat":-29.2,"lon":153.4,"regions":["Northern NSW","South-East Queensland"]},
{"id":"N94599","st":"N","wmo":"94599","prod":"60801","name":"Cape Byron","lat":-28.6,"lon":153.6,"regions":["Northern NSW","South-East Queensland"]},
{"id":"N94650","st":"N","wmo":"94650","prod":"60801","name":"Maitland Airport","lat":-32.7,"lon":151.5,"regions":["Sydney & central NSW"]},
{"id":"N94702","st":"N","wmo":"94702","prod":"60801","name":"Hay Airport","lat":-34.5,"lon":144.8,"regions":["Southern NSW & ACT"]},
{"id":"N94712","st":"N","wmo":"94712","prod":"60801","name":"Young","lat":-34.2,"lon":148.2,"regions":["Southern NSW & ACT"]},
{"id":"N94714","st":"N","wmo":"94714","prod":"60801","name":"Cootamundra","lat":-34.6,"lon":148.0,"regions":["Southern NSW & ACT"]},
{"id":"N94716","st":"N","wmo":"94716","prod":"60801","name":"Goulburn","lat":-34.7,"lon":149.7,"regions":["Southern NSW & ACT"]},
{"id":"N94723","st":"N","wmo":"94723","prod":"60801","name":"Wellington","lat":-32.6,"lon":149.0,"regions":["Sydney & central NSW"]},
{"id":"N94727","st":"N","wmo":"94727","prod":"60801","name":"Mudgee","lat":-32.6,"lon":149.6,"regions":["Sydney & central NSW"]},
{"id":"N94729","st":"N","wmo":"94729","prod":"60801","name":"Bathurst Airport","lat":-33.4,"lon":149.7,"regions":["Sydney & central NSW"]},
{"id":"N94740","st":"N","wmo":"94740","prod":"60801","name":"Gunnedah Resource Centre","lat":-31.0,"lon":150.3,"regions":["Northern NSW"]},
{"id":"N94741","st":"N","wmo":"94741","prod":"60801","name":"Lithgow","lat":-33.5,"lon":150.1,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N94743","st":"N","wmo":"94743","prod":"60801","name":"Mount Boyce","lat":-33.6,"lon":150.3,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N94744","st":"N","wmo":"94744","prod":"60801","name":"Katoomba","lat":-33.7,"lon":150.3,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N94746","st":"N","wmo":"94746","prod":"60801","name":"Moss Vale","lat":-34.5,"lon":150.4,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N94749","st":"N","wmo":"94749","prod":"60801","name":"Bellambi","lat":-34.4,"lon":150.9,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N94750","st":"N","wmo":"94750","prod":"60801","name":"Nowra","lat":-34.9,"lon":150.5,"regions":["Southern NSW & ACT"]},
{"id":"N94751","st":"N","wmo":"94751","prod":"60801","name":"Jervis Bay Airfield","lat":-35.1,"lon":150.7,"regions":["Southern NSW & ACT"]},
{"id":"N94752","st":"N","wmo":"94752","prod":"60801","name":"Badgerys Creek","lat":-33.9,"lon":150.7,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N94754","st":"N","wmo":"94754","prod":"60801","name":"Nullo Mountain","lat":-32.7,"lon":150.2,"regions":["Sydney & central NSW"]},
{"id":"N94755","st":"N","wmo":"94755","prod":"60801","name":"Camden","lat":-34.0,"lon":150.7,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N94757","st":"N","wmo":"94757","prod":"60801","name":"Campbelltown","lat":-34.1,"lon":150.8,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N94758","st":"N","wmo":"94758","prod":"60801","name":"Murrurundi","lat":-31.8,"lon":150.8,"regions":["Sydney & central NSW"]},
{"id":"N94759","st":"N","wmo":"94759","prod":"60801","name":"Terrey Hills","lat":-33.7,"lon":151.2,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N94760","st":"N","wmo":"94760","prod":"60801","name":"Horsley Park","lat":-33.9,"lon":150.9,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N94761","st":"N","wmo":"94761","prod":"60801","name":"Barraba","lat":-30.4,"lon":150.6,"regions":["Northern NSW"]},
{"id":"N94763","st":"N","wmo":"94763","prod":"60801","name":"Penrith","lat":-33.7,"lon":150.7,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N94764","st":"N","wmo":"94764","prod":"60801","name":"Parramatta","lat":-33.8,"lon":151.0,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N94765","st":"N","wmo":"94765","prod":"60801","name":"Bankstown","lat":-33.9,"lon":151.0,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N94766","st":"N","wmo":"94766","prod":"60801","name":"Canterbury","lat":-33.9,"lon":151.1,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N94767","st":"N","wmo":"94767","prod":"60801","name":"Sydney Airport","lat":-33.9,"lon":151.2,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N94768","st":"N","wmo":"94768","prod":"60801","name":"Sydney - Observatory Hill","lat":-33.9,"lon":151.2,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N94769","st":"N","wmo":"94769","prod":"60801","name":"Fort Denison","lat":-33.9,"lon":151.2,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N94772","st":"N","wmo":"94772","prod":"60801","name":"Guyra","lat":-30.2,"lon":151.7,"regions":["Northern NSW"]},
{"id":"N94773","st":"N","wmo":"94773","prod":"60801","name":"Armidale","lat":-30.5,"lon":151.7,"regions":["Northern NSW"]},
{"id":"N94774","st":"N","wmo":"94774","prod":"60801","name":"Newcastle Nobbys","lat":-32.9,"lon":151.8,"regions":["Sydney & central NSW"]},
{"id":"N94775","st":"N","wmo":"94775","prod":"60801","name":"Tocal","lat":-32.6,"lon":151.6,"regions":["Sydney & central NSW"]},
{"id":"N94776","st":"N","wmo":"94776","prod":"60801","name":"Williamtown","lat":-32.8,"lon":151.8,"regions":["Sydney & central NSW"]},
{"id":"N94780","st":"N","wmo":"94780","prod":"60801","name":"Little Bay","lat":-34.0,"lon":151.3,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N94782","st":"N","wmo":"94782","prod":"60801","name":"Gosford","lat":-33.4,"lon":151.4,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N94783","st":"N","wmo":"94783","prod":"60801","name":"Mount Seaview","lat":-31.4,"lon":152.2,"regions":["Northern NSW"]},
{"id":"N94785","st":"N","wmo":"94785","prod":"60801","name":"Kempsey Airport","lat":-31.1,"lon":152.8,"regions":["Northern NSW"]},
{"id":"N94792","st":"N","wmo":"94792","prod":"60801","name":"Woolbrook","lat":-31.0,"lon":151.4,"regions":["Northern NSW"]},
{"id":"N94799","st":"N","wmo":"94799","prod":"60801","name":"Port Macquarie Airport","lat":-31.4,"lon":152.9,"regions":["Northern NSW"]},
{"id":"N94862","st":"N","wmo":"94862","prod":"60801","name":"Yarrawonga","lat":-36.0,"lon":146.0,"regions":["Southern NSW & ACT","Victoria inland"]},
{"id":"N94901","st":"N","wmo":"94901","prod":"60801","name":"Hume Reservoir","lat":-36.1,"lon":147.0,"regions":["Victoria inland"]},
{"id":"N94909","st":"N","wmo":"94909","prod":"60801","name":"Burrinjuck Dam","lat":-35.0,"lon":148.6,"regions":["Southern NSW & ACT"]},
{"id":"N94910","st":"N","wmo":"94910","prod":"60801","name":"Wagga Wagga","lat":-35.2,"lon":147.5,"regions":["Southern NSW & ACT","Victoria inland"]},
{"id":"N94915","st":"N","wmo":"94915","prod":"60801","name":"Perisher Valley","lat":-36.4,"lon":148.4,"regions":["Victoria inland"]},
{"id":"N94918","st":"N","wmo":"94918","prod":"60801","name":"Tumbarumba","lat":-35.8,"lon":148.0,"regions":["Southern NSW & ACT","Victoria inland"]},
{"id":"N94919","st":"N","wmo":"94919","prod":"60801","name":"Khancoban","lat":-36.2,"lon":148.1,"regions":["Victoria inland"]},
{"id":"N94921","st":"N","wmo":"94921","prod":"60801","name":"Cooma Airport","lat":-36.3,"lon":149.0,"regions":["Southern NSW & ACT","Victoria inland"]},
{"id":"N94923","st":"N","wmo":"94923","prod":"60801","name":"Cooma","lat":-36.2,"lon":149.1,"regions":["Southern NSW & ACT","Victoria inland"]},
{"id":"N94925","st":"N","wmo":"94925","prod":"60801","name":"Tuggeranong","lat":-35.4,"lon":149.1,"regions":["Southern NSW & ACT"]},
{"id":"N94926","st":"N","wmo":"94926","prod":"60801","name":"Canberra","lat":-35.3,"lon":149.2,"regions":["Southern NSW & ACT"]},
{"id":"N94927","st":"N","wmo":"94927","prod":"60801","name":"Braidwood","lat":-35.4,"lon":149.8,"regions":["Southern NSW & ACT"]},
{"id":"N94938","st":"N","wmo":"94938","prod":"60801","name":"Ulladulla","lat":-35.4,"lon":150.5,"regions":["Southern NSW & ACT"]},
{"id":"N94943","st":"N","wmo":"94943","prod":"60801","name":"Nerriga","lat":-35.1,"lon":150.1,"regions":["Southern NSW & ACT"]},
{"id":"N94944","st":"N","wmo":"94944","prod":"60801","name":"Kapooka (Defence)","lat":-35.1,"lon":147.3,"regions":["Southern NSW & ACT"]},
{"id":"N95541","st":"N","wmo":"95541","prod":"60801","name":"Inverell","lat":-29.8,"lon":151.1,"regions":["Northern NSW"]},
{"id":"N95570","st":"N","wmo":"95570","prod":"60801","name":"Grafton Airport","lat":-29.8,"lon":153.0,"regions":["Northern NSW"]},
{"id":"N95571","st":"N","wmo":"95571","prod":"60801","name":"Grafton AgRS","lat":-29.6,"lon":153.0,"regions":["Northern NSW"]},
{"id":"N95684","st":"N","wmo":"95684","prod":"60801","name":"Holsworthy (Defence)","lat":-34.1,"lon":150.9,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N95686","st":"N","wmo":"95686","prod":"60801","name":"Marrangaroo (Defence)","lat":-33.4,"lon":150.1,"regions":["Sydney & central NSW"]},
{"id":"N95716","st":"N","wmo":"95716","prod":"60801","name":"Goulburn Airport","lat":-34.8,"lon":149.7,"regions":["Southern NSW & ACT"]},
{"id":"N95721","st":"N","wmo":"95721","prod":"60801","name":"Cowra","lat":-33.8,"lon":148.7,"regions":["Sydney & central NSW"]},
{"id":"N95722","st":"N","wmo":"95722","prod":"60801","name":"Temora","lat":-34.4,"lon":147.5,"regions":["Southern NSW & ACT"]},
{"id":"N95726","st":"N","wmo":"95726","prod":"60801","name":"Orange Airport","lat":-33.4,"lon":149.1,"regions":["Sydney & central NSW"]},
{"id":"N95729","st":"N","wmo":"95729","prod":"60801","name":"Coffs Harbour Airport","lat":-30.3,"lon":153.1,"regions":["Northern NSW"]},
{"id":"N95734","st":"N","wmo":"95734","prod":"60801","name":"Narrabri","lat":-30.3,"lon":149.8,"regions":["Northern NSW"]},
{"id":"N95740","st":"N","wmo":"95740","prod":"60801","name":"Gunnedah Airport","lat":-31.0,"lon":150.2,"regions":["Northern NSW"]},
{"id":"N95745","st":"N","wmo":"95745","prod":"60801","name":"Port Kembla Harbour","lat":-34.5,"lon":150.9,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N95747","st":"N","wmo":"95747","prod":"60801","name":"Murrurundi Gap","lat":-31.7,"lon":150.8,"regions":["Northern NSW","Sydney & central NSW"]},
{"id":"N95748","st":"N","wmo":"95748","prod":"60801","name":"Albion Park","lat":-34.6,"lon":150.8,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N95749","st":"N","wmo":"95749","prod":"60801","name":"Kiama","lat":-34.7,"lon":150.9,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N95752","st":"N","wmo":"95752","prod":"60801","name":"Wattamolla","lat":-34.1,"lon":151.1,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N95753","st":"N","wmo":"95753","prod":"60801","name":"Richmond","lat":-33.6,"lon":150.8,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N95754","st":"N","wmo":"95754","prod":"60801","name":"Merriwa","lat":-32.2,"lon":150.2,"regions":["Sydney & central NSW"]},
{"id":"N95756","st":"N","wmo":"95756","prod":"60801","name":"Kurnell","lat":-34.0,"lon":151.2,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N95757","st":"N","wmo":"95757","prod":"60801","name":"Lucas Heights (ANSTO)","lat":-34.1,"lon":151.0,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N95758","st":"N","wmo":"95758","prod":"60801","name":"Scone Airport","lat":-32.0,"lon":150.8,"regions":["Sydney & central NSW"]},
{"id":"N95761","st":"N","wmo":"95761","prod":"60801","name":"Holsworthy","lat":-34.0,"lon":150.9,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N95762","st":"N","wmo":"95762","prod":"60801","name":"Tamworth Airport","lat":-31.1,"lon":150.8,"regions":["Northern NSW"]},
{"id":"N95765","st":"N","wmo":"95765","prod":"60801","name":"Sydney Olympic Park","lat":-33.8,"lon":151.1,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N95766","st":"N","wmo":"95766","prod":"60801","name":"Sydney Harbour","lat":-33.8,"lon":151.3,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N95767","st":"N","wmo":"95767","prod":"60801","name":"Lake Macquarie - Cooranbong","lat":-33.1,"lon":151.5,"regions":["Sydney & central NSW"]},
{"id":"N95768","st":"N","wmo":"95768","prod":"60801","name":"North Head","lat":-33.8,"lon":151.3,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N95770","st":"N","wmo":"95770","prod":"60801","name":"Norah Head","lat":-33.3,"lon":151.6,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N95771","st":"N","wmo":"95771","prod":"60801","name":"Cessnock Airport","lat":-32.8,"lon":151.3,"regions":["Sydney & central NSW"]},
{"id":"N95773","st":"N","wmo":"95773","prod":"60801","name":"Armidale Airport","lat":-30.5,"lon":151.6,"regions":["Northern NSW"]},
{"id":"N95774","st":"N","wmo":"95774","prod":"60801","name":"Mangrove Mountain","lat":-33.3,"lon":151.2,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N95784","st":"N","wmo":"95784","prod":"60801","name":"Taree Airport","lat":-31.9,"lon":152.5,"regions":["Northern NSW"]},
{"id":"N95869","st":"N","wmo":"95869","prod":"60801","name":"Deniliquin","lat":-35.6,"lon":144.9,"regions":["Southern NSW & ACT"]},
{"id":"N95896","st":"N","wmo":"95896","prod":"60801","name":"Albury","lat":-36.1,"lon":147.0,"regions":["Victoria inland"]},
{"id":"N95908","st":"N","wmo":"95908","prod":"60801","name":"Thredbo Village","lat":-36.5,"lon":148.3,"regions":["Victoria inland"]},
{"id":"N95909","st":"N","wmo":"95909","prod":"60801","name":"Thredbo Top Station","lat":-36.5,"lon":148.3,"regions":["Victoria inland"]},
{"id":"N95916","st":"N","wmo":"95916","prod":"60801","name":"Cabramurra","lat":-35.9,"lon":148.4,"regions":["Southern NSW & ACT","Victoria inland"]},
{"id":"N95925","st":"N","wmo":"95925","prod":"60801","name":"Mount Ginini","lat":-35.5,"lon":148.8,"regions":["Southern NSW & ACT","Victoria inland"]},
{"id":"N95935","st":"N","wmo":"95935","prod":"60801","name":"Narooma","lat":-36.2,"lon":150.1,"regions":["Southern NSW & ACT"]},
{"id":"N95937","st":"N","wmo":"95937","prod":"60801","name":"Moruya Airport","lat":-35.9,"lon":150.1,"regions":["Southern NSW & ACT"]},
{"id":"N95940","st":"N","wmo":"95940","prod":"60801","name":"Point Perpendicular","lat":-35.1,"lon":150.8,"regions":["Southern NSW & ACT"]},
{"id":"N99012","st":"N","wmo":"99012","prod":"60801","name":"PORTABLE NPWS NSW06","lat":-35.7,"lon":148.4,"regions":["Southern NSW & ACT","Victoria inland"]},
{"id":"N99071","st":"N","wmo":"99071","prod":"60801","name":"PORTABLE RFSNSW01","lat":-33.6,"lon":151.0,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N99072","st":"N","wmo":"99072","prod":"60801","name":"PORTABLE RFSNSW02","lat":-34.7,"lon":148.8,"regions":["Southern NSW & ACT"]},
{"id":"N99106","st":"N","wmo":"99106","prod":"60801","name":"PORTABLE RFSNSW03","lat":-35.8,"lon":149.3,"regions":["Southern NSW & ACT"]},
{"id":"N99118","st":"N","wmo":"99118","prod":"60801","name":"PORTABLE RFSNSW09","lat":-32.0,"lon":152.0,"regions":["Northern NSW","Sydney & central NSW"]},
{"id":"N99129","st":"N","wmo":"99129","prod":"60801","name":"PORTABLE WN01 (Water NSW)","lat":-34.3,"lon":150.6,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N99143","st":"N","wmo":"99143","prod":"60801","name":"PORTABLE NPWS NSW04","lat":-36.8,"lon":148.6,"regions":["Victoria inland"]},
{"id":"N99145","st":"N","wmo":"99145","prod":"60801","name":"ACT PCS1","lat":-35.2,"lon":149.1,"regions":["Southern NSW & ACT"]},
{"id":"N99146","st":"N","wmo":"99146","prod":"60801","name":"ACT PCS2","lat":-35.3,"lon":149.0,"regions":["Southern NSW & ACT"]},
{"id":"N99152","st":"N","wmo":"99152","prod":"60801","name":"PORTABLE NPWS NSW05","lat":-33.8,"lon":150.6,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N99388","st":"N","wmo":"99388","prod":"60801","name":"Harden RF68 (RFS)","lat":-34.6,"lon":148.4,"regions":["Southern NSW & ACT"]},
{"id":"N99390","st":"N","wmo":"99390","prod":"60801","name":"Bellingen RF70 (RFS)","lat":-30.4,"lon":152.9,"regions":["Northern NSW"]},
{"id":"N99393","st":"N","wmo":"99393","prod":"60801","name":"Deer Vale RF73 (RFS)","lat":-30.4,"lon":152.5,"regions":["Northern NSW"]},
{"id":"N99394","st":"N","wmo":"99394","prod":"60801","name":"Deua River RF74 (RFS)","lat":-35.8,"lon":150.0,"regions":["Southern NSW & ACT"]},
{"id":"N99597","st":"N","wmo":"99597","prod":"60801","name":"Tumut RF60 (RFS)","lat":-35.3,"lon":148.2,"regions":["Southern NSW & ACT","Victoria inland"]},
{"id":"N99598","st":"N","wmo":"99598","prod":"60801","name":"PORTABLE RFSNSW59","lat":-35.7,"lon":148.0,"regions":["Southern NSW & ACT","Victoria inland"]},
{"id":"N99753","st":"N","wmo":"99753","prod":"60801","name":"PORTABLE RFSNSW11","lat":-29.6,"lon":152.5,"regions":["Northern NSW"]},
{"id":"N99762","st":"N","wmo":"99762","prod":"60801","name":"Tidbinbilla","lat":-35.5,"lon":148.9,"regions":["Southern NSW & ACT","Victoria inland"]},
{"id":"N99763","st":"N","wmo":"99763","prod":"60801","name":"Mullion","lat":-35.1,"lon":148.8,"regions":["Southern NSW & ACT"]},
{"id":"N99764","st":"N","wmo":"99764","prod":"60801","name":"Kowen Forest","lat":-35.3,"lon":149.3,"regions":["Southern NSW & ACT"]},
{"id":"N99765","st":"N","wmo":"99765","prod":"60801","name":"Gudgenby","lat":-35.7,"lon":149.0,"regions":["Southern NSW & ACT","Victoria inland"]},
{"id":"N99786","st":"N","wmo":"99786","prod":"60801","name":"PORTABLE RFSNSW15","lat":-29.1,"lon":152.5,"regions":["Northern NSW","South-East Queensland"]},
{"id":"N99791","st":"N","wmo":"99791","prod":"60801","name":"Bidgeemia RF52 (RFS)","lat":-35.4,"lon":146.4,"regions":["Victoria inland"]},
{"id":"N99793","st":"N","wmo":"99793","prod":"60801","name":"PORTABLE RFSNSW54","lat":-28.9,"lon":153.1,"regions":["Northern NSW","South-East Queensland"]},
{"id":"N99825","st":"N","wmo":"99825","prod":"60801","name":"PORTABLE RFSNSW58","lat":-34.1,"lon":149.6,"regions":["Southern NSW & ACT","Sydney & central NSW"]},
{"id":"N99946","st":"N","wmo":"99946","prod":"60801","name":"ACT PCS3","lat":-35.4,"lon":149.3,"regions":["Southern NSW & ACT"]},
{"id":"N99998","st":"N","wmo":"99998","prod":"60801","name":"Henty RF51 (RFS)","lat":-35.5,"lon":147.0,"regions":["Victoria inland"]},
{"id":"N99999","st":"N","wmo":"99999","prod":"60801","name":"PORTABLE NPWS NSW02","lat":-33.1,"lon":150.1,"regions":["Sydney & central NSW"]},
{"id":"Q94142","st":"Q","wmo":"94142","prod":"60801","name":"Cowley Beach (Defence)","lat":-17.7,"lon":146.1,"regions":["North Queensland"]},
{"id":"Q94280","st":"Q","wmo":"94280","prod":"60801","name":"Innisfail Aero","lat":-17.6,"lon":146.0,"regions":["North Queensland"]},
{"id":"Q94284","st":"Q","wmo":"94284","prod":"60801","name":"Arlington Reef","lat":-16.7,"lon":146.1,"regions":["North Queensland"]},
{"id":"Q94285","st":"Q","wmo":"94285","prod":"60801","name":"Low Isles","lat":-16.4,"lon":145.6,"regions":["North Queensland"]},
{"id":"Q94287","st":"Q","wmo":"94287","prod":"60801","name":"Cairns","lat":-16.9,"lon":145.7,"regions":["North Queensland"]},
{"id":"Q94288","st":"Q","wmo":"94288","prod":"60801","name":"Cairns Racecourse","lat":-16.9,"lon":145.7,"regions":["North Queensland"]},
{"id":"Q94352","st":"Q","wmo":"94352","prod":"60801","name":"Mackay Racecourse","lat":-21.2,"lon":149.2,"regions":["North Queensland"]},
{"id":"Q94360","st":"Q","wmo":"94360","prod":"60801","name":"Collinsville","lat":-20.6,"lon":147.8,"regions":["North Queensland"]},
{"id":"Q94365","st":"Q","wmo":"94365","prod":"60801","name":"Proserpine Airport","lat":-20.5,"lon":148.6,"regions":["North Queensland"]},
{"id":"Q94367","st":"Q","wmo":"94367","prod":"60801","name":"Mackay","lat":-21.1,"lon":149.2,"regions":["North Queensland"]},
{"id":"Q94368","st":"Q","wmo":"94368","prod":"60801","name":"Hamilton Island","lat":-20.4,"lon":149.0,"regions":["North Queensland"]},
{"id":"Q94397","st":"Q","wmo":"94397","prod":"60801","name":"Moranbah Airport","lat":-22.1,"lon":148.1,"regions":["North Queensland"]},
{"id":"Q94418","st":"Q","wmo":"94418","prod":"60801","name":"Canungra (Defence)","lat":-28.0,"lon":153.2,"regions":["Northern NSW","South-East Queensland"]},
{"id":"Q94419","st":"Q","wmo":"94419","prod":"60801","name":"Greenbank (Defence)","lat":-27.7,"lon":153.0,"regions":["Northern NSW","South-East Queensland"]},
{"id":"Q94420","st":"Q","wmo":"94420","prod":"60801","name":"Tin Can Bay (Defence)","lat":-25.9,"lon":153.0,"regions":["South-East Queensland"]},
{"id":"Q94542","st":"Q","wmo":"94542","prod":"60801","name":"Dalby","lat":-27.2,"lon":151.3,"regions":["South-East Queensland"]},
{"id":"Q94549","st":"Q","wmo":"94549","prod":"60801","name":"Kingaroy","lat":-26.6,"lon":151.8,"regions":["South-East Queensland"]},
{"id":"Q94552","st":"Q","wmo":"94552","prod":"60801","name":"Oakey","lat":-27.4,"lon":151.7,"regions":["South-East Queensland"]},
{"id":"Q94553","st":"Q","wmo":"94553","prod":"60801","name":"Applethorpe","lat":-28.6,"lon":152.0,"regions":["South-East Queensland"]},
{"id":"Q94555","st":"Q","wmo":"94555","prod":"60801","name":"Warwick","lat":-28.2,"lon":152.1,"regions":["South-East Queensland"]},
{"id":"Q94561","st":"Q","wmo":"94561","prod":"60801","name":"Redland (Alexandra Hills)","lat":-27.5,"lon":153.2,"regions":["South-East Queensland"]},
{"id":"Q94562","st":"Q","wmo":"94562","prod":"60801","name":"Gatton","lat":-27.5,"lon":152.3,"regions":["South-East Queensland"]},
{"id":"Q94566","st":"Q","wmo":"94566","prod":"60801","name":"Gympie","lat":-26.2,"lon":152.6,"regions":["South-East Queensland"]},
{"id":"Q94567","st":"Q","wmo":"94567","prod":"60801","name":"Maryborough","lat":-25.5,"lon":152.7,"regions":["South-East Queensland"]},
{"id":"Q94568","st":"Q","wmo":"94568","prod":"60801","name":"Amberley","lat":-27.6,"lon":152.7,"regions":["South-East Queensland"]},
{"id":"Q94569","st":"Q","wmo":"94569","prod":"60801","name":"Sunshine Coast Airport","lat":-26.6,"lon":153.1,"regions":["South-East Queensland"]},
{"id":"Q94570","st":"Q","wmo":"94570","prod":"60801","name":"Tewantin","lat":-26.4,"lon":153.0,"regions":["South-East Queensland"]},
{"id":"Q94575","st":"Q","wmo":"94575","prod":"60801","name":"Archerfield","lat":-27.6,"lon":153.0,"regions":["Northern NSW","South-East Queensland"]},
{"id":"Q94576","st":"Q","wmo":"94576","prod":"60801","name":"Brisbane","lat":-27.5,"lon":153.0,"regions":["South-East Queensland"]},
{"id":"Q94578","st":"Q","wmo":"94578","prod":"60801","name":"Brisbane Airport","lat":-27.4,"lon":153.1,"regions":["South-East Queensland"]},
{"id":"Q94580","st":"Q","wmo":"94580","prod":"60801","name":"Gold Coast Seaway","lat":-27.9,"lon":153.4,"regions":["Northern NSW","South-East Queensland"]},
{"id":"Q94584","st":"Q","wmo":"94584","prod":"60801","name":"Double Island Point","lat":-25.9,"lon":153.2,"regions":["South-East Queensland"]},
{"id":"Q94590","st":"Q","wmo":"94590","prod":"60801","name":"Inner Beacon","lat":-27.3,"lon":153.2,"regions":["South-East Queensland"]},
{"id":"Q94591","st":"Q","wmo":"94591","prod":"60801","name":"Banana Bank","lat":-27.5,"lon":153.3,"regions":["South-East Queensland"]},
{"id":"Q94592","st":"Q","wmo":"94592","prod":"60801","name":"Coolangatta","lat":-28.2,"lon":153.5,"regions":["Northern NSW","South-East Queensland"]},
{"id":"Q94593","st":"Q","wmo":"94593","prod":"60801","name":"Point Lookout","lat":-27.4,"lon":153.5,"regions":["South-East Queensland"]},
{"id":"Q94594","st":"Q","wmo":"94594","prod":"60801","name":"Cape Moreton","lat":-27.0,"lon":153.5,"regions":["South-East Queensland"]},
{"id":"Q95286","st":"Q","wmo":"95286","prod":"60801","name":"Mareeba","lat":-17.1,"lon":145.4,"regions":["North Queensland"]},
{"id":"Q95292","st":"Q","wmo":"95292","prod":"60801","name":"South Johnstone","lat":-17.6,"lon":146.0,"regions":["North Queensland"]},
{"id":"Q95367","st":"Q","wmo":"95367","prod":"60801","name":"Mackay Airport","lat":-21.2,"lon":149.2,"regions":["North Queensland"]},
{"id":"Q95529","st":"Q","wmo":"95529","prod":"60801","name":"Miles","lat":-26.7,"lon":150.2,"regions":["South-East Queensland"]},
{"id":"Q95543","st":"Q","wmo":"95543","prod":"60801","name":"Gayndah","lat":-25.6,"lon":151.6,"regions":["South-East Queensland"]},
{"id":"Q95551","st":"Q","wmo":"95551","prod":"60801","name":"Toowoomba","lat":-27.5,"lon":151.9,"regions":["South-East Queensland"]},
{"id":"Q95565","st":"Q","wmo":"95565","prod":"60801","name":"Hervey Bay","lat":-25.3,"lon":152.9,"regions":["South-East Queensland"]},
{"id":"Q95566","st":"Q","wmo":"95566","prod":"60801","name":"Beerburrum","lat":-27.0,"lon":153.0,"regions":["South-East Queensland"]},
{"id":"Q95572","st":"Q","wmo":"95572","prod":"60801","name":"Nambour","lat":-26.6,"lon":152.9,"regions":["South-East Queensland"]},
{"id":"Q95575","st":"Q","wmo":"95575","prod":"60801","name":"Beaudesert AWS","lat":-28.0,"lon":153.0,"regions":["Northern NSW","South-East Queensland"]},
{"id":"Q99083","st":"Q","wmo":"99083","prod":"60801","name":"PORTABLE QFDB BR","lat":-27.2,"lon":153.0,"regions":["South-East Queensland"]},
{"id":"Q99122","st":"Q","wmo":"99122","prod":"60801","name":"PORTABLE QFDI (Inglewood)","lat":-28.4,"lon":151.1,"regions":["South-East Queensland"]},
{"id":"Q99123","st":"Q","wmo":"99123","prod":"60801","name":"PORTABLE QFDJ (North Tamborine)","lat":-27.9,"lon":153.2,"regions":["Northern NSW","South-East Queensland"]},
{"id":"Q99124","st":"Q","wmo":"99124","prod":"60801","name":"PORTABLE QFDK (Ravenshoe)","lat":-17.6,"lon":145.5,"regions":["North Queensland"]},
{"id":"Q99127","st":"Q","wmo":"99127","prod":"60801","name":"PORTABLE QFDN (Wieambilla)","lat":-27.1,"lon":150.5,"regions":["South-East Queensland"]},
{"id":"Q99128","st":"Q","wmo":"99128","prod":"60801","name":"PORTABLE QFDM (Anduramba)","lat":-27.2,"lon":152.1,"regions":["South-East Queensland"]},
{"id":"Q99435","st":"Q","wmo":"99435","prod":"60801","name":"Wellcamp Airport","lat":-27.6,"lon":151.8,"regions":["South-East Queensland"]},
{"id":"Q99496","st":"Q","wmo":"99496","prod":"60801","name":"North West 10 Beacon","lat":-27.0,"lon":153.2,"regions":["South-East Queensland"]},
{"id":"Q99497","st":"Q","wmo":"99497","prod":"60801","name":"Hope Banks Beacon","lat":-27.4,"lon":153.3,"regions":["South-East Queensland"]},
{"id":"V94107","st":"V","wmo":"94107","prod":"60801","name":"Kerang Airport","lat":-35.8,"lon":143.9,"regions":["Southern NSW & ACT","Victoria inland"]},
{"id":"V94126","st":"V","wmo":"94126","prod":"60801","name":"Warragul (Nilma North)","lat":-38.1,"lon":146.0,"regions":["Victoria coast","Victoria inland"]},
{"id":"V94826","st":"V","wmo":"94826","prod":"60801","name":"Cape Nelson","lat":-38.4,"lon":141.5,"regions":["Victoria coast"]},
{"id":"V94828","st":"V","wmo":"94828","prod":"60801","name":"Portland Airport","lat":-38.3,"lon":141.5,"regions":["Victoria coast"]},
{"id":"V94829","st":"V","wmo":"94829","prod":"60801","name":"Hamilton","lat":-37.6,"lon":142.1,"regions":["Victoria coast","Victoria inland"]},
{"id":"V94830","st":"V","wmo":"94830","prod":"60801","name":"Port Fairy","lat":-38.4,"lon":142.2,"regions":["Victoria coast"]},
{"id":"V94833","st":"V","wmo":"94833","prod":"60801","name":"Mount William","lat":-37.3,"lon":142.6,"regions":["Victoria inland"]},
{"id":"V94834","st":"V","wmo":"94834","prod":"60801","name":"Ararat","lat":-37.3,"lon":143.0,"regions":["Victoria inland"]},
{"id":"V94835","st":"V","wmo":"94835","prod":"60801","name":"Ben Nevis","lat":-37.2,"lon":143.2,"regions":["Victoria inland"]},
{"id":"V94836","st":"V","wmo":"94836","prod":"60801","name":"Stawell","lat":-37.1,"lon":142.7,"regions":["Victoria inland"]},
{"id":"V94837","st":"V","wmo":"94837","prod":"60801","name":"Warrnambool","lat":-38.3,"lon":142.5,"regions":["Victoria coast"]},
{"id":"V94838","st":"V","wmo":"94838","prod":"60801","name":"Hopetoun Airport","lat":-35.7,"lon":142.4,"regions":["Victoria inland"]},
{"id":"V94839","st":"V","wmo":"94839","prod":"60801","name":"Charlton","lat":-36.3,"lon":143.3,"regions":["Victoria inland"]},
{"id":"V94840","st":"V","wmo":"94840","prod":"60801","name":"Mortlake","lat":-38.1,"lon":142.8,"regions":["Victoria coast","Victoria inland"]},
{"id":"V94842","st":"V","wmo":"94842","prod":"60801","name":"Cape Otway","lat":-38.9,"lon":143.5,"regions":["Victoria coast"]},
{"id":"V94843","st":"V","wmo":"94843","prod":"60801","name":"Swan Hill","lat":-35.4,"lon":143.5,"regions":["Victoria inland"]},
{"id":"V94844","st":"V","wmo":"94844","prod":"60801","name":"Kerang","lat":-35.7,"lon":143.9,"regions":["Southern NSW & ACT","Victoria inland"]},
{"id":"V94846","st":"V","wmo":"94846","prod":"60801","name":"Aireys Inlet","lat":-38.5,"lon":144.1,"regions":["Victoria coast","Victoria inland"]},
{"id":"V94847","st":"V","wmo":"94847","prod":"60801","name":"Point Wilson","lat":-38.1,"lon":144.5,"regions":["Victoria coast","Victoria inland"]},
{"id":"V94849","st":"V","wmo":"94849","prod":"60801","name":"Maryborough","lat":-37.1,"lon":143.7,"regions":["Victoria inland"]},
{"id":"V94852","st":"V","wmo":"94852","prod":"60801","name":"Ballarat","lat":-37.5,"lon":143.8,"regions":["Victoria coast","Victoria inland"]},
{"id":"V94853","st":"V","wmo":"94853","prod":"60801","name":"South Channel Island","lat":-38.3,"lon":144.8,"regions":["Victoria coast","Victoria inland"]},
{"id":"V94854","st":"V","wmo":"94854","prod":"60801","name":"Avalon","lat":-38.0,"lon":144.5,"regions":["Victoria coast","Victoria inland"]},
{"id":"V94855","st":"V","wmo":"94855","prod":"60801","name":"Bendigo","lat":-36.7,"lon":144.3,"regions":["Victoria inland"]},
{"id":"V94856","st":"V","wmo":"94856","prod":"60801","name":"Puckapunyal West (Defence)","lat":-37.0,"lon":144.9,"regions":["Victoria coast","Victoria inland"]},
{"id":"V94857","st":"V","wmo":"94857","prod":"60801","name":"Geelong Racecourse","lat":-38.2,"lon":144.4,"regions":["Victoria coast","Victoria inland"]},
{"id":"V94858","st":"V","wmo":"94858","prod":"60801","name":"Puckapunyal-Lyon Hill (Defence)","lat":-36.9,"lon":145.1,"regions":["Victoria coast","Victoria inland"]},
{"id":"V94859","st":"V","wmo":"94859","prod":"60801","name":"Redesdale","lat":-37.0,"lon":144.5,"regions":["Victoria coast","Victoria inland"]},
{"id":"V94860","st":"V","wmo":"94860","prod":"60801","name":"Kilmore Gap","lat":-37.4,"lon":145.0,"regions":["Victoria coast","Victoria inland"]},
{"id":"V94861","st":"V","wmo":"94861","prod":"60801","name":"Echuca","lat":-36.2,"lon":144.8,"regions":["Southern NSW & ACT","Victoria inland"]},
{"id":"V94862","st":"V","wmo":"94862","prod":"60801","name":"Yarrawonga","lat":-36.0,"lon":146.0,"regions":["Southern NSW & ACT","Victoria inland"]},
{"id":"V94863","st":"V","wmo":"94863","prod":"60801","name":"She Oaks","lat":-37.9,"lon":144.1,"regions":["Victoria coast","Victoria inland"]},
{"id":"V94864","st":"V","wmo":"94864","prod":"60801","name":"Coldstream","lat":-37.7,"lon":145.4,"regions":["Victoria coast","Victoria inland"]},
{"id":"V94865","st":"V","wmo":"94865","prod":"60801","name":"Laverton","lat":-37.9,"lon":144.8,"regions":["Victoria coast","Victoria inland"]},
{"id":"V94866","st":"V","wmo":"94866","prod":"60801","name":"Melbourne Airport","lat":-37.7,"lon":144.8,"regions":["Victoria coast","Victoria inland"]},
{"id":"V94870","st":"V","wmo":"94870","prod":"60801","name":"Moorabbin Airport","lat":-38.0,"lon":145.1,"regions":["Victoria coast","Victoria inland"]},
{"id":"V94871","st":"V","wmo":"94871","prod":"60801","name":"Frankston Beach","lat":-38.1,"lon":145.1,"regions":["Victoria coast","Victoria inland"]},
{"id":"V94872","st":"V","wmo":"94872","prod":"60801","name":"Ferny Creek","lat":-37.9,"lon":145.3,"regions":["Victoria coast","Victoria inland"]},
{"id":"V94874","st":"V","wmo":"94874","prod":"60801","name":"Mangalore","lat":-36.9,"lon":145.2,"regions":["Victoria coast","Victoria inland"]},
{"id":"V94875","st":"V","wmo":"94875","prod":"60801","name":"Shepparton","lat":-36.4,"lon":145.4,"regions":["Victoria inland"]},
{"id":"V94876","st":"V","wmo":"94876","prod":"60801","name":"Frankston (Ballam Park)","lat":-38.2,"lon":145.2,"regions":["Victoria coast","Victoria inland"]},
{"id":"V94878","st":"V","wmo":"94878","prod":"60801","name":"Hunters Hill","lat":-36.2,"lon":147.5,"regions":["Victoria inland"]},
{"id":"V94881","st":"V","wmo":"94881","prod":"60801","name":"Eildon Fire Tower","lat":-37.2,"lon":145.8,"regions":["Victoria coast","Victoria inland"]},
{"id":"V94882","st":"V","wmo":"94882","prod":"60801","name":"Lake Eildon","lat":-37.2,"lon":145.9,"regions":["Victoria coast","Victoria inland"]},
{"id":"V94886","st":"V","wmo":"94886","prod":"60801","name":"Pound Creek","lat":-38.6,"lon":145.8,"regions":["Victoria coast","Victoria inland"]},
{"id":"V94889","st":"V","wmo":"94889","prod":"60801","name":"Wangaratta","lat":-36.4,"lon":146.3,"regions":["Victoria inland"]},
{"id":"V94891","st":"V","wmo":"94891","prod":"60801","name":"Latrobe Valley","lat":-38.2,"lon":146.5,"regions":["Victoria coast","Victoria inland"]},
{"id":"V94892","st":"V","wmo":"94892","prod":"60801","name":"Rhyll","lat":-38.5,"lon":145.3,"regions":["Victoria coast","Victoria inland"]},
{"id":"V94893","st":"V","wmo":"94893","prod":"60801","name":"Wilsons Promontory","lat":-39.1,"lon":146.4,"regions":["Victoria coast","Victoria inland"]},
{"id":"V94894","st":"V","wmo":"94894","prod":"60801","name":"Mount Buller","lat":-37.1,"lon":146.4,"regions":["Victoria inland"]},
{"id":"V94898","st":"V","wmo":"94898","prod":"60801","name":"Cerberus","lat":-38.4,"lon":145.2,"regions":["Victoria coast","Victoria inland"]},
{"id":"V94903","st":"V","wmo":"94903","prod":"60801","name":"Falls Creek","lat":-36.9,"lon":147.3,"regions":["Victoria inland"]},
{"id":"V94905","st":"V","wmo":"94905","prod":"60801","name":"Mount Hotham Airport","lat":-37.0,"lon":147.3,"regions":["Victoria inland"]},
{"id":"V94906","st":"V","wmo":"94906","prod":"60801","name":"Mount Hotham","lat":-37.0,"lon":147.1,"regions":["Victoria inland"]},
{"id":"V94908","st":"V","wmo":"94908","prod":"60801","name":"Omeo","lat":-37.1,"lon":147.6,"regions":["Victoria inland"]},
{"id":"V94913","st":"V","wmo":"94913","prod":"60801","name":"Gelantipy","lat":-37.2,"lon":148.3,"regions":["Victoria inland"]},
{"id":"V94920","st":"V","wmo":"94920","prod":"60801","name":"Warracknabeal Airport","lat":-36.3,"lon":142.4,"regions":["Victoria inland"]},
{"id":"V94949","st":"V","wmo":"94949","prod":"60801","name":"Hogan Island","lat":-39.2,"lon":147.0,"regions":["Victoria coast"]},
{"id":"V95822","st":"V","wmo":"95822","prod":"60801","name":"Dartmoor","lat":-37.9,"lon":141.3,"regions":["Victoria coast"]},
{"id":"V95825","st":"V","wmo":"95825","prod":"60801","name":"Casterton","lat":-37.6,"lon":141.3,"regions":["Victoria coast"]},
{"id":"V95826","st":"V","wmo":"95826","prod":"60801","name":"Portland Harbour","lat":-38.3,"lon":141.6,"regions":["Victoria coast"]},
{"id":"V95833","st":"V","wmo":"95833","prod":"60801","name":"Kyabram","lat":-36.3,"lon":145.1,"regions":["Southern NSW & ACT","Victoria inland"]},
{"id":"V95835","st":"V","wmo":"95835","prod":"60801","name":"Longerenong","lat":-36.7,"lon":142.3,"regions":["Victoria inland"]},
{"id":"V95836","st":"V","wmo":"95836","prod":"60801","name":"Tatura","lat":-36.4,"lon":145.3,"regions":["Victoria inland"]},
{"id":"V95837","st":"V","wmo":"95837","prod":"60801","name":"Rutherglen","lat":-36.1,"lon":146.5,"regions":["Victoria inland"]},
{"id":"V95839","st":"V","wmo":"95839","prod":"60801","name":"Horsham","lat":-36.7,"lon":142.2,"regions":["Victoria inland"]},
{"id":"V95840","st":"V","wmo":"95840","prod":"60801","name":"Westmere","lat":-37.7,"lon":142.9,"regions":["Victoria coast","Victoria inland"]},
{"id":"V95843","st":"V","wmo":"95843","prod":"60801","name":"Strathbogie","lat":-36.8,"lon":145.7,"regions":["Victoria inland"]},
{"id":"V95845","st":"V","wmo":"95845","prod":"60801","name":"Mount Gellibrand","lat":-38.2,"lon":143.8,"regions":["Victoria coast","Victoria inland"]},
{"id":"V95864","st":"V","wmo":"95864","prod":"60801","name":"St Kilda Harbour RMYS","lat":-37.9,"lon":145.0,"regions":["Victoria coast","Victoria inland"]},
{"id":"V95866","st":"V","wmo":"95866","prod":"60801","name":"Essendon Airport","lat":-37.7,"lon":144.9,"regions":["Victoria coast","Victoria inland"]},
{"id":"V95872","st":"V","wmo":"95872","prod":"60801","name":"Fawkner Beacon","lat":-37.9,"lon":144.9,"regions":["Victoria coast","Victoria inland"]},
{"id":"V95874","st":"V","wmo":"95874","prod":"60801","name":"Viewbank","lat":-37.7,"lon":145.1,"regions":["Victoria coast","Victoria inland"]},
{"id":"V95881","st":"V","wmo":"95881","prod":"60801","name":"Wonthaggi","lat":-38.6,"lon":145.6,"regions":["Victoria coast","Victoria inland"]},
{"id":"V95890","st":"V","wmo":"95890","prod":"60801","name":"Yarram Airport","lat":-38.6,"lon":146.7,"regions":["Victoria coast","Victoria inland"]},
{"id":"V95896","st":"V","wmo":"95896","prod":"60801","name":"Albury","lat":-36.1,"lon":147.0,"regions":["Victoria inland"]},
{"id":"V95901","st":"V","wmo":"95901","prod":"60801","name":"Mount Baw Baw","lat":-37.8,"lon":146.3,"regions":["Victoria coast","Victoria inland"]},
{"id":"V95907","st":"V","wmo":"95907","prod":"60801","name":"East Sale Airport","lat":-38.1,"lon":147.1,"regions":["Victoria inland"]},
{"id":"V95913","st":"V","wmo":"95913","prod":"60801","name":"Mount Moornapa","lat":-37.7,"lon":147.1,"regions":["Victoria inland"]},
{"id":"V95936","st":"V","wmo":"95936","prod":"60801","name":"Melbourne (Olympic Park)","lat":-37.8,"lon":145.0,"regions":["Victoria coast","Victoria inland"]},
{"id":"V95941","st":"V","wmo":"95941","prod":"60801","name":"Point Cook","lat":-37.9,"lon":144.8,"regions":["Victoria coast","Victoria inland"]},
{"id":"V99813","st":"V","wmo":"99813","prod":"60801","name":"Cressy (CFA)","lat":-38.0,"lon":143.6,"regions":["Victoria coast","Victoria inland"]},
{"id":"V99815","st":"V","wmo":"99815","prod":"60801","name":"Wycheproof (CFA)","lat":-36.1,"lon":143.2,"regions":["Victoria inland"]},
{"id":"V99818","st":"V","wmo":"99818","prod":"60801","name":"Victoria Portable AWS F (CFA)","lat":-37.1,"lon":144.2,"regions":["Victoria coast","Victoria inland"]},
{"id":"V99819","st":"V","wmo":"99819","prod":"60801","name":"Victoria Portable AWS G (CFA)","lat":-37.6,"lon":144.4,"regions":["Victoria coast","Victoria inland"]},
{"id":"V99821","st":"V","wmo":"99821","prod":"60801","name":"Trentham East (CFA)","lat":-37.4,"lon":144.4,"regions":["Victoria coast","Victoria inland"]},
{"id":"V99822","st":"V","wmo":"99822","prod":"60801","name":"Glenburn (CFA)","lat":-37.3,"lon":145.5,"regions":["Victoria coast","Victoria inland"]},
{"id":"V99826","st":"V","wmo":"99826","prod":"60801","name":"Gerangamete (CFA)","lat":-38.4,"lon":143.7,"regions":["Victoria coast","Victoria inland"]},
{"id":"V99827","st":"V","wmo":"99827","prod":"60801","name":"Mt Burnett (CFA)","lat":-38.0,"lon":145.5,"regions":["Victoria coast","Victoria inland"]},
{"id":"V99828","st":"V","wmo":"99828","prod":"60801","name":"O'Shannassy Catchment (Melbourne Water)","lat":-37.6,"lon":145.8,"regions":["Victoria coast","Victoria inland"]},
{"id":"V99901","st":"V","wmo":"99901","prod":"60801","name":"Victoria Portable AWS N (CFA)","lat":-36.0,"lon":144.1,"regions":["Southern NSW & ACT","Victoria inland"]}
]}'''

if __name__ == "__main__":
    main()

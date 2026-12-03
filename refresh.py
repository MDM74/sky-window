#!/usr/bin/env python3
"""Sky Window data refresh.

Pulls 7-day hourly forecasts from four global weather models (via Open-Meteo),
tide heights (Open-Meteo marine) and the latest Bureau of Meteorology station
observations for each flying site (South-East Queensland and New South Wales), then writes
forecast.json for the dashboard page to read.

Run:  python3 refresh.py [output_path]
Stdlib only. Scoring happens in the page, so thresholds can change without
re-running this script.
"""
import json, math, os, re, ssl, sys, time, urllib.error, urllib.request, urllib.parse
from datetime import datetime, timezone, timedelta

TZ = "Australia/Brisbane"
# state: (timezone, BOM observation JSON product, BOM observation page product)
STATES = {
    "qld": ("Australia/Brisbane", "IDQ60901", "IDQ60801"),
    "nsw": ("Australia/Sydney", "IDN60901", "IDN60801"),
}
AEST = timezone(timedelta(hours=10))
DAY_START, DAY_END = 5, 19            # local hours kept (inclusive start, exclusive end)
DAYS = 7
ONLY = [m for m in os.environ.get("SKYWINDOW_MODELS", "").split(",") if m]  # testing: limit models

# ECMWF's 9 km run on Open-Meteo carries no pressure-level data, so ECMWF's upper-air fields
# (850/700 hPa wind, temperature, heights, and the launch-band profile) come from its 0.25 deg run.
UPPER_SOURCE = {"ec": "ecmwf_ifs025"}
UPPER_VARS = ["wind_speed_850hPa", "wind_direction_850hPa", "temperature_850hPa", "temperature_700hPa",
              "geopotential_height_850hPa", "geopotential_height_700hPa",
              "relative_humidity_850hPa", "relative_humidity_700hPa"]
MIN_REFRESH_H = 2.4      # do not refetch if the published forecast is younger than this
STALE_OBS_H = 3          # a station reading older than this is treated as stale
MODELS = [  # (open-meteo id, short key, label)
    ("ecmwf_ifs", "ec", "ECMWF IFS 9 km"),
    ("gfs_global", "gfs", "NOAA GFS"),
    ("icon_global", "icon", "DWD ICON"),
    ("ukmo_global_deterministic_10km", "uk", "UK Met Office 10 km"),
]

# dirs: list of [from_deg, to_deg, label] read clockwise. wind: [min, ideal_lo, ideal_hi, max] km/h
# mode: ridge | thermal | both.  Sources: SAFA National Site Guide (siteguide.org.au) and club pages.
SITES = [
    dict(id="rainbow", name="Rainbow Beach", sub="Carlo Sand Blow", region="Cooloola Coast", lat=-25.9148, lon=153.0996,
         height=90, mode="ridge", dirs=[[0, 67.5, "N–ENE"]], wind=[15, 18, 30, 36], rating="PG2",
         club="Sunshine Coast Free Flyers", url="https://freeflyers.com.au/rainbow-beach/",
         bom=("94584", "Double Island Point"), tide=(-25.905, 153.13), tide_note="Some high tides leave no safe beach landing below launch.",
         note="Site guide lists NNE–ENE; flown from the sand blow in a northerly on 1 Nov 2026, so N is included here.", radar="IDR083"),
    dict(id="teewah", name="Teewah Beach", sub="Coloured sands", region="Cooloola Coast", lat=-26.26887, lon=153.06666,
         height=30, mode="ridge", dirs=[[67.5, 112.5, "E"]], wind=[17, 20, 30, 35], rating="PG2",
         club="Sunshine Coast Free Flyers", url="https://freeflyers.com.au/teewah-beach/",
         bom=("94570", "Tewantin"), tide=(-26.27, 153.10), tide_note="4WD beach access: check tide before driving.", radar="IDR083"),
    dict(id="sunrise", name="Sunrise Beach", sub="Noosa", region="Sunshine Coast", lat=-26.4152, lon=153.1102,
         height=23, mode="ridge", dirs=[[67.5, 112.5, "E"]], wind=[17, 20, 30, 35], rating="All levels (induction required)",
         club="Sunshine Coast Free Flyers", url="https://freeflyers.com.au/sunrise/",
         bom=("94569", "Sunshine Coast Airport"), tide=(-26.415, 153.14), radar="IDR083"),
    dict(id="cartwright", name="Point Cartwright", sub="Buddina", region="Sunshine Coast", lat=-26.68041, lon=153.13835,
         height=22, mode="ridge", dirs=[[112.5, 157.5, "SSE–ESE"]], wind=[17, 20, 30, 35], rating="PG2 (controlled airspace)",
         club="Sunshine Coast Free Flyers", url="https://freeflyers.com.au/carties/",
         bom=("94569", "Sunshine Coast Airport"), note="Full SCFF members only (no visiting or temporary members). Controlled airspace: a Tower Contact Officer must be in place and you must check in every flight."),
    dict(id="moffats", name="Moffat Beach", sub="Caloundra headland", region="Sunshine Coast", lat=-26.790351, lon=153.144828,
         height=12, mode="ridge", dirs=[[0, 22.5, "N–NNE"]], wind=[19, 22, 30, 35], rating="PG4",
         club="Sunshine Coast Free Flyers", url="https://freeflyers.com.au/moffats/",
         bom=("94569", "Sunshine Coast Airport"), note="Cliff launch above rocks with a road directly behind. Self-assessment and a supervised first flight are required; check in every flight."),
    dict(id="kings", name="Kings Beach", sub="Caloundra", region="Sunshine Coast", lat=-26.802527, lon=153.14456,
         height=15, mode="ridge", dirs=[[157.5, 180, "S–SSE"]], wind=[19, 22, 30, 35], rating="Experienced pilots",
         club="Sunshine Coast Free Flyers", url="https://freeflyers.com.au/kings-beach/",
         bom=("94569", "Sunshine Coast Airport"), tide=(-26.805, 153.17), tide_note="Do not fly at high tide: no contingency landing.", note="Low launch above rocks and surf; needs about 12 knots straight on. Check in every flight."),
    dict(id="buchys", name="Buchy's", sub="Gerrards Lookout", region="Sunshine Coast Hinterland", lat=-26.731103, lon=152.901987,
         height=375, mode="both", dirs=[[67.5, 112.5, "ENE–ESE"]], wind=[12, 16, 26, 32], rating="PG2",
         club="Sunshine Coast Free Flyers", url="https://freeflyers.com.au/buchys/",
         bom=("95572", "Nambour"), holfuy="1622"),
    dict(id="towers", name="Towers", sub="Maleny plateau", region="Sunshine Coast Hinterland", lat=-26.778957, lon=152.915607,
         height=463, mode="thermal", dirs=[[0, 45, "N–NE"]], wind=[3, 6, 20, 28], rating="PG4",
         club="Sunshine Coast Free Flyers", url="https://freeflyers.com.au/towers/",
         bom=("95572", "Nambour"), note="Tight, thermic launch and a tricky bombout with powerlines. Sensitive site: carpool from Hovards Rd. No top landing."),
    dict(id="widgee", name="Mt Widgee", sub="West of Gympie", region="Wide Bay", lat=-26.2476, lon=152.361,
         height=620, mode="both", dirs=[[90, 157.5, "E–SSE"]], wind=[12, 16, 26, 32], rating="PG2",
         club="Sunshine Coast Free Flyers", url="https://freeflyers.com.au/widgee/",
         bom=("94566", "Gympie"), bom_alt=[("94549", "Kingaroy")], note="Bombout owner needs 24 hours notice.", radar="IDR083"),
    dict(id="tamborine", name="Mt Tamborine", sub="Tambo launch", region="Gold Coast Hinterland", lat=-27.95028, lon=153.18104,
         height=548, mode="thermal", dirs=[[225, 315, "SW–NW"]], wind=[3, 6, 20, 28], rating="PG4", cta=7500,
         club="Canungra Hang Gliding Club", url="https://siteguide.org.au/Sites/Details/Mt.%20Tamborine",
         bom=("95575", "Beaudesert"), holfuy="1312", note="CHGC members, or visitors accompanied by a CHGC member. PG2 pilots need full safety-officer supervision and may not fly 10am–3pm (Sept–March) unless supervised by a CFI or SSO. UHF radio mandatory. Little room for error between launch and landing."),
    dict(id="beechmont", name="Beechmont", sub="Rosin's Lookout", region="Gold Coast Hinterland", lat=-28.117819, lon=153.201971,
         height=530, mode="both", dirs=[[45, 157.5, "NE–SSE"]], wind=[12, 16, 26, 32], rating="PG2",
         club="Canungra Hang Gliding Club", url="https://siteguide.org.au/Sites/Details/Beechmont%20-%20Rosin's%20Lookout",
         bom=("95575", "Beaudesert"), holfuy="1342", note="CHGC members; visiting pilots need a site briefing from a CHGC safety officer or duty pilot first. UHF radio mandatory. The Big Shelf is the only official bombout."),
    dict(id="hinchies", name="Hinchcliffe's", sub="Flattop", region="Gold Coast Hinterland", lat=-28.07125, lon=153.14554,
         height=527, mode="thermal", dirs=[[90, 180, "E–S"]], wind=[3, 6, 20, 28], rating="PG3", cta=6500,
         club="Canungra Hang Gliding Club", url="https://siteguide.org.au/Sites/Details/Hinchcliffe's%20(Hart's,%20Flattop)",
         bom=("95575", "Beaudesert"), note="CHGC members, or visitors accompanied by a CHGC member. PG2 pilots require direct supervision."),
    dict(id="barney", name="Mt Barney", sub="Scenic Rim (launch unconfirmed)", region="Scenic Rim", lat=-28.2833, lon=152.7000,
         height=1189, height_note="terrain height at the plotted point; launch unconfirmed", mode="thermal", dirs=[], wind=[0, 4, 20, 28], rating="Not a recognised SAFA site",
         club=None, url="https://siteguide.org.au/",
         bom=("95575", "Beaudesert"), note="Area forecast only. Mt Barney is not a listed SAFA flying site: there is no recognised launch, site rules or landing area, and it is inside a national park. Launch direction is unknown, so wind direction is not scored. Do not treat a good score as clearance to fly."),
    dict(id="killarney", name="Killarney", sub="Four launches", region="Darling Downs", lat=-28.22152, lon=152.35104,
         height=1078, height_note="N launch, from terrain model", mode="both", dirs=[[337.5, 45, "N launch (NNW–NE)"], [67.5, 112.5, "E launch"], [112.5, 157.5, "SE launch (ESE–SSE)"], [247.5, 292.5, "W launch (WSW–WNW)"]],
         wind=[12, 16, 28, 34], rating="N PG2 · SE PG3 · E/W PG4",
         club=None, url="https://siteguide.org.au/Sites/Details/Killarney",
         bom=("94555", "Warwick"), live=("FreeFlight Wx: Killarney SE", "https://www.freeflightwx.com/killarney/"),
         note="All launches and landings are on private land run by Wicked Wings: contact the club before visiting."),
    dict(id="wilsons", name="Wilson's", sub="Toowoomba Range", region="Darling Downs", lat=-27.69168, lon=151.99881,
         height=718, mode="thermal", dirs=[[22.5, 67.5, "NE"]], wind=[3, 6, 20, 28], rating="PG4",
         club="Wicked Wings", url="https://siteguide.org.au/Sites/Details/Wilson's",
         bom=("95551", "Toowoomba"), live=("FreeFlight Wx: Wilson's", "https://www.freeflightwx.com/wilsons/")),
    dict(id="mamacreek", name="Ma Ma Creek", sub="Lockyer Valley", region="Darling Downs", lat=-27.63696, lon=152.14366,
         height=366, height_note="from terrain model", mode="both", dirs=[[22.5, 112.5, "NE–E"]], wind=[12, 16, 26, 30], rating="PG2",
         club="Wicked Wings", url="https://siteguide.org.au/Sites/Details/Ma%20Ma%20Creek",
         bom=("94562", "Gatton"), note="Military airspace limits on weekdays; contact Wicked Wings first.", live=("FreeFlight Wx: Ma Ma", "https://www.freeflightwx.com/mama/")),
]

# New South Wales. Sources: SAFA National Site Guide and club pages. Wind ranges are starting estimates (km/h).
NSW_SITES = [
    dict(id="stanwell", name="Stanwell Park", sub="Bald Hill", region="Sydney & Illawarra", lat=-34.2240, lon=150.9971,
         height=180, mode="ridge", dirs=[[90, 202.5, "E–SSW"]], wind=[10, 14, 26, 30], rating="PG4",
         club="FlyStanwell (Stanwell Park HG & PG Club)", url="https://siteguide.org.au/Sites/Details/Stanwell%20Park%20-%20Bald%20Hill",
         bom=("94749", "Bellambi"), radar="IDR033", tide=(-34.226, 151.03), live=("FreeFlight Wx: Stanwell Park", "https://www.freeflightwx.com/stanwell/"),
         note="Club membership needed (3-day membership available). Landing markers must be set out before anyone flies."),
    dict(id="longreef", name="Long Reef", sub="Northern Beaches", region="Sydney & Illawarra", lat=-33.7418, lon=151.3140,
         height=30, mode="ridge", dirs=[[22.5, 67.5, "NE face"], [135, 180, "SE face (S–SE)"]], wind=[15, 18, 30, 35],
         rating="NE PG2 · SE PG2/3 supervised", club="Sydney Paragliding & Hang Gliding Club",
         url="https://siteguide.org.au/Sites/Details/Long%20Reef%20NE", bom=("95768", "North Head"), radar="IDR713",
         tide=(-33.742, 151.34)),
    dict(id="hill60", name="Hill 60", sub="Port Kembla", region="Sydney & Illawarra", lat=-34.4915, lon=150.9173,
         height=60, mode="ridge", dirs=[[22.5, 67.5, "NE"]], wind=[15, 18, 30, 35], rating="PG2",
         club="Local schools (Adventure Paragliding, HangglideOz)", url="https://siteguide.org.au/Sites/Details/Hill%2060",
         bom=("94749", "Bellambi"), radar="IDR033",
         note="Some local residents want flying here stopped: keep well clear of houses and follow the site guide exactly. Mainly a hang gliding site. The afternoon NE sea breeze can reach 25 knots; talk to locals first."),
    dict(id="blackheath", name="Mt Blackheath", sub="Blue Mountains", region="Blue Mountains", lat=-33.6437, lon=150.2449,
         height=1040, mode="both", dirs=[[247.5, 292.5, "Main launch (WSW–WNW)"], [0, 45, "North ramp (N–NE)"]],
         wind=[4, 8, 20, 26], rating="PG2–4 supervised · PG5 to 15 kt", club="Blue Mountains Hang Gliding Club",
         url="https://siteguide.org.au/Sites/Details/Mt%20Blackheath", bom=("94743", "Mount Boyce"), radar="IDR713",
         note="Site briefing from a BMHGC safety officer required. Powerful thermals; strong local effects."),
    dict(id="catho", name="Catherine Hill Bay", sub="Catho's", region="Hunter & Central Coast", lat=-33.1513, lon=151.6299,
         height=37, mode="ridge", dirs=[[67.5, 112.5, "ENE–ESE"]], wind=[18, 20, 30, 35], rating="PG2",
         club="Central Coast Sky Surfers", url="https://siteguide.org.au/Sites/Details/Catherine%20Hill%20Bay%20(Catho's)",
         bom=("95770", "Norah Head"), radar="IDR043", tide=(-33.151, 151.66)),
    dict(id="merewether", name="Merewether", sub="Hickson St Lookout, Newcastle", region="Hunter & Central Coast",
         lat=-32.9533, lon=151.7464, height=None, mode="ridge", dirs=[[135, 180, "S–SSE"]], wind=[18, 20, 30, 35],
         rating="S face PG2 · E face PG3 supervised", club="Newcastle Paragliding Club / NHGC",
         url="https://siteguide.org.au/Sites/Details/Merewether%20-%20Hickson%20Street%20Lookout",
         bom=("94774", "Newcastle Nobbys"), radar="IDR043"),
    dict(id="northbrother", name="North Brother", sub="Laurieton", region="Mid North Coast", lat=-31.6572, lon=152.7779,
         height=465, mode="both", dirs=[[22.5, 90, "NNE–E"]], wind=[10, 14, 26, 32], rating="PG4 (PG2/3 via local CFI)",
         club="Mid North Coast Flyers", url="https://siteguide.org.au/Sites/Details/North%20Brother%20Lookout",
         bom=("94799", "Port Macquarie Airport"),
         note="Best early in the day before the sea breeze. Visitors fly with an MNCF member; briefing required."),
    dict(id="bonnyhills", name="Bonny Hills", sub="Grants Headland", region="Mid North Coast", lat=-31.6077, lon=152.8394,
         height=35, mode="ridge", dirs=[[90, 135, "E–SE"]], wind=[15, 18, 28, 33], rating="PG3",
         club="Mid North Coast Flyers", url="https://siteguide.org.au/Sites/Details/Grants%20Headland%20-%20SE%20Bonnys",
         bom=("94799", "Port Macquarie Airport"), tide=(-31.608, 152.87)),
    dict(id="crescent", name="Crescent Head", sub="S and E launches", region="Mid North Coast", lat=-31.1932, lon=152.9790,
         height=None, mode="ridge", dirs=[[90, 135, "E launch (E–SE)"], [135, 180, "S launch (SE–S)"]], wind=[15, 18, 30, 35],
         rating="S launch all levels · E launch experienced", club=None,
         url="https://siteguide.org.au/Sites/Details/Crescent%20Head", bom=("94785", "Kempsey Airport"), bom_rep=False,
         tide=(-31.193, 153.01)),
    dict(id="borah", name="Mt Borah", sub="Manilla", region="North West Slopes", lat=-30.6793, lon=150.6116,
         height=850, mode="thermal", dirs=[[22.5, 67.5, "NE launch"], [67.5, 112.5, "E launch"], [135, 202.5, "S launch"], [225, 315, "W launch"]],
         wind=[3, 6, 20, 28], rating="PG2", club="Manilla Sky Sailors / flymanilla.com",
         url="https://siteguide.org.au/Sites/Details/Manilla%20-%20Mt%20Borah", bom=("95762", "Tamworth Airport"), radar="IDR693",
         note="World-renowned XC site with flatlands in front. The road to the top closes when wet."),
    dict(id="lakegeorge", name="Lake George", sub="Collector launch", region="Southern Tablelands", lat=-34.9699, lon=149.3748,
         height=910, mode="both", dirs=[[67.5, 112.5, "E"]], wind=[12, 16, 26, 32], rating="PG2",
         club="ACT Hang Gliding & Paragliding Association", url="https://siteguide.org.au/Sites/Details/Lake%20George%20(Collector)",
         bom=("95716", "Goulburn Airport"), radar="IDR403",
         note="Private land: check in with the QR codes at the top and bottom gates.", live=("FreeFlight Wx: Lake George", "https://www.freeflightwx.com/acthpa/lakegeorge/")),
]
for _s in NSW_SITES:
    _s["state"] = "nsw"
SITES = SITES + NSW_SITES

VARS = ["wind_speed_10m", "wind_direction_10m", "wind_speed_80m", "wind_direction_80m", "wind_gusts_10m", "temperature_2m", "dew_point_2m",
        "cloud_cover_low", "cloud_cover", "precipitation", "precipitation_probability", "cape", "lifted_index",
        "boundary_layer_height", "shortwave_radiation", "wind_speed_850hPa", "wind_direction_850hPa",
        "temperature_850hPa", "temperature_700hPa", "geopotential_height_850hPa", "geopotential_height_700hPa",
        "cloud_cover_mid", "cloud_cover_high", "relative_humidity_850hPa", "relative_humidity_700hPa"]
SHORT = dict(wind_speed_10m="ws", wind_direction_10m="wd", wind_speed_80m="ws80", wind_direction_80m="wd80", wind_gusts_10m="wg", temperature_2m="t", dew_point_2m="td",
             cloud_cover_low="lcc", cloud_cover="cc", precipitation="pr", precipitation_probability="pp", cape="cape",
             boundary_layer_height="blh", shortwave_radiation="sw", wind_speed_850hPa="w850", wind_direction_850hPa="d850",
             temperature_850hPa="t850", temperature_700hPa="t700", geopotential_height_850hPa="z850", geopotential_height_700hPa="z700",
             lifted_index="li", cloud_cover_mid="mcc", cloud_cover_high="hcc", relative_humidity_850hPa="rh850", relative_humidity_700hPa="rh700")
DIRVARS = {"wd", "d850", "wd80"}
DIRSPEED = {"wd": "wind_speed_10m", "d850": "wind_speed_850hPa", "wd80": "wind_speed_80m"}
MVARS = ("ws", "wd", "wg", "pr", "blh", "cape", "lcc", "ws80", "wd80")

# Coastal ridge sites: score on the 80 m model wind. Checked 31 Oct - 3 Nov 2026 against exposed BOM
# stations (Double Island Pt 96 m, Norah Head, Cape Moreton, Bellambi, North Head): the models' 10 m
# wind on coastal land cells read 1.2-2x too light, the 80 m wind was close to observed (ratio ~0.85-1.2).
# Models without an 80 m level (UKMO) are scaled from 10 m by the other models' 80/10 m ratio that hour.
COAST_LEVEL = 80
DEFAULT_80_10 = 1.4

# Wind at launch height: for hill launches (>= INLAND_MIN m above sea level) the 10 m model wind
# describes the model's smoothed ground, not an exposed launch. We build a vertical wind profile from
# the 10 m wind plus pressure-level winds (with their heights) and average it over the band pilots fly
# in, from launch height to BAND_TOP m above launch.
INLAND_MIN = 200
BAND_TOP = 300
LEVELS = [1000, 975, 950, 925, 900, 850]
LVARS = [f"{v}_{l}hPa" for l in LEVELS for v in ("wind_speed", "wind_direction", "geopotential_height")] + ["wind_speed_10m", "wind_direction_10m"]


def uv(spd, d):
    return -spd * math.sin(math.radians(d)), -spd * math.cos(math.radians(d))


def band_wind(launch, prof):
    """prof: list of (height_asl, u, v) sorted by height. Returns (speed, dir) averaged over the band."""
    if len(prof) < 2:
        return None, None
    us = vs = 0.0; n = 0
    for dz in range(0, BAND_TOP + 1, 50):
        z = launch + dz
        lo = max((p for p in prof if p[0] <= z), key=lambda p: p[0], default=prof[0])
        hi = min((p for p in prof if p[0] >= z), key=lambda p: p[0], default=prof[-1])
        if hi[0] == lo[0]:
            u, v = lo[1], lo[2]
        else:
            f = (z - lo[0]) / (hi[0] - lo[0]); u = lo[1] + f * (hi[1] - lo[1]); v = lo[2] + f * (hi[2] - lo[2])
        us += u; vs += v; n += 1
    u, v = us / n, vs / n
    spd = math.hypot(u, v)
    d = (math.degrees(math.atan2(-u, -v)) + 360) % 360
    return round(spd, 1), round(d)


def fetch_levels(sites, tz):
    """Pressure-level winds for hill launches only (keeps the API call budget down)."""
    idx = [i for i, s in enumerate(sites) if (s.get("height") or 0) >= INLAND_MIN]
    out = {}
    if not idx:
        return idx, out
    lats = ",".join(str(sites[i]["lat"]) for i in idx)
    lons = ",".join(str(sites[i]["lon"]) for i in idx)
    for mid, key, _ in MODELS:
        if ONLY and key not in ONLY:
            continue
        q = urllib.parse.urlencode(dict(latitude=lats, longitude=lons, hourly=",".join(LVARS), models=UPPER_SOURCE.get(key, mid),
                                        timezone=tz, forecast_days=DAYS, wind_speed_unit="kmh"))
        try:
            data = get_json("https://api.open-meteo.com/v1/forecast?" + q)
            out[key] = data if isinstance(data, list) else [data]
        except Exception as e:
            print("levels failed", key, e, file=sys.stderr)
    return idx, out


def launch_series(site, d):
    """Band-averaged wind for every hour of one model's response d (or None)."""
    h = d.get("hourly", {}); launch = site["height"]
    n = len(h.get("time", []))
    sp, dr = [], []
    for i in range(n):
        prof = []
        w10, d10 = h.get("wind_speed_10m", [None] * n)[i], h.get("wind_direction_10m", [None] * n)[i]
        if w10 is not None and d10 is not None:
            prof.append((launch + 10, *uv(w10, d10)))  # 10 m wind sits at the bottom of the band
        for l in LEVELS:
            z = h.get(f"geopotential_height_{l}hPa", [None] * n)[i]
            w = h.get(f"wind_speed_{l}hPa", [None] * n)[i]
            dd = h.get(f"wind_direction_{l}hPa", [None] * n)[i]
            if None in (z, w, dd) or z <= launch + 10:
                continue  # levels at or below the launch are skipped (often below ground in the model)
            prof.append((z, *uv(w, dd)))
        prof.sort()
        a, b = band_wind(launch, prof) if len(prof) >= 2 else (None, None)
        sp.append(a); dr.append(b)
    return sp, dr


def ssl_ctx():
    for p in (os.environ.get("SSL_CERT_FILE"), "/root/.ccr/ca-bundle.crt"):
        if p and os.path.exists(p):
            return ssl.create_default_context(cafile=p)
    return ssl.create_default_context()


CTX = ssl_ctx()


def get_json(url, tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "SkyWindow/1.0 (paragliding dashboard)"})
            with urllib.request.urlopen(req, timeout=60, context=CTX) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:  # noqa
            err = e
            time.sleep(2 + 3 * i)
    raise RuntimeError(f"fetch failed: {url[:120]}… {err}")


def r1(x, nd=1):
    return None if x is None else round(x, nd)


def vec_mean(dirs, speeds):
    u = v = 0.0; n = 0
    for d, s in zip(dirs, speeds):
        if d is None:
            continue
        w = s if s else 1.0
        u += w * math.sin(math.radians(d)); v += w * math.cos(math.radians(d)); n += 1
    if not n:
        return None
    return round((math.degrees(math.atan2(u, v)) + 360) % 360)


def fetch_models(sites, tz):
    lats = ",".join(str(s["lat"]) for s in sites)
    lons = ",".join(str(s["lon"]) for s in sites)
    out = {}
    for mid, key, _ in MODELS:
        if ONLY and key not in ONLY:
            continue
        q = urllib.parse.urlencode(dict(latitude=lats, longitude=lons, hourly=",".join(VARS), models=mid,
                                        timezone=tz, forecast_days=DAYS, wind_speed_unit="kmh"))
        try:
            data = get_json("https://api.open-meteo.com/v1/forecast?" + q)
            if isinstance(data, dict):
                data = [data]
            out[key] = data
        except Exception as e:
            print("model failed", key, e, file=sys.stderr)
            continue
        if key in UPPER_SOURCE:
            q2 = urllib.parse.urlencode(dict(latitude=lats, longitude=lons, hourly=",".join(UPPER_VARS), models=UPPER_SOURCE[key],
                                             timezone=tz, forecast_days=DAYS, wind_speed_unit="kmh"))
            try:
                up = get_json("https://api.open-meteo.com/v1/forecast?" + q2)
                up = up if isinstance(up, list) else [up]
                for d, u in zip(out[key], up):
                    pos = {t: i for i, t in enumerate(u["hourly"]["time"])}
                    for v in UPPER_VARS:
                        src = u["hourly"].get(v) or []
                        d["hourly"][v] = [src[pos[t]] if t in pos and pos[t] < len(src) else None for t in d["hourly"]["time"]]
            except Exception as e:
                print("upper-air failed", key, e, file=sys.stderr)
    return out


def fetch_tides(sites, tz):
    res = {}
    pts = [s for s in sites if s.get("tide")]
    if not pts:
        return res
    q = urllib.parse.urlencode(dict(latitude=",".join(str(s["tide"][0]) for s in pts),
                                    longitude=",".join(str(s["tide"][1]) for s in pts),
                                    hourly="sea_level_height_msl", timezone=tz, forecast_days=DAYS))
    try:
        data = get_json("https://marine-api.open-meteo.com/v1/marine?" + q)
        if isinstance(data, dict):
            data = [data]
        for s, d in zip(pts, data):
            t, h = d["hourly"]["time"], d["hourly"]["sea_level_height_msl"]
            ext = []
            for i in range(1, len(h) - 1):
                if None in (h[i - 1], h[i], h[i + 1]):
                    continue
                if h[i] >= h[i - 1] and h[i] > h[i + 1]:
                    ext.append([t[i], "H", round(h[i], 2)])
                elif h[i] <= h[i - 1] and h[i] < h[i + 1]:
                    ext.append([t[i], "L", round(h[i], 2)])
            res[s["id"]] = dict(ext=ext, series=[[t[i], r1(h[i], 2)] for i in range(len(t))
                                                 if DAY_START <= int(t[i][11:13]) < DAY_END])
    except Exception as e:
        print("tides failed", e, file=sys.stderr)
    return res


def fetch_obs():
    res = {}
    wanted = set()
    for s in SITES:
        prod = STATES[s.get("state", "qld")][1]
        for st in [s["bom"]] + s.get("bom_alt", []):
            wanted.add((prod, st[0]))
    for prod, wmo in sorted(wanted):
        # metro-area stations publish under the x60901 product, the rest of the state under x60801
        d = None
        for pr in (prod, prod.replace("60901", "60801")):
            try:
                d = get_json(f"https://www.bom.gov.au/fwo/{pr}/{pr}.{wmo}.json", tries=1)["observations"]["data"][:8]
                break
            except Exception as e:
                err = e
        try:
            if d is None:
                raise RuntimeError(err)
            res[wmo] = [dict(t=o.get("local_date_time_full"), dir=o.get("wind_dir"), ws=o.get("wind_spd_kmh"),
                             wg=o.get("gust_kmh"), temp=o.get("air_temp"), rh=o.get("rel_hum")) for o in d]
        except Exception as e:
            print("obs failed", wmo, e, file=sys.stderr)
    return res


# ---------------------------------------------------------------------------------------------
# Soundings (for the skew-T on thermal sites): temperature, dew point and height on pressure levels.
# Two models only (ECMWF 0.25 deg and GFS) to stay well inside the Open-Meteo request budget.
SND_MODELS = [("ecmwf_ifs025", [1000, 925, 850, 700, 600, 500]),
              ("gfs_global", [1000, 975, 950, 925, 900, 850, 800, 700, 600, 500])]
SND_LEVELS = [1000, 975, 950, 925, 900, 850, 800, 700, 600, 500]
SND_HOURS = range(7, 18)


def fetch_soundings(sites, tz):
    """{site index: {"lv": levels, "T": [[...]...], "D": ..., "Z": ...}} indexed by hour string."""
    idx = [i for i, s in enumerate(sites) if s["mode"] != "ridge"]
    if not idx:
        return {}
    lats = ",".join(str(sites[i]["lat"]) for i in idx)
    lons = ",".join(str(sites[i]["lon"]) for i in idx)
    per = []
    for mid, lv in SND_MODELS:
        hv = [f"{v}_{l}hPa" for l in lv for v in ("temperature", "dew_point", "geopotential_height")]
        q = urllib.parse.urlencode(dict(latitude=lats, longitude=lons, hourly=",".join(hv), models=mid,
                                        timezone=tz, forecast_days=DAYS))
        try:
            d = get_json("https://api.open-meteo.com/v1/forecast?" + q)
            per.append(d if isinstance(d, list) else [d])
        except Exception as e:
            print("soundings failed", mid, e, file=sys.stderr)
    out = {}
    for j, i in enumerate(idx):
        snd = {}
        for dl in per:
            h = dl[j]["hourly"]
            for k, t in enumerate(h["time"]):
                if int(t[11:13]) not in SND_HOURS:
                    continue
                row = snd.setdefault(t, {})
                for l in SND_LEVELS:
                    vals = (h.get(f"temperature_{l}hPa", [None] * (k + 1))[k], h.get(f"dew_point_{l}hPa", [None] * (k + 1))[k],
                            h.get(f"geopotential_height_{l}hPa", [None] * (k + 1))[k])
                    if None in vals:
                        continue
                    row.setdefault(l, []).append(vals)
        clean = {}
        for t, row in snd.items():
            lv = [l for l in SND_LEVELS if l in row]
            if len(lv) < 4:
                continue
            clean[t] = [[l, round(sum(v[0] for v in row[l]) / len(row[l]), 1), round(sum(v[1] for v in row[l]) / len(row[l]), 1),
                         round(sum(v[2] for v in row[l]) / len(row[l]))] for l in lv]
        out[i] = clean
    return out


# ---------------------------------------------------------------------------------------------
# AusRASP (ausrasp.com): WRF soaring forecasts run by volunteers for the paragliding and hang gliding
# associations (QSA, NSWHPA). Gridded hourly products are read at each thermal site. To keep the load
# on their server small we only download when a new model run is published (checked with one small
# file per region), only for thermal sites, four hours a day, and reuse the last values otherwise.
RASP_BASE = "https://ausrasp.com"
RASP_REGIONS = {"SEQ": "qld", "NSWNORTH": "nsw", "NSWSOUTH": "nsw"}
RASP_HOURS = ["1000", "1200", "1400", "1600"]
RASP_PARAMS = {  # key -> list of stems to try in order (first that exists is used)
    "w": ["wstar_cms", "wstar"],          # thermal updraft velocity
    "pg": ["hglider_pg", "hglider"],       # thermalling height (m above sea level)
    "cb": ["zsfclclmask"],                 # cumulus cloudbase where cu forms (m ASL; SEQ only)
    "cape": ["cape"],
    "st": ["stars"],                       # AusRASP star rating (0-5)
}
RASP_METEOGRAMS = {"tamborine": "Canungra", "beechmont": "Canungra", "hinchies": "Canungra", "widgee": "Widgee",
                   "buchys": "Buchys", "towers": "Buchys", "mamacreek": "MaMa", "killarney": "Killarney",
                   "wilsons": "Wilsons", "borah": "Manilla", "lakegeorge": "Collector", "blackheath": "Blackheath",
                   "stanwell": "Stanwell"}
UA = "SkyWindow/1.0 (+https://github.com/MDM74/sky-window)"


def get_text(url, tries=2):
    err = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=60, context=CTX) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            err = e
        except Exception as e:  # noqa
            err = e
        time.sleep(2 + 3 * i)
    raise RuntimeError(f"fetch failed: {url} {err}")


def rasp_parse(text):
    """Parse a RASP .data grid: header lines then rows, south row first (checked against land/sea)."""
    t = text.split("\n")
    if t and t[0].startswith("---"):
        t = t[1:]
    m = re.search(r"Indexs=\s*(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+Proj=\s*lambert\s+([\d.]+)\s+([\d.]+)\s+([-\d.]+)\s+([-\d.]+)"
                  r"\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)", t[1])
    i1, i2, j1, j2 = map(int, m.groups()[:4])
    dx, dy, t1, t2, slon, clat, clon = map(float, m.groups()[4:])
    mult = float(re.search(r"Mult=\s*([-\d.]+)", t[2]).group(1))
    unit = (re.search(r"Unit=\s*(\S+)", t[2]) or [None, ""])[1]
    day = re.search(r"Day=\s*(\d+)\s+(\d+)\s+(\d+)", t[2]).groups()
    run = re.search(r"\[(\d+)hrFcst@(\d+)z\]", t[0])
    rows = [[float(v) for v in l.split()] for l in t[3:] if l.strip()]
    return dict(nx=i2 - i1 + 1, ny=j2 - j1 + 1, dx=dx, dy=dy, t1=t1, t2=t2, slon=slon, clat=clat, clon=clon,
                mult=mult, unit=unit, rows=rows, date="%04d-%02d-%02d" % tuple(map(int, day)),
                run=(run.group(0) if run else ""))


def rasp_value(g, lat, lon):
    """Nearest grid value at lat/lon (Lambert conformal, grid centred on clat/clon)."""
    R = 6370000.0
    p1, p2 = math.radians(g["t1"]), math.radians(g["t2"])
    n = math.sin(p1) if abs(g["t1"] - g["t2"]) < 1e-6 else \
        math.log(math.cos(p1) / math.cos(p2)) / math.log(math.tan(math.pi / 4 + p2 / 2) / math.tan(math.pi / 4 + p1 / 2))
    F = math.cos(p1) * math.tan(math.pi / 4 + p1 / 2) ** n / n
    rho = lambda la: R * F / math.tan(math.pi / 4 + math.radians(la) / 2) ** n
    th = lambda lo: n * math.radians(lo - g["slon"])
    X = lambda la, lo: rho(la) * math.sin(th(lo))
    Y = lambda la, lo: -rho(la) * math.cos(th(lo))
    x, y = X(lat, lon) - X(g["clat"], g["clon"]), Y(lat, lon) - Y(g["clat"], g["clon"])
    i = round((g["nx"] - 1) / 2 + x / g["dx"])
    j = round((g["ny"] - 1) / 2 + y / g["dy"])
    if not (0 <= i < g["nx"] and 0 <= j < g["ny"]):
        return None
    v = g["rows"][j][i]
    return v / g["mult"] if g["mult"] not in (0, 1) else v


def rasp_region_for(s):
    """Which AusRASP region covers a site (the one where the site sits furthest from the edge)."""
    b = {"SEQ": (-28.96, 149.67, -25.33, 153.80), "NSWNORTH": (-33.62, 147.35, -28.45, 153.52),
         "NSWSOUTH": (-37.31, 145.26, -31.73, 152.04)}
    best, margin = None, 0.15
    for r, (so, we, no, ea) in b.items():
        if RASP_REGIONS[r] != s.get("state", "qld"):
            continue
        m = min(s["lat"] - so, no - s["lat"], s["lon"] - we, ea - s["lon"])
        if m > margin:
            best, margin = r, m
    return best


# ---------------------------------------------------------------------------------------------
# Cross-country route planner. For each thermal site and the next ROUTE_DAYS days it searches the
# AusRASP grid for the furthest point a paraglider could reach between the first usable thermals and
# ~16:45, using a time-dependent fastest-path search:
#   climb   = 0.8 x thermal strength + convergence bonus - 1.1 m/s paraglider circling sink
#   speed   = MacCready average speed in still air (36 km/h glide, 1.25 m/s glide sink) + wind at thermal height
#   blocked = too little lift (climb < 0.3 m/s or usable depth < 400 m; sea counts as no lift),
#             storm cells (CAPE >= 1500 J/kg) and approximate controlled/military airspace circles.
# Confidence per point comes from the margins (climb, depth), sunshine, storm potential and lead time.
ROUTE_DAYS = 4
ROUTE_STEMS = {"dw": ["dwcrit"], "wd": ["blwinddir"], "wsp": ["blwindspd"], "conv": ["wblmaxmin"], "sun": ["sfcsunpct"]}
ROUTE_END_H = 16.75
SINK_PG, VGLIDE, SINK_GLIDE = 1.1, 10.0, 1.25
# Rough no-go circles around major controlled and military airspace (lat, lon, radius km). Approximate:
# real airspace has steps and corridors, so pilots must still check the charts.
AIRSPACE_AVOID = [("Brisbane", -27.384, 153.117, 35), ("Archerfield", -27.570, 153.008, 10), ("Amberley", -27.640, 152.712, 25),
                  ("Gold Coast", -28.164, 153.505, 18), ("Sunshine Coast", -26.603, 153.091, 15), ("Oakey", -27.411, 151.735, 18),
                  ("Sydney", -33.946, 151.177, 45), ("Richmond", -33.600, 150.781, 20), ("Williamtown", -32.795, 151.834, 30),
                  ("Canberra", -35.307, 149.195, 25), ("Tamworth", -31.084, 150.847, 10), ("Nowra", -34.949, 150.537, 20)]


def _lcc_consts(g):
    p1, p2 = math.radians(g["t1"]), math.radians(g["t2"])
    n = math.sin(p1) if abs(g["t1"] - g["t2"]) < 1e-6 else \
        math.log(math.cos(p1) / math.cos(p2)) / math.log(math.tan(math.pi / 4 + p2 / 2) / math.tan(math.pi / 4 + p1 / 2))
    F = math.cos(p1) * math.tan(math.pi / 4 + p1 / 2) ** n / n
    return n, F, 6370000.0


def _lcc_xy(g, lat, lon):
    n, F, R = _lcc_consts(g)
    rho = R * F / math.tan(math.pi / 4 + math.radians(lat) / 2) ** n
    th = n * math.radians(lon - g["slon"])
    return rho * math.sin(th), -rho * math.cos(th)


def rasp_latlon(g, i, j):
    """Inverse of the grid lookup: centre of cell (i, j) as (lat, lon)."""
    n, F, R = _lcc_consts(g)
    xc, yc = _lcc_xy(g, g["clat"], g["clon"])
    X = xc + (i - (g["nx"] - 1) / 2) * g["dx"]
    Y = yc + (j - (g["ny"] - 1) / 2) * g["dy"]
    rho = math.copysign(math.hypot(X, Y), n)
    th = math.atan2(X / rho, -Y / rho)
    lon = g["slon"] + math.degrees(th / n)
    lat = math.degrees(2 * math.atan((R * F / rho) ** (1 / n)) - math.pi / 2)
    return lat, lon


def _km(a, b, c, d):
    return 6371 * 2 * math.asin(math.sqrt(math.sin(math.radians(c - a) / 2) ** 2 +
                                          math.cos(math.radians(a)) * math.cos(math.radians(c)) * math.sin(math.radians(d - b) / 2) ** 2))


def plan_routes(region, grids, sites, day):
    """grids[(hour, key)] -> parsed grid for one region and day. Returns {site id: route dict}."""
    hours = sorted({h for h, _ in grids})
    need = ("w", "dw", "wd", "wsp", "conv")
    hours = [h for h in hours if all((h, k) in grids for k in need)]
    if len(hours) < 2:
        return {}
    g0 = grids[(hours[0], "w")]
    nx, ny = g0["nx"], g0["ny"]
    # cell geometry: lat/lon and true east/north unit vectors in grid coordinates (grid can be rotated)
    ll = [[rasp_latlon(g0, i, j) for i in range(nx)] for j in range(ny)]
    basis = {}
    def bvec(j, i):
        if (j, i) not in basis:
            la, lo = ll[j][i]
            x0, y0 = _lcc_xy(g0, la, lo); xe, ye = _lcc_xy(g0, la, lo + 0.05); xn, yn = _lcc_xy(g0, la + 0.05, lo)
            e = (xe - x0, ye - y0); nn = (xn - x0, yn - y0)
            le, ln_ = math.hypot(*e), math.hypot(*nn)
            basis[(j, i)] = ((e[0] / le, e[1] / le), (nn[0] / ln_, nn[1] / ln_))
        return basis[(j, i)]
    blocked = [[any(_km(ll[j][i][0], ll[j][i][1], a, b) < r for _, a, b, r in AIRSPACE_AVOID) for i in range(nx)] for j in range(ny)]
    wind_kt = grids[(hours[0], "wsp")]["unit"].lower() in ("kt", "knots")

    def val(key, j, i, t):
        hs = [h for h in hours if (h, key) in grids]
        if not hs:
            return None
        if t <= hs[0]:
            a = b = hs[0]
        elif t >= hs[-1]:
            a = b = hs[-1]
        else:
            a = max(h for h in hs if h <= t); b = min(h for h in hs if h >= t)
        va = grids[(a, key)]["rows"][j][i] / (grids[(a, key)]["mult"] if grids[(a, key)]["mult"] not in (0, 1) else 1)
        vb = grids[(b, key)]["rows"][j][i] / (grids[(b, key)]["mult"] if grids[(b, key)]["mult"] not in (0, 1) else 1)
        if key == "wd":  # direction: interpolate on the circle
            if a == b:
                return va
            f = (t - a) / (b - a); d = ((vb - va + 540) % 360) - 180
            return (va + f * d) % 360
        return va if a == b else va + (t - a) / (b - a) * (vb - va)

    def cell(j, i, t):
        w = val("w", j, i, t)
        if grids[(hours[0], "w")].get("stem") == "wstar_cms":
            w = w / 100.0
        dw = val("dw", j, i, t) or 0
        conv = val("conv", j, i, t) or 0
        cape = val("cape", j, i, t) or 0
        bonus = 0.6 if conv >= 100 else 0.3 if conv >= 50 else 0
        fade = 1.0 if t <= 16 else max(0.0, 1 - (t - 16) / 1.0)  # thermals fade after 4 pm
        climb = max(0.0, (0.8 * w + bonus) * fade - SINK_PG)
        wsp = (val("wsp", j, i, t) or 0) * (0.5144 if wind_kt else 1.0)
        return dict(w=w, dw=dw, conv=conv, cape=cape, climb=climb, wsp=wsp, wd=val("wd", j, i, t) or 0,
                    sun=val("sun", j, i, t), cb=val("cb", j, i, t))

    def flyable(c):
        return c["climb"] >= 0.3 and c["dw"] >= 400 and c["cape"] < 1500

    out = {}
    import heapq
    for s in sites:
        # launch cell = nearest grid point
        x, y = _lcc_xy(g0, s["lat"], s["lon"]); xc, yc = _lcc_xy(g0, g0["clat"], g0["clon"])
        si = round((nx - 1) / 2 + (x - xc) / g0["dx"]); sj = round((ny - 1) / 2 + (y - yc) / g0["dy"])
        if not (0 <= si < nx and 0 <= sj < ny):
            continue
        start = None
        for k in range(0, 13):  # 10:00 to 13:00 in 15-minute steps
            t0 = 10 + k * 0.25
            c0 = cell(sj, si, t0)
            if c0["climb"] >= 0.5 and c0["dw"] >= 500 and c0["cape"] < 1500:
                start = t0; break
        if start is None:
            out[s["id"]] = dict(none="Not enough lift at launch for a cross-country flight on this day.")
            continue
        best = {(sj, si): start}; parent = {}
        heap = [(start, sj, si)]
        while heap:
            t, j, i = heapq.heappop(heap)
            if t > best.get((j, i), 99) + 1e-9:
                continue
            c = cell(j, i, t)
            if not flyable(c) and (j, i) != (sj, si):
                continue
            vxc = VGLIDE * c["climb"] / (c["climb"] + SINK_GLIDE)
            # wind blowing TO, in true east/north components
            to = math.radians((c["wd"] + 180) % 360)
            we, wn = c["wsp"] * math.sin(to), c["wsp"] * math.cos(to)
            (ex, ey), (nx_, ny_) = bvec(j, i)
            for dj in (-1, 0, 1):
                for di in (-1, 0, 1):
                    if not dj and not di:
                        continue
                    jj, ii = j + dj, i + di
                    if not (0 <= jj < ny and 0 <= ii < nx) or blocked[jj][ii]:
                        continue
                    gx, gy = di * g0["dx"], dj * g0["dy"]
                    dist = math.hypot(gx, gy)
                    ux, uy = gx / dist, gy / dist
                    # unit step direction in true east/north (solve with the local basis)
                    det = ex * ny_ - nx_ * ey
                    ue, un = (ux * ny_ - nx_ * uy) / det, (ex * uy - ux * ey) / det
                    nrm = math.hypot(ue, un); ue, un = ue / nrm, un / nrm
                    gs = vxc + we * ue + wn * un
                    if gs < 1.5:
                        continue
                    tn = t + dist / gs / 3600
                    if tn > ROUTE_END_H or tn >= best.get((jj, ii), 99):
                        continue
                    cn = cell(jj, ii, tn)
                    if cn["cape"] >= 1500 or (cn["dw"] < 250):
                        continue
                    best[(jj, ii)] = tn; parent[(jj, ii)] = (j, i)
                    heapq.heappush(heap, (tn, jj, ii))
        la0, lo0 = ll[sj][si]
        far = max(best, key=lambda k: (_km(la0, lo0, *ll[k[0]][k[1]]), -best[k]))
        dist_km = _km(la0, lo0, *ll[far[0]][far[1]])
        if dist_km < 8:
            out[s["id"]] = dict(none="Lift too weak or short-lived to leave the launch area.")
            continue
        path = [far]
        while path[-1] in parent:
            path.append(parent[path[-1]])
        path.reverse()
        lead = [1.0, 0.9, 0.8, 0.7][min(day, 3)]
        pts = []
        for k, (j, i) in enumerate(path):
            t = best[(j, i)]; c = cell(j, i, t)
            m1 = min(1, max(0, (c["climb"] - 0.3) / 1.2)); m2 = min(1, max(0, (c["dw"] - 400) / 1100))
            sunf = 1 if (c["sun"] is None or c["sun"] >= 75) else 0.75 if c["sun"] >= 50 else 0.5
            stormf = 0.5 if c["cape"] >= 1000 else 1
            conf = round(lead * sunf * stormf * (0.55 * m1 + 0.45 * m2), 2)
            la, lo = ll[j][i]
            pts.append([round(la, 4), round(lo, 4), round(t, 2), conf, 1 if c["conv"] >= 50 else 0,
                        round(c["climb"], 1), round(c["dw"]), (1 if c["cb"] else 0) if c["cb"] is not None else None,
                        round(c["wd"]), round(c["wsp"] * 3.6)])
        brg = (math.degrees(math.atan2(math.radians(pts[-1][1] - pts[0][1]) * math.cos(math.radians(pts[0][0])),
                                       math.radians(pts[-1][0] - pts[0][0]))) + 360) % 360
        out[s["id"]] = dict(start=round(start, 2), end=pts[-1][2], km=round(dist_km), bearing=round(brg), pts=pts,
                            conf=round(sum(p[3] for p in pts) / len(pts), 2))
    return out


def route_field(grids, hour):
    """A coarse thermal-strength / convergence / cumulus picture of the region for the route maps."""
    if (hour, "w") not in grids:
        return None
    g = grids[(hour, "w")]
    step = max(1, math.ceil(max(g["nx"], g["ny"]) / 45))
    cells = []
    for j in range(0, g["ny"], step):
        for i in range(0, g["nx"], step):
            w = g["rows"][j][i] / (100.0 if g.get("stem") == "wstar_cms" else 1)
            conv = grids[(hour, "conv")]["rows"][j][i] if (hour, "conv") in grids else 0
            cb = grids[(hour, "cb")]["rows"][j][i] if (hour, "cb") in grids else None
            if w < 1 and conv < 50:
                continue  # weak cells are not drawn; skip them to keep routes.json small
            la, lo = rasp_latlon(g, i, j)
            cells.append([round(la, 2), round(lo, 2), round(w, 1), 1 if conv >= 50 else 0])
    return dict(hour=hour, km=round(g["dx"] * step / 1000, 1), cells=cells)


ROUTES, FIELDS = {}, {}   # filled by fetch_rasp; written to routes.json


def fetch_rasp(previous):
    """{site id: {"region", "run", "met", "h": {"YYYY-MM-DDTHH:00": {w, pg, cb, cape, st}}}}"""
    prev_sites = {s["id"]: s.get("rasp") for s in (previous or {}).get("sites", []) if s.get("rasp")}
    out = {}
    for region in RASP_REGIONS:
        sites = [s for s in SITES if s["mode"] != "ridge" and rasp_region_for(s) == region]
        if not sites:
            continue
        try:
            probe = get_text(f"{RASP_BASE}/{region}/OUT+0/FCST/stars.curr.1300lst.d2.data")
            run = (rasp_parse(probe)["date"] + " " + rasp_parse(probe)["run"]) if probe else None
        except Exception as e:
            print("ausrasp unavailable", region, e, file=sys.stderr)
            run = None
        reuse = run and all(prev_sites.get(s["id"], {}).get("run") == run for s in sites)
        if reuse or not run:
            for s in sites:  # keep the last good values (the page ignores dates that have passed)
                if prev_sites.get(s["id"]):
                    out[s["id"]] = prev_sites[s["id"]]
            if not run:
                continue
            if reuse:
                print("ausrasp", region, "unchanged, reusing", run)
                continue
        vals = {s["id"]: {} for s in sites}
        missing = set()  # stems this region does not publish (404 once -> not asked again)
        for day in range(DAYS):
            day_grids = {}
            for hr in RASP_HOURS:
                params = dict(RASP_PARAMS, **(ROUTE_STEMS if day < ROUTE_DAYS else {}))
                for key, stems in params.items():
                    g = None
                    for stem in [x for x in stems if x not in missing]:
                        try:
                            txt = get_text(f"{RASP_BASE}/{region}/OUT+{day}/FCST/{stem}.curr.{hr}lst.d2.data")
                        except Exception as e:
                            print("ausrasp fetch failed", region, day, hr, stem, e, file=sys.stderr)
                            txt = None
                        if txt is None and day == 0:
                            missing.add(stem)
                        if txt:
                            try:
                                g = rasp_parse(txt); g["stem"] = stem
                                break
                            except Exception as e:
                                print("ausrasp parse failed", stem, e, file=sys.stderr)
                    if not g:
                        continue
                    day_grids[(int(hr[:2]), key)] = g
                    if key not in RASP_PARAMS:
                        continue
                    t = f"{g['date']}T{hr[:2]}:00"
                    for s in sites:
                        v = rasp_value(g, s["lat"], s["lon"])
                        if v is None:
                            continue
                        if key == "w" and stem == "wstar_cms":
                            v = v / 100.0  # wstar_cms is in cm/s
                        vals[s["id"]].setdefault(t, {})[key] = round(v, 2) if key in ("w", "st") else round(v)
                time.sleep(0.2)  # be gentle with a volunteer-run server
            if day < ROUTE_DAYS and day_grids:
                date = next(iter(day_grids.values()))["date"]
                try:
                    r = plan_routes(region, day_grids, sites, day)
                    for sid, route in r.items():
                        ROUTES.setdefault(sid, {})[date] = route
                    FIELDS.setdefault(region, {})[date] = route_field(day_grids, 13 if (13, "w") in day_grids else 14)
                except Exception as e:
                    print("route planning failed", region, date, e, file=sys.stderr)
        for s in sites:
            if vals[s["id"]]:
                out[s["id"]] = dict(region=region, run=run, met=RASP_METEOGRAMS.get(s["id"]), h=vals[s["id"]])
        print("ausrasp", region, "updated", run, sum(len(v) for v in vals.values()), "site-hours")
    return out


def obs_age_h(rows, tz):
    """Hours since a station's latest reading (rows carry local station time)."""
    if not rows or not rows[0].get("t"):
        return None
    try:
        from zoneinfo import ZoneInfo
        t = datetime.strptime(rows[0]["t"], "%Y%m%d%H%M%S").replace(tzinfo=ZoneInfo(tz))
        return round((datetime.now(timezone.utc) - t).total_seconds() / 3600, 1)
    except Exception:
        return None


def pick_station(s, obs_page, obs):
    """Primary BOM station unless it is stale or empty; then the first fresh backup."""
    tz = STATES[s.get("state", "qld")][0]
    choices = [s["bom"]] + s.get("bom_alt", [])
    best = None
    for wmo, name in choices:
        rows = obs.get(wmo, [])
        age = obs_age_h(rows, tz)
        cand = dict(id=wmo, name=name, page=obs_page, obs=rows, age_h=age, rep=s.get("bom_rep", True),
                    backup=(wmo != s["bom"][0]))
        if age is not None and age <= STALE_OBS_H:
            return cand
        if best is None or (age is not None and (best["age_h"] is None or age < best["age_h"])):
            best = cand
    return best


def quality_check(data):
    """Return (fatal_problems, warnings). Fatal problems stop the old data being overwritten."""
    fatal, warn = [], []
    by_state = {}
    for s in data["sites"]:
        by_state.setdefault(s["state"], []).append(s)
        n = len(s["t"])
        if n < 60:
            fatal.append(f"{s['id']}: only {n} forecast hours")
            continue
        for k in ("ws", "wd", "t", "pr"):
            miss = sum(v is None for v in s["c"].get(k, [None] * n))
            if miss > n * 0.1:
                fatal.append(f"{s['id']}: {k} missing for {miss}/{n} hours")
        if s.get("wl") and sum(v is None for v in s["c"]["wsl"]) > n * 0.1:
            warn.append(f"{s['id']}: launch-height wind missing for some hours")
        for k, hi in (("ws", 150), ("wsl", 200), ("wg", 220), ("t", 50)):
            vals = [v for v in s["c"].get(k, []) if v is not None]
            if vals and (max(vals) > hi or min(vals) < (-20 if k == "t" else 0)):
                fatal.append(f"{s['id']}: {k} out of range ({min(vals)}..{max(vals)})")
        if s["bom"] is None or s["bom"]["age_h"] is None:
            warn.append(f"{s['id']}: no station observations")
        elif s["bom"]["age_h"] > STALE_OBS_H:
            warn.append(f"{s['id']}: station {s['bom']['name']} last reported {s['bom']['age_h']} h ago")
    ok = [m for m in data["models"] if m["ok"]]
    if len(ok) < 2:
        fatal.append(f"only {len(ok)} weather model(s) returned data")
    for st, group in by_state.items():
        per = {k for s in group for k in s["m"]}
        if len(per) < 2:
            fatal.append(f"{st}: only {len(per)} model(s)")
    return fatal, warn


def build(previous=None):
    obs = fetch_obs()
    try:
        rasp = fetch_rasp(previous)
    except Exception as e:
        print("ausrasp failed", e, file=sys.stderr)
        rasp = {}
    sites_out, ok_models = [], set()
    for state, (tz, _, obs_page) in STATES.items():
        group = [s for s in SITES if s.get("state", "qld") == state]
        if group:
            sites_out += build_state(state, tz, obs_page, group, obs, ok_models)
    for s in sites_out:
        if s["id"] in rasp:
            s["rasp"] = rasp[s["id"]]
    return dict(generated=datetime.now(AEST).isoformat(timespec="minutes"),
                models=[dict(key=k, id=m, label=l, ok=k in ok_models) for m, k, l in MODELS],
                states=[dict(id=k, tz=v[0]) for k, v in STATES.items()],
                sites=sites_out)


def build_state(state, tz, obs_page, sites, obs, ok_models):
    models = fetch_models(sites, tz)
    lidx, levels = fetch_levels(sites, tz)
    tides = fetch_tides(sites, tz)
    snd = fetch_soundings(sites, tz)
    keys = [k for _, k, _ in MODELS if k in models]
    ok_models.update(keys)
    if not keys:
        print("no models for", state, file=sys.stderr)
        return []
    sites_out = []
    for idx, s in enumerate(sites):
        per = {k: models[k][idx] for k in keys}
        ref = per[keys[0]]
        times = ref["hourly"]["time"]
        elev = ref.get("elevation")
        times_out, cons, mod = [], {SHORT[v]: [] for v in VARS}, {k: {sk: [] for sk in MVARS} for k in keys}
        for i, t in enumerate(times):
            if not (DAY_START <= int(t[11:13]) < DAY_END):
                continue
            times_out.append(t)
            for v in VARS:
                sk = SHORT[v]
                vals = [(k, per[k]["hourly"].get(v, [None] * len(times))[i]) for k in keys]
                good = [(k, x) for k, x in vals if x is not None]
                if sk in DIRVARS:
                    spv = DIRSPEED[sk]
                    sp = {k: per[k]["hourly"].get(spv, [None] * len(times))[i] for k in keys}
                    cons[sk].append(vec_mean([x for _, x in good], [sp[k] for k, _ in good]))
                else:
                    cons[sk].append(r1(sum(x for _, x in good) / len(good), 0 if sk in ("cape", "blh", "sw", "z850", "z700", "lcc", "cc", "pp", "mcc", "hcc", "rh850", "rh700") else 1) if good else None)
                if sk in MVARS:
                    for k, x in vals:
                        mod[k][sk].append(None if x is None else (round(x) if sk in ("wd", "blh", "cape", "lcc") else r1(x)))
        # wind in the flying band above a hill launch, per model and as a consensus
        if (s.get("height") or 0) < INLAND_MIN and keys:
            n = len(times_out); ls = {}
            for k in keys:
                ls[k] = (list(mod[k]["ws80"]), list(mod[k]["wd80"]))
            for i in range(n):
                ratios = [mod[k]["ws80"][i] / mod[k]["ws"][i] for k in keys
                          if mod[k]["ws80"][i] is not None and mod[k]["ws"][i] and mod[k]["ws"][i] > 2]
                rat = min(2.5, max(1.0, sum(ratios) / len(ratios))) if ratios else DEFAULT_80_10
                for k in keys:
                    if ls[k][0][i] is None and mod[k]["ws"][i] is not None:
                        ls[k][0][i] = r1(mod[k]["ws"][i] * rat)
                        ls[k][1][i] = mod[k]["wd"][i]
            for k in keys:
                mod[k]["wsl"], mod[k]["wdl"] = ls[k]
            cons["wsl"], cons["wdl"] = [], []
            for i in range(n):
                good = [(ls[k][0][i], ls[k][1][i]) for k in keys if ls[k][0][i] is not None and ls[k][1][i] is not None]
                cons["wsl"].append(r1(sum(g[0] for g in good) / len(good)) if good else None)
                cons["wdl"].append(vec_mean([g[1] for g in good], [g[0] for g in good]) if good else None)
        for k in keys:  # raw 80 m columns are folded into wsl/wdl; drop them to keep the file small
            mod[k].pop("ws80", None); mod[k].pop("wd80", None)
        cons.pop("ws80", None); cons.pop("wd80", None)
        if idx in lidx and levels:
            j = lidx.index(idx)
            ls = {}
            for k in keys:
                if k in levels and j < len(levels[k]):
                    a, b = launch_series(s, levels[k][j])
                    lt = levels[k][j].get("hourly", {}).get("time", [])
                    pos = {t: n for n, t in enumerate(lt)}
                    ls[k] = ([a[pos[t]] if t in pos else None for t in times_out], [b[pos[t]] if t in pos else None for t in times_out])
            if ls:
                for k in keys:
                    mod[k]["wsl"], mod[k]["wdl"] = ls.get(k, ([None] * len(times_out), [None] * len(times_out)))
                cons["wsl"], cons["wdl"] = [], []
                for i in range(len(times_out)):
                    good = [(ls[k][0][i], ls[k][1][i]) for k in ls if ls[k][0][i] is not None and ls[k][1][i] is not None]
                    cons["wsl"].append(r1(sum(g[0] for g in good) / len(good)) if good else None)
                    cons["wdl"].append(vec_mean([g[1] for g in good], [g[0] for g in good]) if good else None)
        o = dict(id=s["id"], name=s["name"], sub=s["sub"], region=s["region"], lat=s["lat"], lon=s["lon"],
                 height=s["height"], height_note=s.get("height_note"), band=(BAND_TOP if (s.get("height") or 0) >= INLAND_MIN else None) if "wsl" in cons else None,
                 wl=("band" if (s.get("height") or 0) >= INLAND_MIN else "coast") if "wsl" in cons else None, elev=elev, mode=s["mode"], dirs=s["dirs"], wind=s["wind"], rating=s["rating"],
                 club=s["club"], url=s["url"], cta=s.get("cta"), note=s.get("note"), holfuy=s.get("holfuy"), live=s.get("live"),
                 state=state, tz=tz, radar=s.get("radar"),
                 bom=pick_station(s, obs_page, obs),
                 tide=tides.get(s["id"]), tide_note=s.get("tide_note"), t=times_out, c=cons, m=mod,
                 snd=snd.get(idx))
        sites_out.append(o)
    return sites_out


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "forecast.json"
    # The workflow tries hourly because GitHub drops many scheduled runs; skip when data is still fresh.
    if not os.environ.get("SKYWINDOW_FORCE") and os.path.exists(out):
        try:
            age = (datetime.now(AEST) - datetime.fromisoformat(json.load(open(out))["generated"])).total_seconds() / 3600
            if 0 <= age < MIN_REFRESH_H:
                print(f"skip: forecast is {age:.1f} h old (refreshes when over {MIN_REFRESH_H} h)")
                sys.exit(0)
        except Exception as e:
            print("could not read existing forecast, refreshing:", e)
    try:
        previous = json.load(open(out))
    except Exception:
        previous = None
    data = build(previous)
    fatal, warn = quality_check(data)
    data["qa"] = dict(warnings=warn)
    for w in warn:
        print("warning:", w)
    if fatal:
        for p in fatal:
            print("QUALITY CHECK FAILED:", p, file=sys.stderr)
        sys.exit("forecast.json not updated: data failed quality checks")
    routes_path = os.path.join(os.path.dirname(os.path.abspath(out)), "routes.json")
    try:
        old_routes = json.load(open(routes_path))
    except Exception:
        old_routes = {}
    today = datetime.now(AEST).strftime("%Y-%m-%d")
    merged = dict(generated=data["generated"], sites={}, fields={},
                  airspace=[dict(name=n, lat=a, lon=b, km=r) for n, a, b, r in AIRSPACE_AVOID],
                  model=dict(sink=SINK_PG, glide_kmh=VGLIDE * 3.6, glide_sink=SINK_GLIDE, end=ROUTE_END_H))
    for sid, days in (old_routes.get("sites") or {}).items():   # carry forward when AusRASP did not change
        merged["sites"][sid] = {d: r for d, r in days.items() if d >= today}
    for reg, days in (old_routes.get("fields") or {}).items():
        merged["fields"][reg] = {d: f for d, f in days.items() if d >= today}
    for sid, days in ROUTES.items():
        merged["sites"][sid] = days
    for reg, days in FIELDS.items():
        merged["fields"][reg] = days
    with open(routes_path, "w") as f:
        json.dump(merged, f, separators=(",", ":"))
    with open(out, "w") as f:
        json.dump(data, f, separators=(",", ":"))
    ok = [m["key"] for m in data["models"] if m["ok"]]
    print(f"wrote {out}: {len(data['sites'])} sites, models {ok}, {os.path.getsize(out)//1024} KB")

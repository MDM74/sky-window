# Sky Window — project notes for Claude

Paragliding forecast dashboard for South-East Queensland and New South Wales, built for a group of
free-flight pilots (Felix and friends). Live at https://mdm74.github.io/sky-window/ (`#qld` / `#nsw`
open a state directly). Owner: Mark (repo MDM74/sky-window). Mark is not a developer: explain changes
in plain language, and keep the public page free of internal notes or "ask Claude" wording.

## How it works

- `refresh.py` (Python stdlib only) fetches data and writes `forecast.json`. Scoring is NOT done here.
- `index.html` is the whole site: one self-contained page (inline CSS/JS, Google Fonts only) that
  reads `forecast.json` and does all scoring in the browser, so thresholds can change without a refresh.
- `.github/workflows/refresh.yml` chains itself: each run refreshes, waits ~2 h 45 min, then dispatches the
  next run (GitHub dropped ~90% of scheduled runs in Nov 2026, leaving data 6–12 h old). The hourly cron is
  only a safety net that restarts the chain; the concurrency group keeps one run active and one waiting.
  Dispatched runs set `SKYWINDOW_FORCE=1`; cron runs skip when data is under `MIN_REFRESH_H` (2.4 h).
  Manual run: Actions tab, or `gh api -X POST repos/MDM74/sky-window/actions/workflows/refresh.yml/dispatches -f ref=main`.
  The page flags data older than 4.5 h.
- GitHub Pages serves the `main` branch root. Repo must stay public (Pages is free only for public repos).
- `refresh.py` runs `quality_check()` before writing. Fatal problems (fewer than 2 models, >10% missing
  hours, impossible values) exit non-zero so the previous forecast stays live. Warnings go into
  `forecast.json` → `qa.warnings` and appear as "data notes" on the page.

## Data sources (all free)

- **Open-Meteo** forecast API, 7 days hourly, four global models: ECMWF IFS 9 km (`ec`), NOAA GFS
  (`gfs`), DWD ICON (`icon`), UK Met Office 10 km (`uk`, ends ~1 day early). Consensus = mean (vector mean
  for directions); per-model winds kept for the agreement/confidence check.
- ECMWF 9 km has **no pressure-level data** on Open-Meteo, so ECMWF upper-air fields (850/700 hPa wind,
  temperature, heights, humidity, and the launch-band profile) come from `ecmwf_ifs025` (`UPPER_SOURCE`).
- ICON has no boundary-layer height; consensus uses the other models.
- **Open-Meteo Marine** sea level for tide highs/lows at beach sites (modelled, not official tables).
- **BOM station observations** JSON (`IDQ60901`/`IDN60901`, falling back to `x60801` for country
  stations). Each site has a primary station, optional `bom_alt` backups used when the primary is over
  3 h stale, and `bom_rep=False` where the station is not representative (Kempsey for Crescent Head).
- **AusRASP** (ausrasp.com, WRF soaring forecasts run by volunteers for QSA/NSWHPA; regions SEQ 6 km + 2 km,
  NSWNORTH and NSWSOUTH 4 km). `fetch_rasp()` reads gridded `.data` files (Lambert grid, south row first —
  verified against land/sea) at thermal sites for 10/12/14/16 h (09/11/13/15 before 3 Dec), 7 days: thermal strength (`wstar_cms`/`wstar`),
  paraglider thermalling height (`hglider_pg`, NSW only has `hglider`), cumulus base (`zsfclclmask`, SEQ only),
  CAPE and stars. It only downloads when a new run appears (one probe file per region per refresh) and reuses the
  previous values otherwise — keep it that way, it is a volunteer server. Page links to each region's viewer and
  the nearest meteogram (`RASP_METEOGRAMS`).
- **Soundings**: temperature, dew point and height on pressure levels from ECMWF 0.25° and GFS for thermal sites,
  07–17 h (`fetch_soundings()`), drawn as a skew-T in each inland site panel.
- Not used, by design: BOM's own forecast API (terms forbid reuse), SkySight/XC Skies (subscription,
  no API), Holfuy launch stations (API needs station-owner permission), Windy API (paid). Linked only.
- Open-Meteo free tier has a daily request budget. Current use is well within it, but many more sites
  or more frequent refreshes could hit it. Heavy testing from a shared IP can also hit it.

## Sites

27 sites in `SITES` / `NSW_SITES` (16 QLD, 11 NSW), mostly from the SAFA National Site Guide and club
pages. Each has launch arcs (`dirs`, degrees clockwise), `wind` = [min, ideal low, ideal high, max] km/h
(starting estimates unless the guide gives limits), `mode` (ridge / thermal / both), height, rating,
club, BOM station, optional tide point, radar, CTA ceiling and notes. Mt Barney is not a listed SAFA site
(launch and directions unknown, height from terrain model). NSW times use Australia/Sydney.

## Scoring (index.html → hourCalc / dayCalc)

- Score 0–100: Good ≥60, Marginal 35–59, Unlikely <35. Day score = best 3-hour average; the window is
  the run of hours ≥70% of the peak. Confidence from per-model agreement; 4+ days out capped at Medium.
- **Wind used for scoring:** coastal sites (<200 m) use the models' **80 m wind**; hill launches (≥200 m)
  use the wind averaged over **launch height to +300 m** from pressure-level profiles. Gusts add the 10 m
  gust spread. The 10 m wind is shown alongside but not scored.
- **Direction:** full marks inside a launch arc, then a smooth fall-off (22.5° outside = half, 45° = zero).
  Thermal sites accept wind under 8 km/h from most directions.
- **Thermals (09:00–17:00):** strength = Deardorff convective velocity w* from sunshine, boundary-layer
  depth and ground dryness (dry air → stronger). 1.2 m/s workable, 1.8 good, 2.5+ strong. Also usable
  lift height (lower of BL top and cloudbase), sunshine reduced by low/mid/high cloud, wind at ~1,500 m,
  rain, storm risk (CAPE + rain chance). Cumulus vs blue day, cu spread-out risk (850 hPa RH ≥80%) and
  overdevelopment risk (700 hPa RH ≥60% with CAPE ≥500) are shown and trim the score.
- **AusRASP blend:** thermal strength = mean of our w* and AusRASP's; usable lift height = mean of our top and
  AusRASP's paraglider thermalling height; cumulus uses AusRASP's cumulus-base layer where available. Added
  3 Dec 2026: it lowered coastal-hinterland sites (Towers, Buchy's) where AusRASP shows sea air capping thermals
  ~500 m above launch, which matched AusRASP's own ~2-star rating.
- **Cloud and sunshine (3 Dec 2026 review):** sunshine = model shortwave ÷ clear-sky estimate (Haurwitz, from
  sun position; `clearSky()`), shown as "sun %". It drives thermal strength; cloud-cover layers are display-only
  because they count fair-weather cu as low cloud (model mean 68% clear vs 94% sun from radiation and AusRASP,
  correlation with AusRASP sun 0.5 vs 0.8 for radiation). Cloud was previously counted twice. "Cloud on launch
  likely" (score ×0.15) on hill sites when low cloud ≥60%, cloudbase within 150 m of launch and sun <60%.
- **Storm potential:** CAPE = higher of the global models and AusRASP. Storm risk (score ×0.45) needs a rain signal:
  CAPE ≥1000 with rain chance ≥20%, lifted index ≤ −4 with CAPE ≥500 and rain chance ≥15%, or CAPE ≥2500 with rain
  chance ≥10%. CAPE ≥1800 without that is "Unstable air: storms possible" (×0.8). Changed 11 Dec 2026: CAPE alone
  (≥1800, driven by ICON/UK; EC/GFS/AusRASP ~1,200–1,800) floored Tamborine to 22 on a 0%-rain morning pilots rated
  good; it now scores 39 with a 46 peak at noon, matching AusRASP's 4.4 stars at 12:00.
- The 850–700 hPa lapse rate is displayed but deliberately **not** scored (it sits above the boundary layer
  and is normally stable on good days — this was the cause of the Tamborine under-scoring below).

## XC route map (added 3 Dec 2026)

- `refresh.py` → `plan_routes()` builds a suggested cross-country route per thermal site for the next
  `ROUTE_DAYS` (4) days from the AusRASP grids (`ROUTE_STEMS`: w*, thermalling height, convergence `wblmaxmin`,
  BL wind, CAPE, sunshine, cumulus base) and writes `routes.json` (loaded lazily by the page; kept for dates ≥ today).
- Method: time-dependent shortest-time search over the grid (8 neighbours). Climb = 0.8·w* (+0.3/0.6 m/s for
  convergence) faded after 16 h, minus `SINK_PG` 1.1; cross-country speed from MacCready (`VGLIDE`, `SINK_GLIDE`)
  plus the wind component. Cells are blocked with climb <0.3 m/s, thermalling height <400 m, CAPE ≥1500, or inside an
  `AIRSPACE_AVOID` circle (approximate controlled-airspace keep-outs, NOT real boundaries). Start = first 10:00–13:00
  slot with usable lift; ends 16:45; destination = farthest reachable cell.
- Confidence per segment = lead-time × sunshine × storm factor × lift margin: ≥0.55 green, ≥0.3 amber, else red.
- No terrain, landing-option or real airspace awareness: the page says it is a planning idea, not a flight plan.
- Tapping the small route map (or "Open detailed map") opens a full-screen zoomable map: Leaflet 1.9.4 from cdnjs plus
  OpenTopoMap tiles (contours, peaks, spot heights; OSM street map as an alternative layer). This is the only outside
  script, loaded only when that map is opened. Tap the route for climb/height/wind; phone back button or Esc closes it.
  Tile servers are free community services: keep it to on-demand viewing, never prefetch tiles.
- Load on AusRASP: about 600 small files once per new daily run, reused otherwise.

## Lessons from real flying (calibration history)

- **1 Nov 2026, Rainbow Beach:** pilots flew from the Carlo Sand Blow in a northerly; dashboard said 8.
  Double Island Point (96 m) recorded N 28–35 km/h vs 11–13 forecast. Checks at six exposed coastal BOM
  stations showed model 10 m wind 1.2–2× too light and 80 m wind close to observed → coastal sites now use
  80 m wind. Rainbow's arc widened to N–ENE (guide says NNE–ENE).
- **9 Nov 2026, Mt Tamborine:** SkySight showed excellent conditions; dashboard said 30. Cause was the
  lapse-rate factor flooring thermal scores → replaced with w*. Re-scored 90.
- **11 Dec 2026, Killarney heights check:** pilots queried cloudbase over 3,000 m. It is above sea level (launch 1,078 m),
  and three sources agreed for Sat 12 Dec (models' launch T/Td ~2,950 m, AusRASP 3,150 m, ECMWF/GFS sounding ~3,000–3,300 m);
  Warwick obs on 11 Dec (33.6 °C, RH 33%) gave a ~2,800 m base, matching that day's forecast. Hourly table headers now say
  "above sea level" and top of lift also shows height above launch.
- Verification (3–7 Nov): 80 m coastal forecasts within ~10% of exposed-station winds on average,
  direction errors ~15–22°. Rainbow is the noisiest site (headland station).

## Link and site audit (15 Nov 2026)

All page links and all 27 sites were re-checked against the SAFA site guide (KML export at
siteguide.org.au/Kml/Open and /Kml/Closed) and club pages; all sites were open. Each site can carry
`live` (FreeFlight Wx launch station link), `holfuy`, `radar` and `note` (access/safety rules shown as
"Site notes"). Repeat this audit every few months: sites close and rules change. Re-checked 28 Nov 2026: all links fine,
all sites still open; Mt Borah now uses Tamworth Airport (Barraba only reports at 9 am).

## Open items

- Mt Barney real launch location and facing direction.
- Pilots' sanity check of wind ranges, especially inland sites and Rainbow's maximum.
- Compare thermal strength and cloudbase with what pilots report after flights, and tune thresholds.
- Possible additions: Open-Meteo ensemble (chance-of-flyable), Victoria/ACT sites, regional (not
  single-point) view like SkySight maps.

## Working on it

- Test scoring changes against real data: download the live `forecast.json`, load the `<script>` from
  `index.html` in Node with stubbed `document`/`localStorage`, and call `dayCalc` / `hourCalc`. Older
  forecasts are in git history (`git log -- forecast.json`) for backtesting.
- Check page changes at phone width (~400 px) and in dark mode; the page must not scroll sideways.
- The units switch (ft/m, km/h/knots) is per viewer: format every displayed wind with `W()`/`WU()`,
  heights with `Hft()`/`Hm()`, thermal strength with `TH()`.
- Commit with a clear message explaining the why; changes go live about a minute after pushing.

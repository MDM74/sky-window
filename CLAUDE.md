# Sky Window — project notes for Claude

Paragliding / parakite forecast dashboard for eastern Australia, South Australia and Western Australia, used by a group of free-flight pilots
(Felix and friends). Live at https://mdm74.github.io/sky-window/. Owner: Mark (repo MDM74/sky-window).
Mark is not a developer: explain changes in plain language, and keep the public page free of internal
notes or "ask Claude" wording.

## History

- Until 14 Dec 2026 the site was a two-state (SEQ + NSW, 27 sites) version with AusRASP blending, XC route
  maps, forecast skew-Ts and a calibrated storm/cloud model. It is in git history (last commit before the
  switch: the one that adds `sites.json`; old files `forecast.json`, `routes.json`, old `refresh.py`).
- On 14 Dec 2026 Mark chose to replace it with **Felix's rebuild**, made in a claude.ai artifact
  ("Sky Window SEQ", claude.ai/artifact/DUpnmWPshDGCtxCdRSR7TE, Felix has editor access). Felix's version
  is the source of truth now; carry future changes from that artifact into this repo when Mark asks.
  The old features were deliberately dropped with it; re-adding them is a possible future job.

## How it works

- `refresh.py` (Python stdlib only) reads `sites.json` + `stations.json` and writes `forecast-<slug>.json`
  for 14 regions: 7 eastern (seq, nq, nnsw, syd, snsw, vicc, vici; listed in `regions.json`) and 7 in SA and WA
  (sa, per, whb, sww, swc, mwa, nwa; listed in `regions-west.json`, see "South and Western Australia"). Open-Meteo forecast (4 models:
  ECMWF IFS 9 km, GFS, ICON, UKMO 10 km; 20 hourly variables, 06–19 h local, 7 days), Open-Meteo Marine
  sea level for ridge-site tides, BOM `fwo/ID?60801` observation JSON for 341 stations.
  If `sites.json` is missing it falls back to the embedded `KIT` copy (that is how refresh-py.txt in the
  artifact is self-contained); the repo uses the json files.
- `index.html` is the whole page (inline CSS/JS, Google Fonts only). It does all scoring in the browser,
  has paraglider and parakite (wing size) modes, a Live wind "Near me" card, terrain maps, and a hand-made "Observed today" snapshot (`OBS`, BOM sounding, SEQ only; its hand-copied Holfuy readings were removed 2 Jan 2027, don't add any back) that is shown only on the day it was taken.
- `.github/workflows/refresh.yml` chains itself: refresh, wait ~4 h 35 min, dispatch the next run.
  Hourly cron is a safety net that skips when `regions.json` is under 4.25 h old.
  **Open-Meteo budget:** ~1,570 weighted calls per refresh (182 sites × 4 models × 2 for >10 variables,
  plus tides); 5 a day ≈ 7,900 of the free 10,000. The free limits are also 600 a minute and 5,000 an hour: hence the 4.5 s pauses. More sites or more frequent refreshes will hit the limit.
- If the fetch step fails (21 and 22 Dec 2026: Open-Meteo answered 429 to GitHub's shared address), the next run starts after 40 min
  instead of ~4 h 35; before 28 Dec it waited the full time, leaving the forecasts ~8 h old.
- No `quality_check` like the old version: if every model fails, refresh.py crashes and the previous
  files stay live.

## Front page map (added 14 Dec 2026, Mark's request)

- The start page is a clickable map of eastern Australia with the regions coloured (`AUS_EAST` / `AUS_WEST`, shown one half at a time since 2 Jan 2027:
  Natural Earth 50 m states clipped into region bands with shapely, simplified 0.04°, ~15 KB; `RCOL` colours,
  `RLAB` label/leader positions, site dots from `sites.json`). The old region cards were removed; the dropdown
  stays in the region view's toolbar next to a **Map** button. The site title also goes home.
- The address carries the region (`#seq` … `#nwa`; old `#qld`/`#nsw` map to seq/nnsw), so the phone's Back
  button returns to the map and links can be shared. The front page always shows first unless the link has a
  region; the last region viewed is outlined and offered as "Continue to …".

- Theme switch (top right of the header): Auto (device setting) / Light / Dark, saved per device as `sw-theme`
  and applied by a tiny script in `<head>` before the page paints; uses the existing `:root[data-theme]` CSS.

## Live now (added 14 Dec 2026)

- Each site panel has a **Live now** box: the site's FreeFlightWx launch station (last ~5 min averaged), the nearest
  BOM station with its 3-hour trend, and Holfuy launch stations as Holfuy's own embeddable widget (rose mode, knots).
- `obs.py` builds `obs.json` (BOM stations named in forecast-*.json, re-fetched when 25+ min old; FreeFlightWx
  `table.php?h=1` for every `FF(...)` slug in index.html). `.github/workflows/obs.yml` loops every 10 min for
  ~5.5 h, force-pushes obs.json as the only file on the orphan `live` branch (no history on main), then dispatches
  itself; hourly cron restarts it and exits when obs.json is under 20 min old.
- The page reads `https://raw.githubusercontent.com/MDM74/sky-window/live/obs.json` (CORS open; browsers cannot
  fetch BOM directly: it answers 403 to cross-origin requests) and re-reads it every 4 min while visible.
- **Live wind card** (`#liveCard`, on the front page and in every region): *Near me* uses the browser's
  geolocation (watchPosition; never sent anywhere) and draws every station with a reading within 20/35/50 km as
  arrows on a compass ring plus a list with 3-hour bar trends; *Along my route* does the same for the drawn route's
  corridor (route mode later removed). obs.json therefore covers all BOM stations in stations.json (`meta` gives name/lat/lon) and FreeFlightWx beacons
  (`ffmeta` gives label/lat/lon/time zone). About 9 MB of BOM requests every 30 min.
- Live wind has a **Compass / Terrain** switch (remembered per device as `sw-lvview`): Terrain is a Leaflet relief map
  (`renderLiveTopo()`, same `topoBase()` layers) centred on the viewer with the radius rings, station wind arrows
  (tap for reading, distance, age) and, inside a region, the sites' score circles.
- **Flight mode** (`#fly`, `openFly()`): full-screen, high-contrast in-flight view opened from "⤢ Flight mode" in the
  Live wind card and "⤢ Flight" in the region toolbar. Day (white/black) or Night (black/white) remembered as
  `sw-flynight`; huge nearest-station reading with a thick north-up arrow dial, next 7 stations as large rows,
  GPS height (m + ft), ground speed and heading from high-accuracy watchPosition; Screen Wake Lock keeps the screen
  on; tries Fullscreen API. Close: 56 px "✕ CLOSE", phone Back, Esc. Readings older than 3 h are left out.
  Three views (big NEAREST / COMPASS / TERRAIN switch, remembered as `sw-flyview2`; opens on COMPASS by default, Mark 16 Dec): Nearest = hero + rows;
  Compass = high-contrast ring (`flyCompass()`, you in the middle, heading pointer when moving); Terrain = Leaflet
  relief map `FLY.map` (`flyTerrain()`, range ring, big station arrows, your position; fits on first show or range
  change, then follows you at the pilot's zoom). Compass/Terrain list all stations (up to 8) beneath.
- BOM refuses some User-Agents with a URL in them; keep `SkyWindow/1.0 (paragliding planning dashboard)`.
- A private claude.ai version ("Sky Window Live", via Mark's Parallel Search connector) was built first and deleted
  on 14 Dec at Mark's request: it only worked for people with that connector, so the public panel replaced it.

## Wind flow in Flight mode (trial, 16 Dec 2026, Mark's request)

- Apple Weather-style moving lines on Flight mode's **Terrain** map (`FLOW`, `flowFetch()` … `flowUpdate()` in index.html),
  switched by a map button that cycles FLOW OFF → GROUND → MY HEIGHT (remembered as `sw-flyflow`, default off). The button's
  second line gives the model's wind at the pilot's position.
- Colours (28 Dec 2026, Mark's request): ground wind is magenta, wind at the pilot's height is near black, and the button's background
  matches. The colour follows what is really drawn, so MY HEIGHT without a GPS height is magenta (`flowGround()`, `flowInk()`).
  White was tried for ground and was too faint on the pale terrain.
- Data: the phone itself fetches Open-Meteo `best_match` on a 7×7 grid spanning ±1.6 × the range ring around the pilot
  (10 m wind plus 975–700 hPa wind and geopotential height, 3 hours, `cell_selection=nearest`): ~127 weighted calls and ~80 KB
  per fetch, from the phone's own IP allowance, not the refresh job's. Refetched when 30 min old, when the pilot has moved
  more than 0.6 × range from the grid centre, or when the range grows; at most once a minute (5 min after an error).
- Time-interpolated between model hours; "MY HEIGHT" interpolates linearly in height between 10 m above model ground and the
  pressure levels using GPS altitude (no GPS height → ground). Space: bilinear between grid points; nothing drawn outside the grid.
- Drawing: a canvas in its own Leaflet pane (z 450, under the station arrows), particles faded with `destination-in`, ~30 fps,
  stopped when the view isn't Terrain, Flight mode is closed, or the page is hidden. With prefers-reduced-motion it draws still
  arrows instead. The canvas is reset on move/zoom (skipped when `panTo` lands on the same spot after each GPS fix).
- It is the model, not a measurement: at Tamborine on 16 Dec it showed a N/S convergence line while stations read SE. The
  button's aria-label says lines are the model and arrows are live readings.

## Wind flow on the home map (16 Dec 2026, Mark's request)

- The front page region map has the same kind of moving lines (`HFLOW`, `hfLoad()` … `hfLoop()` in index.html; `HF` was
  already taken by the Holfuy link helper): the model's 10 m wind *now* over the half of the map being shown, on a canvas (`#hfCv`) laid
  over the SVG (`pointer-events:none`, so region taps go through), placed with the map's own projection (`ausP`/`AUS`).
- Size (26 Dec 2026): `.ausmap-wrap` needs its `width:100%`; without it the flex panel shrank the map to 300 px. Max 560 px, less on
  short windows (`72vh`, never under 420). Label sizes are in map units, so they scale with the map: bigger units under 600 px wide.
  Check label overlaps at 320 px after moving anything in `RLAB`.
- On by default; "Wind flow: on/off" button under the map, remembered as `sw-homeflow`.
- Data: the visitor's browser fetches Open-Meteo on a 2° grid, lon 130–160, lat −10 to −44 (West & South half: lon 110–140, kept in `sw-homeflow-west`; 288 points = 288 of its own
  10,000 free daily calls, ~100 KB uncompressed, sent compressed), keeps it 2 hours in `sw-homeflow-data` (forecast_hours=4,
  so it stays valid). A 1.5° grid (456 points, 179 KB) was too heavy for a page some people leave open.
- Open-Meteo refuses more than 600 points a minute from one internet address, and both halves together are 576, so a second device at home
  can leave the map without lines. A failed load is tried again by itself after 65 s, 3 min, then every 10 min (`HF_WAIT`) while the map is on screen.
- Runs only while the map is on screen (IntersectionObserver), the page is visible and the front page is showing; still
  arrows with prefers-reduced-motion; line colour follows the theme's text colour.

## Radar, airspace, landings and glide check (added 16 Dec 2026, Mark's request)

- **Extra map layers** on every Leaflet map (`addExtras(m,ctl,opt)`: inline region map, full-screen terrain, Live wind
  terrain, Flight terrain), in each map's layers menu, remembered per device as `sw-x-radar` / `sw-x-air` / `sw-x-land`
  (defaults: radar off except Flight mode, airspace off, landings on):
  - *Rain radar (live)*: RainViewer public API (`api.rainviewer.com/public/weather-maps.json`, latest past frame,
    colour scheme 2, free tiles max zoom 7 so `maxNativeZoom:7`; personal/community use, credit RainViewer). Refreshed
    every 5 min while visible; time shown top right of the map.
  - *Airspace* and *Landings & no-landing zones*: `airspace.json` / `landings.json`, built by `places.py` from the
    Australian National Site Guide downloads (siteguide.org.au/Downloads: XCTrack JSON for landings/no-landing/
    powerlines; OpenAir "including airspace below FL125" for airspace; the whole country (`BOX`); NOTAM-activated danger and
    restricted areas drawn dotted without fill). LZ elevations from AWS terrarium tiles (zoom 12).
    `.github/workflows/places.yml` reruns it every 6 h and commits only if changed; on bad data it exits and the old
    files stay. It does not touch forecast or obs files.
- **Site panels**: "Landing fields" box (`landHTML()`): Site Guide landings within 12 km of launch, distance/bearing,
  elevation, height below launch, still-air glide needed, Google Maps directions; count of no-landing/no-fly/powerlines.
- **Flight mode safety strip** (`renderSafe()`): glide check to the best mapped landing within 30 km (`flyReach()`:
  pilot's glide ratio `sw-glide` from the footer, trim 10.5 m/s or 12.5 m/s for 1:10+, wind from the nearest station;
  IN REACH ≥150 m arrival margin, MARGINAL 0–150, TOO FAR), drawn as a line on Compass and Terrain; airspace at the
  pilot's position (point in polygon, GPS height in ft): red "IN AIRSPACE" for controlled/always-active, amber for
  NOTAM-activated areas, "Airspace above" otherwise. Guide only; phone GPS height can differ ~40 m from sea level.

## Changes later on 14 Dec 2026 (Mark's requests)

- **Route planner removed** (Draw route, corridor stations, "Along my route"): *Near me* replaces it. Old code is in
  git history (commit before "Remove route planner").
- **Terrain map**: "⤢ Terrain map" on the region map card and in every site panel opens a full-screen Leaflet 1.9.4
  (cdnjs, loaded on demand) map on OpenTopoMap tiles (OSM street layer as alternative): site circles coloured by the
  selected day's score (popup with details and "Open site details"), launch-direction wedges, live wind arrows from
  obs.json (region area only, readings under 3 h old), and the viewer's position if Near me is on. Opened from a
  site it centres on the launch at zoom 13. Back button / Esc / ✕ close it and return to the same scroll position.
  Tile servers are free community services: on-demand viewing only.

- **Live now redesign** (Mark: "more professional"): full-width box at the top of each site panel, one tile per
  station: compass dial (green arc = launch sectors, arrow downwind, colour = speed band), big knots + gusts,
  direction in words and degrees, launch check badge for launch stations (On / Crosswind / Gusty / Strong / Off /
  Light), trend bars (FreeFlightWx: last hour in 10-min averages from `tr` in obs.json; BOM: last 3 hours), reading
  age and station link. Holfuy stations (Tamborine 1312, Beechmont 1342, Buchy's 1622, Hinchcliffe's 1341, Sunrise Beach 569,
  Bald Hill 156) get a matching tile holding two Holfuy widgets: `mode=wind` (now) and `mode=average` (15-min table);
  Holfuy's data may not be copied without station-owner permission, so no numbers of ours for them.

- **Inline topo map** (Mark: "main map topographical layout and zoom isn't working"): the region Map box itself is now
  a Leaflet/OpenTopoMap map (`#lmap`, `inlineMap()` called from `renderMap()`), following the day, hour slider and
  filters; site circles with score + forecast-wind pointer, launch wedges, names from zoom 8, popups with "Open site
  details", Live wind as an optional layer. Scroll-wheel zoom is off so the page still scrolls; "⤢ Full screen"
  opens the overlay. The old SVG map is kept as the fallback if Leaflet can't load (SVG elements have no `.hidden`
  property: use the attribute).
- **Default base layer is "Terrain (no roads)"** (Mark disliked OpenTopoMap's coloured roads): `reliefLayer()` draws
  each tile in the browser from AWS Terrain Tiles (terrarium PNGs, CORS open, no key): height tint, NW hill shading,
  contours from zoom 10 (100/50/25 m, every 5th darker). Place names are our own town list from maps.json (CARTO's
  label tiles now need an API key). Town names (all regions' lists) are a dot on the exact spot with the name above it, shown only
  on the terrain base (OpenTopoMap/OSM print their own, and the doubled labels looked misplaced; Mark, 16 Dec). OpenTopoMap (roads, peak names) and OSM street map remain in the layers menu.
- Map markers scale with zoom (`labelZoom()`): dots below zoom 7, 75% at 7–9, full size from 9. Never give Leaflet
  icon elements `position:relative`: it put every marker in normal flow and shifted them (sites appeared stacked and
  misplaced until 14 Dec).

## Verification on 14 Dec 2026 (before publishing)

- All 739 outside links returned 200: 126 site-guide/club pages (each with its own page title, no
  soft-404s), FreeFlightWx and Holfuy beacons, 289 BOM station pages and JSON feeds.
- 31 BOM stations are manual (9 am / 3 pm) or intermittent, so their readings can be 14–20 h old
  (e.g. Katoomba, Armidale, Goulburn, Cooma, Point Lookout); "PORTABLE QFDN (Wieambilla)" is a portable
  fire-weather station 37 h stale. Candidates to swap for AWS stations. Done 16 Dec 2026, see "BOM stations" below.
- Sites with no launch arcs in `sites.json` (scored as "any direction" at 0.85): Bonny Hills NE, Mt Borah
  (guide says "All"), Conargo, Phillip Island, Locksley, Mt Buffalo, The Paps, Portland, Birchip, Mt Barney.
  Fixed 16 Dec 2026, see "Launch directions" below.
- Removed from the page when publishing: a link to a private claude.ai artifact ("Sky Window Live") and
  three "ask Claude" messages; the stale OBS snapshot is now hidden instead of shown with a notice.

## Coastal wind trial (23 Dec 2026, Mark's request)

- `?trial=coast` switches it on (`S.trial`); the normal address is unchanged. Paragliders at `mode:"ridge"` sites are scored on, and shown,
  95% of the 100 m model wind (`COAST_K`) instead of the 10 m wind; direction stays 10 m. Each card also shows the normal site's score.
- Why: against 19 exposed coastal BOM stations, 14-23 Dec, daytime, launch-suitable directions, real wind was 1.32x the 10 m forecast and
  0.94x the 100 m one. Of hours scored Good, 6% (now) and 7% (trial) were really over 17 kt; truly good hours found rose from 24% to 67%.
  16% of the trial's Good hours were really under 8 kt (6% now). The 10 m wind was about right at Rhyll, Port Fairy and Aireys Inlet.
- The pre-rebuild site used 80 m wind on the coast for the same reason (commit be015f1). Hill sites were not checked.
- Next: Felix compares it with real flying days; then make it the default or remove it.

## Safety review (23 Dec 2026, Mark's request)

Every site compared with the Site Guide's own export (`/Kml/Open`, `/Kml/Closed`, one entry per launch) and its full text.
The 18 Dec check looked only for "closed" and missed "temporarily prohibited for use by Parks Victoria": search for
*prohibited, in breach, not permitted, forbidden, HG only* as well.

- **`bar: [label, reason]`** in sites.json = never scored, ✕ everywhere, sorted last. Closed: Eagles Nest, Cave Hill, Mt Buangor
  (Parks Victoria). Hang gliders only: Colliers Gap, Eagle Rise, Mt Donna Buang, Winkipop, Mt Buffalo Gorge ramp.
- **`warn`** = must-know rules (radio, airspace, induction, wind limit), shown in a red box at the top of the site panel; 58 sites.
- 28 Dec 2026: nine more `warn` boxes (67 sites now) from the Site Guide text and freeflyers.com.au site pages: Kilcunda, Eungella, Rex Lookout,
  Mt Buffalo Reed's, Rainbow Beach, Teewah, Mt Widgee, Buchy's, Towers. The first pass missed rules in the body text and on club pages. Eungella's
  marker is still the average of its two launches, ~200 m apart. Bells Beach's "HG only" text refers to Winkipop, not to Southside.
- 30 Dec 2026: required radios added to seven `warn` boxes that had missed them: Teewah, Point Cartwright, Moffat, Kings, Sunrise (UHF ch 14), Montes
  (UHF ch 20) and Cooks Terrace (its PG2 rule only). Moffat also says PG2/PG3 may not fly. When reading a source, check which heading or bullet a rule
  sits under: Long Reef's mandatory VHF is for *powered* paragliders only, so it is left out.
- 30 Dec 2026: Kings Beach rating changed from "Experienced pilots" to PG4 (its club page: "This is a PG4 Site"), and its box now gives the
  SAFA + club membership and visitor briefing rules.
- 2 Jan 2027: two rules added from the club pages: Buchy's (PG2 only under supervision) and Point Cartwright (full members only, no temporary or
  visiting members). Club pages also give Widgee E to S and Teewah E to ESE; ours stay E to SSE and E until the club answers.
- **Heights are above sea level.** The import had taken "agl" figures (or read "1,380m" as 380) for 24 sites, which skewed top of
  lift and landing glide. Where the guide gives no sea-level height, or it disagrees with the terrain, `height` is null and
  the page shows the terrain model's figure (Gillies: guide 750 m, terrain ~510 m at its pin; Mt Buffalo: guide 1,380 m, terrain ~1,290 and ~1,220 m).
- Wind limits set from the guide's paraglider figures (Broadwater had the hang-glider range). SE Heaton (~6 kt) and West Heaton
  (7 kt) have hard limits in the guide's *Hazards* section, not its header; the first pass missed them and had 10. Read the hazards
  text too. Estimates a pilot should confirm: NNE Heaton (6, as SE), Hunter Lookout (12), Werribee (13; guide "not above 10–15").
- Mona Vale no longer includes SSW (guide: rotor, do not launch); Merewether is 135–175°. Markers that were the average of
  several launches moved to a real launch, except Portland (ten launches).
- The page overlays `SAFE_KEYS` from sites.json on the forecast (`applySafety()`), so corrections show without waiting for a refresh.
- Readings: no launch verdict on an old reading (30 min beacons, 90 min BOM); nothing over 3 h is drawn; older ones are faded.
- Flight mode: a GPS error used to replace `#fyBody`, after which the view never came back. Errors now go to `#fyGps`, which also
  warns when the fix is over a minute old; the glide check is never better than MARGINAL without a recent wind reading.
- Verified unchanged: airspace.json and landings.json rebuild identically from source with nothing dropped; FreeFlightWx is in mph
  on all 16 beacons; 45 sampled BOM stations match BOM; UK model values match Open-Meteo exactly. Taree Airport's wind sensor is out again.
- Not covered by the page: NOTAM status, Total Fire Bans, radio zones (RMZ are not in airspace.json), same-day closures.

## Link and data check (18 Dec 2026, Mark's request)

- Data: all 7 forecast files 0.4 h old with all 4 models and 7 days; obs.json 6 min old; all 257 BOM stations had
  wind within 2 h (Cooma Airport and Taree Airport working again), all 16 FreeFlightWx beacons and 6 Holfuy widgets
  current; radar frame 6 min old; landings/airspace from Site Guide v907 (11 Dec). Tiles, fonts, Leaflet all 200.
- Links: 411 checked (sites, clubs, beacons, BOM station pages, each for a real page title). Only fault: the Site Guide
  merged "Killarney - N Launch" into its "Killarney" page (all four launches), so `url` now points there.
- No Site Guide page says a site is closed. Eagle Rise, Mt Donna Buang, Cave Hill, Colliers Gap and Mt Buangor are
  hang-glider only launches; their `rating` already says "HG only".
- The "cancelled" runs in Actions are the hourly backup runs set aside while a chained run was queued: harmless.
- BOM times in obs.json (`t`) are UTC, not local.

## Launch directions (16 Dec 2026, Mark's request)

- Arcs follow the existing convention: one listed direction = that point ±22.5°, "A-B" = A to B exactly, a list
  or several launches = one arc per entry (`dirFactor()` takes the best arc, so multi-launch sites score the
  launch that suits the wind).
- Added from the Site Guide: Bartletts Reserve - NE Bonnys (N, NE sea breeze), Manilla - Mt Borah (W, E, S, NE
  launches), The Paps (N, W, E, SW, S, SE launches), Portland (its ten launches, "all except N").
- Mt Buffalo – Reed's Lookout: the guide gives no direction; NE–E from "gets the morning sun", the AWS terrain
  aspect at the guide's point (falls away to ~67°) and the neighbouring Gorge ramp (NNE–ENE). A site `note` says so.
- Tow paddocks (`tow: true` and no arcs: Conargo, Locksley Field, Birchip) now score any direction as fully on
  (factor 1, shown as "any direction (tow)"); other arc-less sites keep the 0.85 "unknown" factor.
- **Phillip Island** (id `phillip-island`, the Site Guide's umbrella page placed at the island's centre) was removed
  from `sites.json` (Mark, 16 Dec): its real launches Dunvegan Rd, Fisher St, Grossard Pt and Rhyll are separate
  sites, and the umbrella entry scored any direction, so it showed "Good" when none of them worked. 125 sites now.
- Still without arcs: **Mt Barney** (not a Site Guide site; launch unknown, needs Felix's group).
- Only `sites.json` was edited (forecast files are left to the refresh job, so a PR never conflicts with it);
  refresh.py copies `dirs`/`note` into `forecast-*.json`, so the arcs appear at the next refresh after merging.
  The embedded `KIT` in refresh.py (artifact fallback) was not updated.

## BOM stations (16 Dec 2026, Mark's request)

- Removed 34 stations that are no use for live wind (289 → 257 after adding 2): 20 that read only at 9 am, 6 that
  read two or three times a day (Thredbo Village, Inverell, Kerang, Mount Seaview, Wonthaggi, Ararat), 5 that had
  stopped or were patchy (Lithgow, Maryborough Vic, Point Lookout, Murwillumbah, PORTABLE QFDN Wieambilla) and 3 with
  no wind sensor (Inverell RS, Bathurst Agricultural Station, Gunnedah Resource Centre). Found from obs.json reading
  ages/intervals and three days of BOM JSON; the full list is in the commit.
- Nearly all had an automatic station within ~15 km already listed (Katoomba→Mount Boyce, Armidale→Armidale Airport,
  Goulburn→Goulburn Airport, Thredbo Village→Thredbo Top Station …). Of the 169 stations on BOM's state pages
  (`/nsw|vic|qld/observations/<state>all.shtml`) not in the list, 120 report half-hourly with wind, but none is closer
  to any site than a listed one. Added only two to close "Near me" gaps: **Glen Innes Airport** N94588 (for the
  Inverell area, regions copied from Inverell) and **Montague Island** N94939 (for Narooma, regions from Narooma).
- Station `regions` (as built before) roughly = within ~120 km of a site in that region (matches 286/289); new stations
  took the regions of the one they replace.
- Kept on purpose: **Cooma Airport** (proper AWS, 27 h outage on 16 Dec) and **Taree Airport** (AWS, wind sensor out:
  no wind for 3+ days on 16 Dec). If they stay broken, remove them.
- `refresh.py` `nearest_station()` now links each site to the nearest station that has reported wind in the last 6 h
  (`reporting_wind()`; falls back to the plain nearest if none, e.g. BOM unreachable). So broken or manual stations
  never become a site's "nearest BOM station" (on 16 Dec this moved Indian Head, Middle Brother and Nellies from
  Taree Airport to Port Macquarie Airport).
- `obs.py` drops readings of stations no longer in stations.json (it used to carry every previous entry forward).
- `stations.json` entries still carry an old embedded `obs` (13 Dec, from the artifact); refresh.py uses it only if
  a BOM fetch fails, and `reporting_wind()` treats it as stale.

## Garmin watch feed (26 Dec 2026, Mark's request)

- `watch.mjs` (Node, no packages) cuts the site's data into small files for the "Sky Window" fēnix 6X app, one per 1° square with a site
  within ~55 km, named by its south-west corner. The app's source is not in this repo (Mark's computer, `/mnt/spare/sky-window-watch`).
  - `node watch.mjs live w obs.json` → `w/<lat>_<lon>.txt` (under 5 KB): readings and today's/tomorrow's paraglider scores. Run by obs.yml
    every 10 min and published beside obs.json on the `live` branch. If it fails, obs.json still goes out. Lines: `V` version, times and
    hashes; `S` station; `L` launch (fields are listed in the app's `Feed.mc`). Text, because raw.githubusercontent serves everything as text/plain.
  - `node watch.mjs places watch` → `watch/land-*.json`, `watch/air-*.json` (under 20 KB), committed by places.yml when they change and
    served by Pages. Airspace outlines are simplified by up to 40 m. The live file carries their hashes, so the watch downloads them only when changed.
- Scores and readings come from index.html's own functions, cut out by marker text (`cut()`) and run in Node. If those markers are renamed
  the watch feed stops with "index.html changed", so run `node watch.mjs live /tmp/w <obs.json>` after editing the scoring code.
- The watch applies the page's `flyReach()`, `flyAirspace()` and `launchCheck()` rules itself: change them there too (its `tools/check.mjs` compares both).
- Changing the file format: raise the `V|1` number only together with a new app version; the app ignores versions it doesn't know.

## App design (2 Jan 2027, Mark's request)

The site was restyled to match the phone app (`../sky-window-app`). Where older sections mention the region toolbar, header theme switch
or expanding site rows, this section wins. Scoring, glide, airspace, launch checks and stale limits were not changed.

- **Addresses:** none = home, `#seq` = region, `#seq/rainbow` = one site, `#near`, `#more`, `#sources`. `qld` and `nsw` still work. `route()` picks the
  view, `showView()` shows its sections (`VIEWS`). Back must always work: Flight mode and the full-screen map add their own history entry.
- **Safety, sources and liability** (`#sources`, linked from the footer and More): the same words as the app's `lib/ui/sources.dart` and `terms.dart` ("website" in
  place of "app"); change both together when the wording or a source changes, and raise `SW_TERMS` (top of index.html) so everyone is asked to accept it again.
  Until it is accepted (`sw-terms`, per device) `<html>` has the class `ask`: only that page shows, and `init()`, `route()` and the wind lines wait. Links to a
  site are kept and open afterwards. The button must stay below all the wording.
  Open-Meteo requires its linked credit beside the data, so it stays in the footer. Never say a source gave permission unless it has.
- **Front page caution** ("Planning aid only…"): also the app's words (`SafetyBanner`). Keep it above the map.
- **Tabs** (`#tabs`): bottom bar on phones, side rail on computers. Tapping Forecast again goes up a level. Theme and "how scores work" are under More.
- **Site page** (`renderSite()` + `detailHTML()`): replaces the expanding rows. Bar reason and "Before you fly" stay at the top, above the scores.
- **My sites:** stars are kept on the device only (`sw-favs`). **Flashing yellow** on the home map: today's best, up to three per region, Good or
  Marginal only, never barred sites, and a region is left out if its forecast is over 7 h old.
- **Forecast downloads** go through `getFc()`: kept in memory 30 min (3 h while moving around inside a region), loaded one region at a time at
  home. `withFc()` scores another region with the page's own functions, then puts the current one back.
- **Near me** starts by itself once it has been used (`sw-near`), and location stops when Near me and Flight mode are both closed.
- **Flight mode:** controls at the bottom, and the whole glide line takes the colour of its answer. On a phone held sideways the map sits on the
  right; the airspace and glide answers must stay visible without scrolling (check 568 x 320).
- Testing: set `sw-terms` in localStorage first, or only the safety page shows. The script is wrapped in a block, so its names can't be reached from outside. Many home page loads make Open-Meteo answer 429 (no wind lines).

## South and Western Australia (2 Jan 2027, Mark's request)

57 sites (SA 8, WA 49), 84 BOM stations and two FreeFlightWx beacons (`tunk4` Tunkalilla, `ladybay`) in 7 regions, with every feature the
eastern regions have.

- **Two lists on purpose.** Phone app 1.0.8 and older reads `regions.json` and only knows the eastern time zones, so SA and WA are in
  `regions-west.json`. Don't merge them until the app handles the new zones. If that file is missing the page shows the eastern half only.
- **Home map halves:** `HALVES`, `setHalf()`, the West & South / East switch (`#mapSw`, west on the left like the map), remembered as `sw-half`. Opening a region picks its half.
  Only the half on show downloads forecasts (today's best) and wind lines.
- **Adelaide's half hour:** Open-Meteo's rows are whole UTC hours, so its "12:00" for Adelaide is really 12:30. `on_the_hour()` averages
  neighbouring rows, and `fetch_tides()` adds 30 minutes. Needed for any half-hour time zone.
- **Tides:** the sea level is read about 3 km out the way the launch faces (`sea_point()`), because "a little east" is land in WA.
  `turning_points()` drops false highs and lows where the level only pauses (common in the south-west's small tides); applies to all states.
- **Sources:** the SAFA Site Guide, except **Seaford** and **Snapper Point** (South Australian Paragliding pages, map positions estimated).
  Avalon, Warnbro and Two Rocks have approximate pins. Wind ranges are our starting estimates, as in the east. Observatory Point's direction is
  marked "SE?" in the guide. A local pilot should confirm these.
- **Left out:** sites the guide lists as closed or not permitted (e.g. Bluff Knoll, Frenchman's Peak, West Cape Howe's Back Beach and Dingo's
  Beach), and Eucla and Windy Harbour. Don't add them without the site guide or club saying they are open.
- 14 of the 57 new sites are 45 km or more from the nearest BOM station, and none of the 14 has a launch station. Furthest, at more than 60 km: both Kalbarri sites, Cape Couvier, Lynton and Westonia. The site page shows the distance.
- SAHPGA and HGPAWA are credited as contact points only: no site information was taken from their pages.
- The phone app needs its own update for the new regions and the three new lines in the source list (`lib/ui/sources.dart`, `termsVersion` 3).

## Working on it

- Test the page locally: serve the repo folder (`python3 -m http.server`) and open it in Playwright at
  ~400 px and desktop, light and dark; it must not scroll sideways. Firefox can be installed for
  Playwright into a separate PLAYWRIGHT_BROWSERS_PATH (pilots use it).
- Open-Meteo answers 429 from the shared cloud IP; run refresh.py through the workflow, not locally.
- Commit with a clear message explaining the why; changes go live about a minute after pushing.

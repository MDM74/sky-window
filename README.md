# Sky Window

Paragliding and parakite forecast dashboard for eastern Australia: South-East and North Queensland,
Northern NSW, Sydney & central NSW, Southern NSW & the ACT, and Victoria (coast and inland).
Live at https://mdm74.github.io/sky-window/

## Files
- `index.html` — the whole page. It loads `regions.json`, `maps.json` and one `forecast-<region>.json`
  at a time, and does all scoring in the browser.
- `refresh.py` — rebuilds the data (Python, no extra packages): Open-Meteo forecasts from four models
  (ECMWF, GFS, ICON, UK Met Office), Open-Meteo Marine tides and Bureau of Meteorology observations.
- `sites.json` — the 125 sites: launch arcs (degrees), wind range in km/h `[min, ideal low, ideal high, max]`,
  height, mode (ridge / thermal / both), rating, club and site-guide link.
- `stations.json` — the 257 BOM weather stations used for observations, site panels and Live wind.
- `maps.json` — coastline outlines and town labels for each region's map.

## How it refreshes
A GitHub Action (`.github/workflows/refresh.yml`) runs `python3 refresh.py .` about every 4 hours and
commits the new `forecast-*.json` and `regions.json`. Each run queues the next one; an hourly schedule
restarts the chain if it ever stops. To refresh now: **Actions → Refresh forecast → Run workflow**.

## Changing sites
Edit `sites.json`, commit, then run the workflow. Adding many sites uses more of Open-Meteo's free daily
allowance (about 8 "calls" per site per refresh), so keep the total under ~200 sites or refresh less often.

Data: Open-Meteo (CC BY 4.0), Bureau of Meteorology, SAFA National Site Guide, FreeFlightWx, Holfuy.

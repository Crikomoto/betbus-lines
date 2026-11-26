# betbus-lines

Public line data for the BetBus app. The app downloads `vrn-lines.json` and `qnv-trips.json`
from GitHub Pages (daily check and an "Update lines" button), so new timetables reach phones without an app update.

- Source: VRN und RNN GTFS-Sollfahrplandaten (opendata.vrn.de), © Verkehrsverbund Rhein-Neckar GmbH,
  licence Datenlizenz Deutschland – Namensnennung – Version 2.0 (dl-de/by-2-0). Changes: converted from GTFS,
  filtered to bus lines in the BetBus map regions, variants merged.
- Build: `.github/workflows/build.yml` runs every Monday (and on demand): download the feed,
  `python3 -I tools/vrn_gtfs_lines.py gtfs data/index.json site/vrn-lines.json "" site/qnv-trips.json`, publish `site/`.
- `tools/` and `data/index.json` are copies from the private app repo; refresh them with the app repo's
  `tools/sync_lines_repo.sh` when the converter changes.

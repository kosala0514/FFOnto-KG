# FFOnto-KG

A wildfire knowledge graph for California, built on the FFOnto ontology. The pipeline downloads public fire, satellite, weather, fuel, facility and land data, cleans and spatially links it, maps it to RDF, validates it with SHACL and loads it into GraphDB.

The default study period is **July 2026**.

The build has two phases:

- **Phase 1** covers fires, thermal hotspots, station weather and facilities across California.
- **Phase 2** adds fuel models, fuel moisture, modelled wind, fire history, roads and protected land around one fire (the Elephant fire, *E*) and one site (*S*, 39.72982, -120.12423). It needs the Phase 1 output.

## Data sources

| Source | Content | Script |
| --- | --- | --- |
| [NIFC WFIGS](https://data-nifc.opendata.arcgis.com/) | Fire incidents and perimeters | `download_nifc_wfigs.py` |
| [NASA FIRMS](https://firms.modaps.eosdis.nasa.gov/) | VIIRS and MODIS thermal hotspots | `download_nasa_firms.py` |
| [NOAA GHCNh](https://www.ncei.noaa.gov/products/global-historical-climatology-network-hourly) | Hourly station weather | `download_noaa_ghcnh.py` |
| HIFLD layers (public ArcGIS copies) | Hospitals, schools, fire stations | `download_hifld.py` |

HIFLD Open was shut down in 2025, so the facility layers are fixed, older snapshots held by other agencies (hospitals and public schools date from 2018–19). They do not reflect July 2026. The download script records where each layer came from in `sources.json`.

### Phase 2 sources

| Source | Content | Script |
| --- | --- | --- |
| [LANDFIRE](https://landfire.gov/) | Scott & Burgan 40 fuel models, 30 m | `download_landfire_fbfm40.py` |
| [NOAA HRRR](https://registry.opendata.aws/noaa-hrrr-pds/) | Hourly modelled wind and gust | `download_hrrr.py` |
| [Open-Meteo](https://open-meteo.com/) | Modelled wind, and weather for FWI | `download_open_meteo.py`, `download_fwi_weather.py` |
| [gridMET](https://www.climatologylab.org/gridmet.html) | 100-hour and 1000-hour dead fuel moisture | `download_gridmet.py` |
| NFMD, through FEMS | Live fuel moisture samples | `download_nfmd_fems.py` |
| CAL FIRE and USGS PAD-US | Historic fire perimeters, protected areas | `download_reference_layers.py` |
| NIFC WFIGS | Earlier fires around S | `download_nifc_history.py` |
| [OpenStreetMap](https://download.geofabrik.de/) | Roads, forests, protected areas | `download_osm.py` |

`download_firms_history.py` and `download_goes18.py` are also in the repository, but the build does not use their data yet.

## Requirements

- Python 3.9 or later (developed with 3.14)
- A free [NASA FIRMS MAP_KEY](https://firms.modaps.eosdis.nasa.gov/api/map_key/)
- [GraphDB](https://graphdb.ontotext.com/), running at `http://localhost:7200`
- Optional: PostgreSQL with PostGIS, at `localhost:5432`

## Setup

```bash
git clone https://github.com/kosala0514/FFOnto-KG.git
cd FFOnto-KG
python3 -m venv .venv
source .venv/bin/activate
pip install -r preprocessing/requirements.txt
pip install -r preprocessing/requirements-phase2.txt  # Phase 2
pip install pyshacl                              # for validation
pip install -r mapping/requirements-postgis.txt  # optional
```

## Build Phase 1

![Phase 1 pipeline](docs/phase_1_dark.png)

Run all commands from the project folder. Downloaded and generated data is not stored in the repository, so you have to build it.

### 1. Download

```bash
export FIRMS_MAP_KEY=your_key
python3 download_nasa_firms.py
python3 download_nifc_wfigs.py
python3 download_noaa_ghcnh.py
python3 download_hifld.py
```

Raw files go to `california_wildfire_2026_07/`.

### 2. Clean

```bash
python3 preprocessing/preprocess.py
```

This converts times to UTC and units to metric, repairs invalid polygons, removes duplicates and range-checks weather values. Output and quality reports go to `processed_2026_07/`. The raw files are not modified. Use `--inspect-only` to produce only the reports.

### 3. Link

```bash
python3 preprocessing/link_to_fire.py
```

Distances are straight-line, computed in California Albers (EPSG:3310), and measured from the fire perimeter. Facilities and stations near a fire with no mapped perimeter are measured from the incident point.

| Link | Default limit | Option |
| --- | --- | --- |
| Fire to facility | 10 km | `--facility-km` |
| Fire to hotspot (perimeters only) | 1 km | `--hotspot-km` |
| Fire to weather station | 50 km | `--station-km` |

### 4. Map to RDF

```bash
python3 mapping/map_to_rdf.py
```

Turtle files and a triple count (`summary.json`) go to `knowledge_graph/`.

### 5. Validate

```bash
python3 mapping/validate.py
```

The report is written to `knowledge_graph/validation_report.json`. The script exits with status 1 if there is any violation. Warnings do not fail the run.

### 6. Load into GraphDB

```bash
python3 mapping/load_graphdb.py --repository ffonto
```

The script creates the repository with SHACL validation if it does not exist, and loads each file into its own named graph, so rerunning does not duplicate data. Use `--reload-shapes` after editing the shapes. If GraphDB security is on, set `GRAPHDB_USER` and `GRAPHDB_PASSWORD`.

GraphDB does not enforce the warning-level rules or the date-order rules. Only `validate.py` checks those. GraphDB also ignores `sh:xone`, so do not use it in the shapes.

If `knowledge_graph/phase2/` exists, this script loads it after Phase 1.

### Optional: load geometries into PostGIS

```bash
export PGPASSWORD=your_password
python3 mapping/load_postgis.py
```

This fills five tables in the `ffonto` schema, keyed by the same IRIs as the graph. `PGHOST`, `PGPORT` and `PGUSER` override the connection defaults. Reruns empty and refill the tables.

## Build Phase 2

![Phase 2 pipeline](docs/phase_2.png)

Build Phase 1 first.

### 1. Download

```bash
python3 download_open_meteo.py
python3 download_fwi_weather.py
python3 download_hrrr.py              # several GB
python3 download_gridmet.py
python3 download_nifc_history.py
python3 download_reference_layers.py
python3 download_osm.py               # about 1.3 GB
LANDFIRE_EMAIL=you@example.org python3 download_landfire_fbfm40.py
python3 download_nfmd_fems.py         # prints a link to open in a browser
python3 download_nfmd_fems.py --samples downloaded.csv
```

FEMS refuses requests from scripts, so the live fuel moisture file has to be saved from a browser.

### 2. Clean, link, map and validate

```bash
python3 preprocessing/preprocess_phase2.py
python3 preprocessing/link_phase2.py
python3 mapping/map_phase2_to_rdf.py
python3 mapping/validate_phase2.py
```

Cleaned data and links go to `processed_2026_07/phase2/`, and Turtle files to `knowledge_graph/phase2/`. To rerun over existing output, add `--overwrite` to the link and mapping commands.

| Linked data | Kept within | Option of `link_phase2.py` |
| --- | --- | --- |
| Roads | 20 km of E | `--road-km` |
| Forests and protected areas | 20 km of E | `--area-km` |

Past fires are limited by the download: CAL FIRE within 50 km of S, WFIGS within 20 km. Fuel shares can also be calculated for another area with `--area file.geojson`, if it lies inside the downloaded fuel tiles.

### 3. Load into GraphDB

```bash
python3 mapping/load_graphdb.py --repository ffonto-kg-phase-2
```

For a repository that already holds an older build, add `--reload-shapes`.

## Competency questions

### Phase 1

The `queries/` folder holds one SPARQL query per question. Run them all with:

```bash
python3 queries/run_queries.py ffonto
```

Pass the repository name: without it the script uses `ffonto-kg-v3`.

| Query | Question |
| --- | --- |
| `cq1` | When was fire E discovered, and when was the first hotspot within *d* km? |
| `cq2` | What are the type, size, containment and behaviour of fire E? |
| `cq3` | Are hotspot count and fire radiative power rising or falling? |
| `cq4` | What was the weather at site S around time T? |
| `cq5` | Which schools and hospitals are inside or near fire E? |
| `cq6` | Which hotspots were detected near site S in the hours before T? |
| `cq7` | Which of those hotspots are inside or near a wildfire perimeter? |
| `cq8` | Which fire stations are nearest to fire E? |
| `cq9` | Was detection D made by day or by night? |

To try other inputs, edit the `VALUES` lines in a query. Sample output is in [queries/results.txt](queries/results.txt).

### Phase 2

The nine queries are in [queries/phase2/](queries/phase2/). Run and test them with:

```bash
python3 queries/phase2/run_queries.py
python3 queries/phase2/test_queries.py
```

Results are saved in `queries/phase2/results/`. Questions 4 and 6 return nothing yet: they need the Fire Weather Index (FWI), which is not calculated. Only its daily inputs are prepared. See [queries/phase2/README.md](queries/phase2/README.md).

## Ontology

The namespace is `http://purl.org/ffonto#`. The entry point is [ontology/ffonto.ttl](ontology/ffonto.ttl).

| Folder | Content |
| --- | --- |
| `ontology/modules/` | Eight modules: core, event, weather, fuel, assets, detection, danger, projection |
| `ontology/vocab/` | SKOS code lists |
| `ontology/shapes/` | SHACL shapes |
| `ontology/candidate/` | Reserved for automation once the system is live (not loaded) |
| `ontology/previous/` | Earlier version, kept for reference |

Some classes, such as those in the projection module, are declared from the module design and have no data yet. [docs/phase_2_ontology_gaps.md](docs/phase_2_ontology_gaps.md) records what Phase 2 added.

## July 2026 build

| Item | Count |
| --- | --- |
| Fire incidents | 1,539 |
| Fire perimeters | 90 |
| Thermal hotspots | 5,751 |
| Weather stations | 247 |
| Weather reports (cleaned rows) | 973,901 |
| Facilities | 16,676 |
| Triples in the data files | 3,891,065 |
| SHACL violations | 0 |

Validation also raised warnings for fires whose source record gives no containment status (790) or no size (703).

Phase 2 adds 62,819 triples with 0 violations, and warnings for past fires with no containment status (341) or size (14).

## Limitations

- Mapped perimeters are often final footprints, not the fire's extent at a given time.
- A thermal hotspot is not necessarily a wildfire.
- Fire-to-hotspot links come from distance and date, so they are associations, not confirmed attributions.
- Query distances from a site use a flat-earth approximation in the Phase 1 queries.
- Phase 2 links are fixed to one fire and one site. Other ones need the link and mapping steps rerun, and some need new downloads.
- Wind and dead fuel moisture are modelled, not measured. HRRR and Open-Meteo wind speeds at S differ.
- CAL FIRE and WFIGS fire history overlap, and not every match is found. Do not add their counts.

## Other months

This section covers Phase 1. The Phase 2 steps have only been run for July 2026.

The download and cleaning scripts for FIRMS, WFIGS and GHCNh accept `--month YYYY-MM`. For another month:

- Copy or point `download_hifld.py --out` to that month's `hifld/` folder.
- Pass `--data processed_YYYY_MM` to `link_to_fire.py`, `map_to_rdf.py` and `load_postgis.py`.
- Check the FIRMS availability warnings. Recent months may need the near-real-time (`_NRT`) products through `--sources`.

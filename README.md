# FFOnto-KG

A wildfire knowledge graph for California, built on the FFOnto ontology. The pipeline downloads public fire, satellite, weather and facility data, cleans and spatially links it, maps it to RDF, validates it with SHACL and loads it into GraphDB.

The default study period is **July 2026**.

```
<img width="1442" height="1782" alt="Feasibility-Page-27 drawio" src="https://github.com/user-attachments/assets/8c0ebd53-a5ff-4f7a-8329-2f2c75f82fb5" />

```

## Data sources

| Source | Content | Script |
| --- | --- | --- |
| [NIFC WFIGS](https://data-nifc.opendata.arcgis.com/) | Fire incidents and perimeters | `download_nifc_wfigs.py` |
| [NASA FIRMS](https://firms.modaps.eosdis.nasa.gov/) | VIIRS and MODIS thermal hotspots | `download_nasa_firms.py` |
| [NOAA GHCNh](https://www.ncei.noaa.gov/products/global-historical-climatology-network-hourly) | Hourly station weather | `download_noaa_ghcnh.py` |
| HIFLD layers (public ArcGIS copies) | Hospitals, schools, fire stations | `download_hifld.py` |

HIFLD Open was shut down in 2025, so the facility layers are fixed, older snapshots held by other agencies (hospitals and public schools date from 2018–19). They do not reflect July 2026. The download script records where each layer came from in `sources.json`.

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
pip install pyshacl                              # for validation
pip install -r mapping/requirements-postgis.txt  # optional
```

## Build the knowledge graph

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

GraphDB does not enforce the warning-level rules or the date-order rules. Only `validate.py` checks those.

### Optional: load geometries into PostGIS

```bash
export PGPASSWORD=your_password
python3 mapping/load_postgis.py
```

This fills five tables in the `ffonto` schema, keyed by the same IRIs as the graph. `PGHOST`, `PGPORT` and `PGUSER` override the connection defaults. Reruns empty and refill the tables.

## Competency questions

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

## Ontology

The namespace is `http://purl.org/ffonto#`. The entry point is [ontology/ffonto.ttl](ontology/ffonto.ttl).

| Folder | Content |
| --- | --- |
| `ontology/modules/` | Eight modules: core, event, weather, fuel, assets, detection, danger, projection |
| `ontology/vocab/` | SKOS code lists |
| `ontology/shapes/` | SHACL shapes |
| `ontology/candidate/` | Terms awaiting expert review (not loaded) |
| `ontology/previous/` | Earlier version, kept for reference |

Some classes, mainly in the fuel, danger and projection modules, are declared from the module design and have no data yet.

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

## Limitations

- Mapped perimeters are often final footprints, not the fire's extent at a given time.
- A thermal hotspot is not necessarily a wildfire.
- Fire-to-hotspot links come from distance and date, so they are associations, not confirmed attributions.
- Query distances from a site use a flat-earth approximation.

## Other months

The download and cleaning scripts for FIRMS, WFIGS and GHCNh accept `--month YYYY-MM`. For another month:

- Copy or point `download_hifld.py --out` to that month's `hifld/` folder.
- Pass `--data processed_YYYY_MM` to `link_to_fire.py`, `map_to_rdf.py` and `load_postgis.py`.
- Check the FIRMS availability warnings. Recent months may need the near-real-time (`_NRT`) products through `--sources`.

# Polar lights

## Project Overview
Polar Lights is a data-processing and visualization project for auroral and ionospheric monitoring. The pipeline coordinates multiple workflows (aurora mapping, ROTI, adjusted TEC, and supporting data products) and writes output plots and artifacts for a selected date.

## Run in Google Colab

You can create the graphs you are interested. To do so, follow the link below. First, run the **Set up environment** block, and then proceed to whichever section interests you.

[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/Yuri-ga1/Polar-lights/blob/main/notebooks/00_examples_and_run.ipynb)

[Open notebook 03 — AIA Synoptic in Colab](https://colab.research.google.com/github/Yuri-ga1/Polar-lights/blob/Solar-disk-plotter/notebooks/03_coronal_hole_aia_colab.ipynb)

## Installation (Poetry)
1. Install Poetry (if not already installed).
2. Install dependencies:

```bash
poetry install
```

3. Run commands in the Poetry environment with `poetry run ...` or open a shell:

```bash
poetry shell
```

## Backend API

The HTTP backend has a separate entrypoint and optional dependencies:

```bash
poetry install --extras backend
poetry run uvicorn app.backend.api:create_app --factory --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000/docs` for the catalog, availability, data and job APIs.
Run `poetry run python -m app.backend.worker` in a separate terminal/service to
execute background jobs. API processes only accept and serve jobs by default.
See [worker lifecycle, recovery and migration](docs/worker.md).

The backend uses `files/processed/data.csv` and preserves the existing notebook
caches and pipeline interfaces. See [backend setup and API contracts](docs/backend.md)
for Arrow maps, streaming keograms, render jobs, configuration and tests.
Runtime TOML settings, Hot Reload rules and job snapshots are documented in
[configuration](docs/configuration.md).

## Web interface

The Stage 1 workspace lives in `frontend/`. With Node 22.12+ and the backend
running separately on port 8000:

```bash
cd frontend
npm ci
npm run dev
```

Open `http://127.0.0.1:5173`. Use `npm run dev:mock` for a standalone demo with
MSW synthetic data. See the [frontend guide](frontend/README.md) for controls,
API integration, persistence, and unit/browser test commands.

## Running the Pipeline
You can run the pipeline from Python by calling the existing entrypoint in `main.py` or by constructing `MainPipelineConfig` and calling `run_main_pipeline`.

Example:

```python
from app.pipeline.main_pipeline import MainPipelineConfig, run_main_pipeline

config = MainPipelineConfig(
    date_str="2024-01-15",
    download_base_dir="files",
    plots_base_dir="results",
    ionosonde_code=None,
    cosmic_station_codes=None,
    simurg_email=None,
)

run_main_pipeline(config)
```

Local data uses one shared store: raw responses are in `files/raw/<source>/`,
normalized tables are in `files/processed/<source>.csv`. SIMuRG map files are
kept unchanged in `files/maps/<product>/`, so their original date/DOY filenames
remain available to the processor. Repeating a supported
space-weather request reuses processed data and downloads only missing ranges.
Generated plots are stored under `results/<date>/`.

For the Aurora Observations map, the source can be selected with
`source="aurorasaurus"` or `source="spaceweatherlive"` in
`run_observation_workflow` (or with `observation_source` in
`MainPipelineConfig`).

SpaceWeatherLive requests use a random 10–20 second delay and up to three
attempts. Failed dates or observation pages are reported and skipped so the
remaining workflow can continue.

## Notebook Usage
Use the notebook at `notebooks/00_examples_and_run.ipynb` as the visual entry point.

- **Section 1 — Examples (precomputed results):**
  Displays committed reference plots only (no pipeline execution).
- **Section 2 — Run with your parameters:**
  Lets you set `date_str`, optional station/email parameters, run the real pipeline, and show generated PNG outputs inline.

Reference examples are stored in:

- `notebooks/graph_examples/` (committed gallery assets)

Runtime-generated outputs are stored in:

- `results/`

Downloaded source files are stored under `files/raw/`; processed tables and
multidimensional maps are stored under `files/processed/` and `files/maps/`.

## SDO/HMI solar disk with NOAA active regions

```bash
poetry install
poetry run python -m app.pipeline.solar_disk_pipeline --date 2026-01-20 --time 12:00:00
```

The compatible default downloads the nearest Helioviewer HMI continuum JP2 and the historical NOAA
Solar Region Summary, rotates region coordinates to the HMI WCS epoch, and saves
an annotated PNG plus source/coordinate metadata in `results/2026-01-20/`.
Subsequent runs use the file cache; `--force-download` refreshes it.

```python
from app.pipeline.solar_disk_pipeline import SolarDiskConfig, build_solar_disk

fig, ax = build_solar_disk(SolarDiskConfig(requested_time="2026-01-20T12:00:00Z"))
```

See [the solar disk section in the main notebook](notebooks/00_examples_and_run.ipynb) for multiple dates and
`PlotConstructor` integration, and [source and coordinate details](docs/solar_disk.md)
for the scientific conventions, configuration, and control-run verification.

For scientific JSOC FITS, use `SolarDiskConfig(provider="jsoc", jsoc_email=email,
requested_time="2026-01-20T12:00:00Z")`. The notebook asks for your registered
email. Shared SQLite and lossless HDF5 reuse one observation across users; repeat
requests read local data with zero JSOC HTTP calls. `provider="auto"` permits a
labelled visual JP2 fallback. See [JSOC/SDO acquisition](docs/jsoc_sdo.md).

To render every available ROTI or adjusted TEC map from a notebook, stream the
SIMuRG slices into `plot_all_maps`. The helper splits output into several PNG
files instead of trying to place the whole time range into one oversized figure.

```python
from app.simurg.simurg_processor import DataProduct, SimurgProcessor
from app.visualization.roti_plotter import plot_all_maps

processor = SimurgProcessor(folder_path="files/2025-04-16/simurg")

output_dir = plot_all_maps(
    data=processor.iter_slices("2025-04-16", product_type=DataProduct.TEC_ADJUSTED),
    product_type="tec_adjusted",
    save_dir="results/2025-04-16",
    maps_per_figure=4,
    show_noon_line=True,
    terminator_height_km=0,
)
```

For `PlotConstructor`, use `time="all"` or `plot_all_times=True` in map params.

### Manual plume tracking

[`notebooks/02_plume_tracking.ipynb`](notebooks/02_plume_tracking.ipynb) tracks
manual upper plume boundaries on local TEC adjusted maps. Set at least two UTC
timestamps, inspect maps without annotations, then enter ordered `(lon, lat)`
vertices (or use the optional interactive mouse picker). The notebook shows
individual boundaries, paired overlays, the vertical intersection with the
second boundary, both triangle legs, and a directed displacement arrow.
Speed is the great-circle central angle between boundary centers divided by
elapsed hours, in degrees/hour; direction is the initial spherical bearing.
The directed map arc follows that same great circle. Longitude/latitude triangle
guides are optional and do not determine speed. Centers retain the halfway point
along the manually drawn longitude/latitude polyline. PNG, CSV, and annotation
JSON export is optional.

## Логирование

Backend, frontend и научный pipeline сохраняют отдельные JSONL-журналы в `logs/`.
Настройки, корреляция событий, ротация, примеры и тесты описаны в
[docs/logging.md](docs/logging.md).

## Docker deployment

The production stack runs the frontend, API and background worker with Docker
Compose. The supported host is Ubuntu 24.04 on Linux amd64 with Docker Compose
v2.39 or newer. Install Docker Engine and the Compose plugin from Docker’s
[official Ubuntu repository](https://docs.docker.com/engine/install/ubuntu/):

```bash
sudo apt update
sudo apt install -y ca-certificates curl
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
sudo tee /etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: $(. /etc/os-release && echo "${UBUNTU_CODENAME:-$VERSION_CODENAME}")
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
sudo apt update
sudo apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo systemctl enable --now docker
sudo docker run hello-world
sudo docker compose version
```

Run the following from the repository root for the first setup. Set `POLAR_UID`
and `POLAR_GID` in `.env` to the numbers printed by `id -u` and `id -g`; these
let the containers write data as your account rather than root.

```bash
cp .env.example .env
chmod 600 .env
id -u
id -g
# Enter those values as POLAR_UID and POLAR_GID in the file.
nano .env
mkdir -p files/raw files/processed files/maps files/cache files/jobs results logs
sudo chown "$(id -u):$(id -g)" files files/raw files/processed files/maps files/cache files/jobs results logs
sudo docker compose config --quiet
sudo docker compose build
sudo docker compose up -d --wait --wait-timeout 180
sudo docker compose ps
```

Open <http://127.0.0.1:8080>. Follow startup with `sudo docker compose logs -f api worker`
to watch the services; press Ctrl+C to stop following logs. To stop the stack while
keeping its containers and data, run `sudo docker compose stop`. Start the stopped
containers again with:

```bash
sudo docker compose start
```

To bring the stack up after a machine reboot, or to apply source changes, use:

```bash
sudo docker compose up -d --build --wait
```

The deployment guide covers permissions for existing data, configuration, upgrades,
backups, cleanup and health checks.

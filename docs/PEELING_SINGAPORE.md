# Peeling Singapore: the film in the dashboard

A narrated, interactive 2:16 film (tab **Peeling Singapore**, `/#film`) and a 46-second vertical Short, both drawn by the same engine from the same data. It belongs to lens `urban_av_sim_v2`, so the two-lens cap still holds.

**Can be changed later (owner, 2026-12-22):** the film is embedded here as it is for now. Once it is on Teranolika, the embed can be replaced with the YouTube player to keep the dashboard light. New films go to YouTube first and are not embedded.

## Where things are

| Part | Place |
|---|---|
| Engine, shaders, traffic, rule model | `web/film/{film,gfx,sim,model,console,tab}.js`, `film.css` |
| Timeline: cameras, layer cues, numbers, sources | `web/film/beats.js` |
| Narration text | `web/film/script.json` |
| Build scripts | `scripts/film/` |
| Scene pack, images, audio, Short (about 14 MB plus the MP4) | `${MARGADATA_DIR}/lenses/urban_av_sim_v2/film_singapore/` |
| Raw inputs | `gdrive:margagrid-lake/raw/singapore_open/2026-12/singapore_open_2026-12.tar.zst`, hashes in `SOURCES.lock.yaml` (`sg_*`, `nasa_blue_marble_*`) |

The server hands out film data at `/film/singapore/<name>` from a fixed allowlist (`FILM_FILES`).

## What is real and what is a scenario

- **Measured:** signs, signal heads, painted lines, kerbs, arrows, lamps, parking lots (LTA, URA); land use (URA Master Plan 2025, SingStat); car park occupancy and taxi positions for Wednesday 16 December 2026 (data.gov.sg feeds); speeds, vehicles and ridership (LTA, SingStat); the satellite photograph (Sentinel-2).
- **Estimated:** heights of about 70% of the buildings (no height tag in OpenStreetMap); the 95% parked share; the 84% empty lane.
- **Assumed:** every capacity gain. Also the 120 s signal cycle, vehicle mix and demand at the junction, because Singapore does not publish them. Cars at the junction are simulated.

The rule model is `web/film/model.js`. Main results: one expressway lane goes from 2,000 to 4,000 vehicles an hour at 100% automated; +11% at one third automated; +33% at one third if every car broadcasts. Booked slots lift a main-road lane at the junction from 871 to 1,667 vehicles an hour. The 500 hectares is that spare 48% times 3,177 lane-km times 3.3 m, with today's traffic. It treats every main-road lane as if it were limited by a junction like this one, so read it as an upper bound.

## Rebuild

```
python -I scripts/film/fetch_inputs.py RAW LIVE 2026-12-16
python scripts/film/satellite_search.py S2 && python scripts/film/satellite_composite.py S2 && python scripts/film/satellite_grade.py S2/comp.npy OUT S2/preview.jpg
python -I scripts/film/build_pack.py --raw RAW --osm Singapore.osm.pbf --live LIVE --out OUT
HF_HUB_OFFLINE=1 ~/fsdata/venv/bin/python scripts/film/build_audio.py --out OUT --cache CACHE
python scripts/film/render_frames.py short 1080x1920 30 0 1391 FRAMES
```

`earth.jpg` and `region.jpg` are NASA Blue Marble images from GIBS and sit in the archive. If the narration changes, rebuild the audio first: every cue in `beats.js` is tied to a spoken word, and `tests/test_film.py` fails if a cue word disappears.

## Another city

The engine needs a pack with the same arrays, two junction paths and new cues. The hard part is the data: few cities publish kerbs, signs and painted lines as open vector layers.

# nepal-map-agent

AI assistants for Nepal that answer **disaster** and **tourism** questions using
**grounded geographic data** (OpenStreetMap, official boundaries and the 2021 census),
built as a **microservices** system.

> Core idea: the AI never guesses geography. It calls a data service that returns
> real data and says honestly when data is missing (**unknown ≠ none**).

This is also a learning project: the goal is to understand microservices
architecture (service boundaries, API gateway, service-to-service calls, Docker
networking), not just to ship features.

---

## 1. System overview

```
                         client (curl / future frontend)
                                       │
                                       │  NORTH-SOUTH traffic (outside → system)
                                       ▼  only public port: 8000
                         ┌───────────────────────────┐
                         │        api-gateway        │
                         │ routing · auth · timeouts │
                         │ rate limit · request IDs  │
                         │ CORS · combined /health   │
                         └──┬──────────┬──────────┬──┘
                /disaster/* │          │ /tourism/*│ /geo/*
                            ▼          ▼          │
              ┌──────────────────┐ ┌──────────────────┐
              │ disaster-        │ │ tourism-         │   │
              │ assistant        │ │ assistant        │   │
              │ LLM + geo tools  │ │ LLM + geo tools  │   │
              └────────┬─────────┘ └────────┬─────────┘   │
                       │                    │             │
                       │   EAST-WEST traffic (service → service, direct,
                       │   inside the Docker network, NOT via the gateway)
                       ▼                    ▼             ▼
                     ┌──────────────────────────────────────┐
                     │              geo-data                │──► Nominatim (fallback)
                     │ /resolve /profile /amenities         │──► tlf-geo boundaries
                     │ /amenities/area  (+ /pois planned)   │     + 2021 census
                     └──────────────────┬───────────────────┘
                                        │ SQL (owned by geo-data only)
                                        ▼
                     ┌──────────────────────────────────────┐
                     │   PostGIS  (OSM data from .pbf)      │
                     └──────────────────────────────────────┘
```

### Services

| Service              | Role                                                     | Port (internal)  | Public?                      | Status                |
| -------------------- | -------------------------------------------------------- | ---------------- | ---------------------------- | --------------------- |
| `api-gateway`        | Single entry point; forwards requests to services        | 8000             | **Yes** (only one)           | Planned               |
| `geo-data`           | Grounded geography + amenity data API; owns PostGIS      | 8001             | Via gateway at `/geo/*`      | **Done** (126 tests)  |
| `disaster-assistant` | LLM agent for disaster questions, uses geo-data as tools | 8002             | Via gateway at `/disaster/*` | Started (config only) |
| `tourism-assistant`  | LLM agent for tourism questions, uses geo-data as tools  | 8003             | Via gateway at `/tourism/*`  | Planned               |
| `postgis`            | Spatial database (Postgres 18 + PostGIS 3.6)             | 5432 (host 5433) | No                           | **Done**              |

_(Ports 8000, 8002 and 8003 are proposed; 8001 and 5433 are in use today.)_

---

## 2. Design principles

1. **Each service owns its data.** Only `geo-data` touches PostGIS. Everyone
   else reaches the data through `geo-data`'s HTTP API. No other service gets
   database credentials.
2. **One public door.** Only the gateway's port is exposed. Every other service
   is reachable only inside the Docker network, by container name
   (e.g. `http://nepal-geo-data:8001`).
3. **North-south vs east-west traffic (decision: Option A).**
   - _North-south_ (outside → system) **always goes through the gateway**, where
     auth, rate limits and CORS apply.
   - _East-west_ (service → service) **goes directly** between services, not
     through the gateway. Reasons: one LLM question can trigger 3–5 geo-data
     calls (fewer hops is faster); internal calls shouldn't use up the user's
     rate limit; the system's insides keep working even if the gateway is slow.
   - The switch is one line: assistants read `GEO_DATA_URL` from the environment.
4. **The gateway has no business logic.** It routes, protects and observes.
   It never knows what a hospital or a trek is.
5. **geo-data is a first-class, reusable service.** It's not just a backend for
   the assistants: a frontend can call `/geo/amenities` directly (instant, free,
   deterministic) without paying for an LLM.
6. **Unknown ≠ none.** Missing OSM tags are returned as `null`/unknown with a
   warning, never as zero. Assistants must pass `data_warning` on to users.
7. **Fail clearly.** Every cross-service call has a timeout and a defined
   behaviour when the other side is down (e.g. 502/503/504 with a message, never
   a hang).

---

## 3. Request flow examples

**A. Direct data request (no LLM)**

```
client ──GET /geo/amenities?lat=27.99&lon=83.22──► gateway
gateway ──(checks key, rate limit, adds X-Request-ID)──► geo-data /amenities
geo-data ──SQL──► PostGIS ──► geo-data ──JSON──► gateway ──► client
```

**B. Assistant question**

```
client ──POST /disaster/ask {"question": "Hospitals near Chhatradev?"}──► gateway
gateway ──► disaster-assistant /ask
disaster-assistant ──► LLM: "here is the question + available tools"
LLM ──► "call resolve('Chhatradev')"
disaster-assistant ──direct──► geo-data /resolve        ← east-west
LLM ──► "call amenities(lat, lon, 10000)"
disaster-assistant ──direct──► geo-data /amenities      ← east-west
LLM ──► final grounded answer (incl. data warning)
disaster-assistant ──► gateway ──► client
```

The same `X-Request-ID` is logged by every service, so you can follow one
request through all of them.

---

## 4. Component responsibilities

### api-gateway (planned, own FastAPI service)

- Route by path prefix: `/geo/*` → geo-data, `/disaster/*` → disaster-assistant,
  `/tourism/*` → tourism-assistant.
- Per-route timeouts (assistants are slow because of the LLM, e.g. 60 s; geo-data
  e.g. 10 s).
- Simple API-key auth (real user accounts/JWT later).
- Rate limiting. This matters because LLM calls cost money and `/resolve` can fall
  back to Nominatim (max 1 request/s).
- Generate/forward `X-Request-ID`.
- CORS (moves here from geo-data).
- `GET /health`: combined health of every service behind it.

### geo-data (done)

- `GET /health`: database status + OSM `data_as_of`.
- `GET /resolve?q=`: 3-tier place resolver (curated landmarks → 77 districts and
  753 local levels → Nominatim), with ambiguity detection.
- `GET /profile?lat&lon`: province → ward hierarchy + 2021 demographics.
- `GET /amenities?lat&lon&radius_m`: disaster amenities in 7 categories.
- `POST /amenities/area`: amenities inside a polygon or a local-level code.
- **Planned:** a tourism POI endpoint (e.g. `/pois?kind=tourism`) for hotels,
  viewpoints, temples, trekking etc. It goes in geo-data because geo-data owns
  the database.
- Details: [`services/geo-data/README.md`](services/geo-data/README.md).

### disaster-assistant / tourism-assistant (in progress / planned)

- `POST /ask`: takes a question, runs an LLM tool-calling loop, returns a
  grounded answer.
- `geo_client.py`: the only file that talks to geo-data over HTTP.
- `tools.py`: geo-data functions described as tools the LLM can call.
- `config.py`: `GEO_DATA_URL`, timeouts, LLM settings from environment variables.
- The LLM API key lives **only** in the assistants' environment, never in the
  gateway's.
- The two assistants have the same structure and different prompts and tools.

---

## 5. Decisions

| Decision                 | Choice                                            | Why                                                                                                        |
| ------------------------ | ------------------------------------------------- | ---------------------------------------------------------------------------------------------------------- |
| Gateway technology       | Own FastAPI service                               | Learn what a gateway does inside (vs. Nginx/Traefik config)                                                |
| Internal traffic         | Direct service-to-service (Option A)              | Fewer hops, gateway not a single point of failure for internal calls, rate limits only for outside traffic |
| Is geo-data public?      | Yes, through the gateway at `/geo/*`              | Reusable by frontends without LLM cost                                                                     |
| Where tourism data lives | New endpoint in geo-data                          | geo-data owns PostGIS; avoids two services sharing one database                                            |
| Assistant behaviour      | LLM agent with tool calling                       | Assistants choose which geo-data calls to make                                                             |
| Choosing an assistant    | Explicit routes (`/disaster/ask`, `/tourism/ask`) | Simple; automatic routing would be a separate router service later                                         |

### Open questions

- [ ] **LLM provider:** OpenAI / Anthropic / Gemini / Ollama (local)?
- [ ] **Shared code** between the assistants (geo client, LLM loop): copy into
      each service (simpler, no coupling) or a small shared package?
- [ ] **Auth:** single API key now, JWT later?
- [ ] **API versioning** for geo-data once it's public (`/geo/v1/...`)?

---

## 6. Roadmap

1. **Finish the geo client** in `disaster-assistant` (fill in the blanks; rename
   `db_client.py` → `geo_client.py`; add `profile()` and `amenities()`; handle
   timeouts/errors).
2. **disaster-assistant:** `tools.py` + LLM loop + `POST /ask`, run locally.
3. **api-gateway:** routing, timeouts, request IDs, then auth and rate limit.
4. **geo-data:** add the tourism POI endpoint.
5. **tourism-assistant:** same pattern as disaster-assistant.
6. **docker-compose:** add all services, close every port except the gateway's.
7. **Tests** for each new service (mock the services they depend on).

---

## 7. Repository layout

```
nepal-map-agent/
├── README.md                 ← this file (concept + system design)
├── docker-compose.yml        ← postgis + geo-data (more services to come)
├── .env.example              ← copy to .env
├── migrate_from_old.ps1      ← move .env, data/, .git from an older copy
├── data/                     ← nepal-latest.osm.pbf (git-ignored, ~390 MB)
├── scripts/
│   ├── refresh_osm.ps1           monthly OSM re-import with safe DB swap
│   ├── register_refresh_task.ps1 Windows scheduled task (don't run yet)
│   └── verify_geo_data.ps1       end-to-end smoke test for geo-data
└── services/
    ├── geo-data/             ← done
    ├── disaster-assistant/   ← in progress
    ├── tourism-assistant/    ← planned
    └── api-gateway/          ← planned
```

---

## 8. Quick start (current state)

```powershell
# 1. Config
copy .env.example .env        # then set real passwords

# 2. Database
docker compose up -d postgis

# 3. First time only: import OSM data
#    (see services/geo-data/README.md, section 4)

# 4. Everything
docker compose up --build -d
docker compose ps             # both services should be "healthy"

# 5. Check
powershell -ExecutionPolicy Bypass -File scripts\verify_geo_data.ps1
# API docs: http://localhost:8001/docs
```

The imported data lives in the `osm_pgdata` Docker volume, so restarting
containers does **not** require a re-import.

Moving from an older copy of the project: see `migrate_from_old.ps1`.

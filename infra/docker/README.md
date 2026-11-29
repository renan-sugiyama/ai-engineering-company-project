# Local Docker Compose development

Run the commands below from the repository root with Docker Desktop running and
Docker Compose 2.20.2 or newer. The Compose configuration loads `.env.local`
automatically; it is not necessary to pass `--env-file`.
These images are for development, not production. They mount the repository
into the containers; local environment files are therefore accessible inside
the application containers even though they are excluded from image builds.

## Configuration

For telemetry, reporting, dashboard, or the full stack, configure the existing
`.env.local` file with `TELEMETRY_POSTGRES_PASSWORD`,
`TELEMETRY_OWNER_PASSWORD`, and `TELEMETRY_INGEST_PASSWORD`. Use the same
passwords as the existing PostgreSQL volume.

For knowledge queries, configure `.env.local` at the repository root with
`EMBEDDING_MODEL`, `EMBEDDING_API_KEY`, `EMBEDDING_BASE_URL`,
`GENERATION_MODEL`, `GENERATION_API_KEY`, and `GENERATION_BASE_URL`. On first
startup the knowledge initializer uses the embedding provider to create the
collection, which may incur costs. It leaves an existing collection unchanged.
Reindexing is explicit and replaces the collection:

```sh
docker compose exec knowledge-api python -c 'from data.process.rag import setup; print(setup())'
```

The dashboard uses a separate SQLite volume for authentication and starts with
no users. To generate a password hash inside its container:

```sh
docker compose exec -e PYTHONPATH=/workspace/services/auth-api auth-api python -m app.passwords
```

Then run `docker compose exec auth-api python` and insert the generated hash:

```python
import sqlite3
connection = sqlite3.connect('/data/auth.sqlite3')
connection.execute('INSERT INTO users (id, username, password_hash) VALUES (?, ?, ?)',
                   ('operator-001', 'operator', '<generated-password-hash>'))
connection.commit()
connection.close()
```

## Start and stop

The root Makefile provides shortcuts for the Compose commands:

```sh
make help
make up                         # All services
make incident                   # Incident API and UI
make inventory                  # Inventory API and UI
make up SERVICE=inventory-api   # One service and its dependencies
make up PROFILE=dashboard       # One profile
make up BUILD=1                 # Build before starting
make stop SERVICE=inventory-api # Stop one service
make ps
make logs SERVICE=incident-api
make down                       # Remove containers, preserving volumes
```

`make stop PROFILE=dashboard` stops every service in that profile, including
shared dependencies that may be used by other profiles.

The equivalent Compose commands are:

```sh
# Individual application or pair
docker compose --profile incident up -d --build
docker compose --profile inventory up -d --build
docker compose --profile website up -d --build
docker compose --profile knowledge up -d --build
docker compose --profile dashboard up -d --build

# Individual service, including its declared dependencies
docker compose up -d --build inventory-api

# All services
docker compose --profile '*' up -d --build

# Status and logs
docker compose --profile '*' ps -a
docker compose logs -f incident-api

# Stop selected services without stopping shared dependencies
docker compose stop incident-manager incident-api

# Stop and remove all Compose containers, preserving named volumes
docker compose --profile '*' down
```

Additional profiles are `auth`, `aggregator`, `telemetry`, `reporting`, and
`infrastructure`. Stopping an entire profile also stops its shared services,
which may affect other running groups. `up --no-deps` skips initialization and
should only be used when the required dependencies are already available.

Local addresses: website `http://localhost:3000`, dashboard
`http://localhost:3001`, knowledge assistant `http://localhost:3002`, inventory
manager `http://localhost:5173`, and incident manager `http://localhost:5174`.
The APIs use ports 8000 through 8006, respectively: telemetry, inventory,
dashboard aggregator, auth, incident, reporting, and knowledge.

## Data and reloads

PostgreSQL and Qdrant retain their existing Compose volumes. Auth, inventory,
and incident SQLite databases use separate named Docker volumes; existing
SQLite files from local, non-Docker runs are not imported automatically.
Do not use `down --volumes` unless you intend to delete these Docker databases.

Code is bind-mounted with development reload enabled. Polling is enabled by
default for Docker Desktop; set `WATCHFILES_FORCE_POLLING`,
`CHOKIDAR_USEPOLLING`, or `WATCHPACK_POLLING` to `false` to disable it where
native file notifications work. Node dependencies are refreshed when a
frontend's package manifest or lockfile changes and the container is started.
After changing Python requirements, rebuild the affected image with
`docker compose up -d --build <service>`.

Do not run local applications and the containerized applications on the same
ports simultaneously. Use Compose to stop containerized applications.

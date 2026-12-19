# BRC Analytics Backend

Backend infrastructure for BRC Analytics, organized as a collection of services.

## Structure

```
backend/
├── docker-compose.yml     # Service orchestration
├── nginx.conf            # Reverse proxy configuration
├── docker-build.sh       # Build script with version sync
│
└── api/                  # FastAPI REST API service
    ├── app/              # Application code
    ├── Dockerfile        # API service container
    ├── pyproject.toml    # Python dependencies
    └── README.md         # API-specific documentation
```

## Quick Start

```bash
cd backend

# Create environment file
cp api/.env.example api/.env

# Build and start all services, with the version from package.json and the
# Node version from .nvmrc. Build through this script: a plain
# `docker compose build` stops because NODE_VERSION isn't set.
./docker-build.sh

# Check health
curl http://localhost:8080/api/v1/health

# View logs
docker compose logs -f

# Stop services
docker compose down
```

## Services

- **nginx** (port 8080): Reverse proxy, public-facing entry point
- **api**: FastAPI REST API (internal, accessed via nginx)
- **redis**: Cache layer (internal)

See `api/README.md` for API-specific documentation.

## Port Configuration

For security, only nginx is exposed externally. Backend services (API, Redis) are only accessible within the Docker network.

- External access: `http://localhost:8080` → nginx → routes to services
- Direct backend access (dev only): `docker compose exec backend curl http://localhost:8000`

## Running Tests

API smoke tests verify the backend endpoints are working correctly.

```bash
# Start services first (if not already running)
cd backend
cp api/.env.example api/.env
./docker-build.sh

# Wait for healthy status
curl http://localhost:8080/api/v1/health

# Run smoke tests
cd api
uv run --extra dev pytest tests/ -v

# Stop services when done
cd ..
docker compose down -v
```

Tests can also target a different endpoint via environment variable:

```bash
API_BASE_URL=https://staging.example.com uv run --extra dev pytest tests/ -v
```

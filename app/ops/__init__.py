"""Database operations: backup, restore, retention cleanup, disk monitoring.

Operates on the self-hosted MongoDB instance (docker-compose.yml "mongo"
service) via `docker exec` (mongodump/mongorestore run inside the container,
so no MongoDB Database Tools install is needed on the host).
"""

OPS_RUNS = "ops_runs"
MONGO_CONTAINER = "web-data-extractor-mongo"

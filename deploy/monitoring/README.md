# Monitoring stack

Prometheus and Grafana run on the same VPS as the API. Both bind to localhost; the public proxy does not expose monitoring.

## Services

| Service | Address | Purpose |
|---|---|---|
| API `/metrics` | `127.0.0.1:9090` | Prometheus scrape target |
| Prometheus | `127.0.0.1:9091` | metrics storage |
| Grafana | `127.0.0.1:3001` | dashboards, login required |

Grafana has anonymous access and sign-up disabled. Prometheus has no public authentication and is reachable only from localhost.

## Configuration

Copy the example and set strong passwords:

```bash
cd /opt/movie-picker/monitoring
cp .env.example .env
chmod 600 .env
```

Required values:

```text
GRAFANA_ADMIN_USER=admin
GRAFANA_ADMIN_PASSWORD=...
POSTGRES_DB=app
POSTGRES_ANALYTICS_USER=analytics_ro
POSTGRES_ANALYTICS_PASSWORD=...
```

## Read-only PostgreSQL role

Grafana reads analytics tables through a dedicated read-only role. Run once as the database owner (replace the container name with the PostgreSQL container on the host):

```bash
read -rsp 'Analytics role password: ' ANALYTICS_PASSWORD; echo

docker exec -i movie-picker-vps-postgres-1 \
  psql -U app -d app -v ON_ERROR_STOP=1 \
  -v analytics_password="$ANALYTICS_PASSWORD" <<'SQL'
CREATE ROLE analytics_ro LOGIN PASSWORD :'analytics_password';
GRANT CONNECT ON DATABASE app TO analytics_ro;
GRANT USAGE ON SCHEMA public TO analytics_ro;
GRANT SELECT ON search_events, movie_events, user_movies TO analytics_ro;
SQL
```

The password in the SQL command must match `POSTGRES_ANALYTICS_PASSWORD` in `.env`.

## Start

```bash
docker compose --env-file .env -f compose.yaml up -d
```

Prometheus/API checks:

```bash
curl -fsS http://127.0.0.1:9090/metrics >/dev/null && echo api-metrics-ok
curl -fsS http://127.0.0.1:9091/-/ready
curl -fsS http://127.0.0.1:3001/api/health
```

## Access from another device

Use an SSH tunnel; do not open the ports publicly:

```bash
ssh -N \
  -L 3001:127.0.0.1:3001 \
  -L 9091:127.0.0.1:9091 \
  deploy@SERVER
```

Open `http://127.0.0.1:3001` and sign in with the Grafana admin credentials.

## Dashboards

Files are provisioned from `grafana/dashboards/`:

- **Movie Picker — API** — HTTP/RAG/PostgreSQL runtime metrics from Prometheus;
- **Search Analytics** — search queries, zero-result rate, results and RAG errors from PostgreSQL;
- **Movie Engagement** — current likes/watchlists and rating/status transitions from PostgreSQL.

The PostgreSQL datasource uses the `POSTGRES_ANALYTICS_*` environment variables; the Prometheus datasource uses the local Prometheus listener.

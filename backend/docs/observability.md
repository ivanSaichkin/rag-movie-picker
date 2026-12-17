# Наблюдаемость и мониторинг

Документ описывает, как Go-сервис отдаёт метрики, как они защищены от перегрузки и как устроен стек Prometheus + Grafana. Решения и компромиссы — в [decisions.md](decisions.md).

## 1. Что и зачем

Мониторинг отвечает на три вопроса:

1. **Жив ли API** — HTTP-запросы, ошибки, in-flight.
2. **Где задержка** — HTTP, RAG и PostgreSQL pool отдельно.
3. **Что происходит с зависимостями** — gRPC-ошибки RAG и состояние пула БД.

Метрики не влияют на бизнес-логику: HTTP-слой и адаптеры только наблюдают, а домен и сервисы не импортируют Prometheus.

## 2. Отдельный listener

Метрики не входят в основной router:

```text
METRICS_ADDR=127.0.0.1:9090
```

- пустое значение **выключает** listener; это значение по умолчанию;
- в Docker Compose явно задаётся `METRICS_ADDR=0.0.0.0:9090`, а наружу публикуется только `127.0.0.1:9090`;
- на VPS API работает в `network_mode: host`, поэтому достаточно `127.0.0.1:9090`;
- сбой metrics listener **не останавливает API**: ошибка пишется в лог, Prometheus target становится `DOWN`, основной сервер продолжает работу.

Порты:

| Компонент | Адрес | Доступ |
|---|---|---|
| API | `127.0.0.1:8080` | публично через Caddy |
| API metrics | `127.0.0.1:9090` | только localhost/SSH |
| Prometheus | `127.0.0.1:9091` | только localhost/SSH |
| Grafana | `127.0.0.1:3001` | SSH-туннель, вход по паролю |

`/metrics` никогда не проксируется через Caddy.

## 3. Метрики

### HTTP

| Метрика | Тип | Labels |
|---|---|---|
| `movie_picker_http_requests_total` | counter | `method`, `route`, `status` |
| `movie_picker_http_request_duration_seconds` | histogram | `method`, `route` |
| `movie_picker_http_in_flight_requests` | gauge | — |
| `movie_picker_http_response_size_bytes` | histogram | `method`, `route` |

`route` — шаблон Gin (`/api/v1/movies/:movie_id`), а не реальный URL. `method` нормализуется: стандартные HTTP-методы сохраняются, всё остальное превращается в `OTHER`.

### RAG

| Метрика | Тип | Labels |
|---|---|---|
| `movie_picker_rag_requests_total` | counter | `operation`, `code` |
| `movie_picker_rag_request_duration_seconds` | histogram | `operation` |

`operation` — `catalog`, `movie` или `recommend`; `code` — ограниченный набор: `ok`, `not_found`, `invalid_argument`, `unavailable`, `deadline_exceeded`, `internal`.

### PostgreSQL

| Метрика | Тип | Labels |
|---|---|---|
| `movie_picker_db_pool_connections` | gauge | `state` = `acquired`, `idle`, `total`, `max` |

Плюс стандартные `go_*` и `process_*` из Prometheus Go collector.

## 4. Защита от кардинальности

Правила:

- никаких `user_id`, email, query, movie title и сырых URL в labels;
- route — только шаблон, неизвестный маршрут — `unmatched`;
- method — фиксированный набор, остальное — `OTHER`;
- status — HTTP-код;
- RAG code — класс ошибки, а не текст gRPC.

Это важно: каждая уникальная комбинация labels создаёт постоянную серию. Без нормализации клиент мог бы отправлять произвольные HTTP-методы и постепенно раздувать память процесса.

## 5. Порядок middleware

```text
RequestID → Logging → Metrics → Recovery → CheckOrigin → ...
```

`Metrics` находится **снаружи** `Recovery`. Иначе при панике его deferred-код прочитал бы статус `200`, а `Recovery` записал бы `500` уже после. Регрессионный тест проверяет, что паника учитывается как 500.

## 6. Prometheus и Grafana

Стек лежит в [deploy/monitoring](../../deploy/monitoring):

```text
deploy/monitoring/
  compose.yaml
  prometheus.yml
  grafana/
    provisioning/
      datasources/prometheus.yml
      dashboards/dashboards.yml
    dashboards/movie-picker.json
```

- Prometheus: `v3.5.3`, scrape `127.0.0.1:9090`, retention 7 дней / 512 МБ;
- Grafana: `11.4.4-security-01`, anonymous и sign-up выключены;
- оба контейнера в `network_mode: host` и слушают только localhost;
- память ограничена по 192 МБ на контейнер;
- `restart: unless-stopped`.

Обе версии выбраны как patched для затронутых CVE: [Grafana CVE-2025-4123](https://grafana.com/blog/grafana-security-release-high-severity-security-fix-for-cve-2025-4123/) и [Prometheus GHSA-8rm2-7qqf-34qm](https://github.com/prometheus/prometheus/security/advisories/GHSA-8rm2-7qqf-34qm). Теги зафиксированы.

## 7. Доступ администратора

Домена нет, поэтому Grafana и Prometheus не публикуются наружу. Доступ через SSH-туннель:

```bash
ssh -N \
  -L 3001:127.0.0.1:3001 \
  -L 9091:127.0.0.1:9091 \
  deploy@SERVER
```

После этого:

- Grafana: `http://127.0.0.1:3001`;
- Prometheus targets: `http://127.0.0.1:9091/targets`;
- сырые метрики: `http://127.0.0.1:9090/metrics`.

Пароль Grafana хранится только в `/opt/movie-picker/monitoring/.env` с правами `600`.

## 8. Дашборд

Панели:

- HTTP RPS по route;
- p50/p95/p99 HTTP;
- 5xx rate;
- in-flight;
- RAG p95 и ошибки;
- PostgreSQL pool;
- Go goroutines.

SQL-дашборды читают PostgreSQL через read-only роль `analytics_ro`:

- **Search Analytics** — запросы, zero-result, результаты, ошибки, стратегии;
- **Movie Engagement** — лайки, списки, добавления, конверсия, удаления.

Дашборды и ограничения аналитики — в [analytics.md](analytics.md).

Формула 5xx:

```promql
sum(rate(movie_picker_http_requests_total{status=~"5.."}[5m]))
/
sum(rate(movie_picker_http_requests_total[5m]))
```

Без `clamp_min`: при низком трафике он занижает долю ошибок (например, 50% превращает в 10%).

Окно `[5m]` — это **среднее за 5 минут**, а не пиковый RPS. Для короткого нагрузочного теста (20–30 секунд) график показывает примерно в 10 раз меньше. В таких прогонах используется приближённый диапазон Grafana или `$__rate_interval`/`irate(...[30s])`; k6 summary даёт точный RPS.

## 9. Эксплуатация

Включение на VPS:

```text
METRICS_ADDR=127.0.0.1:9090
```

Запуск стека:

```bash
cd /opt/movie-picker/monitoring
cp .env.example .env
chmod 600 .env
# задать GRAFANA_ADMIN_PASSWORD и POSTGRES_ANALYTICS_PASSWORD
docker compose --env-file .env -f compose.yaml up -d
```

Проверки:

```bash
curl -fsS http://127.0.0.1:8080/ready
curl -fsS http://127.0.0.1:9090/metrics | head
curl -fsS http://127.0.0.1:9091/-/ready
curl -fsS http://127.0.0.1:3001/api/health
```

Prometheus target `movie-picker-api` должен быть `UP`.

## 10. Ограничения

- метрики хранятся только в памяти процесса и Prometheus; долгосрочного хранилища нет;
- при падении metrics listener API продолжает работать, но мониторинг недоступен; эксплуатационный сигнал — `up{job="movie-picker-api"} == 0`;
- Grafana OSS настроена на локальный вход; 2FA/SSO не настроены;
- нет tracing и централизованных логов;
- retention Prometheus ограничен размером и временем;
- история нагрузки в k6 не связана автоматически с аннотациями Grafana.

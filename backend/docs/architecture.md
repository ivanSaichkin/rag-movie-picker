# Архитектура Go-бэкенда

Документ описывает, как устроен сервис, из каких слоёв он состоит и как проходят основные сценарии. Это не замена [корневому README](../../README.md): требования и HTTP-контракт остаются там, здесь — реализация и причины решений. Отдельные компромиссы собраны в [decisions.md](decisions.md).

## 1. Контекст

```text
Браузер (HTML/CSS/JS, тот же origin)
                 │ HTTP/JSON
                 ▼
        Go API (backend/) ───────── PostgreSQL
          │        │                 аккаунты, refresh-токены,
          │        │                 история, чаты, списки
          │        └── Redis (опционально): лимиты, кеш каталога
          │
          │ gRPC
          ▼
   Python recommender ──── Qdrant: BM25 + dense
          │
          └── внешний LLM (опционально)
```

Границы ответственности:

- **Go** — HTTP, авторизация, пользовательские данные, история, чаты и личные списки. Go не обращается к Qdrant и LLM напрямую.
- **Python** — подготовка запроса, BM25, эмбеддинги, поиск в Qdrant, выбор фильмов и объяснения через LLM.
- **PostgreSQL** — единственный источник пользовательских данных; снимки истории и карточек хранятся в JSONB.
- **Redis** — необязательная зависимость: лимиты и кеш каталога с fallback в память.
- **Prometheus/Grafana** — отдельный локальный контур наблюдаемости; API отдаёт `/metrics` только на внутреннем listener.

## 2. Слои и зависимости

```text
interfaces/http ──► domain/ports ◄── infrastructure
      │                  ▲                  │
      └── dto/handlers   │                  └── postgres, ragclient, cache, services
                         │
                    domain/models, domain/rules
                         ▲
                       app (сборка)
```

| Пакет | Ответственность | Чего не делает |
|---|---|---|
| `internal/interfaces/http/dto` | JSON-контракты, коды ошибок | не знает SQL и gRPC |
| `internal/interfaces/http/handlers` | разбор запроса, вызов сервиса, ответ | не содержит бизнес-правил |
| `internal/interfaces/http/server/middleware` | request id, логи, recovery, Origin, auth, лимиты, HTTP-метрики | не ходит в БД |
| `internal/domain/models` | доменные структуры | не содержит JSON-тегов хранения |
| `internal/domain/rules` | валидация, ошибки, лимиты, переходы статусов | не знает HTTP и PostgreSQL |
| `internal/domain/ports` | интерфейсы репозиториев, сервисов, кеша | не содержит реализаций |
| `internal/infrastructure/persistence/postgres` | SQL, миграции, JSONB-кодеки, readiness | не знает HTTP DTO |
| `internal/infrastructure/clients/ragclient` | gRPC-клиент RAG, deadline, `request_id`, маппинг ошибок | не знает HTTP |
| `internal/infrastructure/services/*` | бизнес-сценарии: auth, catalog, recommendation, history, usermovies | не создаёт соединения |
| `internal/platform/metrics` | реестр Prometheus, HTTP/RAG-метрики, handler | не содержит бизнес-логики и HTTP-маршрутов |
| `internal/app` | единственное место сборки конкретных зависимостей | не содержит бизнес-логики |

Правило: зависимости направлены внутрь, к `domain`. HTTP-слой не импортирует PostgreSQL, а сервисы не создают пулы, клиентов или Redis. Конкретные реализации выбираются в фабриках `internal/app`.

## 3. Сборка и жизненный цикл

`cmd/api/main.go`:

1. загружает конфигурацию из окружения;
2. создаёт JSON-логгер;
3. вызывает `app.New`;
4. запускает `app.Run` и ждёт сигнал остановки.

`app.New` состоит из трёх фабрик:

- `newInfrastructure` — `pgxpool`, кеш (Redis + fallback или память), gRPC-соединение;
- `newServices` — репозитории, Argon2id, JWT, auth/catalog/recommendation/history/usermovies, cleanup;
- `newHTTPServer` — handlers, middleware, лимитеры, router, `http.Server`;
- metrics listener — отдельный `http.Server`, включается только при непустом `METRICS_ADDR`.

`app.Run` запускает HTTP-сервер, фоновую очистку refresh-токенов и, если включён, metrics listener. Сбой metrics listener логируется, но **не отменяет** основной сервер: доступность API важнее наблюдаемости. При остановке сначала закрывается HTTP, затем RAG-соединение, кеш и пул PostgreSQL. Порядок важен: обработчики не должны использовать уже закрытый пул.

## 4. Сценарии

### 4.1. Регистрация и вход

```text
POST /auth/register|login
  → bindJSON (закрытый контракт)
  → auth.Service
      → validate email/password
      → Argon2id hash / verify
      → users.Create / users.FindByEmail
      → refresh token (32 байта) + family_id
      → sha256(token) в refresh_tokens
      → access JWT HS256
  → Set-Cookie refresh (HttpOnly, SameSite=Strict, Path=/api/v1/auth)
  → 201/200 + access_token
```

Регистрация по умолчанию отключена: при `REGISTRATION_ENABLED=false` маршрут не регистрируется, поэтому ответ — 404. Это не «скрытая» проверка в handler, а отсутствие маршрута.

### 4.2. Refresh, logout, `/me`

- refresh читает cookie, ищет SHA-256 в БД и проверяет срок;
- отозванный токен означает повторное использование: отзывается вся семья `family_id`;
- успешная ротация: старый токен отзывается условным `UPDATE`, создаётся новый в той же семье;
- logout отзывает refresh и очищает cookie; access-токен остаётся валидным до истечения;
- `/me` берёт `user_id` из проверенного access-токена.

### 4.3. Гостевой поиск

```text
POST /guest/recommendations
  → RateLimit("guest", 10/мин)
  → catalog.Service (кеш 5 минут или RAG)
  → валидация query/filters/limit/strategy
  → RAG.Recommend с disable_llm=true и generate_explanations=false
  → ответ без записи в БД
```

Гость не может продолжить чат: `chat_id` в гостевом запросе отклоняется. LLM отключается на сервере, даже если клиент прислал `generate_explanations=true`.

### 4.4. Подбор авторизованного пользователя

```text
POST /recommendations
  → Authenticate (user_id)
  → при chat_id: history.CheckChat (владение)
  → catalog.Service + rules (фильтры, стратегия, лимит)
  → RAG.Recommend
  → history.Create:
       BEGIN
         новый чат INSERT / существующий SELECT ... FOR UPDATE
         INSERT search_history (chat_id, query, filters, requested_limit, response)
       COMMIT
  → 200: chat_id, history_id, mode, items, warnings
```

Ключевые свойства:

- снимок ответа сохраняется в JSONB и при открытии истории RAG не вызывается;
- если снимок не сохранился, пользователь всё равно получает ответ, но видит warning `HISTORY_NOT_SAVED` (`history_id` = `null`);
- чат и первый ход создаются в одной транзакции; добавление в существующий чат блокирует строку чата, чтобы параллельные запросы и удаление не потерялись;
- чат без сохранённых ходов не отображается: заголовок и даты выводятся из `search_history`, а не хранятся отдельно.

### 4.5. История и чаты

- `GET /history` — плоская страница всех ходов пользователя, новые сверху;
- `GET /history/{id}` — полный снимок одного хода;
- `GET /chats` — сводка чатов, заголовок — первые 80 символов самого раннего оставшегося хода;
- `GET /chats/{id}` — чат и его ходы в хронологическом порядке;
- `DELETE /chats/{id}` — удаляет чат, а `ON DELETE CASCADE` удаляет все его ходы;
- `DELETE /history/{id}` — удаляет один ход; чат исчезает, когда у него не остаётся ходов.

Заголовок, вычисляемый из хода, — осознанное решение: удаление одного запроса не оставляет «висящий» заголовок, который ссылается на удалённый текст.

### 4.6. Личные списки

`PUT /my/movies/{id}`:

1. проверяет статус и правило оценки (`liked` только для `watched`);
2. ищет существующую строку;
3. при первой записи получает карточку из RAG и сохраняет JSONB-снимок;
4. при обновлении не вызывает RAG и не меняет снимок;
5. `want_to_watch → watched` переносит оценку из запроса; обратный переход и `watched` без `liked` очищают оценку.

Снимок карточки неизменяем: пользователь видит тот фильм, который был на момент добавления, даже если каталог обновился.

## 5. Ошибки и контракт

Доменные ошибки (`rules`): `ErrNotFound`, `ErrConflict`, `ErrEmailTaken`, `ErrInvalidCredentials`, `ErrUnauthenticated`, `ErrTokenExpired`, `ErrInvalidArgument`, `ErrUnavailable`, `ErrDeadlineExceeded`, `ErrRegistrationDisabled`.

`respondServiceError` отображает:

| Доменная ошибка | HTTP | Код |
|---|---|---|
| `ErrNotFound` | 404 | `NOT_FOUND` |
| `ErrInvalidArgument` | 422 | `VALIDATION_ERROR` |
| `ErrUnavailable` | 503 | `DEPENDENCY_UNAVAILABLE` |
| `ErrDeadlineExceeded` | 504 | `DEADLINE_EXCEEDED` |
| validation | 422 | `VALIDATION_ERROR` |
| прочее | 500 | `INTERNAL` |

RAG-клиент переводит `NotFound` → `ErrNotFound`, `InvalidArgument` → `ErrInvalidArgument`, `Unavailable` → `ErrUnavailable`, `DeadlineExceeded` → `ErrDeadlineExceeded`. Наружу не уходят сырые gRPC-ошибки и внутренние детали — только `code` и безопасное сообщение.

## 6. Данные

- `users`, `refresh_tokens`, `search_history`, `chats`, `user_movies`, `search_events`, `movie_events`;
- пользовательские запросы всегда фильтруются по `user_id` из токена;
- JSONB-снимки отделены от домена и HTTP DTO: кодеки лежат в persistence;
- миграции встроены в бинарник; API их не применяет, это делает отдельный `cmd/migrate` или Compose-сервис;
- `/ready` проверяет PostgreSQL и актуальную версию схемы; RAG в readiness не входит.

Подробно — в [database.md](database.md).

## 7. Кеш и лимиты

- каталог кешируется на 5 минут под ключом `catalog:current`; карточки фильмов не кешируются;
- лимиты — фиксированное окно по IP; login/register/refresh/guest;
- Redis опционален; при сбое `FallbackCache` уходит в память, лимитер работает fail-open;
- подробности — в [caching.md](caching.md), [cache.md](cache.md), [rate-limiting.md](rate-limiting.md).

## 8. Наблюдаемость

### Метрики

Метрики выключены по умолчанию. Явное включение:

```text
METRICS_ADDR=127.0.0.1:9090
```

Listener отдельный, не входит в основной router и не проксируется через Caddy. В Docker Compose API слушает `0.0.0.0:9090`, но наружу порт публикуется только на `127.0.0.1`.

Метрики:

- HTTP: запросы, latency histogram, in-flight, размер ответа;
- RAG: запросы, latency, ограниченный `code`;
- PostgreSQL: acquired/idle/total/max connections;
- стандартные `go_*` и `process_*`.

Labels ограничены: route — шаблон Gin, method — стандартный набор + `OTHER`, без `user_id`, query и email. Подробно — в [observability.md](observability.md).

### Порядок middleware

`Metrics` находится перед `Recovery`, поэтому паника учитывается как `500`, а не `200`. Это закреплено регрессионным тестом.

### Prometheus/Grafana

Стек — в [deploy/monitoring](../../deploy/monitoring); Grafana и Prometheus слушают localhost, доступ — через SSH-туннель. Grafana с авторизацией, anonymous/sign-up выключены. Для нагрузки и результатов — [load-testing.md](load-testing.md).

## 9. Конфигурация и запуск

Конфиг загружается один раз из переменных окружения и валидируется до открытия ресурсов. Обязательны `DATABASE_URL` и `JWT_SECRET` (≥32 символов). Остальные настройки имеют безопасные значения по умолчанию; `REDIS_ADDR` пуст — память; `REGISTRATION_ENABLED` по умолчанию `false`; `RAG_GRPC_ADDR` по умолчанию `127.0.0.1:50051`; `METRICS_ADDR` пуст — metrics listener выключен.

Ошибка конфигурации завершает старт: сервис не должен работать в полунастроенном состоянии. Compose передаёт те же переменные через `.env`, а миграции выполняет отдельный сервис.

## 10. Тесты и проверки

| Уровень | Что проверяет |
|---|---|
| unit | правила, сервисы с fake-портами, handlers, middleware, DTO |
| integration | репозитории на PostgreSQL через testcontainers |
| e2e | HTTP + PostgreSQL + gRPC-заглушка RAG: auth, гостевой поиск, подбор, чат, история, списки, refresh |
| contract | сгенерированные Go/Python-клиенты gRPC |
| lint/security | golangci-lint, `go vet`, `gofmt` |

Тесты с реальной БД отделены тегом `integration`, e2e — тегом `e2e`. Обычные unit-тесты не требуют Docker, сети и модели.

Полное покрытие:

```bash
make coverage
```

Даёт **85.9%** statements: unit + integration + e2e.

## 11. Деплой

Образ собирается в CI из `backend/Dockerfile` вместе с `frontend/` и пушится в GHCR. На сервере Compose скачивает образ, выполняет миграции и пересоздаёт API; Caddy завершает TLS, Python-рекомендер работает отдельно. Monitoring-стек запускается отдельным Compose-проектом и не трогает тома API/PostgreSQL/Qdrant. Подробности — в [deploy/vps/README.md](../../deploy/vps/README.md) и [observability.md](observability.md).

## 12. Аналитика

Аналитика хранится в PostgreSQL отдельно от пользовательских таблиц:

- `search_events` — компактные события поисков: запрос, фильтры, стратегия, mode, результат и ошибки;
- `movie_events` — переходы статусов и оценок личных списков.

Запись best-effort: аналитика не участвует в транзакции пользовательской операции и не влияет на её результат. Срок хранения задаёт `ANALYTICS_RETENTION_DAYS` (по умолчанию 90 дней). Grafana читает таблицы через read-only роль; SQL-дашборды — `Search Analytics` и `Movie Engagement`.

Подробно — в [analytics.md](analytics.md); конкурентность и блокировки — в [concurrency.md](concurrency.md).

## 13. Известные ограничения

- access-токен не отзывается до истечения срока;
- лимиты без Redis локальны для экземпляра;
- снимки истории и карточек не обновляются автоматически;
- нет tracing/OpenTelemetry и полноценного аудита;
- при падении metrics listener API работает, но мониторинг недоступен; эксплуатационный сигнал — `up{job="movie-picker-api"} == 0`;
- один экземпляр API — деплой с коротким простоем;
- полный список компромиссов — в [decisions.md](decisions.md).

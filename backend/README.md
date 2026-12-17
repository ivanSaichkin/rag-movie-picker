# Go-бэкенд RAG Movie Picker

![Go backend CI](https://github.com/ivanSaichkin/rag-movie-picker/actions/workflows/backend-ci.yml/badge.svg)
![Go 1.26](https://img.shields.io/badge/Go-1.26-00ADD8?logo=go&logoColor=white)
![PostgreSQL 16](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)
![Redis 7](https://img.shields.io/badge/Redis-7-DC382D?logo=redis&logoColor=white)
![License MIT](https://img.shields.io/badge/license-MIT-blue.svg)

HTTP API для подбора фильмов: аккаунты, JWT-авторизация, история, чаты и личные списки в PostgreSQL, вызовы Python RAG по gRPC, метрики и мониторинг.

`Go 1.26` · `gin` · `PostgreSQL 16` · `Redis 7` · `gRPC` · `Prometheus` · `Grafana` · `Docker`

Требования и архитектура — в [корневом README](../README.md). Здесь — реализация, решения и эксплуатация сервиса.

## Возможности

Сервис реализует:

- конфигурация из окружения, JSON-логи, `request_id`, единый конверт ошибок, `/health` и `/ready`;
- graceful shutdown, миграции `users`, `refresh_tokens`, `search_history`, `chats`, `user_movies` и репозитории аккаунтов и refresh-токенов;
- Argon2id, access/refresh JWT, ротация refresh-токенов с отзывом семьи, проверка `Origin`, ограничение частоты через Redis или память;
- gRPC-клиент RAG с дедлайном и `request_id` в metadata, кеш каталога на 5 минут, `GET /api/v1/catalog` и `GET /api/v1/movies/{movie_id}`;
- подбор `POST /api/v1/recommendations` с валидацией фильтров по каталогу и снимком результата в `search_history`, история `GET/DELETE /api/v1/history`;
- гостевой каталог и поиск через `/api/v1/guest`, с отключением LLM на сервере;
- чаты владельца через `/api/v1/chats`, продолжение через поле `chat_id` в запросе подбора;
- личные списки `GET/PUT/DELETE /api/v1/my/movies` со снимком карточки из RAG на первой записи;
- Prometheus-метрики на отдельном listener: HTTP, RAG, PostgreSQL pool, `go_*`/`process_*`;
- monitoring-стек Prometheus + Grafana с авторизацией и доступом только через SSH-туннель;
- аналитика поиска и личных списков в PostgreSQL: `search_events`, `movie_events`, retention 90 дней и SQL-дашборды Grafana.

Каталог, карточки, подбор и первые записи в личные списки обращаются к Python RAG: при недоступном сервисе такие ручки отвечают 503 (каталог может отдаться из кеша), а вход продолжит работать. Фронтенд использует тот же origin, что и API.

## Документация

| Документ | Содержание |
|---|---|
| [architecture.md](docs/architecture.md) | слои, сборка, жизненный цикл, сценарии, данные, наблюдаемость |
| [decisions.md](docs/decisions.md) | принятые решения и компромиссы в формате ADR |
| [observability.md](docs/observability.md) | метрики, Prometheus, Grafana, доступ администратора |
| [analytics.md](docs/analytics.md) | `search_events`, `movie_events`, retention, SQL-дашборды |
| [concurrency.md](docs/concurrency.md) | гонки, блокировки, транзакции, graceful shutdown и ключевые вопросы эксплуатации |
| [load-testing.md](docs/load-testing.md) | методика k6, API-only и полный путь, результаты и ограничения |
| [api.md](docs/api.md) | HTTP API: эндпоинты, ошибки, пагинация, идемпотентность |
| [auth.md](docs/auth.md) | JWT, refresh-ротация, cookie, CSRF, лимиты |
| [database.md](docs/database.md) | схема PostgreSQL, чаты, JSONB, транзакции, миграции |
| [caching.md](docs/caching.md) | Redis, fallback, ключи и TTL |
| [cache.md](docs/cache.md) | кеш каталога: ключ, формат, актуальность |
| [rate-limiting.md](docs/rate-limiting.md) | лимиты, окна, клиентский IP, отказы |
| [deploy/vps/README.md](../deploy/vps/README.md) | CI/CD и деплой на VPS |

## Локальные постеры

Docker Compose подключает `../../data/raw/TMDB 75000 Popular/posters` относительно каталога `backend` только для чтения. Чтобы использовать другой каталог, укажите `POSTERS_DIR` в `backend/.env`. При запуске Go без Docker передайте `POSTERS_DIR` через окружение процесса.

При старте API индексирует имена JPEG вида `<movie_id>_ru_<hash>.jpg` и `<movie_id>_en_<hash>.jpg`. Файлы читаются при выборе фильма. Русская обложка имеет приоритет, за ней идёт английская. Если нет обеих, интерфейс оставляет жанровую иллюстрацию. После добавления файлов перезапустите API. Пересобирать индекс Qdrant не нужно.

## Контракт RAG

Контракт — [proto/rag/v1/rag.proto](../proto/rag/v1/rag.proto), сгенерированные клиенты — в [pkg/ragapi](../pkg/ragapi). Бэкенд использует только `Recommend`, `GetMovie` и `GetCatalog`.

`POST /api/v1/recommendations` передаёт в RAG поле `disable_llm` для отключения всех обращений к LLM в текущем запросе. Поле `generate_explanations` управляет отдельно финальным выбором.

Бэкенд использует только `Recommend`, `GetMovie` и `GetCatalog`. Границы контракта:

- `InspectRecommendation` не вызывается и не проксируется: RPC возвращает диагностику (сырые промпты, ответы LLM, кандидатов и тайминги), наружу она не отдаётся;
- `RecommendRequest.candidate_limit` не передаётся: итоговое количество задаётся `limit`, пул кандидатов RAG считает по своей формуле;
- `Catalog.max_candidates` не попадает в `GET /api/v1/catalog` и не участвует в валидации лимитов.

## Структура

```text
backend/
├── cmd/
│   ├── api/                    # HTTP-сервер
│   └── migrate/                # up | down <steps> | version
├── internal/
│   ├── app/                    # точка сборки зависимостей и жизненный цикл
│   ├── config/                 # env → Config, валидация
│   ├── platform/               # сквозные помощники (request id, metrics)
│   ├── domain/
│   │   ├── models/             # User, Session, Catalog, MovieCard, History, Chat, UserMovie
│   │   ├── rules/              # доменные ошибки и валидация
│   │   └── ports/              # контракты репозиториев, сервисов, кеша
│   ├── infrastructure/
│   │   ├── adapters/           # logger, router, password, token, cache
│   │   ├── clients/            # gRPC-клиент RAG
│   │   ├── persistence/postgres/  # пул, миграции, репозитории, readiness
│   │   └── services/           # auth, catalog, cleanup, history, recommendation, usermovies
│   └── interfaces/http/
│       ├── dto/                # JSON-контракты
│       ├── handlers/           # health, auth, catalog, recommendation, history, chats, user_movie
│       └── server/             # http.Server и middleware
├── pkg/testutils/              # httptest-хелперы для тестов
├── docs/                       # детальная документация сервиса
├── test/                       # e2e
├── Makefile
└── .golangci.yml
```

Модуль — `github.com/ivanSaichkin/rag-movie-picker/backend`. Контракт gRPC лежит отдельным модулем в `../pkg/ragapi` и подключается через `replace`; изменения контракта приходят из `development` и регенерируют обе стороны.

## Запуск

```bash
cd backend
export DATABASE_URL='postgres://postgres:postgres@127.0.0.1:5432/rag_movie_picker?sslmode=disable'
export JWT_SECRET='dev-secret-that-is-at-least-32-chars'

go run ./cmd/migrate up        # применить миграции, SQL встроен в бинарник
go run ./cmd/migrate version   # версия схемы и флаг dirty
go run ./cmd/migrate down 1    # откатить одну миграцию
export FRONTEND_DIR=../frontend # необязательно для запуска только API
make run                       # go run ./cmd/api, без REDIS_ADDR кеш в памяти

curl -i 127.0.0.1:8080/health
curl -i 127.0.0.1:8080/ready
```

Обязательные переменные — `DATABASE_URL` и `JWT_SECRET` (не короче 32 символов). Полный список настроек и их значения по умолчанию приведены в корневом README, раздел «Интерфейс и эксплуатация». Redis необязателен: без `REDIS_ADDR` ограничения частоты считаются в памяти, при недоступном Redis сервис откатывается на память и пишет предупреждение в лог с троттлингом.

## Docker

```bash
cp .env.example .env        # задайте свой JWT_SECRET
docker compose up -d --build
curl -i 127.0.0.1:8080/health
docker compose down -v
```

Compose поднимает PostgreSQL с volume `pgdata`, Redis, одноразовый сервис миграций и Go. Сайт и API доступны по адресу `http://127.0.0.1:8080` при стандартных настройках. При смене `HTTP_PORT` укажите соответствующий `ALLOWED_ORIGIN`. Python запускается отдельно. Compose подключается к нему по `RAG_GRPC_ADDR_CONTAINER` (по умолчанию `host.docker.internal:50051`).

Цели Makefile: `docker-build`, `up`, `down`, `logs`.

## E2E

```bash
make test-e2e     # go test -tags=e2e ./test/e2e/
```

Тест поднимает PostgreSQL в контейнере и gRPC-заглушку RAG, запускает приложение и проходит сценарий по HTTP: регистрация, `/auth/me`, каталог, подбор с сохранением в историю, чтение и удаление истории, «Хочу посмотреть» → просмотрено → оценка, ротация refresh-токена, повторное использование старого токена, выход и валидация. Нужен Docker; фронтенд не участвует.

## Проверки

```bash
make check              # go fmt, go vet, golangci-lint, тесты с -race
make test-integration   # PostgreSQL в testcontainers, нужен Docker
```

`make coverage` запускает unit + integration + e2e и печатает общее покрытие; полный прогон требует Docker.

`make check` использует `golangci-lint` из `PATH`; нужна версия 2.15 или новее, собранная с Go 1.26+, иначе линтер откажется работать с `go 1.26.0` в `go.mod`. Версию можно передать явно: `make check GOLANGCI_LINT=/путь/к/golangci-lint`.

Интеграционные тесты помечены тегом `integration` и не входят в обычный `go test ./...`; им нужен Docker. Обычные unit-тесты не требуют БД, сети и модели.

## Ограничения текущего этапа

- Отзыв access-токена при выходе не мгновенный: токен живёт до истечения `ACCESS_TOKEN_TTL` (15 минут по умолчанию), отзывается только refresh.
- Ограничение частоты считается на экземпляр приложения; общий счётчик включается только при настроенном Redis.
- Возможности контракта RAG, которые бэкенд не использует, перечислены в разделе «Контракт RAG».

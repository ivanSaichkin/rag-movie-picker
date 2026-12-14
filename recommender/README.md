# Python RAG сервис

Локальная реализация поиска фильмов: собственный BM25, трансформерные эмбеддинги, Qdrant, RRF и LLM через OpenRouter-совместимый API. Go-бэкенд и подключение фронтенда не входят в этот сервис.

Отдельная [документация по архитектуре RAG](docs/architecture.md): компоненты, хранение данных, алгоритмы и прохождение запроса.

## Подготовка и запуск

Выполняйте команды из `recommender` под Python 3.12 или 3.13. В основном конфиге используется Qdrant на `127.0.0.1:6333`. [Инструкция запуска Docker и Go](../README.md#локальный-запуск) приведена в корне проекта.

```powershell
uv sync --locked --extra embeddings
uv run --locked --extra embeddings python scripts/prepare_popular_dataset.py
uv run --locked --extra embeddings movie-rag import
uv run --locked --extra embeddings movie-rag serve
```

По умолчанию скрипт читает `../../data/raw/TMDB 75000 Popular`. В каталоге должны быть `summary.json` со статусом `complete`, `index.jsonl` и файлы `details/<id>.json.gz`. Постеры для индекса не нужны. Можно передать `--source`, `--workers` и `--output`. При изменении пути к CSV обновите `index.dataset_path`. Все пути TOML отсчитываются от файла конфигурации.

Подготовка создаёт `.state-75k/movies.csv`. Импорт записывает в коллекцию `movies_popular_75k_v1` пакеты по 512 фильмов, а E5 обрабатывает внутри пакета по 16 текстов. При первом запуске нужна загрузка модели или её локальный кеш. Для работы только из кеша установите `transformer.local_only = true`. Если процесс прерван, повторите команду импорта. Чтобы сменить корпус, задайте новые `index.state_dir` и `qdrant.collection`. Импорт не удаляет прежние коллекции.

Для поиска без трансформера, сервера Qdrant и LLM подготовьте тот же CSV и выполните команды ниже. Встроенный Qdrant открывает данные эксклюзивно. Перед повторным импортом остановите сервис.

```powershell
uv sync --locked
uv run --locked movie-rag import --config config.bm25.toml
uv run --locked movie-rag serve --config config.bm25.toml
```

Гостевой режим всегда работает без LLM. Для полного отключения внешнего ранжирования установите `llm.enabled = false`. Для генерации укажите `LLM_API_KEY` в локальном `.env` рядом с конфигом. Переменная окружения имеет приоритет. Настроенная модель OpenRouter платная. В Git ключ не добавляйте.

## Вызов gRPC

Контракт находится в `../proto/rag/v1/rag.proto`; сгенерированные Python- и Go-файлы включены в проект. Запрос можно выполнить встроенным примером:

```powershell
uv run --locked --extra embeddings python scripts/query.py --disable-llm "Фантастика про космос" --limit 5
uv run --locked --extra embeddings python scripts/query.py --disable-llm "Фантастика про космос" --strategy transformer --limit 10 --no-generate-explanations
```

Доступны `Recommend`, `GetMovie`, `GetCatalog` и стандартный unary gRPC health `Check`. Порт без TLS предназначен только для localhost/доверенной внутренней сети, не для публичного доступа.

Ответ содержит `mode`, `strategy_used`, `items` и `warnings`. `items` содержат карточки `movie`; общее пояснение передаётся в `explanation`, признак подходящих кандидатов — в `has_matches`. Поле `reason` читается для совместимости со старой историей, новая генерация его не заполняет. `GetCatalog` возвращает также `available_strategies` и `default_strategy`. Неизвестные числовые поля protobuf не устанавливаются. Отсутствующее поле `generate_explanations` отличается от явного `false`. HTTP API и история относятся к Go-бэкенду.

### Диагностика одного запроса

`RecommendRequest.candidate_limit` задаёт N кандидатов до финального выбора; `limit` — итоговое K. N должно быть от K до `search.max_candidates` (по умолчанию 1000). Если N отсутствует, используется прежняя формула, ограниченная размером каталога и `max_candidates`. Менять состав или перестраивать индекс для этого не нужно. `GetCatalog` сообщает `max_candidates`.

Для исследований есть отдельный RPC `InspectRecommendation` с теми же полями запроса. Он выполняет тот же сценарий, но возвращает `RecommendationInspection`: обычный `response`, `diagnostics` и поля `error_code`, `error_message`. При доменной ошибке можно получить диагностику без успешного `response`; транспортные ошибки и истёкший клиентский дедлайн по-прежнему могут завершать RPC. У обычного `Recommend` сохраняются прежние ошибки gRPC и отсутствие сырых промптов в ответе.

Диагностика содержит пул поиска со score, ID кандидатов, реально отправленных на финальный выбор, время RAG/поиска/вызовов LLM и отдельные HTTP-попытки с телом запроса, ответом провайдера и текстом модели до разбора JSON. Заголовки авторизации не включаются, точное значение API-ключа редактируется. Текстовые поля ограничены 256 Ki символов, обрезание отмечается флагами. Это исследовательский метод для доверенной внутренней сети: в данных есть пользовательский текст и карточки кандидатов; автоматически в журналы они не записываются.

## Проверки

Без тяжёлого эмбеддера:

```powershell
uv sync --locked
uv run --locked ruff check src/movie_rag tests scripts
uv run --locked ruff format --check src/movie_rag tests scripts
uv run --locked pytest
```

Unit-тесты используют fake-эмбеддер и подставной LLM. Интеграционные тесты запускают embedded Qdrant и настоящий gRPC на случайном локальном порту, не требуют Docker, ключа или платных запросов.

Необязательный smoke-test настоящей модели из кеша:

```powershell
uv sync --locked --extra embeddings
$env:RUN_MODEL_TESTS = "1"
uv run --locked --extra embeddings pytest -m model
```

Проверка полного каталога не заменяет оценку качества на размеченных запросах: Precision@k и сравнение стратегий выполняются отдельно.

## Проверки в GitHub Actions

В `.github/workflows` находятся два независимых workflow:

- `rag-ci.yml` — Ruff, тесты на Python 3.12 и 3.13 и сборка пакета. Выполняются unit- и локальные интеграционные тесты с embedded Qdrant и gRPC; тяжёлая модель не устанавливается, тест `model` исключён. Ключ LLM и датасет не нужны.
- `rag-contract.yml` — повторная генерация Python/Go-клиентов, проверка отсутствия изменений относительно коммита, форматирование, `go vet` и Go-тесты с детектором гонок. Версии Go-генераторов совпадают с локальным скриптом.

Проверки запускаются при изменении соответствующих файлов на push в `main`, `development`, `ml_*` и в pull request в `main`/`development`. Также предусмотрен ручной запуск `workflow_dispatch` (интерфейс GitHub требует наличия workflow в default branch). У workflow только права чтения репозитория; они ничего не публикуют и не деплоят.

Это проверки кода и контракта, не проверка качества рекомендаций на полном каталоге или доступности реального LLM API. Из-за фильтров путей workflow может быть пропущен при несвязанных изменениях; учитывайте это при настройке обязательных проверок ветки.

## Обновление protobuf

Генераторы Go устанавливаются в локальный `.tools`, не глобально:

```powershell
$env:GOBIN = Join-Path (Get-Location) ".tools"
go install google.golang.org/protobuf/cmd/protoc-gen-go@v1.36.6
go install google.golang.org/grpc/cmd/protoc-gen-go-grpc@v1.5.1
./scripts/generate-proto.ps1
```

После генерации проверьте Python-тесты и `go test ./...`, `go vet ./...` в `../pkg/ragapi`. Сгенерированные файлы вручную не редактируются. Зависимости Python фиксируются `uv.lock`, Go — `go.mod`/`go.sum`.

## Отбор и пояснение LLM

После поиска `LLMRanker` передаёт модели исходный запрос, фильтры, лимит и первые полные карточки, которые помещаются в `llm.context_bytes`. Глубину пула задают настройки поиска или явный `candidate_limit`. Модель оценивает каждую переданную карточку и упорядочивает фильмы по предпочтительности внутри каждой оценки.

Пример внутреннего ответа для двух кандидатов:

```json
{"assessments": [{"movie_id": 157336, "relevance": 1}, {"movie_id": 286217, "relevance": 0}], "explanation": "Начните с «Интерстеллара», если хочется истории о дальнем космическом путешествии."}
```

`1` означает подтверждённое совпадение, `0` — возможную альтернативу, `-1` — исключение. Сервис показывает до `limit` фильмов с оценкой `1`. Если единиц нет, выводит альтернативы с оценкой `0` и `has_matches=false`. Если все оценки отрицательны, выдача пустая. Пояснение помогает выбрать среди показанных фильмов. При сбое провайдера или некорректном наборе оценок возвращается поисковый топ с `GENERATION_UNAVAILABLE`.

Промпт и валидация находятся в `src/movie_rag/ranking/llm_ranker.py`, клиент OpenRouter — в `src/movie_rag/adapters/openrouter.py`. Оценки используются внутри сервиса. Go получает карточки из каталога, одно `explanation` и признак `has_matches` через существующий `RecommendResponse`.

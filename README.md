# Local Translation Service

Локальный HTTP-сервис машинного перевода с подключаемыми движками-провайдерами.

## Цель MVP

Сделать отдельный сервис, который:

- выполняет перевод локально через Argos и Marian или через явно выбранный Iishko;
- отдельно аннотирует URL, HTML или готовый текст через внешний ИИ-провайдер;
- не требует авторизации;
- предоставляет стабильный HTTP API;
- по умолчанию переводит текст с английского на указанный целевой язык через Argos Translate;
- позволяет явно выбрать Marian/CTranslate2 как альтернативный локальный движок;
- позволяет явно выбрать переводчик;
- позволяет передавать параметры конкретному переводчику;
- не привязывает API-контракт к одной библиотеке или модели.

## Выбранный стек

- Python 3.12+
- FastAPI
- Uvicorn
- Pydantic v2
- Argos Translate — первый и default provider
- MarianMT через CTranslate2 — второй provider
- pytest — тесты
- Docker — опционально, но предусмотрен с начала проекта

Почему Python: Argos Translate, Marian/CTranslate2 и большинство локальных ML-инструментов имеют нативную Python-интеграцию. Это позволяет не держать отдельный Python worker рядом с Node.js API.

## Основной API

### Приоритет моделей Iishko

В `.env` задайте одно имя или список моделей в порядке приоритета.

```dotenv
IISHKO_MODEL=glm-5.3-flash,qwen3-vl-plus,minimax-m3,kimi-k3,gpt-6.3-astra
```

Для `annotate`, `title`, `content` и явного перевода через `iishko` сервис
начинает с первой модели. При недоступности модели, временном ограничении
частоты запросов, сбое сервера или сети он пробует следующую в пределах
общего таймаута. Ошибки ключа и баланса останавливают перебор.
Явный `annotator_params.model` закрепляет одну модель на весь запрос.
`/health` проверяет доступ к API по ключу без генерации.

Во всех четырёх методах `metadata.model` показывает модель, которая выдала
результат. При автоматическом переходе к резервной модели
`metadata.fallback_used` равно `true`. Для `content` поле `metadata.models`
перечисляет все модели, обработавшие части страницы. Если их несколько,
`metadata.model` равно `null`.

### Генерация заголовка

`POST /v1/title` принимает готовый текст и формирует один заголовок на преобладающем языке исходного текста:

```json
{"text":"Moon phases","annotator":"iishko","annotator_params":{"model":"glm-5.3-flash"}}
```

`annotator` и `annotator_params` необязательны. Выбор модели также доступен в
`/v1/annotate` через `annotator_params.model`. Без него используется конфигурация
провайдера. Для `qwen_local` имя должно обслуживаться настроенным llama.cpp.
Текст для заголовка ограничен 30 000 символами, ответ — 120, без усечения.
Используются общий worker pool и таймаут аннотации. При выборе `iishko` текст
отправляется внешнему провайдеру. Подробности: [API-контракт](docs/03-api-contract.md),
[оценка качества заголовков](docs/11-title-evaluation.md).

### Аннотация контента

`POST /v1/annotate` принимает ровно один из трёх вариантов входа:

```json
{"url":"https://example.org/article"}
```

```json
{"html":"<main><p>Article content.</p></main>"}
```

```json
{"text":"Article content."}
```

Сервис извлекает основной текст из URL или HTML и формирует аннотацию в 2–3 предложениях на преобладающем языке
исходного материала. Готовый `text` передаётся модели без очистки. Это отдельная
функция с внешним ИИ-вызовом: подготовленный текст уходит выбранному провайдеру.
По умолчанию используется `iishko`. Ключ задаётся
через `IISHKO_API_KEY` в окружении, а не в запросе. Также доступен отдельный
`annotator: "qwen_local"`: локальный Qwen3.5-4B Q5_K_M через llama.cpp. Его адрес
задаётся `QWEN_LOCAL_BASE_URL` (по умолчанию `http://127.0.0.1:8081/v1`),
имя модели — `QWEN_LOCAL_MODEL` (`qwen3.5-4b`). На production прежний alias `qwen3-4b` также
обслуживает новую модель. Qwen использует отдельную инструкцию краткого пересказа.
Если выбранный провайдер не готов, `/v1/annotate`
возвращает `503 annotator_unavailable`. `GET /v1/annotators` показывает
зарегистрированных аннотаторов и их готовность.

`GET /health` показывает доступность приложения и готовность всех
зарегистрированных переводчиков и аннотаторов. Результат проверки доступа к
API Iishko по настроенному ключу кэшируется на минуту.

Локальную модель можно запустить отдельно от API:

```bash
brew install llama.cpp
mkdir -p models/qwen3.5-4b
python -c 'from huggingface_hub import hf_hub_download; hf_hub_download(repo_id="bartowski/Qwen_Qwen3.5-4B-GGUF", filename="Qwen_Qwen3.5-4B-Q5_K_M.gguf", local_dir="models/qwen3.5-4b")'
llama-server --model models/qwen3.5-4b/Qwen_Qwen3.5-4B-Q5_K_M.gguf --alias qwen3.5-4b,qwen3-4b --host 127.0.0.1 --port 8081 --ctx-size 32768 --parallel 1 --gpu-layers 99 --jinja --reasoning off
```

Для CPU запуска параметр `--gpu-layers` можно убрать. API-сервис стартует и без
локальной модели; тогда `qwen_local` отображается как неготовый.

Подробности контракта описаны в [API-контракте](docs/03-api-contract.md).

### Извлечение содержимого

`POST /v1/content` принимает URL, HTML или текст и возвращает полный очищенный
текст страницы в поле `content`. Сервис удаляет явно служебные фрагменты и
сохраняет исходный порядок остальных. Провайдер фильтрации выбирается полем
`annotator` из общего списка `GET /v1/annotators`.

### Перевод

Чтобы отправить текст внешнему провайдеру Iishko, укажите `"translator": "iishko"`.
Используются те же `IISHKO_API_KEY`, `IISHKO_BASE_URL` и `IISHKO_MODEL`, что для
аннотаций и заголовков. `translator_params` можно опустить или передать как `{}`.

Минимальный запрос:

```http
POST /v1/translate
Content-Type: application/json
```

```json
{
  "text": "The spacecraft entered orbit.",
  "target_language": "ru"
}
```

Расширенный запрос:

```json
{
  "text": "The spacecraft entered orbit.",
  "target_language": "ru",
  "source_language": "en",
  "translator": "argos",
  "translator_params": {}
}
```

Пример ответа:

```json
{
  "translation": "Космический аппарат вышел на орбиту.",
  "source_language": "en",
  "target_language": "ru",
  "translator": "argos",
  "metadata": {
    "duration_ms": 42,
    "model": "translate-en_ru",
    "fallback_used": false
  }
}
```

## Значения по умолчанию

- `source_language`: `en`
- `translator`: `argos`
- авторизация: отсутствует
- загрузка моделей и служебных файлов: разрешена

Все значения должны быть настраиваемыми через environment variables.

`MAX_REQUEST_BODY_BYTES=16000000` ограничивает HTTP body до разбора JSON.
`MAX_CONCURRENT_OPERATIONS=4` ограничивает одновременно работающие синхронные
операции, включая проверки провайдеров. Работа после ответа `504` занимает слот
до завершения. Marian отклоняет вход сверх токенного лимита и незавершённый
перевод; длинный текст нужно разделить на более короткие запросы.

После таймаута уже начатая синхронная операция может завершиться, но следующий
этап (проверка provider или inference) не запускается. Все сервисы приложения,
включая внедрённый `AnnotationService`, используют общий лимит операций.

Сервис пишет JSON-записи HTTP-операций в logger `uvicorn.error.translation_service`
(в production — stderr Uvicorn): request id, статус, код ошибки, длительность,
provider и метаданные перевода. Текст, перевод, HTML, URL, query string и параметры
provider в эти записи не включаются.
Идентификаторы provider и языков в журнале ограничены 64 символами.

## API documentation

После запуска сервиса интерактивная документация Scalar доступна по адресу
`http://localhost:8000/docs`. Исходная OpenAPI-схема доступна на
`http://localhost:8000/openapi.json`.

## Установка

Краткий запуск из клонированного репозитория:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
python scripts/install_argos_model.py --from en --to ru
uvicorn translation_service.main:app --host 0.0.0.0 --port 8000
```

Полная инструкция для Linux, macOS и Windows: [установка и запуск](docs/06-installation.md).

Для публикации на hive через существующий Traefik подготовлены `Dockerfile`,
`docker-compose.prod.yml` и `deploy.prod.sh`. Домен: `babelfish.linktool.ru`.
Production Compose также запускает приватный llama.cpp для `qwen_local`,
а deploy-скрипт устанавливает Qwen3.5-4B Q5_K_M с проверкой SHA256.
Настройка окружения, установка моделей и команды:
[публикация на hive](docs/10-hive-deployment.md).

## Argos Translate

Установите зависимости проекта, затем установите нужную языковую модель:

```bash
python -m pip install -e '.[dev]'
python scripts/install_argos_model.py --from en --to ru
```

После установки модели запустите сервис:

```bash
uvicorn translation_service.main:app --host 0.0.0.0 --port 8000
```

Скрипт загружает публичную модель, но количество переводов после установки ничем
не квотируется: inference выполняется локально. Argos также может загрузить
необходимые служебные файлы при первом запросе. Пользовательский текст при этом
не отправляется наружу.

Если среда не имеет доступа к интернету, можно передать заранее скачанные файлы:

```bash
python scripts/install_argos_model.py \
  --from en \
  --to ru \
  --model-file /path/to/translate-en_ru.argosmodel \
  --sbd-model-file /path/to/en.onnx
```

## Marian/CTranslate2

Marian provider регистрируется автоматически под именем `marian`. Установите
оптимизированную модель `en -> ru` в пользовательское хранилище:

```bash
python scripts/install_marian_model.py --from en --to ru
```

Запрос с явным выбором provider:

```json
{
  "text": "A collection of media links about air quality research",
  "source_language": "en",
  "target_language": "ru",
  "translator": "marian"
}
```

Модель скачивается из Hugging Face, конвертируется в CTranslate2 с `int8`
quantization и хранится вне Git-репозитория. Подробнее:
[Marian/CTranslate2](docs/08-marian.md).

## Документация проекта

- [Требования MVP](docs/01-product-requirements.md)
- [Архитектура](docs/02-architecture.md)
- [API-контракт](docs/03-api-contract.md)
- [План разработки](docs/04-development-plan.md)
- [Тестирование и критерии готовности](docs/05-testing-and-acceptance.md)
- [Установка и запуск](docs/06-installation.md)
- [Подключение языков Argos](docs/07-argos-languages.md)
- [Marian/CTranslate2](docs/08-marian.md)
- [Аннотирование](docs/09-annotation-proposal.md)
- [Публикация на hive](docs/10-hive-deployment.md)
- [OpenAPI](openapi.yaml)
- [Инструкции для Codex](AGENTS.md)

## Структура репозитория

```text
.
├── AGENTS.md
├── README.md
├── openapi.yaml
├── pyproject.toml
├── .env.example
├── src/
│   └── translation_service/
│       ├── main.py
│       ├── api/
│       │   ├── routes_health.py
│       │   ├── routes_translate.py
│       │   └── routes_translators.py
│       ├── core/
│       │   ├── config.py
│       │   ├── errors.py
│       │   └── logging.py
│       ├── domain/
│       │   ├── models.py
│       │   └── provider.py
│       ├── services/
│       │   ├── registry.py
│       │   └── translation.py
│       └── providers/
│           ├── argos.py
│           └── marian.py
├── scripts/
│   ├── install_argos_model.py
│   └── install_marian_model.py
└── tests/
    ├── unit/
    └── integration/
```

# Design

## Context

См. `proposal.md` (зачем), `architecture.md` (верхнеуровневая структура) и `specs/agent`, `specs/center`, `specs/sync-protocol` (требования). Здесь — технические решения: схемы БД, контракты API, алгоритмы проверки и DPI-анализа, безопасность и деплой.

Ключевые ограничения: центр на отдельном VPS с IPv4 без домена (self-signed TLS + pinning), агенты на Linux/Windows/Android, Docker не используется, два независимых потока результатов, офлайн-буфер, retention 90 дней.

## Goals / Non-Goals

**Goals:**

- Один универсальный движок проверки MTProto/SOCKS/HTTP с профилями реализаций.
- Глубокая проверка MTProto (полное рукопожатие + аутентифицированный метод).
- DPI-анализ: сбор фингерпринтов и сравнение с профилями.
- Два независимых потока: проверки и DPI-анализ — на агенте, в протоколе и в центре.
- Офлайн-first синхронизация с идемпотентностью по UUID.
- Центр: SQLite, web UI, read API, админ-аутентификация, аудит, сигналы.
- Агент как исполняемый файл/служба и Android-приложение.

**Non-Goals:**

- Автообновление агента.
- Графики и метрики в v1 (закладываем поля, рисуем позже).
- Docker и контейнеризация.
- Multi-admin и RBAC (один администратор).
- CDN/Cloudflare, HA и горизонтальное масштабирование центра.
- Миграция старых данных Python-анализатора.

## Decisions

### D1. Репозиторий и модули

Один Go-модуль в корне проекта, общие типы протокола — в `internal/protocol`.

```
cmd/agent
cmd/center
internal/protocol
internal/store/agentstore
internal/store/centerstore
internal/check
internal/check/mtproto
internal/dpi
internal/sync
internal/auth
internal/ui
android/
legacy/
```

Почему один модуль: общий протокол и модели, простая сборка, единая версия. Альтернатива — два модуля (`agent/`, `center/`) с отдельными `go.mod`; отклонена из-за дублирования типов и сложности синхронизации версий.

Старый Python-каталог `traffic-analyzer/` переносится в `legacy/traffic-analyzer-python/` и не участвует в сборке.

### D2. Идентичность и конфигурация

- Идентичность инстанса определяется **токеном инстанса**: центр хранит хэш токена и выводит `instance_id` из него. Агент не обязан хранить отдельный ID.
- Конфиг агента — TOML: `center_url`, `token`, `tls_pin`, `check_interval` (180 с), `status_interval` (60 с), `data_dir`, `retention_days` (90), `concurrency`, `analysis_concurrency`.
- Конфиг центра — TOML: `listen`, `data_dir`, `admin_login`, `admin_password_hash` (Argon2id), `session_key`, `point_secret_key`, `audit_key`, `tls_cert`, `tls_key`, `retention_days`, лимиты.
- Файлы с секретами — `0600`. Секреты не логируются.
- В конфиге агента **нет** точек анализа и целей — источник истины центр.

### D3. Локальная БД агента

SQLite, WAL, `busy_timeout=5000`, отдельные таблицы для двух потоков.

```sql
meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);

assignments(
  analysis_point_id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  address TEXT NOT NULL,
  implementation TEXT NOT NULL,
  secret_ciphertext BLOB NOT NULL,
  secret_nonce BLOB NOT NULL,
  check_enabled INTEGER NOT NULL,
  analyze_enabled INTEGER NOT NULL,
  params_json TEXT NOT NULL,
  control_points_json TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

check_runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_uid TEXT NOT NULL UNIQUE,
  started_at TEXT NOT NULL,
  finished_at TEXT NOT NULL,
  duration_ms REAL NOT NULL,
  synced_at TEXT,
  sync_error TEXT
);

checks(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id INTEGER NOT NULL REFERENCES check_runs(id) ON DELETE CASCADE,
  check_uid TEXT NOT NULL UNIQUE,
  ts TEXT NOT NULL,
  analysis_point_id TEXT NOT NULL,
  target_name TEXT NOT NULL,
  check_name TEXT NOT NULL,
  result TEXT NOT NULL,
  status INTEGER,
  bytes INTEGER,
  expected_bytes INTEGER,
  min_bytes INTEGER,
  remote_ip TEXT,
  dns_ms REAL, connect_ms REAL, tls_ms REAL, ttfb_ms REAL, total_ms REAL,
  timed_out INTEGER NOT NULL DEFAULT 0,
  error TEXT,
  details_json TEXT NOT NULL
);

control_checks(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id INTEGER NOT NULL REFERENCES check_runs(id) ON DELETE CASCADE,
  control_check_uid TEXT NOT NULL UNIQUE,
  ts TEXT NOT NULL,
  analysis_point_id TEXT NOT NULL,
  control_point_id TEXT NOT NULL,
  address TEXT NOT NULL,
  result TEXT NOT NULL,
  status INTEGER, bytes INTEGER, expected_bytes INTEGER, min_bytes INTEGER,
  dns_ms REAL, connect_ms REAL, tls_ms REAL, ttfb_ms REAL, total_ms REAL,
  timed_out INTEGER NOT NULL DEFAULT 0,
  error TEXT,
  details_json TEXT NOT NULL
);

analysis_runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  analysis_run_uid TEXT NOT NULL UNIQUE,
  started_at TEXT NOT NULL,
  finished_at TEXT NOT NULL,
  duration_ms REAL NOT NULL,
  synced_at TEXT,
  sync_error TEXT
);

analysis_results(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  analysis_run_id INTEGER NOT NULL REFERENCES analysis_runs(id) ON DELETE CASCADE,
  analysis_uid TEXT NOT NULL UNIQUE,
  ts TEXT NOT NULL,
  analysis_point_id TEXT NOT NULL,
  result TEXT NOT NULL,
  detected_implementation TEXT,
  confidence INTEGER,
  fingerprint_json TEXT NOT NULL,
  anomalies_json TEXT NOT NULL,
  details_json TEXT NOT NULL
);

applied_signals(signal_id TEXT PRIMARY KEY, applied_at TEXT NOT NULL);
```

### Назначение таблиц и полей агента

#### `meta`

Служебные пары ключ-значение: версия схемы, локальные флаги, идентификатор установки.

| Поле | Тип | Что это и зачем |
|---|---|---|
| `key` | TEXT PK | Имя настройки. |
| `value` | TEXT | Значение настройки. |

#### `assignments`

Кэш назначенных точек анализа. Нужен, чтобы агент работал без центра и переживал рестарт.

| Поле | Тип | Что это и зачем |
|---|---|---|
| `analysis_point_id` | TEXT PK | ID точки анализа в центре; связывает результаты с точкой. |
| `name` | TEXT | Человекочитаемое имя для логов и UI. |
| `address` | TEXT | `host:port` проверяемого прокси. |
| `implementation` | TEXT | Профиль реализации: `mtg`, `teleproxy`, `unknown` и т.д. |
| `secret_ciphertext` | BLOB | Секрет точки анализа, зашифрованный AES-256-GCM. |
| `secret_nonce` | BLOB | Nonce для расшифровки секрета. |
| `check_enabled` | INTEGER | 1 — выполнять функциональную проверку. |
| `analyze_enabled` | INTEGER | 1 — выполнять DPI-анализ. |
| `params_json` | TEXT | Параметры реализации: `stub_url`, `range_url`, `test_target`, `sni`, `salt`. |
| `control_points_json` | TEXT | Привязанные контрольные точки: id, адрес, протокол, ожидания. |
| `updated_at` | TEXT | Когда назначение последний раз обновлялось центром. |

#### `check_runs`

Один прогон функциональных проверок; единица синхронизации потока проверок.

| Поле | Тип | Что это и зачем |
|---|---|---|
| `id` | INTEGER PK | Локальный идентификатор. |
| `run_uid` | TEXT UNIQUE | UUID прогона; ключ идемпотентности при повторной отправке. |
| `started_at` | TEXT | Начало прогона в UTC. |
| `finished_at` | TEXT | Конец прогона в UTC. |
| `duration_ms` | REAL | Длительность прогона. |
| `synced_at` | TEXT NULL | Когда прогон успешно принят центром; `NULL` — ещё не синхронизирован. |
| `sync_error` | TEXT NULL | Последняя ошибка отправки для диагностики. |

#### `checks`

Одна подпроверка точки анализа: TCP, TLS, FakeTLS, глубокий MTProto, квота и т.п.

| Поле | Тип | Что это и зачем |
|---|---|---|
| `id` | INTEGER PK | Локальный идентификатор. |
| `run_id` | INTEGER FK | Прогон, к которому относится проверка. |
| `check_uid` | TEXT UNIQUE | UUID проверки; ключ идемпотентности. |
| `ts` | TEXT | Время проверки в UTC. |
| `analysis_point_id` | TEXT | Точка анализа, которую проверяли. |
| `target_name` | TEXT | Имя цели для читаемости. |
| `check_name` | TEXT | Тип подпроверки: `tcp`, `faketls`, `deep_mtproto`, `quota`, `control`, ... |
| `result` | TEXT | `ok`, `partial`, `fail`, `skipped`. |
| `status` | INTEGER | HTTP-статус, если применим. |
| `bytes` | INTEGER | Фактически получено байт. |
| `expected_bytes` | INTEGER | Ожидалось байт (Content-Length/Range). |
| `min_bytes` | INTEGER | Минимальный порог для `ok`. |
| `remote_ip` | TEXT | Фактический IP сервера. |
| `dns_ms`, `connect_ms`, `tls_ms`, `ttfb_ms`, `total_ms` | REAL | Тайминги по этапам для диагностики. |
| `timed_out` | INTEGER | 1 — проверка завершилась по таймауту. |
| `error` | TEXT | Текст ошибки, если есть. |
| `details_json` | TEXT | Детали: HMAC, этап, профиль, обнаруженный протокол. |

#### `control_checks`

Результат проверки контрольной точки из справочника, привязанной к точке анализа.

| Поле | Тип | Что это и зачем |
|---|---|---|
| `id` | INTEGER PK | Локальный идентификатор. |
| `run_id` | INTEGER FK | Прогон проверок. |
| `control_check_uid` | TEXT UNIQUE | UUID проверки контрольной точки. |
| `ts` | TEXT | Время проверки. |
| `analysis_point_id` | TEXT | Точка анализа, к которой привязана контрольная точка. |
| `control_point_id` | TEXT | ID контрольной точки в справочнике центра. |
| `address` | TEXT | Адрес/URL контрольной точки. |
| `result` | TEXT | `ok`, `partial`, `fail`. |
| `status`, `bytes`, `expected_bytes`, `min_bytes` | — | Статус и объём ответа для проверки полного тела. |
| `dns_ms`, `connect_ms`, `tls_ms`, `ttfb_ms`, `total_ms` | REAL | Тайминги. |
| `timed_out` | INTEGER | Признак таймаута. |
| `error` | TEXT | Ошибка этапа. |
| `details_json` | TEXT | Дополнительные детали. |

#### `analysis_runs`

Один прогон DPI-анализа; единица синхронизации потока анализа.

| Поле | Тип | Что это и зачем |
|---|---|---|
| `id` | INTEGER PK | Локальный идентификатор. |
| `analysis_run_uid` | TEXT UNIQUE | UUID прогона анализа; ключ идемпотентности. |
| `started_at`, `finished_at` | TEXT | Границы прогона в UTC. |
| `duration_ms` | REAL | Длительность. |
| `synced_at` | TEXT NULL | Когда прогон принят центром; `NULL` — не синхронизирован. |
| `sync_error` | TEXT NULL | Последняя ошибка отправки. |

#### `analysis_results`

Один результат DPI-анализа по точке анализа.

| Поле | Тип | Что это и зачем |
|---|---|---|
| `id` | INTEGER PK | Локальный идентификатор. |
| `analysis_run_id` | INTEGER FK | Прогон анализа. |
| `analysis_uid` | TEXT UNIQUE | UUID результата; ключ идемпотентности. |
| `ts` | TEXT | Время анализа. |
| `analysis_point_id` | TEXT | Проверяемая точка анализа. |
| `result` | TEXT | `ok`, `partial`, `fail`, `skipped`. |
| `detected_implementation` | TEXT | Определённая реализация: `mtg`, `teleproxy`, ... |
| `confidence` | INTEGER | Уверенность 0–100. |
| `fingerprint_json` | TEXT | TLS-фингерпринт: длины, JA3/JA4, extensions, record sizes. |
| `anomalies_json` | TEXT | Список отклонений от профиля. |
| `details_json` | TEXT | Поведенческие пробы и прочие детали. |

#### `applied_signals`

Уже применённые сигналы центра; защищает от повторного выполнения после рестарта.

| Поле | Тип | Что это и зачем |
|---|---|---|
| `signal_id` | TEXT PK | ID сигнала из центра. |
| `applied_at` | TEXT | Когда сигнал был применён. |

Индексы: `checks(analysis_point_id, ts)`, `checks(run_id)`, `control_checks(analysis_point_id, ts)`, `analysis_results(analysis_point_id, ts)`, `check_runs(synced_at)`, `analysis_runs(synced_at)`.

Секреты точек анализа на агенте шифруются локальным ключом `agent.key` (32 байта, файл `0600`, создаётся при первом запуске). Это защищает кэш назначений при потере контроля над файлом БД. Альтернатива — держать секреты только в памяти и перезапрашивать после рестарта; отклонена, потому что офлайн-режим должен переживать рестарт.

### D4. Центральная БД

SQLite, WAL, `busy_timeout=5000`, один писатель, `BEGIN IMMEDIATE` для ingest-транзакций.

```sql
schema_migrations(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);

instances(
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  platform TEXT NOT NULL,
  agent_version TEXT NOT NULL,
  status TEXT NOT NULL,
  update_required INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  last_seen_at TEXT,
  revoked_at TEXT
);

instance_tokens(
  id TEXT PRIMARY KEY,
  instance_id TEXT NOT NULL REFERENCES instances(id),
  token_hash BLOB NOT NULL UNIQUE,
  created_at TEXT NOT NULL,
  last_used_at TEXT,
  revoked_at TEXT
);

read_tokens(
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  token_hash BLOB NOT NULL UNIQUE,
  created_at TEXT NOT NULL,
  last_used_at TEXT,
  revoked_at TEXT
);

analysis_points(
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  address TEXT NOT NULL,
  implementation TEXT NOT NULL,
  secret_ciphertext BLOB NOT NULL,
  secret_nonce BLOB NOT NULL,
  check_enabled INTEGER NOT NULL DEFAULT 1,
  analyze_enabled INTEGER NOT NULL DEFAULT 0,
  params_json TEXT NOT NULL DEFAULT '{}',
  archived_at TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

control_points(
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  address TEXT NOT NULL,
  protocol TEXT NOT NULL,
  expected_status INTEGER,
  min_bytes INTEGER,
  max_bytes INTEGER,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

point_control_points(
  analysis_point_id TEXT NOT NULL REFERENCES analysis_points(id) ON DELETE CASCADE,
  control_point_id TEXT NOT NULL REFERENCES control_points(id) ON DELETE CASCADE,
  PRIMARY KEY (analysis_point_id, control_point_id)
);

assignments(
  instance_id TEXT NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
  analysis_point_id TEXT NOT NULL REFERENCES analysis_points(id) ON DELETE CASCADE,
  assigned_at TEXT NOT NULL,
  PRIMARY KEY (instance_id, analysis_point_id)
);

signals(
  id TEXT PRIMARY KEY,
  instance_id TEXT NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
  kind TEXT NOT NULL,
  payload_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL,
  delivered_at TEXT,
  acked_at TEXT,
  attempts INTEGER NOT NULL DEFAULT 0
);

check_runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  instance_id TEXT NOT NULL,
  run_uid TEXT NOT NULL,
  started_at TEXT NOT NULL,
  finished_at TEXT NOT NULL,
  duration_ms REAL,
  targets INTEGER NOT NULL DEFAULT 0,
  ok INTEGER NOT NULL DEFAULT 0,
  partial INTEGER NOT NULL DEFAULT 0,
  fail INTEGER NOT NULL DEFAULT 0,
  skipped INTEGER NOT NULL DEFAULT 0,
  received_at TEXT NOT NULL,
  UNIQUE(instance_id, run_uid)
);

checks(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  instance_id TEXT NOT NULL,
  run_id INTEGER NOT NULL REFERENCES check_runs(id) ON DELETE CASCADE,
  check_uid TEXT NOT NULL,
  ts TEXT NOT NULL,
  analysis_point_id TEXT NOT NULL,
  target_name TEXT NOT NULL,
  check_name TEXT NOT NULL,
  result TEXT NOT NULL,
  status INTEGER, bytes INTEGER, expected_bytes INTEGER, min_bytes INTEGER,
  remote_ip TEXT,
  dns_ms REAL, connect_ms REAL, tls_ms REAL, ttfb_ms REAL, total_ms REAL,
  timed_out INTEGER NOT NULL DEFAULT 0,
  error TEXT,
  details_json TEXT NOT NULL,
  received_at TEXT NOT NULL,
  UNIQUE(instance_id, check_uid)
);

control_checks(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  instance_id TEXT NOT NULL,
  run_id INTEGER NOT NULL REFERENCES check_runs(id) ON DELETE CASCADE,
  control_check_uid TEXT NOT NULL,
  ts TEXT NOT NULL,
  analysis_point_id TEXT NOT NULL,
  control_point_id TEXT NOT NULL,
  address TEXT NOT NULL,
  result TEXT NOT NULL,
  status INTEGER, bytes INTEGER, expected_bytes INTEGER, min_bytes INTEGER,
  dns_ms REAL, connect_ms REAL, tls_ms REAL, ttfb_ms REAL, total_ms REAL,
  timed_out INTEGER NOT NULL DEFAULT 0,
  error TEXT,
  details_json TEXT NOT NULL,
  received_at TEXT NOT NULL,
  UNIQUE(instance_id, control_check_uid)
);

analysis_runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  instance_id TEXT NOT NULL,
  analysis_run_uid TEXT NOT NULL,
  started_at TEXT NOT NULL,
  finished_at TEXT NOT NULL,
  duration_ms REAL,
  points INTEGER NOT NULL DEFAULT 0,
  received_at TEXT NOT NULL,
  UNIQUE(instance_id, analysis_run_uid)
);

analysis_results(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  instance_id TEXT NOT NULL,
  analysis_run_id INTEGER NOT NULL REFERENCES analysis_runs(id) ON DELETE CASCADE,
  analysis_uid TEXT NOT NULL,
  ts TEXT NOT NULL,
  analysis_point_id TEXT NOT NULL,
  result TEXT NOT NULL,
  detected_implementation TEXT,
  confidence INTEGER,
  fingerprint_json TEXT NOT NULL,
  anomalies_json TEXT NOT NULL,
  details_json TEXT NOT NULL,
  received_at TEXT NOT NULL,
  UNIQUE(instance_id, analysis_uid)
);

auth_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  kind TEXT NOT NULL,
  ip TEXT,
  user_agent TEXT,
  login TEXT,
  password_ciphertext BLOB,
  password_nonce BLOB,
  token_prefix TEXT,
  detail_json TEXT NOT NULL DEFAULT '{}'
);

sessions(
  id TEXT PRIMARY KEY,
  csrf_token TEXT NOT NULL,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  last_seen_at TEXT NOT NULL
);
```

### Назначение таблиц и полей центра

#### `schema_migrations`

История применённых миграций; защищает от повторного применения.

| Поле | Тип | Что это и зачем |
|---|---|---|
| `version` | INTEGER PK | Номер миграции. |
| `applied_at` | TEXT | Когда миграция применена. |

#### `instances`

Зарегистрированные агенты; центр знает, кто и когда выходил на связь.

| Поле | Тип | Что это и зачем |
|---|---|---|
| `id` | TEXT PK | ID инстанса, выдаётся центром. |
| `name` | TEXT UNIQUE | Человекочитаемое имя (`vps-fra`, `home-pc`). |
| `platform` | TEXT | `linux-amd64`, `windows-amd64`, `android`. |
| `agent_version` | TEXT | Версия агента из последнего статуса. |
| `status` | TEXT | `running`, `stopped`, `unknown`. |
| `update_required` | INTEGER | 1 — админ пометил, что агенту нужно обновление. |
| `created_at` | TEXT | Когда инстанс создан. |
| `last_seen_at` | TEXT | Последний статус-вызов или ingest. |
| `revoked_at` | TEXT NULL | Когда инстанс отозван; `NULL` — активен. |

#### `instance_tokens`

Токены инстансов; хранятся только хэши, поддерживается ротация и отзыв.

| Поле | Тип | Что это и зачем |
|---|---|---|
| `id` | TEXT PK | ID токена. |
| `instance_id` | TEXT FK | Какому инстансу принадлежит токен. |
| `token_hash` | BLOB UNIQUE | SHA-256 от полного токена. |
| `created_at` | TEXT | Когда выдан. |
| `last_used_at` | TEXT | Последнее использование. |
| `revoked_at` | TEXT NULL | Когда отозван. |

#### `read_tokens`

Именованные read-only токены для внешнего API.

| Поле | Тип | Что это и зачем |
|---|---|---|
| `id` | TEXT PK | ID токена. |
| `name` | TEXT UNIQUE | Имя потребителя (`grafana`, `laptop`). |
| `token_hash` | BLOB UNIQUE | SHA-256 от полного токена. |
| `created_at` | TEXT | Когда выдан. |
| `last_used_at` | TEXT | Последнее использование. |
| `revoked_at` | TEXT NULL | Когда отозван. |

#### `analysis_points`

Справочник точек анализа: что проверять, с каким секретом и в каких режимах.

| Поле | Тип | Что это и зачем |
|---|---|---|
| `id` | TEXT PK | ID точки анализа. |
| `name` | TEXT | Человекочитаемое имя. |
| `address` | TEXT | `host:port` прокси. |
| `implementation` | TEXT | Профиль реализации. |
| `secret_ciphertext` | BLOB | Секрет одной строкой, зашифрованный AES-256-GCM. |
| `secret_nonce` | BLOB | Nonce для расшифровки. |
| `check_enabled` | INTEGER | 1 — выполнять функциональную проверку. |
| `analyze_enabled` | INTEGER | 1 — выполнять DPI-анализ. |
| `params_json` | TEXT | Параметры реализации (`stub_url`, `range_url`, `test_target`, `sni`, `salt`). |
| `archived_at` | TEXT NULL | Когда точка архивирована; история сохраняется. |
| `created_at`, `updated_at` | TEXT | Служебные метки времени. |

#### `control_points`

Отдельный справочник контрольных точек: внешние адреса для проверки блокировок.

| Поле | Тип | Что это и зачем |
|---|---|---|
| `id` | TEXT PK | ID контрольной точки. |
| `name` | TEXT | Имя (`yandex`, `gmail`). |
| `address` | TEXT | URL или `host:port`. |
| `protocol` | TEXT | `tcp`, `http`, `https`. |
| `expected_status` | INTEGER | Ожидаемый HTTP-статус. |
| `min_bytes` | INTEGER | Минимальный объём тела для `ok`. |
| `max_bytes` | INTEGER | Верхний лимит чтения тела. |
| `created_at`, `updated_at` | TEXT | Служебные метки. |

#### `point_control_points`

Связь many-to-many: какие контрольные точки привязаны к точке анализа.

| Поле | Тип | Что это и зачем |
|---|---|---|
| `analysis_point_id` | TEXT FK | Точка анализа. |
| `control_point_id` | TEXT FK | Контрольная точка. |

#### `assignments`

Связь many-to-many: какая точка анализа назначена какому инстансу.

| Поле | Тип | Что это и зачем |
|---|---|---|
| `instance_id` | TEXT FK | Инстанс. |
| `analysis_point_id` | TEXT FK | Точка анализа. |
| `assigned_at` | TEXT | Когда назначено. |

#### `signals`

Очередь управляющих сигналов инстансу.

| Поле | Тип | Что это и зачем |
|---|---|---|
| `id` | TEXT PK | ID сигнала. |
| `instance_id` | TEXT FK | Кому предназначен. |
| `kind` | TEXT | `stop`, `start`, `refresh_assignments`, `update_required`, `resync`. |
| `payload_json` | TEXT | Дополнительные параметры. |
| `created_at` | TEXT | Когда создан. |
| `delivered_at` | TEXT NULL | Когда выдан агенту. |
| `acked_at` | TEXT NULL | Когда агент подтвердил. |
| `attempts` | INTEGER | Сколько раз выдавался. |

#### `check_runs`

Один прогон проверок от инстанса; контейнер для checks/control_checks.

| Поле | Тип | Что это и зачем |
|---|---|---|
| `id` | INTEGER PK | Локальный ID центра. |
| `instance_id` | TEXT | Кто прислал. |
| `run_uid` | TEXT | UUID прогона; идемпотентность. |
| `started_at`, `finished_at` | TEXT | Границы прогона. |
| `duration_ms` | REAL | Длительность. |
| `targets`, `ok`, `partial`, `fail`, `skipped` | INTEGER | Счётчики для быстрых запросов и UI. |
| `received_at` | TEXT | Когда центр принял прогон. |

#### `checks`

Одна функциональная подпроверка в центре.

| Поле | Тип | Что это и зачем |
|---|---|---|
| `id` | INTEGER PK | ID записи. |
| `instance_id` | TEXT | Источник. |
| `run_id` | INTEGER FK | Прогон. |
| `check_uid` | TEXT | UUID проверки; идемпотентность. |
| `ts` | TEXT | Время проверки. |
| `analysis_point_id`, `target_name` | TEXT | Что проверяли. |
| `check_name` | TEXT | Тип подпроверки. |
| `result` | TEXT | `ok`, `partial`, `fail`, `skipped`. |
| `status`, `bytes`, `expected_bytes`, `min_bytes` | — | HTTP-статус и объёмы. |
| `remote_ip` | TEXT | IP сервера. |
| `dns_ms`, `connect_ms`, `tls_ms`, `ttfb_ms`, `total_ms` | REAL | Тайминги. |
| `timed_out` | INTEGER | Таймаут. |
| `error`, `details_json` | TEXT | Ошибка и детали. |
| `received_at` | TEXT | Когда центр принял. |

#### `control_checks`

Результат проверки контрольной точки в центре.

| Поле | Тип | Что это и зачем |
|---|---|---|
| `id` | INTEGER PK | ID записи. |
| `instance_id` | TEXT | Источник. |
| `run_id` | INTEGER FK | Прогон проверок. |
| `control_check_uid` | TEXT | UUID; идемпотентность. |
| `ts` | TEXT | Время проверки. |
| `analysis_point_id`, `control_point_id`, `address` | TEXT | Что и где проверяли. |
| `result`, `status`, `bytes`, `expected_bytes`, `min_bytes` | — | Результат и объёмы. |
| `dns_ms`, `connect_ms`, `tls_ms`, `ttfb_ms`, `total_ms` | REAL | Тайминги. |
| `timed_out`, `error`, `details_json` | — | Ошибки и детали. |
| `received_at` | TEXT | Когда принято. |

#### `analysis_runs`

Один прогон DPI-анализа от инстанса.

| Поле | Тип | Что это и зачем |
|---|---|---|
| `id` | INTEGER PK | ID записи. |
| `instance_id` | TEXT | Источник. |
| `analysis_run_uid` | TEXT | UUID прогона; идемпотентность. |
| `started_at`, `finished_at` | TEXT | Границы. |
| `duration_ms` | REAL | Длительность. |
| `points` | INTEGER | Сколько точек проанализировано. |
| `received_at` | TEXT | Когда принято. |

#### `analysis_results`

Один результат DPI-анализа в центре.

| Поле | Тип | Что это и зачем |
|---|---|---|
| `id` | INTEGER PK | ID записи. |
| `instance_id` | TEXT | Источник. |
| `analysis_run_id` | INTEGER FK | Прогон анализа. |
| `analysis_uid` | TEXT | UUID результата; идемпотентность. |
| `ts` | TEXT | Время анализа. |
| `analysis_point_id` | TEXT | Точка анализа. |
| `result` | TEXT | `ok`, `partial`, `fail`, `skipped`. |
| `detected_implementation` | TEXT | Определённая реализация. |
| `confidence` | INTEGER | Уверенность 0–100. |
| `fingerprint_json`, `anomalies_json`, `details_json` | TEXT | Фингерпринт, аномалии, детали. |
| `received_at` | TEXT | Когда принято. |

#### `auth_events`

Аудит попыток доступа: входы, токены, rate limit, CSRF, раскрытие пароля.

| Поле | Тип | Что это и зачем |
|---|---|---|
| `id` | INTEGER PK | ID события. |
| `ts` | TEXT | Время. |
| `kind` | TEXT | `login_fail`, `token_invalid`, `rate_limit`, `csrf_fail`, `audit_reveal`. |
| `ip`, `user_agent` | TEXT | Источник запроса. |
| `login` | TEXT | Введённый логин. |
| `password_ciphertext`, `password_nonce` | BLOB | Введённый пароль, зашифрованный AES-256-GCM. |
| `token_prefix` | TEXT | Первые 8 символов невалидного токена. |
| `detail_json` | TEXT | Дополнительные детали. |

#### `sessions`

Серверные сессии администратора.

| Поле | Тип | Что это и зачем |
|---|---|---|
| `id` | TEXT PK | ID сессии (случайные 32 байта). |
| `csrf_token` | TEXT | CSRF-токен для форм. |
| `created_at`, `expires_at`, `last_seen_at` | TEXT | Создание, истечение, последняя активность. |

Индексы: `checks(instance_id, ts)`, `checks(analysis_point_id, ts)`, `checks(result, ts)`, `analysis_results(instance_id, ts)`, `analysis_results(analysis_point_id, ts)`, `check_runs(instance_id, started_at)`, `analysis_runs(instance_id, started_at)`, `auth_events(ts)`, `signals(instance_id, acked_at)`.

Почему отдельные таблицы для проверок и анализа: требование двух потоков; разные схемы, разные курсоры, разные retention-запросы, независимые ошибки.

### D5. Секреты, TLS и аутентификация

- **Админ-пароль**: Argon2id (memory 64 MiB, iterations 3, parallelism 4), соль 16 байт, хэш в конфиге.
- **Токены инстансов/read-токены**: 32 случайных байта, base64url, префикс `ta_`; в БД только SHA-256-хэш; полный токен показывается один раз.
- **Сессии**: случайный 32-байтный ID в HttpOnly/Secure/SameSite=Lax cookie; серверная таблица `sessions`; TTL 12 часов; CSRF-токен на сессию, проверяется для POST/PATCH/DELETE.
- **Шифрование секретов**: AES-256-GCM. В конфиге центра два независимых ключа: `point_secret_key` и `audit_key` (base64, 32 байта, файл `0600`). Для каждой записи — случайный nonce 12 байт. Секреты точек анализа шифруются `point_secret_key`; введённые пароли в аудите — `audit_key`.
- **Аудит**: неудачный вход сохраняет `login` и зашифрованный введённый пароль; в UI пароль маскируется, кнопка «Показать» вызывает `POST /api/v1/admin/audit/{id}/reveal`, который расшифровывает значение и пишет событие `audit_reveal`. Невалидные токены сохраняются с префиксом (первые 8 символов), IP и User-Agent.
- **TLS**: self-signed сертификат (ECDSA P-256, срок 10 лет) генерируется командой `center tls init` или при первом старте. Агент проверяет SPKI SHA-256 pin из конфига; при несовпадении соединение прерывается. При появлении домена сертификат можно заменить на Let's Encrypt, обновив pin у агентов.
- **Лимиты**: тело запроса ≤ 1 МБ gzip / 8 МБ распакованное; ≤ 50 записей в батче; ingest ≤ 60 запросов/мин на инстанс; read API ≤ 120 запросов/мин на токен; login ≤ 10 попыток/15 мин на IP с блокировкой.
- **Заголовки**: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, CSP без inline-скриптов (кроме nonce).

### D6. Протокол

Базовый путь `/api/v1`. Аутентификация — `Authorization: Bearer <token>`.

**Агентские endpoint'ы**

| Метод | Путь | Назначение |
|---|---|---|
| POST | `/agent/status` | статус + назначения + сигналы |
| POST | `/agent/checks` | батч проверок |
| POST | `/agent/analysis` | батч DPI-анализа |
| POST | `/agent/signals/{id}/ack` | подтверждение сигнала |

`POST /agent/status`:

```json
{
  "protocol_version": 1,
  "agent_version": "0.1.0",
  "platform": "linux-amd64",
  "state": "running",
  "mode": "check+analysis",
  "queues": {"checks": 12, "analysis": 3},
  "last_check_at": "2026-12-03T20:00:00Z",
  "update_required": false
}
```

**Поля запроса статуса:**

| Поле | Что это и зачем |
|---|---|
| `protocol_version` | Версия протокола; центр проверяет совместимость. |
| `agent_version` | Версия агента; показывается в UI и используется для `update_required`. |
| `platform` | Платформа и архитектура: `linux-amd64`, `windows-amd64`, `android`. |
| `state` | Текущее состояние: `running`, `stopped`, `error`. |
| `mode` | Активные режимы: `check`, `analysis`, `check+analysis`. |
| `queues` | Размеры очередей несинхронизированных проверок и анализа. |
| `last_check_at` | Время последней завершённой проверки; помогает заметить зависание. |
| `update_required` | Локальный флаг: агент уже знает, что требуется обновление. |

Ответ:

```json
{
  "server_time": "2026-12-03T20:00:05Z",
  "assignments": [
    {
      "analysis_point_id": "ap_...",
      "name": "mtg-main",
      "address": "free-games.work.gd:443",
      "implementation": "mtg",
      "secret": "ee....",
      "check_enabled": true,
      "analyze_enabled": true,
      "params": {"stub_url": "https://free-games.work.gd/", "range_url": "..."},
      "control_points": [
        {"id": "cp_...", "address": "https://gmail.com/", "protocol": "https", "expected_status": 200, "min_bytes": 1000}
      ]
    }
  ],
  "signals": [
    {"id": "sig_...", "kind": "stop", "payload": {}}
  ]
}
```

**Поля ответа статуса:**

| Поле | Что это и зачем |
|---|---|
| `server_time` | Время центра; агент считает расхождение часов. |
| `assignments` | Актуальные точки анализа, назначенные этому инстансу. |
| `assignments[].analysis_point_id` | ID точки анализа в центре. |
| `assignments[].name`, `address`, `implementation` | Что и где проверять и каким профилем. |
| `assignments[].secret` | Секрет одной строкой; передаётся только назначенному агенту. |
| `assignments[].check_enabled`, `analyze_enabled` | Какие режимы выполнять. |
| `assignments[].params` | Параметры реализации (`stub_url`, `range_url`, `test_target`, `sni`, `salt`). |
| `assignments[].control_points` | Привязанные контрольные точки: id, адрес, протокол, ожидания. |
| `signals` | Неподтверждённые сигналы: id, kind, payload. |

`POST /agent/checks`:

```json
{
  "protocol_version": 1,
  "runs": [
    {
      "run_uid": "uuid",
      "started_at": "...",
      "finished_at": "...",
      "duration_ms": 1234,
      "checks": [
        {"check_uid": "uuid", "ts": "...", "analysis_point_id": "ap_...", "target_name": "mtg-main",
         "check_name": "faketls", "result": "ok", "status": null, "bytes": 4662,
         "expected_bytes": null, "min_bytes": null, "remote_ip": "...",
         "dns_ms": 5, "connect_ms": 60, "tls_ms": null, "ttfb_ms": null, "total_ms": 140,
         "timed_out": false, "error": null, "details": {"hmac_match": true}}
      ],
      "control_checks": [
        {"control_check_uid": "uuid", "ts": "...", "analysis_point_id": "ap_...",
         "control_point_id": "cp_...", "address": "https://gmail.com/",
         "result": "ok", "status": 200, "bytes": 150000, "expected_bytes": 150000,
         "min_bytes": 1000, "timed_out": false, "error": null, "details": {}}
      ]
    }
  ]
}
```

**Поля батча проверок:**

| Поле | Что это и зачем |
|---|---|
| `protocol_version` | Версия протокола. |
| `runs` | Пачка прогонов проверок; единица синхронизации потока проверок. |
| `runs[].run_uid` | UUID прогона; ключ идемпотентности. |
| `runs[].started_at`, `finished_at`, `duration_ms` | Границы и длительность прогона. |
| `runs[].checks` | Функциональные подпроверки. |
| `checks[].check_uid` | UUID подпроверки; ключ идемпотентности. |
| `checks[].ts` | Время проверки. |
| `checks[].analysis_point_id`, `target_name` | Что проверяли. |
| `checks[].check_name` | Тип: `tcp`, `faketls`, `deep_mtproto`, `quota`, ... |
| `checks[].result` | `ok`, `partial`, `fail`, `skipped`. |
| `checks[].status`, `bytes`, `expected_bytes`, `min_bytes` | HTTP-статус и объёмы. |
| `checks[].remote_ip` | Фактический IP сервера. |
| `checks[].dns_ms`, `connect_ms`, `tls_ms`, `ttfb_ms`, `total_ms` | Тайминги по этапам. |
| `checks[].timed_out`, `error`, `details` | Таймаут, ошибка, детали. |
| `runs[].control_checks` | Результаты контрольных точек. |
| `control_checks[].control_check_uid` | UUID; ключ идемпотентности. |
| `control_checks[].analysis_point_id`, `control_point_id`, `address` | Какая точка и какая контрольная точка. |
| `control_checks[].result`, `status`, `bytes`, `expected_bytes`, `min_bytes`, `timed_out`, `error`, `details` | Результат и детали. |

`POST /agent/analysis`:

```json
{
  "protocol_version": 1,
  "runs": [
    {
      "analysis_run_uid": "uuid",
      "started_at": "...",
      "finished_at": "...",
      "duration_ms": 800,
      "results": [
        {"analysis_uid": "uuid", "ts": "...", "analysis_point_id": "ap_...",
         "result": "ok", "detected_implementation": "mtg", "confidence": 87,
         "fingerprint": {"client_hello_len": 517, "server_hello_len": 122,
                          "app_data_len": 3200, "ja3": "...", "ja4": "...", "grease": true,
                          "alpn": ["h2"], "key_share": ["x25519"], "ech": false, "pq": false},
         "anomalies": ["app_data_len ниже профиля"], "details": {}}
      ]
    }
  ]
}
```

**Поля батча анализа:**

| Поле | Что это и зачем |
|---|---|
| `protocol_version` | Версия протокола. |
| `runs` | Пачка прогонов DPI-анализа; единица синхронизации потока анализа. |
| `runs[].analysis_run_uid` | UUID прогона; ключ идемпотентности. |
| `runs[].started_at`, `finished_at`, `duration_ms` | Границы и длительность. |
| `runs[].results` | Результаты по точкам анализа. |
| `results[].analysis_uid` | UUID результата; ключ идемпотентности. |
| `results[].ts`, `analysis_point_id` | Время и точка анализа. |
| `results[].result` | `ok`, `partial`, `fail`, `skipped`. |
| `results[].detected_implementation` | Определённая реализация: `mtg`, `teleproxy`, ... |
| `results[].confidence` | Уверенность 0–100. |
| `results[].fingerprint` | Фингерпринт: длины ClientHello/ServerHello/app data, JA3/JA4, GREASE, ALPN, key share, ECH, PQ. |
| `results[].anomalies` | Список отклонений от профиля. |
| `results[].details` | Поведенческие пробы и прочие детали. |

Общие правила:

- **Идемпотентность**: `INSERT ... ON CONFLICT DO NOTHING` по уникальным ключам; ответ `{accepted, duplicates}`.
- **Транзакция**: весь батч в одной транзакции; ошибка откатывает батч.
- **Потоки независимы**: отдельные endpoint'ы, курсоры, backoff и лимиты.
- **Ошибка**: `{"error": {"code": "...", "message": "...", "retryable": true, "details": {}}}`.
- **Версия**: `protocol_version: 1`; при несовместимости `unsupported_protocol_version`.
- **Время**: `ts` агента и `received_at` центра; центр считает skew и отдаёт в read API.
- **Сжатие**: `Content-Encoding: gzip`; распаковка с лимитом.
- **Сигналы**: `stop`, `start`, `refresh_assignments`, `update_required`, `resync`; ack по ID; неподтверждённые повторяются.

### D7. Движок проверки

### Пошаговый алгоритм проверки работоспособности

1. **Вход.** Взять назначение: `analysis_point_id`, `address`, `implementation`, `secret`, `check_enabled`, `params`, `control_points`, а также таймаут и профиль реализации. Если `check_enabled=false` — вернуть `skipped`.
2. **Разбор секрета.** Нормализовать строку (hex/base64, `dd`/`ee`, домен, per-SNI derived), определить транспорт. Ошибка → `fail` с этапом `secret_parse`.
3. **DNS.** Разрешить `address`; записать `dns_ms`. Ошибка → `fail` с этапом `dns`.
4. **TCP.** Установить соединение; записать `connect_ms`. Ошибка/таймаут → `fail` с этапом `tcp`.
5. **Транспорт.**
   - **FakeTLS**: собрать ClientHello, отправить, прочитать ServerHello/CCS/ApplicationData, проверить HMAC. Ошибка → `fail` с этапом `faketls`.
   - **Obfuscated2**: собрать 64-байтный frame, отправить, проверить поток. Ошибка → `fail` с этапом `obfs2`.
6. **Глубокий MTProto.**
   - `req_pq_multi → resPQ`; ошибка → `partial` с этапом `mtproto_respq`.
   - `req_DH_params → server_DH_params_ok`; ошибка → `partial` с этапом `mtproto_dh`.
   - `set_client_DH_params → dh_gen_ok`, вывод auth_key; ошибка → `partial` с этапом `mtproto_key`.
   - `help.getConfig`; ошибка → `partial` с этапом `mtproto_api`.
7. **Обрезка.**
   - Если есть маскировочный URL: HTTPS Range на 64 КБ, сравнить с `Content-Range`/`Content-Length`; меньше и поток встал → `partial` с этапом `truncation_https`.
   - Сырой throughput: отправить 64 КБ через прокси, зафиксировать `sent`/`accepted`/`stalled`; остановка → `partial` с этапом `truncation_raw`.
   - Если оба способа неприменимы → `skipped` с этапом `truncation`.
8. **Контрольные точки.** Для каждой привязанной точки: DNS → TCP → TLS (для https) → HTTP-статус → полное тело; сравнить с ожиданиями. Ошибка → `partial` с этапом `control`.
9. **Классификация.** `ok` — все обязательные этапы прошли; `partial` — транспорт прошёл, но глубокий MTProto/обрезка/контрольная точка не прошли; `fail` — DNS/TCP/транспорт не прошли; `skipped` — режим выключен или этап неприменим.
10. **Сохранение.** Записать `check_run`, `checks`, `control_checks` в локальную SQLite; sync-воркер отправит их отдельным потоком.

Таймауты: общий на проверку — 10 с, connect — 3 с, TLS/handshake — 5 с, тело — 10 с. Проверки не повторяются внутри одного прогона; повторяет только sync-воркер при отправке. Точки анализа проверяются параллельно с ограниченным пулом.

**Разбор секрета.** Вход — одна строка. Поддержка:

1. hex: `[dd|ee]?<32 hex>`; для `ee` далее идёт hex-домен.
2. base64 (standard/URL-safe): декодировать, затем те же правила.
3. raw 16 байт без префикса.
4. per-SNI derived: параметры `base_secret`, `salt`, `sni`; `derived = sha256(salt || hex32(base_secret) || sni)[0:16]`.

Ошибка разбора → `fail` с этапом `secret_parse`.

**Выбор транспорта.**

| Префикс | Транспорт |
|---|---|
| `ee` | FakeTLS |
| `dd` | obfuscated2 secure/padded |
| нет | obfuscated2 intermediate, fallback abridged |
| профиль `mtg` | только FakeTLS |
| профиль `mtproxy` без домена | только obfuscated2 |

**Obfuscated2.** 64-байтный frame: 8 случайных, 32 key, 16 IV, 4 proto tag, 2 DC, 2 случайных. Ключ `sha256(key || secret)`, AES-CTR. На провод уходят первые 56 байт как есть, последние 8 (proto tag + DC) — зашифрованы. После handshake поток шифруется AES-CTR.

**FakeTLS.** ClientHello: TLS record `0x16 0x03 0x01`, версия `0x03 0x03`, random-placeholder, session ID, cipher suites (например, `0x1301`), extensions: SNI, supported_versions, groups, sig algs, key share, GREASE. HMAC-SHA256(secret, hello с обнулённым random); XOR с random; последние 4 байта — timestamp little-endian. Ответ: ServerHello `0x16`, CCS `0x14`, ApplicationData `0x17`; проверка HMAC по `client_random || response` с обнулённым server random. Далее MTProto-фреймы упаковываются в TLS ApplicationData-записи.

**Глубокий MTProto.** После транспорта:

1. `req_pq_multi#be7e8ef1` + nonce.
2. `resPQ#05162463` → nonce, server_nonce, pq, fingerprints.
3. Выбор RSA-ключа по fingerprint из встроенного key ring.
4. `req_DH_params#d712e4be` с RSA-зашифрованными p/q/new_nonce.
5. `server_DH_params_ok#d0e8075c` / `fail`; расшифровка AES-IGE.
6. `set_client_DH_params#f5045f1f`; `dh_gen_ok#3bcbf734` / retry / fail; вывод auth_key.
7. Аутентифицированный вызов `help.getConfig#c4f9186b` (или `ping`) с AES-IGE, msg_key, salt, session_id, msg_id.

Криптопримитивы (AES-IGE, RSA-PKCS1v1.5+SHA1, DH) берём/адаптируем из MIT-библиотеки `gotd/td`; обвязку транспорта и handshake пишем сами. Key ring Telegram встраиваем и обновляем с релизами.

**Обрезка.**

- **HTTPS Range**: `GET` маскировочного URL, `Range: bytes=0-(N-1)`, `Accept-Encoding: identity`; читать до N/EOF; сравнить с `Content-Range`/`Content-Length`; меньше и поток встал → `partial`.
- **Сырой throughput**: после handshake отправить крупный поток (64 КБ) MTProto-фреймов/случайных байт; фиксировать `sent`, `accepted`, `stalled`, `duration`. Результат best-effort: `ok`, `partial`, `inconclusive`. Для SOCKS/HTTP — CONNECT на `params.test_target` (по умолчанию `example.com:443`), TLS + HTTP GET, полное тело.

**SOCKS/HTTP.**

- SOCKS5: `05 01 00` (или auth), CONNECT `test_target`, reply, обмен.
- SOCKS4: CONNECT, reply `0x5A`.
- HTTP: `CONNECT test_target`, ожидание 2xx; при необходимости туннель.
- HTTPS: TLS + GET, статус + тело.
- `unknown`: отдельные соединения — TLS, HTTP GET, CONNECT, SOCKS5, SOCKS4; фиксировать `detected_protocol`.

**Профили реализаций.**

| Профиль | Транспорт по умолчанию | Секрет | Особенности |
|---|---|---|---|
| `mtg` | FakeTLS | `ee` + домен | только FakeTLS, ServerHello 122 Б + 2500–4700 Б app data |
| `mtproxy` | obfs2 | raw/`dd` | TLS-transport только с `-D`, 517-байтный ClientHello |
| `mtprotoproxy` | obfs2 | raw | classic/secure/tls, `TLS_DOMAIN` |
| `mtproto_proxy` | obfs2 | `dd`/`ee`/base64 | per-SNI derived, domain fronting |
| `teleproxy` | FakeTLS | `ee` | 517-байтный Chrome ClientHello, DRS |
| `mtproto_zig` | FakeTLS | `ee`/`dd` | nginx-шаблон, PQ/ML-KEM, DRS |
| `telemt` | FakeTLS | `ee` | fronting-профили, JA3/JA4 |
| `socks5`/`socks4`/`http`/`https` | соответствующий | — | generic |
| `unknown` | пробы | — | определение протокола |

Если известный профиль не прошёл handshake, дополнительно запускаются пробы `unknown`; результат — `partial`/`fail` с `detected_protocol`.

### D8. DPI-анализ

### Пошаговый алгоритм DPI-анализа

1. **Вход.** Взять назначение и профиль; если `analyze_enabled=false` — вернуть `skipped`.
2. **Подготовка проб.** Собрать набор соединений: FakeTLS ClientHello, plain TLS ClientHello, plain HTTP GET, запрос с неизвестным SNI, запрос с неверным секретом.
3. **Сбор TLS-параметров.** Отправить ClientHello, прочитать ServerHello/CCS/ApplicationData; записать версию, cipher, extensions, ALPN, key share, GREASE, ECH, PQ, длины и тайминги записей; вычислить JA3/JA4.
4. **Поведенческие пробы.** Для неверного секрета, plain TLS, plain HTTP и неизвестного SNI зафиксировать реакцию: форвард на реальный сайт, RST, таймаут или иной ответ; сохранить короткий фрагмент ответа.
5. **Сравнение с профилем.** Сопоставить собранные сигналы с ожидаемыми диапазонами/наборами профиля; вычислить `confidence` 0–100 и список `anomalies`.
6. **Классификация.** `ok` — сильное совпадение с профилем; `partial` — часть сигналов совпала; `fail` — прокси не ответил; `skipped` — режим выключен.
7. **Сохранение.** Записать `analysis_run` и `analysis_result` в локальную SQLite; sync-воркер отправит их отдельным потоком.

Пробы выполняются отдельными короткими соединениями с таймаутом 2–3 с и rate limit, чтобы не провоцировать блокировку и не мешать проверкам работоспособности.

Собираем:

- ClientHello: длина, версия, random, session ID, cipher suites, extensions, SNI, ALPN, supported_versions, key_share группы, GREASE, ECH, PQ;
- ServerHello: версия, cipher, extensions, key share, эхо session ID, длины записей;
- последовательность TLS-записей: типы, длины, интервалы, общий объём (DRS);
- JA3/JA4;
- поведение: неверный секрет, plain TLS, plain HTTP, неизвестный SNI — форвард на реальный сайт / RST / таймаут;
- RTT и remote IP.

Сравнение с профилем: ожидаемые диапазоны/наборы; итог — `detected_implementation`, `confidence` 0–100, `anomalies[]`. Активные пробы — с короткими таймаутами, отдельными соединениями и rate limit, чтобы не провоцировать блокировку.

### D9. Центр: API, UI, сигналы

**Read API** (read-токен):

- `GET /api/v1/checks?instance=&point=&result=&from=&to=&limit=&offset=`
- `GET /api/v1/analysis?instance=&point=&implementation=&result=&from=&to=&limit=&offset=`
- `GET /api/v1/instances`, `GET /api/v1/analysis-points`, `GET /api/v1/assignments`

**Admin API** (сессия + CSRF):

- `POST /admin/login`, `POST /admin/logout`, `POST /admin/password`;
- CRUD `/admin/instances`, `/admin/analysis-points`, `/admin/control-points`;
- привязка контрольных точек, назначения инстансам;
- `POST /admin/instances/{id}/signals` (`stop`, `start`, `refresh_assignments`, `update_required`, `resync`);
- `GET /admin/audit`, `POST /admin/audit/{id}/reveal`;
- CRUD `/admin/read-tokens`;
- `POST /admin/instances/{id}/resync`.

**UI**: серверные Go-шаблоны + минимальный JS. Экраны: логин, обзор, инстансы, точки анализа, контрольные точки, назначения, проверки, DPI-анализ, аудит, read-токены, настройки, сигналы. Пароль в аудите маскируется, раскрывается по кнопке.

**Ingest**: `BEGIN IMMEDIATE`; вставка run; `INSERT ... ON CONFLICT DO NOTHING` для checks/control checks/analysis; обновление `last_seen`; commit. Ответ — `accepted`/`duplicates`.

**Сигналы**: таблица `signals`; статус-вызов возвращает невыданные/неподтверждённые; ack ставит `acked_at`; `attempts++` при выдаче. `resync` сбрасывает курсоры агента и переотправляет оба потока.

### D10. Агент: runtime

- Один процесс: конфиг → миграции → планировщик проверок/анализа → два sync-воркера → статус-цикл.
- Проверки и анализ — отдельные пулы (по умолчанию 4 и 2), чтобы DPI не душил проверки.
- Локальные записи короткими транзакциями; WAL; `busy_timeout`.
- Статус-цикл каждые 60 с: отправляет состояние и размеры очередей, применяет сигналы.
- `stop` — останавливает проверки/анализ, статус-цикл продолжается; `start` — возобновляет; `refresh_assignments` — перезапрашивает назначения; `update_required` — только флаг; `resync` — сброс курсоров.
- Graceful shutdown по SIGTERM/SIGINT.
- **Linux**: systemd-юнит, статический бинарник.
- **Windows**: exe + режим службы через `golang.org/x/sys/windows/svc`.
- **Android**: Go-ядро через `gomobile`, Kotlin UI, одна кнопка «Вкл/Выкл», foreground notification, экран настроек (center URL, token, pin), локальная SQLite в приватном каталоге. Без скрытой фоновой работы.

### D11. Деплой и миграция

- Центр: `/etc/traffic-analyzer-center/config.toml`, `/var/lib/traffic-analyzer-center/center.db`, `/etc/traffic-analyzer-center/tls/`, systemd `traffic-analyzer-center.service`.
- Агент: `/etc/traffic-analyzer/agent.toml`, `/var/lib/traffic-analyzer/agent.db`, systemd `traffic-analyzer.service`.
- TLS: `center tls init` генерирует self-signed сертификат и печатает SPKI pin; pin вписывается в конфиг агента.
- Миграция: Python-каталог → `legacy/`; старые данные не переносятся; `audit/blockwatch.sh` больше не используется.
- Rollback: старый Python-бинарник и данные остаются в `legacy/` до подтверждения новой системы; откат — запуск legacy-сервиса.

### D12. Тестирование

- Unit: парсер секретов (hex/base64/`dd`/`ee`/derived), obfs2-frame, FakeTLS HMAC, MTProto-handshake на векторах, AES-GCM, Argon2id, дедуп, лимиты.
- Integration: `httptest`-центр + временная SQLite; офлайн/онлайн sync; повторные батчи; сигналы; read API; аудит.
- E2E: лабораторные прокси (mtg, mtproxy, teleproxy и т.д.); проверка доступности, глубокого handshake, обрезки, DPI-фингерпринтов.
- Security: TLS pin mismatch, CSRF, rate limit, маскирование/раскрытие пароля, отсутствие секретов в логах.
- Android: эмулятор/устройство, включение/выключение, foreground notification, синхронизация.

## Risks / Trade-offs

- **Сложность полного MTProto-рукопожатия** → используем проверенные криптопримитивы `gotd/td`, встраиваем key ring, при отсутствии ключа — понятная ошибка `no_matching_rsa_key`.
- **FakeTLS-фингерпринты вероятностны** → храним `confidence` и `anomalies`, не выдаём абсолютную истину.
- **Сырой throughput может быть неинформативным** → комбинируем с HTTPS Range; при сомнении `partial`/`inconclusive`.
- **Секреты на агенте** → локальный `agent.key` 0600; при потере ключа — перезапрос назначений.
- **SQLite-конкуренция в центре** → WAL, `busy_timeout`, короткие `BEGIN IMMEDIATE`; при росте — вынос в PostgreSQL.
- **Self-signed TLS + pinning** → ротация сертификата требует обновления pin; документируем процедуру.
- **Android ограничивает фон** → foreground notification; пользователь может отключить.
- **Активные DPI-пробы** → rate limit и короткие таймауты, чтобы не провоцировать блокировку.
- **Аудит хранит пароли** → шифрование, доступ только админу, retention 90 дней, каждое раскрытие логируется.
- **Один VPS без HA** → приемлемо для личного мониторинга; при необходимости — резервный центр и ресинк с агентов.

## Migration Plan

1. Перенести Python-версию в `legacy/`, остановить старый наблюдатель.
2. Создать Go-модуль, собрать `agent` и `center`.
3. Развернуть центр на Ubuntu 24.04, сгенерировать TLS, создать админа.
4. Создать инстанс, токен, точки анализа, контрольные точки, назначения.
5. Развернуть агентов, прописать center URL/token/pin.
6. Проверить статус-вызов, оба потока, read API, UI, сигналы.
7. Удалить старые данные и временные файлы; оставить `legacy/` до подтверждения.

## Open Questions

- Графики и метрики в UI — после базового сервиса.
- Конкретный Android UI-стек (Kotlin+XML или Compose) — на этапе Android-реализации.
- Процедура обновления встроенного key ring Telegram RSA — при первом релизе.

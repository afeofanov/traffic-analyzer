# Architecture

## Context

Система распределённого мониторинга Telegram-прокси и сетевых блокировок. Состоит из двух самостоятельных компонентов: **центра** (`traffic-analyzer-center`) и **агента** (`traffic-analyzer`). Мотивация — в `proposal.md`, требования — в `specs/agent`, `specs/center`, `specs/sync-protocol`, детали реализации — в `design.md`.

Ключевые ограничения: без Docker, центр на отдельном VPS с IPv4 без домена (self-signed TLS + pinning), агенты на Linux/Windows/Android, два независимых потока результатов, офлайн-буфер, retention 90 дней.

## General Architecture

### System Context

Центр — источник истины: хранит инстансы, точки анализа, назначения, сигналы и результаты. Агенты — распределённые probes: получают назначения, выполняют проверки и DPI-анализ, буферизуют результаты локально и синхронизируют их с центром.

```
                    +-----------------------------+
                    |   traffic-analyzer-center   |
                    |  Go + SQLite + web/API      |
                    +--------------+--------------+
                                   ^
          статус-вызов + сигналы  |  поток проверок  |  поток DPI-анализа
                                   |
                    +--------------+--------------+
                    |    traffic-analyzer agent   |
                    |  Go + локальная SQLite      |
                    +-----------------------------+
```

### Components

| Компонент | Ответственность | Где работает |
|---|---|---|
| Center | приём, хранение, read API, web UI, auth, сигналы, retention | отдельный VPS |
| Agent | назначения, проверки, DPI-анализ, офлайн-буфер, синхронизация, статус | устройства и сети |
| Protocol | HTTPS JSON+gzip, TLS pinning, идемпотентные UUID, статус-вызов, сигналы | оба |
| Storage | SQLite: отдельные наборы таблиц для проверок и анализа | оба |
| Admin | управление центром через web UI или CLI | браузер/SSH |

### Data Flows

1. Агент периодически вызывает центр со статусом.
2. Центр возвращает актуальные назначения (точки анализа, флаги режимов, секрет, контрольные точки) и сигналы.
3. Агент выполняет проверку и/или DPI-анализ согласно флагам.
4. Результаты пишутся в локальную SQLite и отправляются **двумя отдельными потоками**: проверки и анализ.
5. Центр сохраняет потоки раздельно, дедуплицирует по UUID и отдаёт через read API и UI.
6. Администратор отправляет сигналы через UI/API; агент получает их при следующем статус-вызове и подтверждает.

### Deployment

- **Центр**: Ubuntu 24.04, статический Go-бинарник, systemd, SQLite, HTTPS на выделенном IP, self-signed сертификат и SPKI pinning.
- **Агент Linux**: статический бинарник, systemd.
- **Агент Windows**: исполняемый файл или служба.
- **Агент Android**: обычное приложение с кнопкой «Вкл/Выкл», Go-ядро, foreground notification.
- **Docker не используется нигде.**

### Module Boundaries

```
cmd/agent          — сборка и запуск агента
cmd/center         — сборка и запуск центра
internal/protocol  — общие типы статуса, сигналов, назначений, проверок и анализа
internal/store     — схемы и миграции SQLite (агент и центр)
internal/check     — obfuscated2, FakeTLS, MTProto, SOCKS/HTTP
internal/dpi       — сбор фингерпринтов и профили реализаций
internal/sync      — два независимых sync-воркера
internal/auth      — админ-сессии, токены, аудит
internal/ui        — web UI центра
android/           — Android UI и обвязка Go-ядра
legacy/            — старый Python-анализатор для справки
```

## Center Architecture

### Components

| Компонент | Ответственность |
|---|---|
| HTTP API | ingest проверок и анализа, статус-вызов, read API, admin API |
| Auth | вход админа, сессии, CSRF, instance-токены, read-токены, аудит |
| Store | SQLite, миграции, дедупликация, выборки, retention |
| Signal Queue | `stop`, `start`, `refresh_assignments`, `update_required`, `resync` |
| Web UI | инстансы, точки анализа, контрольные точки, проверки, DPI-анализ, аудит, токены, сигналы |
| Retention Job | удаление записей старше 90 дней |
| TLS | self-signed сертификат, выдача SPKI pin агентам |

### Storage and API

- **Storage**: отдельные таблицы для проверок (`check_runs`, `checks`, `control_checks`) и DPI-анализа (`analysis_runs`, `analysis_results`), плюс `instances`, `instance_tokens`, `read_tokens`, `analysis_points`, `control_points`, `point_control_points`, `assignments`, `signals`, `auth_events`, `sessions`.
- **Agent API**: `/agent/status`, `/agent/checks`, `/agent/analysis`, `/agent/signals/{id}/ack`.
- **Read API**: `/checks` и `/analysis` — раздельно, по read-токену, с фильтрами и пагинацией.
- **Admin API**: инстансы, точки анализа, контрольные точки, назначения, сигналы, read-токены, аудит, смена пароля.

Точные схемы и payload'ы — в `design.md`.

### Auth and Signals

- Один администратор; пароль — Argon2id-хэш в конфиге; сессия в HttpOnly/Secure/SameSite cookie; CSRF для форм.
- Instance- и read-токены хранятся только в виде SHA-256-хэшей; полный токен показывается один раз.
- Аудит: неудачные входы с IP, логином и зашифрованным паролем; маска в UI, раскрытие по кнопке с записью события; невалидные токены — с префиксом и IP.
- Сигналы: создаются админом, выдаются при статус-вызове, подтверждаются агентом; `resync` переотправляет оба потока.

### Deployment

- `/etc/traffic-analyzer-center/config.toml`, `/var/lib/traffic-analyzer-center/center.db`, TLS-каталог.
- systemd-сервис `traffic-analyzer-center.service`.
- Без Docker.

## Agent Architecture

### Components

| Компонент | Ответственность |
|---|---|
| Core / Scheduler | конфиг, миграции, планирование проверок и анализа по флагам |
| Check Engine | TCP/TLS, obfuscated2, FakeTLS, глубокий MTProto, обрезка, контрольные точки, SOCKS/HTTP |
| DPI Analyzer | TLS-фингерпринты, JA3/JA4, record sizes/timing, поведенческие пробы |
| Local Store | SQLite: назначения, проверки, анализ, состояние синхронизации |
| Sync Workers | два независимых потока с backoff и идемпотентностью |
| Status Client | периодический статус-вызов, приём сигналов и назначений |
| Platform UI | Linux/Windows: файл или служба; Android: приложение с кнопкой «Вкл/Выкл» |

### Check Engine

- Одно универсальное ядро: разбор секрета (hex/base64, `dd`/`ee`, домен, per-SNI derived), выбор транспорта, obfuscated2 или FakeTLS, MTProto-рукопожатие.
- Профили реализаций: `mtg`, `mtproxy`, `mtprotoproxy`, `mtproto_proxy`, `teleproxy`, `mtproto_zig`, `telemt`, `unknown`.
- Глубокая проверка: `req_pq_multi → resPQ` → DH → auth key → `help.getConfig`.
- Обрезка: HTTPS Range через маскировочный URL и сырой throughput-тест.
- Отдельные типы: `socks5`, `socks4`, `http`, `https`, `unknown`.
- Контрольные точки — отдельный справочник, проверяются напрямую из сети агента.

### DPI Analyzer

- Сбор ClientHello/ServerHello, JA3/JA4, extensions, ALPN, GREASE, key share, ECH/PQ, размеров и таймингов записей.
- Поведенческие пробы: неверный секрет, plain TLS, HTTP, неизвестный SNI.
- Сравнение с профилем: `detected_implementation`, `confidence`, `anomalies`.

### Local Storage and Sync

- Отдельные таблицы и курсоры для проверок и DPI-анализа.
- Офлайн-first: сначала локальная запись, потом отправка; несинхронизированное не удаляется.
- Два независимых sync-воркера: ошибка одного не блокирует другой.
- Статус-вызов отдельно от ingest; сигналы `stop`, `start`, `refresh_assignments`, `update_required`, `resync`.
- Автообновление не выполняется.

### Platforms

- **Linux**: статический бинарник, systemd.
- **Windows**: exe или служба.
- **Android**: Go-ядро через `gomobile`, Kotlin UI, одна кнопка «Вкл/Выкл», foreground notification, локальная SQLite в приватном каталоге.
- Без Docker.

## External Dependencies

- Go stdlib: `net`, `crypto/tls`, `crypto/aes`, `crypto/hmac`, `net/http`.
- SQLite: `modernc.org/sqlite` (CGO-free, статические бинарники).
- Android: `gomobile` + нативный UI.
- Криптопримитивы MTProto: адаптация MIT-кода `gotd/td` (AES-IGE, RSA, DH).
- Протоколы: MTProto, obfuscated2, FakeTLS, SOCKS4/5, HTTP CONNECT.
- Внешних очередей, Redis и Docker нет.

## Constraints

- **Offline-first**: агент не теряет результаты; несинхронизированное не удаляется.
- **Идемпотентность**: UUID на прогоны и записи; отдельные курсоры у потоков.
- **Retention**: 90 дней на агенте и в центре.
- **Секреты**: шифруются в центре и на агенте, передаются только назначенным агентам по HTTPS, не попадают в логи и read API.
- **Источник истины**: точки анализа, флаги режимов и назначения — в центре.
- **Без Docker** и без автообновления агента.
- **Android**: без скрытой фоновой работы; при включении — foreground notification.
- **Независимость потоков**: ошибка проверок не блокирует анализ и наоборот.

## Open Questions

- Графики и метрики в UI — позже, после базового сервиса.
- Конкретный UI-стек Android (Kotlin+XML или Compose) — на этапе Android-реализации.
- Процедура обновления встроенного RSA key ring Telegram — при первом релизе.

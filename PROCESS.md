# PROCESS

Процесс разработки `traffic-analyzer` с AI-ролями и двумя человеческими gate-точками.

## 1. Принципы

- Все роли, кроме владельца продукта, исполняются AI-агентами.
- Владелец продукта (ты) даёт идею, утверждает требования и архитектуру на **G1**, принимает результат на **G2**.
- В каждой роли — пара агентов с **разными моделями**: автор и независимый проверяющий.
- Автор пишет артефакт, проверяющий — только review-отчёт; автор сам исправляет замечания.
- Ревью и тестирование автоматически повторяются до **3 кругов**. После 3-го круга Coordinator делает triage: **жёсткие блокеры** → остановка и decision brief; **открытые вопросы** → фиксируются и движение продолжается.
- Coordinator — primary-агент, вызывает subagent'ов **по очереди**, ведёт состояние и gate-точки.
- Артефакты — единственный источник передачи контекста между ролями.

## 2. Роли и модели

| Роль | Модель | Ответственность |
|---|---|---|
| **Coordinator** | `opencode-go/deepseek-v4.1-flash#max` | оркестрация, state, gates, отчёты; не пишет код/спеки/тесты |
| **Analyst A1** | `opencode-go/deepseek-v4-pro#max` | пишет `proposal.md` и `specs/*` |
| **Analyst A2** | `opencode-go/gpt-6-luna#max` | проверяет и валидирует требования |
| **Architect R1** | `opencode-go/qwen4-max#high` | пишет `architecture.md` и `design.md` |
| **Architect R2** | `opencode-go/deepseek-v4-pro#high` | проверяет и валидирует архитектуру/дизайн |
| **Developer D1** | `opencode-go/deepseek-v4-pro#max` | простые задачи (сложность 1–2), ревью D2 |
| **Developer D2** | `opencode-go/kimi-k3.1-pro#max` | сложные задачи (3–5), ревью D1 |
| **Tester T1** | `opencode-go/deepseek-v4.1-flash#max` | тест-планы, круг тестирования 1 |
| **Tester T2** | `opencode-go/grok-4.7#xhigh` | валидация тест-планов, adversarial-круг 2 |
| **Владелец** | — | идея, G1, G2 |

Пары:
- Analyst: DeepSeek V4 Pro ↔ GPT-6 Luna
- Architect: Qwen4 Max ↔ DeepSeek V4 Pro
- Developer: DeepSeek V4 Pro ↔ Kimi K3.1 Pro
- Tester: DeepSeek V4.1 Flash ↔ Grok 4.7

Правила моделей:
- автор и проверяющий в паре — разные модели;
- варианты: `#max` для критических артефактов, `#high` для обычных, `#low/#medium` для простых задач;
- Coordinator: `deepseek-v4.1-flash#max`; при сбоях оркестрации fallback — `deepseek-v4-pro#max`;
- для сложности 4–5 к ревью D2 подключается Architect R2;
- пайплайн последовательный, без параллельных пар;
- при лимитах Go — пауза и продолжение после сброса; free-модели только как fallback.

## 3. State machine

Состояние хранится в `process/state.json` (не коммитится) и описывается `process/state.schema.json`.

```
intake
  → analyst_draft → analyst_review (до 3 кругов) → triage
  → architect_draft → architect_review (до 3 кругов) → triage
  → g1_pending → g1_approved
  → dev_assign → dev_draft → dev_review (до 3 кругов) → triage
  → test_plan_draft → test_plan_review (до 3 кругов) → triage
  → test_round_1 → test_round_2 (до 3 кругов) → triage
  → g2_pending → g2_approved
  → released
```

`triage` — решение Coordinator после 3-го круга:
- есть **жёсткие блокеры** → `escalated`, `decision-brief.md`, остановка;
- только **открытые вопросы** → они попадают в `open-questions.md` и `state.open_questions`, процесс идёт дальше.

`escalated` возможен и при непреодолимом конфликте, не только по лимиту кругов.

Инварианты:
- `review_round` и `test_round` — от 0 до 3;
- при `> 3` новый круг не начинается: только triage;
- открытые вопросы не блокируют переход, если нет жёстких блокеров;
- `G1` и `G2` меняет только владелец;
- Coordinator не редактирует артефакты ролей.

## 4. Фазы

### 4.1 Intake

Coordinator:
1. создаёт/выбирает OpenSpec change;
2. заполняет `process/state.json` по `state.example.json`;
3. фиксирует идею в `process/runs/<change>/idea.md`;
4. запускает Analyst A1.

### 4.2 Analyst pair

A1:
- читает идею, ограничения, существующие specs;
- пишет `proposal.md` и `specs/<capability>/spec.md`;
- формулирует acceptance criteria, non-goals, открытые вопросы;
- не пишет архитектуру и код.

A2:
- проверяет полноту, тестируемость, противоречия, трассировку к идее;
- пишет `review-rN.md`, разделяя findings на `blocker` и `open question`;
- не редактирует артефакты.

Цикл:
1. A1 → draft;
2. A2 → `review-r1.md`;
3. A1 → `fixes-r1.md`;
4. A2 → `review-r2.md`;
5. если замечания остались — продолжаем до 3 кругов;
6. после 3-го — triage: blockers → `escalated`; open questions → `open-questions.md` и дальше.

### 4.3 Architect pair

R1:
- читает specs;
- пишет `architecture.md` и `design.md`;
- описывает компоненты, потоки данных, деплой, безопасность, отказоустойчивость, НФТ, ADR;
- не пишет код.

R2:
- проверяет покрытие specs, осуществимость, риски, переусложнение, консистентность;
- пишет `review-rN.md`;
- не редактирует артефакты.

Цикл — как у Analyst, до 3 кругов.

### 4.4 G1 — требования и архитектура

Coordinator собирает `g1-package.md`:
- краткое резюме идеи;
- ссылки на `proposal.md`, `specs/*`, `architecture.md`, `design.md`, `tasks.md`;
- жёсткие блокеры (должно быть пусто);
- открытые вопросы из `open-questions.md` и риски;
- что именно утверждается.

Владелец:
- `approve G1` — требования и архитектура приняты;
- `reject G1` с комментариями — Coordinator возвращает в нужную пару.

До G1 код не пишется.

### 4.5 Developer pair

Coordinator оценивает сложность задачи:

| Балл | Признаки | Автор |
|---|---|---|
| 1 | docs, конфиг, мелкий фикс | D1 |
| 2 | один модуль, без новых зависимостей | D1 |
| 3 | несколько модулей или новая зависимость | D2 |
| 4 | crypto/security/миграции/данные | D2 |
| 5 | протокол, Android, cross-platform | D2 |

Автор:
- реализует код и unit-тесты по `design.md` и `tasks.md`;
- не меняет specs;
- запускает `go test`, `go vet`, линтер;
- коммитит в ветку задачи и открывает PR.

Проверяющий:
- проверяет соответствие design, тесты, ошибки, безопасность, стиль, отсутствие секретов;
- пишет `review-rN.md`;
- не редактирует код автора.

Цикл — до 3 кругов, затем triage: blockers → `escalated`; open questions → `open-questions.md`. Для сложности 5 к ревью подключается Architect R2.

### 4.6 Test plan pair

T1:
- пишет `test-plan.md`;
- строит матрицу `requirement → test case → тип → ожидаемый результат`;
- включает positive, negative, edge, security, regression;
- обеспечивает полное покрытие функционала.

T2:
- валидирует план: пробелы, двусмысленность, негативные/граничные кейсы, воспроизводимость;
- пишет `plan-review-rN.md`;
- не редактирует план.

Цикл — до 3 кругов, затем triage: blockers → `escalated`; open questions → `open-questions.md`.

### 4.7 Testing rounds

Круг 1:
- T1 исполняет утверждённый план;
- пишет `test-report-r1.md` с логами/скриншотами/выводом;
- T2 проверяет доказательства и ищет ложноположительные результаты.

Круг 2:
- T2 делает независимый/adversarial прогон;
- T1 проверяет;
- оба подписывают итог.

Если есть дефекты:
1. Developer-пара исправляет;
2. regression;
3. новый круг тестирования.

Максимум 3 круга. После 3-го — triage: жёсткие блокеры → `escalated`; открытые вопросы и некритичные дефекты → `open-questions.md` и G2.

### 4.8 G2 — приёмка

Coordinator собирает `g2-package.md`:
- сводка тестов и покрытия;
- жёсткие блокеры (должно быть пусто), открытые вопросы и риски;
- артефакты сборки (бинарники, APK);
- ссылки на отчёты T1/T2;
- чеклист релиза.

Владелец:
- `approve G2` — приёмка и релиз;
- `reject G2` с комментариями — возврат в Developer/Tester.

### 4.9 Release

Coordinator:
- создаёт тег/релиз;
- запускает `release.yml`;
- обновляет `process/state.json` → `released`;
- архивирует OpenSpec change.

## 5. Правила кругов

### Что такое жёсткий блокер

Жёсткий блокер — то, что делает продолжение или релиз небезопасным:

- уязвимость или утечка секретов;
- потеря или порча данных;
- падающая сборка или критический тест;
- противоречие в must-have требованиях;
- архитектура, которая не может выполнить обязательное требование;
- отсутствие критичного доступа/секрета для проверки.

### Что такое открытый вопрос

Открытый вопрос — важное, но не блокирующее:

- неоднозначность вне текущего scope;
- улучшение UX/производительности;
- стиль/рефакторинг;
- edge case, который можно обработать позже;
- вопрос к владельцу, не мешающий текущей фазе.

### Ревью и тестирование

- Нормальный цикл — 2 круга.
- Максимум — 3 круга.
- После 3-го — **triage**:
  - есть жёсткие блокеры → `escalated`, `decision-brief.md`, остановка;
  - только открытые вопросы → `open-questions.md`, `state.open_questions`, движение дальше.
- Каждый круг: `review-rN.md` / `test-report-rN.md` + `fixes-rN.md` + обновление state.
- Открытые вопросы не удаляются: они ждут решения на G1/G2 или в следующей фазе.
- Никаких «ещё один кружок» без записи в state. Cap 3 — защита от бесконечного цикла.

## 6. Артефакты

```
openspec/changes/<change>/        # proposal, specs, architecture, design, tasks
process/
  state.json                      # runtime, не коммитится
  state.example.json
  state.schema.json
  roles/                          # промпты ролей
  templates/                      # шаблоны отчётов
  scripts/validate_state.py
  runs/<change>/                  # runtime-артефакты, не коммитятся
    idea.md
    analyst/  draft.md, review-r1.md, fixes-r1.md, review-r2.md
    architect/ draft.md, review-r1.md, fixes-r1.md, review-r2.md
    g1-package.md
    dev/      assignment.md, review-r1.md, fixes-r1.md, review-r2.md
    tests/    test-plan.md, plan-review-r1.md, plan-review-r2.md,
              test-report-r1.md, test-report-r2.md, coverage.md
    open-questions.md               # вопросы, которые ждут, не блокируют
    g2-package.md
    decision-brief.md               # только для жёстких блокеров
```

## 7. Git и CI

Репозиторий: `git@github.com:afeofanov/traffic-analyzer.git`

- `main` защищён: PR обязателен, status checks обязательны, direct push запрещён.
- Ветки: `change/<change-id>`, `task/<change-id>/<task-id>`.
- Developer работает в worktree, коммитит и открывает PR.
- Reviewer оставляет review в PR, author пушит фиксы.
- Tester прикладывает отчёты к PR.
- Coordinator читает `gh pr checks` и артефакты CI.

CI:
- `ci.yml` — OpenSpec, lint, test, build, security, integration, Android (по условию).
- `integration.yml` — nightly/ручной прогон интеграции и реальных прокси.
- `release.yml` — сборка и GitHub Release по тегу.
- `deploy-center.yml` — ручной деплой центра через environment `production`.

Подробности — в `.github/workflows/*.yml`.

## 8. Безопасность

- Секреты не попадают в артефакты, промпты и логи.
- `.gitignore` исключает ключи, сертификаты, `.env`, `targets.json`, БД и логи.
- CI не получает секреты на PR из fork.
- Deploy — только через environment `production` с approve.
- Агенты работают в изолированных worktree; код проходит review до merge.
- Coordinator не может обходить G1/G2 и cap 3.

## 9. Definition of Done

- Все артефакты OpenSpec валидны (`openspec validate --all --strict`).
- Ревью завершено: жёстких блокеров нет; открытые вопросы зафиксированы в `open-questions.md`.
- Тест-план покрывает все требования.
- Тестирование завершено: жёстких блокеров нет; открытые вопросы/некритичные дефекты зафиксированы.
- CI зелёный.
- G2 approved владельцем.
- Изменение заархивировано.

## 10. Запуск и возобновление

1. Скопировать `process/state.example.json` в `process/state.json` и заполнить `change`.
2. Открыть OpenCode в корне репозитория.
3. Запустить Coordinator с промптом из `process/roles/coordinator.md`.
4. Coordinator читает state и продолжает с текущей фазы.
5. Владелец отвечает `approve G1` / `reject G1` / `approve G2` / `reject G2`.
6. После каждого шага Coordinator запускает `python3 process/scripts/validate_state.py process/state.json`.

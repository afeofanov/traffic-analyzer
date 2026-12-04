# process

Рабочий каталог AI-процесса. Основное описание — `../PROCESS.md`.

## Быстрый старт

```bash
cp process/state.example.json process/state.json
python3 process/scripts/validate_state.py process/state.json
```

Затем открой OpenCode в корне репозитория и запусти Coordinator с промптом из `process/roles/coordinator.md`.

## Что коммитится

- `roles/` — промпты ролей;
- `templates/` — шаблоны отчётов;
- `scripts/validate_state.py`;
- `state.schema.json`;
- `state.example.json`.

## Что не коммитится

- `state.json` — runtime-состояние;
- `runs/` — рабочие артефакты конкретного change.

Они исключены в `.gitignore`.

## Команды владельца

- `approve G1` — утвердить требования и архитектуру.
- `reject G1: <причина>` — вернуть на доработку.
- `approve G2` — принять результат и разрешить релиз.
- `reject G2: <причина>` — вернуть в разработку/тестирование.

## Проверка состояния

```bash
python3 process/scripts/validate_state.py process/state.json
```

Проверяет обязательные поля, допустимые фазы, лимиты кругов (0–3), статусы gate-точек, `blockers`/`open_questions` и историю.

## Открытые вопросы

После 3-го круга Coordinator делает triage:

- жёсткие блокеры → `escalated` + `decision-brief.md`;
- открытые вопросы → `process/runs/<change>/open-questions.md` и `state.open_questions`; движение продолжается.

# G2 Package — приёмка

- **Change:** `<change>`
- **Release candidate:** `<tag|commit>`

## Test summary

- Test plan: ...
- Round 1: ...
- Round 2: ...
- Coverage: ...

## Blockers

- должно быть пусто; иначе G2 не выносится.

## Open questions / known issues

| ID | Severity | Classification | Описание | Решение |
|---|---|---|---|---|
| ... | ... | question | ... | ... |

## Artifacts

- `bin/...`
- `dist/...`
- APK/checksums/SBOM:

## Release checklist

- [ ] CI зелёный
- [ ] `openspec validate --all --strict`
- [ ] T1 и T2 подписали отчёты
- [ ] Нет жёстких блокеров; открытые вопросы зафиксированы в `open-questions.md`
- [ ] Секреты не попали в артефакты
- [ ] Документация обновлена

## Decision

- [ ] `approve G2` — принять и разрешить релиз
- [ ] `reject G2` — вернуть с комментариями

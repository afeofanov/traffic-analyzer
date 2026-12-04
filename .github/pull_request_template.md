## Change / task

- Change: `openspec/changes/<change>/`
- Task: `<task-id>`
- Phase: `<dev|test|docs|ci>`

## Что сделано

- ...

## Артефакты

- Specs:
- Architecture/design:
- Test plan/report:

## Проверки

- [ ] `openspec validate --all --strict`
- [ ] `go vet ./...`
- [ ] `go test ./...`
- [ ] `golangci-lint run`
- [ ] сборка Linux/Windows (если применимо)
- [ ] Android (если применимо)

## Ревью

- Round: `<N>/3`
- Review report: `process/runs/<change>/dev/review-r<N>.md`
- Blocking findings закрыты: да/нет

## Безопасность

- [ ] нет секретов, ключей и токенов
- [ ] нет `.env`, `targets.json`, БД и логов
- [ ] секреты не попадают в логи

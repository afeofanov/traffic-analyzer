# GitHub setup

Репозиторий: `git@github.com:afeofanov/traffic-analyzer.git`

## Авторизация

```bash
gh auth login --hostname github.com --git-protocol ssh --web
```

Проверка:

```bash
gh auth status
ssh -T git@github.com
```

## Branch protection `main`

Включено:

- PR обязателен (0 обязательных approvals — AI-ревью и G1/G2 в процессе);
- обязательный status check: `openspec validate`;
- strict: ветка должна быть up to date с `main`;
- linear history;
- force push запрещён;
- удаление ветки запрещено;
- правила применяются и к администраторам;
- требуется resolution conversations.

После появления `go.mod` добавить в required checks:

- `lint`
- `test`
- `security`
- `integration`
- сборки `build ...` для нужных платформ.

## Environment `production`

Создан с required reviewer — владелец (`afeofanov`).

Deploy workflow использует:

- `/opt/traffic-analyzer-center/traffic-analyzer-center`;
- systemd-сервис `traffic-analyzer-center`;
- health URL.

## Secrets

Значения задаёт владелец, в чат и репозиторий они не попадают.

```bash
gh secret set CENTER_HOST --env production
gh secret set CENTER_USER --env production
gh secret set CENTER_SSH_KEY --env production < /path/to/deploy_key
gh secret set CENTER_HEALTH_URL --env production
```

Опционально для ручного real-proxy E2E:

```bash
gh secret set E2E_PROXY_ADDRESS
gh secret set E2E_PROXY_SECRET
```

Проверка:

```bash
gh secret list --env production
gh secret list
```

## Workflows

| Workflow | Триггер | Назначение |
|---|---|---|
| `ci.yml` | PR/push в `main`, manual | OpenSpec, lint, test, build, security, integration, Android |
| `integration.yml` | push в `main`, nightly, manual | интеграционные тесты и real-proxy E2E |
| `release.yml` | тег `v*` | сборка и GitHub Release |
| `deploy-center.yml` | manual + environment `production` | деплой центра |

До появления `go.mod` Go-jobs пропускаются через job `detect`. Это ожидаемо.

## Проверка

```bash
gh run list --limit 10
gh run watch <run-id> --exit-status
```

## Troubleshooting

- «This run likely failed because of a workflow file issue» — проверить workflow локально:

```bash
# actionlint
/tmp/opencode/actionlint -no-color -oneline .github/workflows/*.yml
```

- `hashFiles` нельзя использовать в job-level `if`; для этого есть job `detect`.
- Секреты не должны попадать в PR из fork: workflows используют `pull_request`, не `pull_request_target`.

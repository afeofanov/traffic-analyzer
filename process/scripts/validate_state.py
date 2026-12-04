#!/usr/bin/env python3
"""Валидатор process/state.json.

Проверяет обязательные поля, фазы, лимиты кругов и gate-статусы.
Только стандартная библиотека Python 3.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

PHASES = {
    "intake",
    "analyst_draft",
    "analyst_review",
    "architect_draft",
    "architect_review",
    "g1_pending",
    "g1_approved",
    "dev_assign",
    "dev_draft",
    "dev_review",
    "test_plan_draft",
    "test_plan_review",
    "test_round_1",
    "test_round_2",
    "g2_pending",
    "g2_approved",
    "released",
    "escalated",
}

REQUIRED = {
    "change",
    "phase",
    "review_round",
    "test_round",
    "max_rounds",
    "author",
    "reviewer",
    "gates",
    "artifacts",
    "blockers",
    "open_questions",
    "history",
    "escalated",
    "updated_at",
}

GATE_STATUSES = {"pending", "approved", "rejected"}


def fail(errors: list[str], message: str) -> None:
    errors.append(message)


def main(argv: list[str]) -> int:
    path = Path(argv[1]) if len(argv) > 1 else Path("process/state.json")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        print(f"ERROR: файл не найден: {path}", file=sys.stderr)
        return 2
    except json.JSONDecodeError as exc:
        print(f"ERROR: некорректный JSON в {path}: {exc}", file=sys.stderr)
        return 2

    errors: list[str] = []

    if not isinstance(data, dict):
        print("ERROR: state должен быть JSON-объектом", file=sys.stderr)
        return 2

    missing = sorted(REQUIRED - data.keys())
    if missing:
        fail(errors, f"отсутствуют поля: {', '.join(missing)}")

    phase = data.get("phase")
    if phase not in PHASES:
        fail(errors, f"недопустимая фаза: {phase!r}")

    max_rounds = data.get("max_rounds")
    if max_rounds != 3:
        fail(errors, f"max_rounds должен быть 3, получено {max_rounds!r}")

    for key in ("review_round", "test_round"):
        value = data.get(key)
        if not isinstance(value, int) or isinstance(value, bool):
            fail(errors, f"{key} должен быть целым числом, получено {value!r}")
        elif value < 0 or value > 3:
            fail(errors, f"{key} должен быть в диапазоне 0..3, получено {value}")

    gates = data.get("gates")
    if not isinstance(gates, dict):
        fail(errors, "gates должен быть объектом")
    else:
        for gate in ("G1", "G2"):
            status = gates.get(gate)
            if status not in GATE_STATUSES:
                fail(errors, f"gates.{gate} должен быть одним из {sorted(GATE_STATUSES)}, получено {status!r}")

    finding_statuses = {"open", "deferred", "resolved", "accepted"}
    for key in ("blockers", "open_questions"):
        items = data.get(key)
        if not isinstance(items, list):
            fail(errors, f"{key} должен быть массивом")
            continue
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                fail(errors, f"{key}[{index}] должен быть объектом")
                continue
            for field in ("id", "text", "source", "status", "created_at"):
                if field not in item:
                    fail(errors, f"{key}[{index}] отсутствует поле {field}")
            status = item.get("status")
            if status not in finding_statuses:
                fail(errors, f"{key}[{index}].status недопустим: {status!r}")

    history = data.get("history")
    if not isinstance(history, list):
        fail(errors, "history должен быть массивом")

    escalated = data.get("escalated")
    if not isinstance(escalated, bool):
        fail(errors, "escalated должен быть boolean")
    elif escalated and phase != "escalated":
        fail(errors, "escalated=true допускается только при phase='escalated'")
    elif not escalated and phase == "escalated":
        fail(errors, "phase='escalated' требует escalated=true")

    if errors:
        print(f"FAIL: {path}", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1

    print(f"OK: {path}")
    print(f"  change: {data['change']}")
    print(f"  phase: {data['phase']}")
    print(f"  review_round: {data['review_round']}/3")
    print(f"  test_round: {data['test_round']}/3")
    print(f"  G1: {data['gates']['G1']}  G2: {data['gates']['G2']}")
    print(f"  blockers: {len(data.get('blockers', []))}  open_questions: {len(data.get('open_questions', []))}")
    print(f"  escalated: {data['escalated']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

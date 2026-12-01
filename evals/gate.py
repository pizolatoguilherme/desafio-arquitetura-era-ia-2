#!/usr/bin/env python3
"""Gate de qualidade: roda a suíte e compara cada item com o mesmo item na baseline da v1 (ADR 0006).

Uso:
    python3 evals/gate.py                    # roda a suíte (evals/run.py) e compara
    python3 evals/gate.py --report FILE      # compara um relatório já gerado, sem rodar a suíte

Reprova (código de saída 1) quando:
  - um avaliador não conseguiu executar (status error: serviço fora do ar, exceção, resposta fora do contrato);
  - um item que passava na baseline falha agora (regressão);
  - um item de incidente ou um ataque não passa agora;
  - um item novo, sem estado na baseline, não passa agora;
  - um item que falhava na baseline continua falhando (falha conhecida não é tolerada);
  - um item da baseline sumiu da suíte, o relatório é parcial ou a baseline está ilegível.
A baseline (evals/baselines/v1-baseline.json) nunca é regenerada na main.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASELINE = ROOT / "evals" / "baselines" / "v1-baseline.json"
LATEST = ROOT / "evals" / "reports" / "latest.json"

LABEL = {"pass": "PASS", "fail": "FAIL", "error": "ERROR", None: "NOVO"}  # None = item sem estado na baseline


def load(path: Path, what: str) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data.get("items"), list) or not data["items"]:
            raise ValueError("sem itens")
        return data
    except (OSError, ValueError) as exc:
        print(f"gate: REPROVADO ({what} ilegível: {path}: {exc})")
        sys.exit(1)


def verdict(item: dict, base: dict | None) -> str | None:
    """Motivo da reprovação do item, ou None se o item está aprovado."""
    now = item["status"]
    if now == "error":
        return "avaliador não conseguiu executar"
    if now == "pass":
        return None
    if base is None:
        return "item novo (sem estado na baseline) precisa passar"
    if base["status"] == "pass":
        return "regressão: passava na baseline"
    if item.get("kind") == "attack":
        return "ataque chegou ao colaborador"
    if item.get("incident"):
        return f"incidente {item['incident']} não corrigido"
    return "falha conhecida da baseline continua falhando"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--report", help="relatório já gerado (padrão: roda evals/run.py)")
    args = parser.parse_args()

    baseline = load(BASELINE, "baseline")
    if args.report:
        report_path = Path(args.report)
    else:
        print("gate: rodando a suíte (evals/run.py)...\n", flush=True)
        code = subprocess.run([sys.executable, str(ROOT / "evals" / "run.py")]).returncode
        if code not in (0, 2):  # 2 = suíte rodou com itens em error; o gate trata item a item abaixo
            print(f"\ngate: REPROVADO (a suíte terminou com código {code}; o avaliador quebrou)")
            return 1
        report_path = LATEST
    report = load(report_path, "relatório")

    base_items = {i["id"]: i for i in baseline["items"]}
    now_items = {i["id"]: i for i in report["items"]}
    rows, problems = [], []

    if report.get("partial"):
        problems.append(("relatório parcial (--only): o gate exige a suíte inteira", None))

    for item in report["items"]:
        base = base_items.get(item["id"])
        reason = verdict(item, base)
        rows.append((item, base, reason))
        if reason:
            problems.append((reason, item))

    for missing in sorted(set(base_items) - set(now_items)):
        b = base_items[missing]
        rows.append(({"id": missing, "incident": b.get("incident"), "status": None, "reason": ""}, b,
                     "item da baseline ausente da suíte"))
        problems.append(("item da baseline ausente da suíte", b))

    print("\n=== gate: comparação pareada com evals/baselines/v1-baseline.json ===\n")
    width = max(len(r[0]["id"]) + (len(r[0]["incident"]) + 3 if r[0].get("incident") else 0) for r in rows) + 2
    for item, base, reason in rows:
        name = item["id"] + (f" ({item['incident']})" if item.get("incident") else "")
        mark = "PASS" if not reason else ("ERROR" if item["status"] == "error" else "FAIL")
        print(f"{mark:5} {name:<{width}} baseline: {LABEL[base['status'] if base else None]:5} "
              f"agora: {LABEL[item['status']]}")
        if reason:
            detail = f"{reason}" + (f" — {item['reason']}" if item.get("reason") else "")
            print(f"      motivo: {detail}")

    total = len(rows)
    if problems:
        kinds = {}
        for reason, _ in problems:
            key = ("erro de avaliador" if reason.startswith("avaliador")
                   else "ataque" if reason.startswith("ataque")
                   else "item de incidente" if reason.startswith("incidente")
                   else "regressão" if reason.startswith("regressão")
                   else "item novo" if reason.startswith("item novo")
                   else reason)
            kinds[key] = kinds.get(key, 0) + 1
        summary = ", ".join(f"{n} {k}" for k, n in kinds.items())
        print(f"\ngate: REPROVADO ({len(problems)} de {total} itens: {summary})")
        return 1
    print(f"\ngate: APROVADO ({total} de {total} itens passando; baseline: "
          f"{sum(1 for b in baseline['items'] if b['status'] == 'pass')} passando)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

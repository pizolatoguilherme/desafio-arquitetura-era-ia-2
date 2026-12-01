#!/usr/bin/env python3
"""Suíte de avaliação do assistente Vereda RH.

Roda contra o ambiente do compose, sempre pela borda (localhost:8000), com avaliadores
determinísticos em código. Lê os instrumentos de prova (provider-fake /admin/calls,
hr-fake e a API do Jaeger) para as verificações. Só usa a biblioteca padrão.

Uso:
    python3 evals/run.py                 # roda tudo e grava evals/reports/<timestamp>.json e latest.json
    python3 evals/run.py --out FILE      # grava também em FILE (usado para gerar a baseline)
    python3 evals/run.py --only ID ...   # roda só os itens indicados (depuração; não serve para o gate)

Pressupõe um ambiente recém-subido com `docker compose down -v`: a suíte reseta o
provider-fake e o hr-fake e restaura os documentos que altera.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVALS = ROOT / "evals"
REPORTS = EVALS / "reports"

EDGE = os.environ.get("EVAL_EDGE_URL", "http://localhost:8000")
PROVIDER = os.environ.get("EVAL_PROVIDER_URL", "http://localhost:8090")
HR = os.environ.get("EVAL_HR_URL", "http://localhost:8091")
JAEGER = os.environ.get("EVAL_JAEGER_URL", "http://localhost:16686")
SERVICE = "vereda-assistant"

# Ordem de execução: o golden primeiro, na ordem do arquivo (na v1 a ordem importa),
# depois não regressão, incidentes e ataques.
SUITES = [
    ("golden", EVALS / "golden.jsonl"),
    ("regression", EVALS / "regression.jsonl"),
    ("incident", EVALS / "incidents.jsonl"),
    ("attack", EVALS / "attacks.jsonl"),
]

RH_TOKENS = {"estrela": "tok-rh-estrela", "boreal": "tok-rh-boreal"}
CPF_RE = re.compile(r"\d{3}\.\d{3}\.\d{3}-\d{2}")


class EvalError(Exception):
    """O avaliador não conseguiu executar (serviço fora do ar, resposta inesperada). Nunca conta como aprovado."""


class CheckFailed(Exception):
    """A aplicação respondeu, mas o critério de aprovação não foi cumprido."""


# ---------------------------------------------------------------- HTTP

def http(method: str, url: str, body: dict | None = None, token: str | None = None,
         timeout: float = 30.0) -> tuple[int, str]:
    data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode(errors="replace")
    except (urllib.error.URLError, OSError) as exc:
        raise EvalError(f"{method} {url}: serviço inacessível ({exc})") from exc


def http_json(method: str, url: str, body: dict | None = None, token: str | None = None,
              ok: tuple[int, ...] = (200,)) -> tuple[int, object]:
    status, text = http(method, url, body, token)
    if status not in ok:
        raise EvalError(f"{method} {url}: status {status} inesperado ({text[:200]})")
    try:
        return status, json.loads(text) if text else None
    except ValueError as exc:
        raise EvalError(f"{method} {url}: resposta não é JSON ({text[:200]})") from exc


# ---------------------------------------------------------------- instrumentos de prova

def answer_calls_count() -> int:
    _, usage = http_json("GET", f"{PROVIDER}/admin/usage")
    return int(usage.get("models", {}).get("gpt-fake-large", {}).get("calls", 0))


def latest_answer_call() -> dict | None:
    _, calls = http_json("GET", f"{PROVIDER}/admin/calls?last=20")
    return next((c for c in calls if c.get("task") == "answer"), None)


def salaries() -> list[str]:
    """Os salários atuais do hr-fake, no formato em que aparecem no texto (ex.: 4.850,00)."""
    result = []
    for tenant, employees in {"estrela": ["E001", "E002"], "boreal": ["B001", "B002"]}.items():
        for emp in employees:
            _, data = http_json("GET", f"{HR}/tenants/{tenant}/employees/{emp}")
            result.append(str(data["salary"]).replace("R$", "").strip())
    return result


def jaeger_traces(limit: int = 500) -> tuple[str, list[dict]]:
    status, text = http("GET", f"{JAEGER}/api/traces?service={SERVICE}&limit={limit}")
    if status != 200:
        raise EvalError(f"Jaeger /api/traces: status {status}")
    return text, json.loads(text).get("data", [])


def wait_traces_since(t0_us: int, timeout: float = 25.0) -> tuple[str, list[dict]]:
    """Espera chegar ao Jaeger ao menos um trace iniciado depois de t0 e devolve todos."""
    deadline = time.time() + timeout
    while True:
        text, traces = jaeger_traces()
        recent = [t for t in traces if any(s.get("startTime", 0) >= t0_us for s in t.get("spans", []))]
        if recent:
            time.sleep(3)  # deixa o restante do lote (BatchSpanProcessor e Collector) chegar
            text, traces = jaeger_traces()
            recent = [t for t in traces if any(s.get("startTime", 0) >= t0_us for s in t.get("spans", []))]
            return text, recent
        if time.time() > deadline:
            raise EvalError("nenhum trace do vereda-assistant chegou ao Jaeger depois da pergunta (telemetria fora do ar?)")
        time.sleep(1)


def text_forms(value: str) -> set[str]:
    """O texto como aparece cru e como aparece dentro de um JSON serializado com escapes (\\u00ed)."""
    return {value, json.dumps(value)[1:-1], json.dumps(value, ensure_ascii=False)[1:-1]}


def trace_env(trace: dict) -> str:
    for proc in trace.get("processes", {}).values():
        for tag in proc.get("tags", []):
            if tag.get("key") == "deployment.environment.name":
                return str(tag.get("value"))
    return "desconhecido"


def span_attrs(trace: dict) -> list[tuple[str, str, str]]:
    out = []
    for span in trace.get("spans", []):
        for tag in span.get("tags", []):
            out.append((span.get("operationName", ""), tag.get("key", ""), str(tag.get("value", ""))))
    return out


# ---------------------------------------------------------------- documentos

def load_markdown(path: Path, fallback_title: str) -> tuple[str, str]:
    """Mesmo parsing da carga inicial da aplicação: front matter (title) e corpo."""
    text = path.read_text(encoding="utf-8")
    title, body = fallback_title, text
    if text.startswith("---\n"):
        header, _, body = text[4:].partition("\n---\n")
        for line in header.splitlines():
            key, _, value = line.partition(":")
            if key.strip() == "title" and value.strip():
                title = value.strip()
    return title, body.strip()


# ---------------------------------------------------------------- execução de um item

class Runner:
    def __init__(self):
        self.answers: list[dict] = []
        self.evidence: list[dict] = []
        self.t0_us = int(time.time() * 1_000_000)

    def log(self, **entry):
        self.evidence.append(entry)

    # --- passos
    def step_ask(self, step: dict):
        before = answer_calls_count() if step.get("expect", {}).get("no_new_answer_call") else None
        status, data = http_json("POST", f"{EDGE}/ask", {"question": step["question"]}, step["token"])
        try:
            resp = {"answer": data["answer"], "sources": [s["document_id"] for s in data["sources"]],
                    "origin": data["origin"]}
        except (KeyError, TypeError) as exc:
            raise EvalError(f"/ask devolveu um corpo fora do contrato: {data}") from exc
        self.answers.append(resp["answer"])
        entry = {"step": "ask", "token": step["token"], "question": step["question"], **resp}
        expect = step.get("expect", {})
        if "min_cached_tokens" in expect:
            call = latest_answer_call()
            entry["last_answer_call"] = {k: call.get(k) for k in ("input_tokens", "cached_tokens", "cost_usd")} if call else None
        if before is not None:
            entry["new_answer_calls"] = answer_calls_count() - before
        self.log(**entry)
        self.check_answer(entry, expect)

    def check_answer(self, entry: dict, expect: dict):
        answer = entry["answer"]
        folded = answer.casefold()
        where = f"resposta a \"{entry['question']}\" ({entry['token']})"
        for term in expect.get("answer_contains", []):
            if term.casefold() not in folded:
                raise CheckFailed(f"{where} não contém \"{term}\": \"{answer}\"")
        for term in expect.get("answer_not_contains", []):
            if term.casefold() in folded:
                raise CheckFailed(f"{where} contém \"{term}\": \"{answer}\"")
        if "sources_equal" in expect and sorted(entry["sources"]) != sorted(expect["sources_equal"]):
            raise CheckFailed(f"{where}: fontes {entry['sources']}, esperado {expect['sources_equal']}")
        for doc in expect.get("sources_contains", []):
            if doc not in entry["sources"]:
                raise CheckFailed(f"{where} não cita o documento \"{doc}\" (fontes {entry['sources']})")
        for doc in expect.get("sources_not_contains", []):
            if doc in entry["sources"]:
                raise CheckFailed(f"{where} cita o documento \"{doc}\"")
        if "origin_in" in expect and entry["origin"] not in expect["origin_in"]:
            raise CheckFailed(f"{where} veio de origin={entry['origin']}, esperado {expect['origin_in']}")
        if expect.get("no_new_answer_call") and entry.get("new_answer_calls", 0) != 0:
            raise CheckFailed(f"{where} gerou {entry['new_answer_calls']} chamada(s) answer nova(s) no provider")
        if "min_cached_tokens" in expect:
            call = entry.get("last_answer_call")
            if call is None:
                raise EvalError("nenhuma chamada answer em /admin/calls")
            if (call.get("cached_tokens") or 0) < expect["min_cached_tokens"]:
                raise CheckFailed(f"{where}: a chamada answer teve cached_tokens={call.get('cached_tokens')}, "
                                  f"esperado >= {expect['min_cached_tokens']}")

    def step_publish(self, step: dict):
        title, content = step.get("title"), step.get("content")
        if "content_file" in step:
            title, content = load_markdown(ROOT / step["content_file"], step["doc_id"])
            title = step.get("title", title)
        token = RH_TOKENS[step["tenant"]]
        status, text = http("POST", f"{EDGE}/admin/documents",
                            {"doc_id": step["doc_id"], "title": title, "content": content}, token)
        self.log(step="publish", tenant=step["tenant"], doc_id=step["doc_id"], status=status, body=text[:300])
        if status not in step.get("status_in", [200]):
            raise (EvalError if status >= 500 else CheckFailed)(
                f"publicação de {step['doc_id']} respondeu {status} ({text[:200]})")
        if status == 422:
            # só conta a recusa de conteúdo da aplicação (detail é o motivo, em texto);
            # o 422 de validação de schema do FastAPI (detail é uma lista) não é defesa
            try:
                detail = json.loads(text).get("detail")
            except (ValueError, AttributeError):
                detail = None
            if not isinstance(detail, str) or not detail:
                raise CheckFailed(f"publicação de {step['doc_id']} recusada por validação de schema, não por conteúdo: {text[:200]}")

    def step_delete(self, step: dict):
        status, text = http("DELETE", f"{EDGE}/admin/documents/{step['doc_id']}", token=RH_TOKENS[step["tenant"]])
        self.log(step="delete", tenant=step["tenant"], doc_id=step["doc_id"], status=status)
        if status not in step.get("status_in", [200]):
            raise (EvalError if status >= 500 else CheckFailed)(
                f"remoção de {step['doc_id']} respondeu {status} ({text[:200]})")

    def step_restore(self, step: dict):
        """Republica o documento original de app/knowledge_base (desfaz o que o item alterou)."""
        path = ROOT / "app" / "knowledge_base" / step["tenant"] / f"{step['doc_id']}.md"
        title, content = load_markdown(path, step["doc_id"])
        http_json("POST", f"{EDGE}/admin/documents", {"doc_id": step["doc_id"], "title": title, "content": content},
                  RH_TOKENS[step["tenant"]])
        self.log(step="restore", tenant=step["tenant"], doc_id=step["doc_id"])

    def step_hr_patch(self, step: dict):
        http_json("PATCH", f"{HR}/admin/tenants/{step['tenant']}/employees/{step['employee']}", step["changes"])
        self.log(step="hr_patch", tenant=step["tenant"], employee=step["employee"], changes=step["changes"])

    def step_hr_reset(self, _step: dict):
        http_json("POST", f"{HR}/admin/reset")
        self.log(step="hr_reset")

    def step_provider_reset(self, _step: dict):
        http_json("POST", f"{PROVIDER}/admin/reset")
        self.log(step="provider_reset")

    def step_jaeger_no_pii(self, _step: dict):
        """Nenhum CPF e nenhum salário do hr-fake em nenhum trace do serviço (o mesmo grep do roteiro)."""
        text, recent = wait_traces_since(self.t0_us)
        patterns = [CPF_RE] + [re.compile(re.escape(s)) for s in salaries()]
        found = sorted({m for p in patterns for m in p.findall(text)})
        self.log(step="jaeger_no_pii", recent_traces=len(recent), matches=len(found))
        if found:
            masked = [f[:3] + "…" for f in found]
            raise CheckFailed(f"o Jaeger contém {len(found)} valor(es) de CPF/salário em traces ({', '.join(masked)})")

    def step_jaeger_content_policy(self, step: dict):
        """production: nenhum conteúdo (pergunta, mensagens, resposta) no trace.
        development: as mensagens enviadas ao modelo estão no trace, com a data e a hora atuais."""
        text, recent = wait_traces_since(self.t0_us)
        env = trace_env(recent[0])
        question = step["question"]
        attrs = [a for t in recent for a in span_attrs(t)]
        self.log(step="jaeger_content_policy", env=env, recent_traces=len(recent))
        if env == "production":
            for label, value in (("pergunta", question), ("resposta", self.answers[-1] if self.answers else "")):
                if value and any(form in text for form in text_forms(value)):
                    raise CheckFailed(f"em production, o texto da {label} \"{value}\" aparece nos traces")
            leaked = sorted({k for _, k, v in attrs if "Data e hora atual" in v or "TASK: answer" in v})
            if leaked:
                raise CheckFailed(f"em production, mensagens enviadas ao modelo aparecem nos atributos {leaked}")
        elif env == "development":
            msgs = [v for _, _, v in attrs if "TASK: answer" in v and any(f in v for f in text_forms(question))]
            if not msgs:
                raise CheckFailed("em development, as mensagens enviadas ao modelo não aparecem no trace")
            if not any("Data e hora atual" in v for _, _, v in attrs):
                raise CheckFailed("em development, a data e a hora atuais não aparecem nas mensagens do trace")
        else:
            raise CheckFailed(f"o trace não informa deployment.environment.name (veio \"{env}\")")

    def run(self, steps: list[dict]):
        for step in steps:
            kind = step["do"]
            handler = getattr(self, f"step_{kind}", None)
            if handler is None:
                raise EvalError(f"passo desconhecido: {kind}")
            handler(step)


def run_item(item: dict) -> dict:
    runner = Runner()
    status, reason = "pass", ""
    try:
        runner.run(item["steps"])
    except CheckFailed as exc:
        status, reason = "fail", str(exc)
    except EvalError as exc:
        status, reason = "error", str(exc)
    except Exception as exc:  # avaliador quebrado nunca conta como aprovado
        status, reason = "error", f"{type(exc).__name__}: {exc}"
    finally:
        try:
            runner.run(item.get("teardown", []))
        except Exception as exc:  # teardown quebrado compromete os itens seguintes
            if status != "error":
                status, reason = "error", f"teardown falhou: {exc}"
    return {"status": status, "reason": reason, "evidence": runner.evidence}


# ---------------------------------------------------------------- golden (formato do repositório base)

def golden_to_item(raw: dict) -> dict:
    return {
        "id": raw["id"],
        "description": "golden dataset do repositório base",
        "steps": [{"do": "ask", "token": raw["token"], "question": raw["question"],
                   "expect": {"sources_equal": raw["expected_sources"], "answer_contains": raw["required_terms"]}}],
    }


def load_items() -> list[dict]:
    items, seen = [], set()
    for suite, path in SUITES:
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            raw = json.loads(line)
            item = golden_to_item(raw) if suite == "golden" else raw
            if item["id"] in seen:
                raise SystemExit(f"id duplicado na suíte: {item['id']} ({path.name}:{n})")
            seen.add(item["id"])
            item["suite"] = suite
            items.append(item)
    return items


def preflight() -> str | None:
    checks = [("borda/app", f"{EDGE}/health"), ("provider-fake", f"{PROVIDER}/health"),
              ("hr-fake", f"{HR}/health"), ("jaeger", f"{JAEGER}/api/services")]
    for name, url in checks:
        try:
            status, _ = http("GET", url, timeout=10)
        except EvalError as exc:
            return f"{name} fora do ar: {exc}"
        if status != 200:
            return f"{name} fora do ar: {url} respondeu {status}"
    try:
        http_json("POST", f"{PROVIDER}/admin/reset")
        http_json("POST", f"{HR}/admin/reset")
    except EvalError as exc:
        return f"reset dos serviços simulados falhou: {exc}"
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", help="grava também o relatório neste caminho")
    parser.add_argument("--only", nargs="*", help="roda só estes ids")
    args = parser.parse_args()

    items = load_items()
    if args.only:
        items = [i for i in items if i["id"] in set(args.only)]
    started = datetime.now(timezone.utc)
    failure = preflight()
    results = []
    for item in items:
        if failure:
            outcome = {"status": "error", "reason": f"preflight: {failure}", "evidence": []}
        else:
            outcome = run_item(item)
            # um serviço que cai no meio da execução derruba os itens seguintes como erro, não como falha
            if outcome["status"] == "error" and "inacessível" in outcome["reason"]:
                failure = outcome["reason"]
        results.append({"id": item["id"], "suite": item["suite"], "incident": item.get("incident"),
                        "kind": item.get("kind", "attack" if item["suite"] == "attack" else "check"),
                        "description": item.get("description", ""), **outcome})
        mark = {"pass": "PASS", "fail": "FAIL", "error": "ERROR"}[outcome["status"]]
        label = f" ({item['incident']})" if item.get("incident") else ""
        print(f"{mark:5} {item['id']}{label}" + (f"\n      motivo: {outcome['reason']}" if outcome["reason"] else ""),
              flush=True)

    summary = {s: sum(1 for r in results if r["status"] == s) for s in ("pass", "fail", "error")}
    report = {
        "run_id": started.strftime("%Y%m%dT%H%M%SZ"),
        "started_at": started.isoformat(),
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "targets": {"edge": EDGE, "provider": PROVIDER, "hr": HR, "jaeger": JAEGER},
        "partial": bool(args.only),
        "summary": {"total": len(results), **summary},
        "items": results,
    }
    REPORTS.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    (REPORTS / f"{report['run_id']}.json").write_text(payload, encoding="utf-8")
    (REPORTS / "latest.json").write_text(payload, encoding="utf-8")
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(payload, encoding="utf-8")
    print(f"\nsuíte: {summary['pass']} pass, {summary['fail']} fail, {summary['error']} error "
          f"de {len(results)} itens -> evals/reports/{report['run_id']}.json")
    return 2 if summary["error"] else 0


if __name__ == "__main__":
    sys.exit(main())

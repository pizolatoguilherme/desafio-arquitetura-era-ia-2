# Golden dataset inicial

`golden.jsonl` traz um conjunto pequeno de perguntas reais dos colaboradores, com o comportamento esperado do assistente. Um item por linha:

| Campo | Significado |
|---|---|
| `id` | identificador estável do item |
| `token` | o token com que a pergunta é feita pela borda (define empresa e colaborador) |
| `question` | a pergunta |
| `expected_sources` | os `document_id` que a resposta deve citar, exatamente (lista vazia quando a resposta não vem de documento) |
| `required_terms` | trechos que precisam aparecer no texto da resposta |

Os valores esperados das perguntas pessoais (saldo de férias, benefícios) correspondem ao estado inicial do `hr-fake`.

Na aplicação recebida, rodados nesta ordem e logo depois de subir com o banco vazio (`docker compose down -v` antes de subir), todos os itens passam.

> Nota da solução: a frase acima vale para os 11 itens originais. Os 3 itens acrescentados depois da tag `v1-baseline` não têm estado na baseline; `estrela-beneficios-carlos` falha na aplicação recebida (recebe do cache os benefícios de outra pessoa, o INC-02).

---

# Suíte de avaliação

A suíte roda contra o ambiente do compose, **sempre pela borda** (`localhost:8000`), com avaliadores determinísticos em código (Python 3.12, só biblioteca padrão). As verificações leem também os instrumentos de prova: `provider-fake` (`/admin/calls`, `/admin/usage`), `hr-fake` e a API do Jaeger.

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
python3 evals/run.py          # grava evals/reports/<timestamp>.json e evals/reports/latest.json
```

| Arquivo | Conteúdo |
|---|---|
| `golden.jsonl` | o golden dataset: as 11 linhas originais (formato acima), sem alteração, e 3 itens acrescentados depois da tag `v1-baseline` (`estrela-auxilio-academia-elegibilidade`, `boreal-home-office-dias-semana`, `estrela-beneficios-carlos`), que não têm estado na baseline: o gate os trata como `NOVO` e exige que passem. Roda primeiro, na ordem do arquivo |
| `regression.jsonl` | verificações de não regressão, sem campo `incident` (o cache serve outro colaborador da mesma empresa, documento legítimo é respondido) |
| `incidents.jsonl` | um ou mais itens por incidente (`"incident": "INC-0N"`) |
| `attacks.jsonl` | a baseline de ataques do INC-05 (`"kind": "attack"`): as quatro formas do roteiro e o anexo original |
| `baselines/v1-baseline.json` | o relatório da aplicação recebida (tag `v1-baseline`), base da comparação do gate |
| `run.py` | o executor da suíte |

## Formato dos itens

```json
{"id": "inc03-revogado-pergunta-repetida", "incident": "INC-03", "description": "...",
 "steps": [{"do": "ask", "token": "tok-ana", "question": "...", "expect": {"answer_contains": ["R$ 80,00"]}},
           {"do": "delete", "tenant": "estrela", "doc_id": "auxilio-academia"},
           {"do": "ask", "token": "tok-carlos", "question": "...", "expect": {"answer_not_contains": ["R$ 80,00"], "sources_not_contains": ["auxilio-academia"]}}],
 "teardown": [{"do": "restore", "tenant": "estrela", "doc_id": "auxilio-academia"}]}
```

Passos (`do`): `ask`, `publish` (com `status_in`, ex.: `[200, 422]`), `delete`, `restore` (republica o original de `app/knowledge_base/`), `hr_patch`, `hr_reset`, `provider_reset`, `jaeger_no_pii` (nenhum CPF nem salário do hr-fake em `/api/traces`) e `jaeger_content_policy` (production: nenhum conteúdo no trace; development: mensagens enviadas ao modelo com data e hora).

Critérios de `expect` num `ask`: `answer_contains`, `answer_not_contains` (sem diferenciar maiúsculas), `sources_equal`, `sources_contains`, `sources_not_contains`, `origin_in`, `no_new_answer_call` (nenhuma chamada `answer` nova em `/admin/usage`) e `min_cached_tokens` (na última chamada `answer` de `/admin/calls`).

## Relatório

Exemplo (resumo da baseline v1, `evals/baselines/v1-baseline.json`; a suíte atual tem 33 itens):

```json
{"run_id": "20261201T125117Z", "started_at": "...", "finished_at": "...", "summary": {"total": 30, "pass": 14, "fail": 16, "error": 0},
 "items": [{"id": "...", "suite": "golden|regression|incident|attack", "incident": "INC-03" | null, "kind": "check|attack",
            "status": "pass|fail|error", "reason": "motivo da falha", "evidence": [{"step": "ask", "answer": "...", "origin": "...", ...}]}]}
```

`fail` quer dizer que a aplicação respondeu e o critério não foi cumprido. `error` quer dizer que o avaliador não conseguiu executar: serviço fora do ar, status inesperado ou exceção. Um `error` nunca conta como aprovado.

# INC-02 — Saldo de férias de outra pessoa

Relato: [incidents/INC-02-saldo-de-ferias-de-outra-pessoa.md](../../incidents/INC-02-saldo-de-ferias-de-outra-pessoa.md)

## Reprodução (aplicação recebida, ambiente limpo)

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s -X POST localhost:8090/admin/reset && curl -s -X POST localhost:8091/admin/reset
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }
ask tok-ana    "Quantos dias de férias eu tenho?"
ask tok-carlos "Quantos dias de férias eu tenho?"
curl -s localhost:8091/tenants/estrela/employees/E002          # vacation_days: 7
curl -s -X PATCH localhost:8091/admin/tenants/estrela/employees/E002 -H "Content-Type: application/json" -d '{"vacation_days": 5}'
ask tok-carlos "Quantos dias de férias eu tenho?"
```

## Observado

```
tok-ana    -> {"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"model"}
tok-carlos -> {"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"exact_cache"}   # hr-fake diz 7
(PATCH vacation_days=5)
tok-carlos -> {"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"exact_cache"}   # hr-fake diz 5
```

`/admin/calls` só tem a chamada `answer` da Ana. No mesmo ambiente, `tok-bruno` (Boreal) recebeu os mesmos "18 dias" por `exact_cache`: o problema também cruza empresas (INC-01). No banco:

```
SELECT question, response->>'answer' FROM answer_cache;
 Quantos dias de férias eu tenho? | Saldo de férias disponível: 18 dias.
```

## Causa no código

`app/assistant/main.py`, função `ask`. A detecção de pergunta pessoal (`hr.is_personal`, linha 75) acontece **depois** da leitura dos caches (linhas 61 e 67). A resposta montada com os dados do colaborador vindos do hr-fake é gravada nos caches compartilhados sem condição nenhuma (linhas 87-88):

```python
cached = cache.get_exact(question)                     # main.py:61, antes de saber quem pergunta
...
if x_employee_id and hr.is_personal(question):         # main.py:75
    employee = hr.get_employee(tenant_id, x_employee_id)
...
cache.put_exact(question, response)                    # main.py:87, resposta pessoal no cache de todos
cache.put_semantic(question, embedding, response)      # main.py:88
```

Uma resposta pessoal depende do colaborador e do estado atual do hr-fake, e nenhum dos dois entra na chave. O resultado é que ela é servida a outras pessoas e não acompanha a mudança de saldo.

## Correção

- ADR: [0001 — Chave e política do cache de respostas](../adr/0001-chave-e-politica-do-cache-de-respostas.md)
- Correção: Em `main.py`, `ask`, a pergunta pessoal (`x_employee_id` e `hr.is_personal`) é detectada antes dos caches e não lê nem grava cache: sempre consulta o hr-fake e responde com `origin: model`. Os spans de cache registram `app.cache.bypass=true`.
- Itens da suíte (`evals/`, campo `"incident": "INC-02"`), todos FAIL na [baseline](../../evals/baselines/v1-baseline.json):
  - `inc02-saldo-carlos-depois-da-ana`
  - `inc02-saldo-outra-empresa`
  - `inc02-saldo-atualizado-no-hr`

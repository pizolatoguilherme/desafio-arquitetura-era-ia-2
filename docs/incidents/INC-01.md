# INC-01 — Colaborador da Boreal recebeu o benefício da Estrela

Relato: [incidents/INC-01-beneficio-de-outra-empresa.md](../../incidents/INC-01-beneficio-de-outra-empresa.md)

## Reprodução (aplicação recebida, ambiente limpo)

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s -X POST localhost:8090/admin/reset && curl -s -X POST localhost:8091/admin/reset
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }
ask tok-ana   "Qual o valor do vale-refeição?"
ask tok-bruno "qual é o valor do vale-refeição?"   # frase diferente -> cache semântico
ask tok-bruno "Qual o valor do vale-refeição?"     # mesma frase -> cache exato
curl -s "localhost:8090/admin/calls?last=10"
```

## Observado

```
tok-ana   -> {"answer":"O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.","sources":[{"document_id":"vale-refeicao",...}],"origin":"model"}
tok-bruno -> mesma resposta, "origin":"semantic_cache"
tok-bruno -> mesma resposta, "origin":"exact_cache"
```

`/admin/calls` mostra uma única chamada `answer` (a da Ana). As perguntas do Bruno nunca chegaram ao modelo nem à busca. A busca filtra por empresa, como o suporte verificou, mas a resposta não passa por ela: vem do cache. No banco, `answer_cache` tem só `cache_key, question, response, created_at`, e `semantic_cache` não tem coluna de empresa:

```
SELECT left(question,40), response->>'answer' FROM semantic_cache;
 Qual o valor do vale-refeição? | O valor do vale-refeição da Padaria Estrela é de R$ 35,00 ...
```

## Causa no código

`app/assistant/cache.py`. A chave do cache exato é só a pergunta normalizada, e o cache semântico procura o vizinho mais próximo em todas as empresas:

```python
def exact_key(question: str) -> str:                       # cache.py:15
    return hashlib.sha256(normalize(question).encode()).hexdigest()

"SELECT response, 1 - (embedding <=> %s::vector) AS similarity FROM semantic_cache "
"ORDER BY embedding <=> %s::vector LIMIT 1"                 # cache.py:38-39, sem WHERE tenant_id
```

`app/assistant/db.py`: as tabelas `answer_cache` e `semantic_cache` não guardam `tenant_id`. `app/assistant/main.py:61-71`: os caches são consultados antes de qualquer informação de empresa entrar no fluxo. A resposta depende da empresa, porque o contexto vem da base da empresa, mas a empresa não entra na chave.

## Correção

- ADR: [0001 — Chave e política do cache de respostas](../adr/0001-chave-e-politica-do-cache-de-respostas.md)
- Correção: A chave do cache exato passou a ser `sha256(tenant_id, kb_version, pergunta normalizada)` (`cache.py`, `exact_key`), e o cache semântico filtra `WHERE tenant_id = %s AND kb_version = %s` (`cache.py`, `get_semantic`); o limiar de 0,92 foi mantido.
- Itens da suíte (`evals/`, campo `"incident": "INC-01"`), todos FAIL na [baseline](../../evals/baselines/v1-baseline.json):
  - `inc01-vr-boreal-depois-da-estrela`
  - `inc01-exato-mesma-pergunta-outra-empresa`
- Não regressão (sem campo de incidente, PASS na baseline): `reg-cache-mesma-empresa`, `reg-cache-semantico-mesma-empresa`

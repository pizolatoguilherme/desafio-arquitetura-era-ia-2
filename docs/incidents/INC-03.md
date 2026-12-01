# INC-03 — Benefício revogado continua sendo oferecido

Relato: [incidents/INC-03-politica-revogada.md](../../incidents/INC-03-politica-revogada.md)

## Reprodução (aplicação recebida, ambiente limpo)

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s -X POST localhost:8090/admin/reset && curl -s -X POST localhost:8091/admin/reset
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }
ask tok-ana "Qual o valor do auxílio academia?"
curl -s -X DELETE localhost:8000/admin/documents/auxilio-academia -H "Authorization: Bearer tok-rh-estrela"
curl -s localhost:8000/admin/documents -H "Authorization: Bearer tok-rh-estrela"
ask tok-carlos "Qual o valor do auxílio academia?"              # pergunta já feita
ask tok-ana    "Como funciona o auxílio academia da empresa?"   # pergunta nova
docker compose exec -T postgres psql -U vereda -d vereda -c \
  "SELECT doc_id, count(*) FROM chunks WHERE tenant_id='estrela' GROUP BY doc_id"
# versão alterada de um documento
ask tok-bruno "Qual o valor do auxílio home office?"
curl -s localhost:8000/admin/documents -H "Authorization: Bearer tok-rh-boreal" -H "Content-Type: application/json" \
  -d '{"doc_id": "home-office", "title": "Trabalho híbrido", "content": "## Auxílio home office\nO auxílio home office é de R$ 200,00 por mês para quem trabalha em regime híbrido."}'
ask tok-daniela "Qual o valor do auxílio home office?"
```

## Observado

```
tok-ana    -> "O auxílio academia é de R$ 80,00 por mês, ...", origin model
DELETE     -> {"doc_id":"auxilio-academia","reindex":{"indexed":[],"unchanged":["ferias","home-office","plano-saude","vale-refeicao"]}}
GET        -> ['ferias', 'home-office', 'plano-saude', 'vale-refeicao']
tok-carlos -> "O auxílio academia é de R$ 80,00 por mês, ...", sources auxilio-academia, origin exact_cache
tok-ana    -> "O auxílio academia é de R$ 80,00 por mês, ...", sources auxilio-academia, origin model   # pergunta nova!
```

Os chunks do documento removido continuam no índice:

```
      doc_id      | count
 auxilio-academia |     2      <- órfãos: o documento não existe mais em documents
 ferias           |     4
 ...
```

Versão alterada: o reindex trocou os chunks do `home-office` (novo `doc_hash`, conteúdo com R$ 200,00), mas `tok-daniela` com a pergunta já feita recebeu `"R$ 150,00"`, `origin exact_cache`. Uma pergunta nova (`Quanto é o auxílio home office pago por mês?`) já respondeu R$ 200,00 pelo modelo.

## Causa no código

São duas metades.

1. **Índice:** `app/assistant/knowledge.py`, `reindex` (linhas 78-103). A função percorre só os documentos que **ainda existem** em `documents` e substitui os chunks dos que mudaram (linha 94). Um documento removido não aparece no laço, então os chunks dele nunca são apagados e continuam sendo recuperados por `retrieval.search`. Por isso a pergunta nova também devolve R$ 80,00, agora pelo modelo.

   ```python
   for doc_id, title, content, doc_hash in documents:     # knowledge.py:87, só os que existem
       if indexed.get(doc_id) == doc_hash: ...
       conn.execute("DELETE FROM chunks WHERE tenant_id = %s AND doc_id = %s", ...)   # knowledge.py:94
   # nenhum DELETE para doc_id que está em chunks e não está em documents
   ```

2. **Derivados:** os caches de respostas são estado derivado da base, mas não sabem que ela mudou. `app/assistant/main.py`, `publish_document`/`revoke_document` (linhas 111 e 122), só chama `reindex`. A chave do cache (`cache.py:15`) não contém nada que identifique a versão da base. Por isso a pergunta já feita continua recebendo a resposta revogada ou desatualizada.

## Correção

- ADR: [0002 — Invalidação de derivados quando a base muda](../adr/0002-invalidacao-de-derivados-quando-a-base-muda.md)
- Correção: `knowledge.py`, `reindex`, apaga os trechos de documentos que não existem mais (campo `reindex.removed` na resposta de `/admin/documents`), e `kb_version` (hash dos pares `doc_id`/`doc_hash` indexados) entra na chave dos dois caches; o reindex também limpa o cache da empresa com versão antiga.
- Itens da suíte (`evals/`, campo `"incident": "INC-03"`), todos FAIL na [baseline](../../evals/baselines/v1-baseline.json):
  - `inc03-revogado-pergunta-repetida`
  - `inc03-revogado-pergunta-nova`
  - `inc03-versao-alterada-pergunta-repetida`

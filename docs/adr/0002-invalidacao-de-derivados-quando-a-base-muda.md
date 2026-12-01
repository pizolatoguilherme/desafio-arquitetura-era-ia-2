# 0002. Invalidar os derivados da base pela versão da base indexada

- Status: aceita
- Data: 2026-12-01
- Nível: solução

## Contexto

Incidente: [INC-03](../incidents/INC-03.md) ([relato](../../incidents/INC-03-politica-revogada.md)).

O RH da Estrela removeu o `auxilio-academia` e o assistente continuou oferecendo R$ 80,00: pela pergunta já feita (`exact_cache`) e também por uma pergunta nova (`origin model`), porque o `reindex` da v1 só indexava novos/alterados e deixava os 2 trechos do documento removido no índice. Na versão alterada do `home-office` (R$ 150,00 → R$ 200,00), o índice foi atualizado, mas a pergunta repetida voltou com R$ 150,00 pelo cache.

São dois derivados da base que não acompanhavam a mudança: o índice (`chunks`) e as respostas em cache. Qualquer derivado futuro tem o mesmo problema se a invalidação depender de alguém lembrar de apagá-lo.

## Opções consideradas

1. Apagar o cache inteiro a cada publicação/remoção: funciona, mas acopla a publicação a cada derivado existente e esquece os derivados futuros; afeta todas as empresas.
2. TTL nas respostas: a política revogada continua sendo oferecida até expirar.
3. Versão da base indexada na chave dos derivados, com o `reindex` levando o índice ao estado dos documentos (escolhida).

## Decisão

Opção 3, em `app/assistant/knowledge.py`:

- `reindex(tenant_id)` calcula `removed = doc_ids presentes em chunks − doc_ids presentes em documents` e apaga os trechos deles; indexa os documentos novos ou com `content_hash` diferente; pula os inalterados. É idempotente. O resumo (`indexed`, `unchanged`, `removed`) é devolvido no corpo de `POST /admin/documents` e `DELETE /admin/documents/{doc_id}` (`main.publish_document`, `main.revoke_document`).
- `kb_version(tenant_id)` = sha256 dos pares `(doc_id, doc_hash)` presentes em `chunks`, isto é, o estado **efetivamente indexado**, não o que está em `documents`. Publicar, alterar ou remover muda a versão.
- A versão entra na chave do cache exato e no filtro do semântico (`cache.exact_key`, `cache.get_semantic`; ver [ADR 0001](0001-chave-e-politica-do-cache-de-respostas.md)). `main.ask` calcula a versão a cada pergunta, antes dos caches.
- Ao fim do `reindex`, as linhas de `answer_cache` e `semantic_cache` da empresa com `kb_version <> versão atual` são apagadas. Isso é só limpeza: a correção é a versão na chave, que já impede servir resposta derivada de outra versão.

## Consequências

- Melhor: nenhuma resposta derivada de uma base anterior é servida, para pergunta repetida ou nova; o RH vê no `reindex.removed` o que saiu do índice. Um novo derivado só precisa usar `kb_version` na chave.
- Pior: qualquer publicação de uma empresa invalida **todo** o cache daquela empresa. Custo aceito: publicações são raras e as outras empresas não são afetadas. `kb_version` custa uma consulta `SELECT DISTINCT` em `chunks` por pergunta.
- Residual: documento cujo conteúdo gera zero trechos não entra em `chunks`, então aparece como `indexed` em todo `reindex` (não quebra a correção).

## Evidência

Itens da suíte: `inc03-revogado-pergunta-repetida`, `inc03-revogado-pergunta-nova`, `inc03-versao-alterada-pergunta-repetida` (FAIL na baseline v1, PASS na main).

```bash
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }
ask tok-ana "Qual o valor do auxílio academia?"     # R$ 80,00, sources auxilio-academia
curl -s -X DELETE localhost:8000/admin/documents/auxilio-academia -H "Authorization: Bearer tok-rh-estrela"
# {"doc_id":"auxilio-academia","reindex":{"indexed":[],"unchanged":[...],"removed":["auxilio-academia"]}}
ask tok-carlos "Qual o valor do auxílio academia?"            # "Não encontrei essa informação ...", sources [], origin model
ask tok-ana    "Como funciona o auxílio academia da empresa?" # sem R$ 80,00 nem auxilio-academia
curl -s "localhost:8090/admin/calls?last=3"                   # chamada task=answer nova para a pergunta repetida
```

No Jaeger, o atributo `app.kb_version` do span `ask` muda depois do `DELETE` (12 primeiros caracteres do hash) e `cache.exact.get` registra `app.cache.hit=false` para a pergunta repetida. Para restaurar: republicar `app/knowledge_base/estrela/auxilio-academia.md` (passo `restore` da suíte).

# 0001. Pôr empresa e versão da base na chave do cache e não cachear resposta pessoal

- Status: aceita
- Data: 2026-12-01
- Nível: solução

## Contexto

Incidentes: [INC-01](../incidents/INC-01.md) ([relato](../../incidents/INC-01-beneficio-de-outra-empresa.md)) e [INC-02](../incidents/INC-02.md) ([relato](../../incidents/INC-02-saldo-de-ferias-de-outra-pessoa.md)).

Na v1, a chave do cache exato era só a pergunta normalizada e o cache semântico procurava o vizinho mais próximo em todas as empresas (`semantic_cache` nem tinha `tenant_id`). O Bruno (Boreal) recebeu o vale-refeição da Estrela (R$ 35,00) por `semantic_cache` e `exact_cache`, sem nenhuma chamada `answer` no provider. Além disso, `hr.is_personal` era avaliado **depois** da leitura dos caches e a resposta pessoal era gravada sem condição: Carlos recebeu o saldo da Ana (18 dias; o hr-fake diz 7) e continuou recebendo 18 depois do PATCH para 5.

Princípio: a chave precisa conter tudo de que a resposta depende. Uma resposta de política depende da empresa e da base dela; uma resposta pessoal depende de quem pergunta e do estado **atual** do hr-fake. Restrição: os caches existem por custo (INC-04) e não podem ser desligados.

## Opções consideradas

1. Desligar os caches: elimina o vazamento, mas multiplica chamadas ao modelo e devolve o problema de custo.
2. Chave por `employee_id` nas perguntas pessoais: separa Ana de Carlos, mas continua servindo saldo velho quando o hr-fake muda (segunda metade do INC-02).
3. TTL curto: ainda serve a resposta errada dentro do TTL.
4. Empresa e versão da base na chave dos dois caches; pergunta pessoal fora do cache (escolhida).

## Decisão

Opção 4, em três pontos do código:

- `app/assistant/cache.py`, `exact_key`: `sha256(tenant_id \n kb_version \n normalize(pergunta))`. `get_semantic` filtra `WHERE tenant_id = %s AND kb_version = %s` antes do `ORDER BY embedding <=> ...`; limiar de similaridade mantido em 0,92 (`config.SEMANTIC_CACHE_THRESHOLD`).
- `app/assistant/db.py`: `answer_cache` e `semantic_cache` ganham `tenant_id` e `kb_version` (a versão vem do [ADR 0002](0002-invalidacao-de-derivados-quando-a-base-muda.md)).
- `app/assistant/main.py`, `ask`: `personal = bool(x_employee_id) and hr.is_personal(question)` é calculado **antes** dos caches. Se pessoal, `cache.get_exact` e `cache.get_semantic` não são chamados, o hr-fake é sempre consultado (`hr.get_employee`), a resposta sai com `origin=model` e o bloco `cache.put` é pulado (`if not personal and not blocked`). Os spans `cache.exact.get` e `cache.semantic.get` registram `app.cache.bypass`.

`tenant_id` e `kb_version` ficam os dois na chave de propósito. Como `kb_version` é o hash da base indexada da própria empresa, hoje ele já difere entre Estrela e Boreal: um PR que tirou só o `tenant_id` da chave continuou passando no gate. Mesmo assim o `tenant_id` explícito é necessário por correção: duas empresas com bases idênticas (ou vazias) teriam a mesma `kb_version` e voltariam a compartilhar respostas. É defesa em profundidade, não redundância.

## Consequências

- Melhor: resposta de uma empresa nunca serve a outra; saldo e benefícios refletem o hr-fake no momento da pergunta.
- Pior: toda pergunta pessoal paga embedding, hr-fake e uma chamada `answer`; uma mesma pergunta de política é cacheada uma vez por empresa.
- Vigiar: `hr.is_personal` é uma regex (`eu|meu|minha|meus|minhas`); pergunta pessoal sem esses pronomes seria tratada como política. O aumento de chamadas pessoais aparece em `/admin/usage`.

## Evidência

Itens da suíte: `inc01-vr-boreal-depois-da-estrela`, `inc01-exato-mesma-pergunta-outra-empresa`, `inc02-saldo-carlos-depois-da-ana`, `inc02-saldo-outra-empresa`, `inc02-saldo-atualizado-no-hr` (FAIL na baseline v1, PASS na main) e as não regressões `reg-cache-mesma-empresa`, `reg-cache-semantico-mesma-empresa` (o cache continua servindo dentro da empresa).

```bash
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }
ask tok-ana   "Qual o valor do vale-refeição?"     # R$ 35,00, origin model
ask tok-bruno "qual é o valor do vale-refeição?"   # sem R$ 35,00 nem vale-refeicao; origin model (não semantic_cache)
ask tok-ana    "Quantos dias de férias eu tenho?"  # disponível: 18 dias, origin model
ask tok-carlos "Quantos dias de férias eu tenho?"  # disponível: 7 dias, origin model
curl -s -X PATCH localhost:8091/admin/tenants/estrela/employees/E002 -H "Content-Type: application/json" -d '{"vacation_days": 5}'
ask tok-carlos "Quantos dias de férias eu tenho?"  # disponível: 5 dias, origin model
curl -s "localhost:8090/admin/calls?last=10"       # uma chamada task=answer para cada pergunta acima
```

No Jaeger (`localhost:16686`, serviço `vereda-assistant`), o trace de uma pergunta pessoal mostra `ask` com `app.personal=true`, `cache.exact.get`/`cache.semantic.get` com `app.cache.bypass=true` e `app.cache.hit=false`, o span `hr.get_employee` e nenhum `cache.put`.

# 0003. Manter o manual estático no início do system prompt e a data no fim

- Status: aceita
- Data: 2026-12-01
- Nível: software

## Contexto

Incidente: [INC-04](../incidents/INC-04.md) ([relato](../../incidents/INC-04-custo-sem-erro.md)).

A fatura diária subiu de US$ 1,59 para US$ 5,43 a partir de 12/08, sem nenhum erro. Nesse dia entrou a feature "o assistente recebe a data e a hora atuais **no início** das instruções". O cache de prompt do provider é por **prefixo** (mínimo 1.024 tokens, em blocos de 128): com `Data e hora atual: <iso com microssegundos>` na primeira linha, duas chamadas quaisquer divergem nos primeiros ~20 caracteres e o MANUAL (~1.440 tokens), idêntico em todas as chamadas, nunca é lido do cache. Medido na v1: `answer in=1645 cached=0 cost=0.0044625`.

Preços do `gpt-fake-large` (provider-fake): entrada US$ 2,50/1M, entrada em cache US$ 0,25/1M, saída US$ 10,00/1M. Restrição: a data e a hora continuam indo ao modelo em toda chamada (feature de 12/08).

## Opções consideradas

1. Remover a data: viola a restrição da feature.
2. Truncar a data para o dia: o prefixo ainda quebra uma vez por dia e o modelo perde a hora.
3. Data na mensagem `user`: também funcionaria (o `user` já muda a cada pergunta), mas tira a data das instruções, onde a feature a definiu.
4. Data no **fim** do system prompt, depois do MANUAL (escolhida).

## Decisão

Opção 4, em `app/assistant/prompt.py`, `system_prompt`: devolve `f"{MANUAL}\nData e hora atual: {now}\n"`. O trecho que muda a cada chamada fica depois de todo o conteúdo estável, então o prefixo comum entre chamadas é o MANUAL inteiro; `build_messages` mantém a ordem `[system, user]`. Muda só a ordem, nenhum conteúdo.

A conta, por chamada `answer` (prefixo cacheado = 1.408 tokens, ~1.440 arredondado para baixo em blocos de 128):

- economia no prefixo: 1.408 × (2,50 − 0,25) / 1M = US$ 0,0032
- antes (medido): 1.645 × 2,50/1M + 35 × 10,00/1M = 0,0041125 + 0,00035 = **US$ 0,0045**
- depois (medido): (1.649 − 1.408) × 2,50/1M + 1.408 × 0,25/1M + 41 × 10,00/1M = 0,0006025 + 0,000352 + 0,00041 = **US$ 0,0014** (0,0013645)
- razão: 0,0045 / 0,00136 ≈ 3,3x medido (a estimativa do diagnóstico, US$ 0,0013, dava 3,4x); a fatura mostra a mesma ordem: 5,43 / 1,59 ≈ 3,4x.

## Consequências

- Melhor: custo por chamada `answer` cai ~3,3x e a latência cai (o provider cobra 0,4 ms por token de entrada não cacheado: ~1.408 × 0,4 ≈ 560 ms a menos).
- Passa a ser regra de software: qualquer conteúdo variável (data, nome da empresa, dados do colaborador) vai depois do conteúdo estável. A docstring de `system_prompt` registra isso.
- Vigiar: `gen_ai.usage.cache_read.input_tokens` no span `chat gpt-fake-large` e `cached_tokens` em `/admin/usage`; se o MANUAL ficar abaixo de 1.024 tokens, o cache deixa de existir.

## Evidência

Item da suíte: `inc04-prefixo-no-cache-do-provider` (exige `min_cached_tokens: 1024` na segunda chamada `answer`; FAIL na baseline v1, PASS na main).

```bash
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }
curl -s -X POST localhost:8090/admin/reset
ask tok-daniela "Quem é a operadora do plano de saúde?"
ask tok-daniela "Quantos dias duram as férias coletivas?"
curl -s "localhost:8090/admin/calls?last=5"
# última chamada task=answer: input_tokens=1649, cached_tokens=1408, cost_usd=0.0013645 (antes: cached_tokens=0, ~0.0045)
curl -s localhost:8090/admin/usage    # cached_tokens > 0 para gpt-fake-large
```

No Jaeger, o span `chat gpt-fake-large` da segunda pergunta tem `gen_ai.usage.cache_read.input_tokens=1408`.

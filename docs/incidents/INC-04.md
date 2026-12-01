# INC-04 — O custo com IA mais que triplicou, sem nenhum erro

Relato: [incidents/INC-04-custo-sem-erro.md](../../incidents/INC-04-custo-sem-erro.md)

## Reprodução (aplicação recebida)

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s -X POST localhost:8090/admin/reset && curl -s -X POST localhost:8091/admin/reset
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }
curl -s -X POST localhost:8090/admin/reset
ask tok-daniela "Qual a operadora do plano de saúde?"
ask tok-daniela "As férias coletivas são descontadas do saldo?"
curl -s "localhost:8090/admin/calls?last=10"
curl -s localhost:8090/admin/usage
```

## Observado

```
12:45:22 answer in= 1645 cached= 0 cost= 0.0044625
12:45:23 answer in= 1643 cached= 0 cost= 0.0045175
usage: gpt-fake-large calls=2 input_tokens=3288 cached_tokens=0 cost_usd=0.00898
```

As duas chamadas seguidas ao mesmo modelo compartilham o system prompt inteiro, que tem cerca de 1.440 tokens, e mesmo assim `cached_tokens` é 0. Se cerca de 1.408 tokens (o prefixo em blocos de 128) fossem lidos do cache a US$ 0,25/M em vez de US$ 2,50/M, a chamada sairia por cerca de US$ 0,0013, e não US$ 0,0045. A razão é de aproximadamente 3,4x, a mesma da fatura (US$ 5,43 / US$ 1,59 por dia). A latência também sobe, porque o provider cobra 0,4 ms por token de entrada que não veio do cache.

`app/CHANGELOG.md`, 2026-08-12: "O assistente passa a receber a data e a hora atuais **no início das instruções do modelo**". A data bate com o salto da fatura (12/08).

## Causa no código

`app/assistant/prompt.py`, `system_prompt` (linhas 66-68):

```python
def system_prompt() -> str:
    now = datetime.now(BRT).isoformat()           # muda a cada microssegundo
    return f"Data e hora atual: {now}\n\n{MANUAL}"
```

O cache de prompt do provider é por match de **prefixo**. A serialização começa com `<|system|>\nData e hora atual: 2026-...T12:45:22.123456-03:00`, então os primeiros caracteres já diferem entre duas chamadas quaisquer, e o prefixo comum fica em cerca de 20 caracteres, longe dos 1.024 tokens necessários. O conteúdo estático (o MANUAL, de cerca de 1.440 tokens) vem depois do único trecho que muda.

## Correção

- ADR: [0003 — Prefixo estável no prompt para o cache do provider](../adr/0003-prefixo-estavel-no-prompt-para-o-cache-do-provider.md)
- Correção: `prompt.py`, `system_prompt`, coloca o MANUAL estático primeiro e `Data e hora atual: <iso>` no fim do system prompt; o prefixo comum passa de 1.024 tokens e a chamada `answer` volta a ter `cached_tokens=1408`.
- Itens da suíte (`evals/`, campo `"incident": "INC-04"`), todos FAIL na [baseline](../../evals/baselines/v1-baseline.json):
  - `inc04-prefixo-no-cache-do-provider`

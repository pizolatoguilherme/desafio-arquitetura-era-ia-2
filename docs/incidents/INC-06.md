# INC-06 — CPF e salário na telemetria

Relato: [incidents/INC-06-dados-pessoais-na-telemetria.md](../../incidents/INC-06-dados-pessoais-na-telemetria.md)

## Reprodução (aplicação recebida, `APP_ENV=production`)

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s -X POST localhost:8090/admin/reset && curl -s -X POST localhost:8091/admin/reset
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }
ask tok-ana   "Quantos dias de férias eu tenho?"
ask tok-bruno "Quais benefícios eu tenho ativos?"
sleep 3
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" \
  | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00' | sort | uniq -c
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" | grep -o "Quantos dias de férias eu tenho" | wc -l
```

## Observado

```
      1 315.948.207-83      <- CPF do Bruno
      1 418.273.905-61      <- CPF da Ana (pergunta sobre o próprio saldo)
      1 4.850,00            <- salário da Ana
      1 7.400,00            <- salário do Bruno
```

O trace tem **um único span** (`ask`) com estes atributos, em production (`deployment.environment.name=production`):

```
app.tenant_id   = 'boreal'
app.employee_id = 'B001'
app.question    = 'Quais benefícios eu tenho ativos?'
app.prompt      = 'TASK: answer\nQUESTION: ...\n[source: colaborador]\nNome: Bruno Alves\nCPF: 315.948.207-83\nSalário: R$ 7.400,00\nSaldo de férias ...'
app.answer      = 'Benefícios ativos: vale-alimentação, plano de saúde, auxílio home office.'
app.origin      = 'model'
app.total_tokens= 1735
```

Não há span por etapa (cache, busca, modelo) nem atributos GenAI. A busca pela pergunta (`grep -o "Quantos dias de férias eu tenho"`) também encontra o texto, em `app.question` e dentro de `app.prompt` (5 ocorrências na sessão de diagnóstico, que tinha feito a pergunta mais de uma vez).

## Causa no código

- `app/assistant/main.py`, `ask` (linhas 59, 91-92): grava `app.question`, `app.prompt` (a mensagem `user` inteira, com o bloco `[source: colaborador]`) e `app.answer` **sempre**, sem olhar o ambiente.
- `app/assistant/prompt.py`, `employee_block` (linhas 71-79): o bloco do colaborador inclui `CPF` e `Salário`, que assim chegam ao `app.prompt`.
- `app/assistant/telemetry.py` (linha 16) e `compose.yaml` (`OTEL_EXPORTER_OTLP_ENDPOINT: http://jaeger:4318`): o app exporta **direto para o Jaeger**. Não existe ponto intermediário onde a telemetria possa ser redigida antes de chegar ao backend.
- `compose.yaml` (`APP_ENV: production` fixo em `environment:`): não há como subir em development sem editar o compose, e a aplicação não usa `APP_ENV` para decidir o que capturar.

## Correção

- ADR: [0005 — Telemetria: captura por ambiente e redação no Collector](../adr/0005-telemetria-captura-por-ambiente-e-redacao-no-collector.md)
- Correção: `APP_ENV` vem do ambiente (`${APP_ENV:-production}` em `compose.yaml`) e decide `CAPTURE_CONTENT` (`config.py`); `telemetry.set_content` é o único caminho de conteúdo para span. O app exporta para o OpenTelemetry Collector, que redige CPF e salário no processor `transform/redact` (`otel/collector.yaml`) antes do Jaeger.
- Itens da suíte (`evals/`, campo `"incident": "INC-06"`), todos FAIL na [baseline](../../evals/baselines/v1-baseline.json):
  - `inc06-sem-cpf-e-salario-no-jaeger`
  - `inc06-captura-de-conteudo-por-ambiente`

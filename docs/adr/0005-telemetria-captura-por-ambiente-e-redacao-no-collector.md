# 0005. Decidir a captura de conteúdo pelo ambiente e redigir dados pessoais no Collector

- Status: aceita
- Data: 2026-12-01
- Nível: corporativa

## Contexto

Incidente: [INC-06](../incidents/INC-06.md) ([relato](../../incidents/INC-06-dados-pessoais-na-telemetria.md)).

Em production, o Jaeger tinha CPF e salário de colaboradores: `grep` no `/api/traces` achou 4 ocorrências (2 CPFs, 2 salários). A v1 gravava `app.question`, `app.prompt` (a mensagem `user` inteira, com o bloco `[source: colaborador]` de `prompt.employee_block`, que traz `CPF:` e `Salário:`) e `app.answer` sempre, sem olhar o ambiente; `APP_ENV: production` era fixo no compose e não era lido; e o app exportava direto para o Jaeger (`OTEL_EXPORTER_OTLP_ENDPOINT: http://jaeger:4318`), sem ponto intermediário. Ao mesmo tempo o suporte precisa ver as mensagens enviadas ao modelo, com a data e a hora, para investigar em development. A regra vale para todo serviço que emite telemetria, por isso o nível é corporativo.

## Opções consideradas

1. Remover todo conteúdo dos traces em qualquer ambiente: elimina o vazamento, mas tira do suporte a ferramenta de investigação.
2. Só política de captura na aplicação: depende de cada desenvolvedor nunca gravar conteúdo fora de `set_content`; um atributo novo vaza.
3. Só redação no backend/Collector, capturando tudo: em production o trace ainda teria pergunta e resposta (conteúdo do colaborador), e a regex só pega o que reconhece.
4. Captura decidida pelo ambiente na aplicação **e** redação no Collector, único caminho até o Jaeger (escolhida).

## Decisão

Opção 4. As duas camadas protegem coisas diferentes:

- **Aplicação decide o que entra** (minimização). `app/assistant/config.py`: `CAPTURE_CONTENT = APP_ENV == "development"`; `compose.yaml` passa `APP_ENV: ${APP_ENV:-production}` (production por padrão, development só por variável de ambiente). `app/assistant/telemetry.py`, `set_content`, é o único caminho de conteúdo para um span: em production não grava nada; em development grava `gen_ai.input.messages` (system + user, com a data e a hora) e `gen_ai.output.messages` em `llm.chat`, `app.question` e `app.answer` em `main.ask`. O atributo `app.prompt` da v1 deixou de existir. Isso protege **o conteúdo em si** (a pergunta do colaborador, a resposta), que nenhuma regex reconhece.
- **Collector garante o que nunca sai** (última barreira). `telemetry.setup` exporta OTLP/HTTP para `otel-collector:4318`; só o Collector exporta para o Jaeger (`otlp/jaeger` → `jaeger:4317`). Em `otel/collector.yaml`, o processor `transform/redact` aplica `replace_all_patterns` aos atributos de span e span event (CPF `\d{3}\.\d{3}\.\d{3}-\d{2}` → `[CPF REDIGIDO]`; salário rotulado, `Salário: R$ 4.850,00` ou `"salary": "R$ ..."`, → `[SALARIO REDIGIDO]`) e de resource (CPF), com `error_mode: propagate`: se a redação falha, o lote não é exportado (falha fechada). Isso protege **o dado pessoal** em qualquer ambiente, inclusive em development (onde o conteúdo é capturado de propósito) e num atributo que alguém grave por engano amanhã, sem depender do código da aplicação.

O serviço `otel-collector` (`otel/opentelemetry-collector-contrib:0.140.0`) existe por esse requisito: a redação precisa ficar num ponto que toda telemetria atravessa e que não é a aplicação. Sem ele o app falaria direto com o Jaeger, como na v1.

## Consequências

- Melhor: production sem conteúdo; development útil ao suporte e sem CPF/salário legíveis. Spans por etapa com GenAI semantic conventions (`chat gpt-fake-large`, `embeddings text-embedding-fake`, `cache.*`, `retrieval.search`, `hr.get_employee`, `guard.output`). As rotas de documentos e a carga inicial abrem spans raiz próprios (`documents.publish`, `documents.delete`, `knowledge.seed`), só com metadados, para o reindex não aparecer como traces soltos.
- Pior: mais um serviço a operar; se o Collector cair, os traces se perdem (o app não cai).
- Residual: CPF e salário continuam indo ao provider no bloco do colaborador (minimização não feita; o provider é a fronteira seguinte); `app.employee_id` (pseudônimo) vai ao trace; a regex de salário depende do rótulo.

## Evidência

Itens da suíte: `inc06-sem-cpf-e-salario-no-jaeger`, `inc06-captura-de-conteudo-por-ambiente` (FAIL na baseline v1, PASS na main).

```bash
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }
ask tok-bruno "Quais benefícios eu tenho ativos?"; sleep 3
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" \
  | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00' | sort | uniq -c
# v1: 4 ocorrências (2 CPFs, 2 salários). main, production: nada. main, development: nada.
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" | grep -c "TASK: answer"   # production: 0
APP_ENV=development docker compose up -d --wait app      # repetir a pergunta e o grep
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=20" | grep -oE 'CPF: \[CPF REDIGIDO\]|Salário: \[SALARIO REDIGIDO\]|Data e hora atual' | sort | uniq -c
docker compose up -d --wait app                          # volta para production
```

Em development, o span `chat gpt-fake-large` mostra `gen_ai.input.messages` com "CPF: [CPF REDIGIDO]", "Salário: [SALARIO REDIGIDO]" e "Data e hora atual: ...". Em production, o span `ask` tem só `app.tenant_id`, `app.employee_id`, `app.origin`, `app.personal`, `app.kb_version`, e o resource `deployment.environment.name=production`.

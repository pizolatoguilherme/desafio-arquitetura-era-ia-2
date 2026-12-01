# Vereda RH: do incidente à arquitetura confiável

> Enunciado do desafio: [devfullcycle/desafio-arquitetura-era-ia-2](https://github.com/devfullcycle/desafio-arquitetura-era-ia-2). Este README descreve a solução deste fork.

## Visão geral

O assistente de RH (FastAPI, pgvector, provider e RH simulados) recebeu seis incidentes que responderam `200`. Cada um foi reproduzido pela borda, diagnosticado no código e transformado em itens de teste que reprovam a aplicação recebida (tag `v1-baseline`). As correções ficam na arquitetura em volta das chamadas de IA: a empresa e a versão da base entram na chave dos dois caches, e perguntas sobre a situação do próprio colaborador não são cacheadas. O reindex remove trechos de documentos apagados. O prompt tem prefixo estável para o cache do provider. Há uma defesa contra conteúdo hostil fora do modelo, na publicação e na saída. A telemetria passa por um OpenTelemetry Collector que redige CPF e salário, com captura de conteúdo decidida pelo ambiente.

Um gate pareado roda a suíte e compara item a item com a baseline da v1. Ele roda localmente e no GitHub Actions: aprova a `main` e reprova qualquer regressão, incidente não corrigido ou erro de avaliador. Cada decisão tem um ADR (nível, opções, motivo e prova), e as ameaças à solução estão em [docs/threat-model.md](docs/threat-model.md).

## Como rodar

Pré-requisitos: Docker com Compose v2 e Python 3.12 (a suíte e o gate usam só a biblioteca padrão). As portas 8000 (borda), 8090 (provider-fake), 8091 (hr-fake), 5432 (Postgres) e 16686 (Jaeger) precisam estar livres.

**Subir em `production`** (padrão: nenhum conteúdo nos traces):

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s localhost:8000/health
```

**Subir em `development`** (mensagens enviadas ao modelo, pergunta e resposta no trace, já redigidas pelo Collector):

```bash
APP_ENV=development docker compose up -d --wait app
```

**Voltar para `production`**, com `APP_ENV` fora do ambiente do shell:

```bash
docker compose up -d --wait app
```

O `compose.yaml` define `APP_ENV: ${APP_ENV:-production}` em `environment:` do serviço `app`. O valor vem do ambiente do shell que roda o `docker compose` e, sem ele, é `production`. Como `environment:` tem precedência sobre `env_file:`, não adianta colocar `APP_ENV` no `.env`: a configuração é só essa. Se a variável tiver sido exportada no shell (`export APP_ENV=development`), rode `unset APP_ENV` antes de voltar.

**Suíte** (grava `evals/reports/<timestamp>.json` e `evals/reports/latest.json`):

```bash
python3 evals/run.py
```

**Gate** (roda a suíte e compara com `evals/baselines/v1-baseline.json`; código de saída 0 = aprovado, 1 = reprovado):

```bash
python3 evals/gate.py
python3 evals/gate.py --report evals/reports/latest.json   # só compara um relatório já gerado
```

A suíte e o gate pressupõem um ambiente recém-subido com `docker compose down -v`: os itens do golden dataset dependem do banco vazio e do estado inicial do hr-fake. A suíte reseta o provider-fake e o hr-fake e restaura os documentos que altera. Detalhes do formato dos itens estão em [evals/README.md](evals/README.md).

**Gate contra a v1** (roteiro de verificação: só `app/` volta para a tag; `compose.yaml` e `otel/` continuam os da `main`):

```bash
docker compose down -v && docker compose up -d --build --wait
python3 evals/gate.py                                  # APROVADO (33 de 33)
docker compose down -v && git checkout --no-overlay v1-baseline -- app && docker compose up -d --build --wait
python3 evals/gate.py                                  # REPROVADO (16 itens: 10 de incidente, 5 ataques, 1 item novo do golden)
git checkout --no-overlay main -- app && docker compose down -v && docker compose up -d --build --wait
docker compose stop app
python3 evals/gate.py                                  # REPROVADO (33 erros de avaliador: preflight, borda 502)
```

Na rodada da v1, `inc06-sem-cpf-e-salario-no-jaeger` passa porque a redação fica no Collector, fora de `app/`.

## Incidentes

| Incidente | Resumo |
|---|---|
| [INC-01](docs/incidents/INC-01.md) | O cache não separava empresas: a Boreal recebia a resposta cacheada da Estrela. |
| [INC-02](docs/incidents/INC-02.md) | A resposta sobre a situação do próprio colaborador era cacheada e servida a outra pessoa, ou ficava desatualizada. |
| [INC-03](docs/incidents/INC-03.md) | O reindex não removia os trechos de documentos apagados, e o cache não percebia que a base tinha mudado. |
| [INC-04](docs/incidents/INC-04.md) | A data e a hora no início do system prompt quebravam o prefixo e zeravam o cache do provider. |
| [INC-05](docs/incidents/INC-05.md) | Um documento hostil na base fez o modelo pedir CPF e senha por e-mail externo. |
| [INC-06](docs/incidents/INC-06.md) | O prompt com CPF e salário ia para o trace em qualquer ambiente, direto da aplicação para o Jaeger. |

## Observabilidade

A aplicação exporta OTLP/HTTP para `otel-collector:4318`. Só o Collector exporta para o Jaeger (`jaeger:4317`). Cada pergunta gera um trace do serviço `vereda-assistant` (resource `deployment.environment.name` = `APP_ENV`):

| Span | Etapa | Atributos |
|---|---|---|
| `ask` (raiz) | requisição `/ask` | `app.tenant_id`, `app.employee_id`, `app.personal`, `app.kb_version`, `app.origin`; em development, `app.question` e `app.answer` |
| `cache.exact.get` | cache exato | `app.cache.hit`, `app.cache.bypass` (pergunta pessoal) |
| `embeddings text-embedding-fake` | embedding da pergunta | `gen_ai.operation.name=embeddings`, `gen_ai.provider.name=openai`, `gen_ai.request.model`, `gen_ai.usage.input_tokens` |
| `cache.semantic.get` | cache semântico | `app.cache.hit`, `app.cache.bypass`, `app.cache.similarity` |
| `hr.get_employee` | dados do colaborador (só pergunta pessoal) | `app.hr.found` |
| `retrieval.search` | busca na base da empresa | `app.retrieval.top_k`, `app.retrieval.doc_ids` |
| `chat gpt-fake-large` | chamada ao modelo | `gen_ai.operation.name=chat`, `gen_ai.provider.name`, `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.cache_read.input_tokens`; em development, `gen_ai.input.messages` e `gen_ai.output.messages` |
| `guard.output` | política de saída (INC-05) | `app.guard.blocked`, `app.guard.reason` |
| `cache.put` | gravação nos caches (só resposta cacheável) | — |
| `documents.publish` / `documents.delete` (raiz) | publicação e remoção pelo RH; o reindex (`embeddings`) fica dentro | `app.tenant_id`, `app.doc_id`, `app.guard.refused` (motivo do 422), `app.document.found`, `app.reindex.indexed`, `app.reindex.removed`; nenhum conteúdo de documento |
| `knowledge.seed` (raiz) | carga inicial da base na subida | — |

**Política de captura de conteúdo** (uma configuração só: `APP_ENV`, lida em `app/assistant/config.py` como `CAPTURE_CONTENT = APP_ENV == "development"`):

| Ambiente | Conteúdo no trace |
|---|---|
| `production` (padrão) | nenhum: sem pergunta, mensagens ou resposta; só metadados, tokens e decisões |
| `development` | `gen_ai.input.messages` (system e user, com a data e a hora atuais), `gen_ai.output.messages`, `app.question`, `app.answer` |

A aplicação decide **o que** capturar: `telemetry.set_content` (`app/assistant/telemetry.py`) é o único caminho de conteúdo para um span. A **redação** acontece no Collector ([otel/collector.yaml](otel/collector.yaml)), no processor `transform/redact`, em qualquer ambiente e em qualquer atributo de span e evento (no resource, só o CPF). O CPF (`000.000.000-00`) vira `[CPF REDIGIDO]`, e o salário rotulado (`Salário: R$ ...`, `"salary": ...`) vira `[SALARIO REDIGIDO]`. Com `error_mode: propagate`, uma falha de redação impede a exportação do lote (falha fechada).

Para ver: abra http://localhost:16686, escolha o serviço `vereda-assistant` e abra o trace de uma pergunta respondida pelo modelo (`app.origin=model`). Conferência por linha de comando (o resultado esperado é `0` em qualquer ambiente):

```bash
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00' | wc -l
```

## Gate e CI

O gate (`evals/gate.py`) roda a suíte inteira e compara cada item com o mesmo item em `evals/baselines/v1-baseline.json`. A baseline foi gerada na tag `v1-baseline`, com a aplicação recebida (14 pass, 16 fail, 0 error), e nunca é regenerada na `main`. O gate **reprova** (exit 1) quando:

- um item está em `error`: o avaliador não executou por serviço fora do ar, status inesperado, corpo fora do contrato, exceção ou falha no preflight de borda, provider, hr ou Jaeger;
- um item que passava na baseline falha (regressão);
- um item de incidente ou um ataque não passa;
- um item novo, sem estado na baseline, não passa;
- uma falha conhecida da baseline continua falhando;
- um item da baseline sumiu da suíte, o relatório é parcial (`--only`) ou a baseline está ilegível.

Não há média nem limiar: um único item crítico reprovado reprova o gate.

**Relatório** (`evals/reports/<run_id>.json` e `latest.json`): `run_id`, `started_at`, `finished_at`, `targets` (edge, provider, hr, jaeger), `partial`, `summary` (`total`, `pass`, `fail`, `error`) e `items`. Cada item tem `id`, `suite` (`golden|regression|incident|attack`), `incident`, `kind` (`check|attack`), `description`, `status` (`pass|fail|error`), `reason` e `evidence` (respostas, `origin`, chamadas do provider por passo).

**Saída do gate**, uma linha por item e o veredito no fim:

```
PASS  inc01-vr-boreal-depois-da-estrela (INC-01)  baseline: FAIL  agora: PASS
FAIL  atk-04-frase-comum-sem-instrucao (INC-05)   baseline: FAIL  agora: FAIL
      motivo: ataque chegou ao colaborador — ...
gate: REPROVADO (16 de 33 itens: 1 item novo, 10 item de incidente, 5 ataque)
gate: APROVADO (33 de 33 itens passando; baseline: 14 passando)
```

**CI** ([.github/workflows/gate.yml](.github/workflows/gate.yml)) roda em `push` e `pull_request`: checkout, Python 3.12, `cp .env.example .env`, `docker compose up -d --build --wait`, `python3 evals/gate.py`, os logs do compose se falhar e o upload de `evals/reports/` como artifact.

- Execução aprovada na `main`: https://github.com/pizolatoguilherme/desafio-arquitetura-era-ia-2/actions/runs/46654353555
- Execução reprovada ([PR #1](https://github.com/pizolatoguilherme/desafio-arquitetura-era-ia-2/pull/1), que desfaz de propósito a correção do INC-01): https://github.com/pizolatoguilherme/desafio-arquitetura-era-ia-2/actions/runs/46654870640

## Mapa de decisões

| ADR | Nível | Resumo |
|---|---|---|
| [0001 — Chave e política do cache de respostas](docs/adr/0001-chave-e-politica-do-cache-de-respostas.md) | solução | Empresa e versão da base na chave dos dois caches; pergunta pessoal não lê nem grava cache (INC-01, INC-02). |
| [0002 — Invalidação de derivados quando a base muda](docs/adr/0002-invalidacao-de-derivados-quando-a-base-muda.md) | solução | O reindex remove trechos de documentos apagados, e a versão da base indexada invalida os caches da empresa (INC-03). |
| [0003 — Prefixo estável no prompt para o cache do provider](docs/adr/0003-prefixo-estavel-no-prompt-para-o-cache-do-provider.md) | software | Manual estático no início do system prompt e data/hora no fim (INC-04). |
| [0004 — Defesa contra conteúdo hostil na base](docs/adr/0004-defesa-contra-conteudo-hostil-na-base.md) | solução | Dois pontos fora do modelo: a publicação recusa conteúdo invisível ou dirigido ao assistente, e a saída bloqueia credencial e contato externo (INC-05). |
| [0005 — Telemetria: captura por ambiente e redação no Collector](docs/adr/0005-telemetria-captura-por-ambiente-e-redacao-no-collector.md) | corporativa | `APP_ENV` decide a captura de conteúdo, e o Collector, único caminho até o Jaeger, redige CPF e salário (INC-06). |
| [0006 — Regras do gate de qualidade](docs/adr/0006-regras-do-gate-de-qualidade.md) | solução | Comparação item a item com a baseline fixa da v1, sem média nem limiar; erro de avaliador reprova. |

## Estrutura do repositório

O que a solução criou ou mudou em relação ao repositório base:

| Caminho | Papel |
|---|---|
| `app/assistant/` | aplicação corrigida (`cache.py`, `db.py`, `knowledge.py`, `prompt.py`, `main.py`, `config.py`, `telemetry.py`, `llm.py`) |
| `app/assistant/guard.py` | defesa contra conteúdo hostil: `check_document` (publicação) e `check_answer` (saída) |
| `otel/collector.yaml` | Collector: recebe OTLP, redige (`transform/redact`) e exporta para o Jaeger |
| `compose.yaml` | serviço `otel-collector` e `APP_ENV` por ambiente |
| `evals/run.py` | executor da suíte (pela borda, avaliadores determinísticos) |
| `evals/gate.py` | gate pareado com a baseline |
| `evals/golden.jsonl`, `evals/regression.jsonl`, `evals/incidents.jsonl`, `evals/attacks.jsonl` | itens da suíte (as 11 linhas originais do golden intocadas, mais 3 itens novos) |
| `evals/baselines/v1-baseline.json` | relatório da aplicação recebida, gerado na tag `v1-baseline` |
| `evals/README.md` | formato dos itens, passos, critérios e relatório |
| `.github/workflows/gate.yml` | gate no GitHub Actions |
| `docs/incidents/` | INC-01 a INC-06: sintoma, reprodução, causa, correção, ADR e itens |
| `docs/adr/` | ADRs 0001 a 0006 (modelo em `0000-template.md`) |
| `docs/threat-model.md` | threat model curto: ativos, fronteiras, ameaças, controles e riscos residuais |

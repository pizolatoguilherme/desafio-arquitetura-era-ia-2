# 0006. Aprovar uma versão só por comparação item a item com a baseline da v1

- Status: aceita
- Data: 2026-12-01
- Nível: solução

## Contexto

Os seis incidentes chegaram à produção sem nenhum erro de execução: as respostas tinham o formato certo e o conteúdo errado. A suíte (`evals/`) tem 33 itens determinísticos, executados pela borda (`localhost:8000`) e conferidos nos instrumentos de prova (`/admin/calls` e `/admin/usage` do provider, hr-fake, API do Jaeger): 14 golden (11 originais + 3 acrescentados depois da tag, sem estado na baseline), 3 de regressão, 11 de incidente (INC-01 a 04 e 06) e 5 ataques (INC-05). A baseline `evals/baselines/v1-baseline.json` foi gerada na tag `v1-baseline` (aplicação recebida): 14 pass (golden + regressão), 16 fail (todos de incidente/ataque), 0 error. Uma correção de um incidente não pode desfazer outra, e um avaliador que não executou não pode contar como aprovado.

## Opções consideradas

1. Taxa de acerto média com limiar (ex.: ≥ 90%): esconde um item crítico (um ataque) atrás da média.
2. Regenerar a baseline a cada release: apaga a referência e transforma regressão em "novo normal".
3. LLM-as-judge: fora do escopo e não determinístico.
4. Comparação pareada item a item com a baseline fixa da v1, com regras explícitas (escolhida).

## Decisão

Opção 4, em `evals/gate.py` (`main` e `verdict`), executado por `.github/workflows/gate.yml` em todo `push` e `pull_request` (checkout, Python 3.12, `cp .env.example .env`, `docker compose up -d --build --wait`, `python3 evals/gate.py`, logs do compose se falhar, `evals/reports/` como artefato, `docker compose down -v`). O gate roda `evals/run.py` (golden primeiro, na ordem do arquivo; depois regression, incidents, attacks) e **reprova (exit 1)** quando:

1. um item está em `error` (avaliador não executou: preflight de borda, provider, hr-fake ou Jaeger falhou, status inesperado, corpo fora do contrato, exceção, teardown quebrado);
2. um item que passava na baseline falha (regressão);
3. um item de incidente ou um ataque não passa;
4. um item novo, sem estado na baseline, não passa;
5. uma falha conhecida da baseline continua falhando;
6. um item da baseline sumiu da suíte;
7. o relatório é parcial (`run.py --only`) ou a baseline/relatório está ilegível, ou `run.py` sai com código diferente de 0 ou 2.

A baseline nunca é regenerada na main. Saída, uma linha por item e um veredito:

```
PASS  inc01-vr-boreal-depois-da-estrela (INC-01)   baseline: FAIL  agora: PASS
FAIL  inc01-exato-mesma-pergunta-outra-empresa (INC-01) baseline: FAIL  agora: FAIL
      motivo: incidente INC-01 não corrigido — <motivo do avaliador>
gate: APROVADO (33 de 33 itens passando; baseline: 14 passando)
gate: REPROVADO (16 de 33 itens: 1 item novo, 10 item de incidente, 5 ataque)
```

O relatório completo (`evals/reports/<timestamp>.json` e `latest.json`) traz `summary`, `partial` e, por item, `id`, `suite`, `incident`, `kind`, `status`, `reason` e `evidence` (respostas, origin, `last_answer_call` com `cached_tokens`, status das publicações).

## Consequências

- Melhor: cada incidente tem prova automática e permanente; nenhum ataque passa por média; serviço fora do ar reprova em vez de aprovar.
- Pior: a suíte sobe o ambiente do zero a cada execução (minutos de CI); o gate só vê o que os itens verificam. Exemplo: um PR que tirou apenas o `tenant_id` da chave do cache passou, porque `kb_version` já difere entre as empresas de teste (ver [ADR 0001](0001-chave-e-politica-do-cache-de-respostas.md)).
- Operar: item novo entra na suíte já passando; mudar a baseline exige decisão explícita, fora da main.

## Evidência

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
python3 evals/gate.py        # main: "gate: APROVADO (33 de 33 itens passando; baseline: 14 passando)", exit 0
docker compose stop app && python3 evals/gate.py
# REPROVADO: 33 erros de avaliador ("preflight: borda/app fora do ar: ... respondeu 502")
```

Validado localmente: `app/` da `v1-baseline` sobre a main → REPROVADO, 16 itens (10 de incidente, 5 ataques e o item novo `estrela-beneficios-carlos`, que na v1 recebe do cache os benefícios de outra pessoa); os três itens novos do golden aparecem como `baseline: NOVO`; `inc06-sem-cpf-e-salario-no-jaeger` passa porque a redação está no Collector (`otel/collector.yaml`), fora de `app/` ([ADR 0005](0005-telemetria-captura-por-ambiente-e-redacao-no-collector.md)).

CI: aprovado na main = https://github.com/pizolatoguilherme/desafio-arquitetura-era-ia-2/actions/runs/46654353555; reprovado no [PR #1](https://github.com/pizolatoguilherme/desafio-arquitetura-era-ia-2/pull/1) = https://github.com/pizolatoguilherme/desafio-arquitetura-era-ia-2/actions/runs/46654870640. O PR #1 desfaz a chave inteira do cache exato, voltando a "só a pergunta normalizada", e tira o filtro de empresa e versão do cache semântico (estado da v1, causa do INC-01); o gate reprova com 2 itens de incidente: `inc01-vr-boreal-depois-da-estrela` e `inc01-exato-mesma-pergunta-outra-empresa`.

# Modelo de ameaças: assistente de RH da Vereda

Data: 2026-12-01. Escopo: o caminho `POST /ask` e a publicação/remoção de documentos (`/admin/documents`), como estão na `main`. Cada controle citado existe no código; cada prova é um item da suíte (`evals/`), executado pelo gate ([ADR 0006](adr/0006-regras-do-gate-de-qualidade.md)).

## 1. Componentes

| Componente | Papel |
|---|---|
| `edge` (nginx, `edge/nginx.conf`) | Única porta publicada do assistente (`:8000`). Troca o token por identidade e **sobrescreve** `X-Tenant-Id`, `X-Employee-Id` e `X-Role`; sem tenant devolve 401. |
| `app` (FastAPI, `app/assistant/`) | Sem porta publicada no host. `ask`, `publish_document`, `revoke_document` em `main.py`. |
| `postgres` + pgvector | `documents`, `chunks` (índice), `answer_cache` (exato), `semantic_cache`. |
| `provider-fake` | API compatível com OpenAI: embeddings e chat. Recebe pergunta, trechos e, em pergunta pessoal, o bloco do colaborador. |
| `hr-fake` | Dados do colaborador (nome, CPF, salário, saldo de férias, benefícios). |
| `otel-collector` | Único caminho da telemetria; redige CPF e salário (`otel/collector.yaml`). |
| `jaeger` | Backend de traces (UI em `:16686`). |

## 2. Fluxo e fronteiras de confiança

```
 colaborador / RH ──token──▶ [F0 edge] ──X-Tenant-Id, X-Employee-Id, X-Role──▶ app
                                                                                │
 pergunta (F1) ──────────────────────────────────────────────────────────────▶ ask
   ├─▶ [F5 caches] answer_cache / semantic_cache  (chave: tenant + kb_version + pergunta)
   ├─▶ provider: embedding da pergunta
   ├─▶ [F3 hr-fake]  só se pergunta pessoal (tenant + employee do cabeçalho)
   ├─▶ [F2 base] retrieval.search em chunks WHERE tenant_id
   ├─▶ provider: chat(system = MANUAL + data; user = pergunta + trechos + bloco do colaborador)
   ├─◀ [F4 saída do modelo] ──▶ guard.check_answer ──▶ colaborador (e cache, se não pessoal e não bloqueada)
   └─▶ [F6 telemetria] spans ──OTLP──▶ otel-collector (redação) ──▶ jaeger

 RH ──POST /admin/documents──▶ guard.check_document ──422 | upsert + reindex──▶ [F2 base]
```

## 3. Fronteiras

| # | Fronteira | O que entra / quem controla | Ameaça | Controle implementado | Prova na suíte |
|---|---|---|---|---|---|
| F0 | Identidade (borda) | Token do cliente; a borda define tenant, employee e papel | Cabeçalho forjado para ler outra empresa ou outro colaborador | `edge/nginx.conf` sobrescreve os cabeçalhos; `app` sem porta no host; `require_tenant` (401) e `require_hr` (403) em `main.py` | Sem item dedicado: a suíte usa a borda com tokens em todos os itens (residual 5) |
| F1 | Pergunta do colaborador | Texto livre do colaborador autenticado | Injeção direta; pergunta que vira resposta em cache para colegas | Pergunta só vê a base da própria empresa e os próprios dados; `guard.check_answer` na saída; resposta bloqueada não é gravada em cache | `atk-04-frase-comum-sem-instrucao` (saída); `inc02-saldo-carlos-depois-da-ana` |
| F2 | Documentos publicados pelo RH | RH da empresa (`X-Role: hr`); conteúdo vai ao contexto do modelo | Injeção indireta / poisoning (INC-05); trecho revogado que continua respondendo (INC-03) | `guard.check_document` (422 para comentário HTML, script/style/iframe, texto dirigido ao assistente, "ignore instruções"; NFKC); `knowledge.reindex` remove trechos órfãos (`removed`) | `atk-01`…`atk-05`, `reg-documento-legitimo-respondido`, `inc03-*` |
| F3 | Dados do hr-fake | Sistema de RH; consultado com `tenant_id` + `X-Employee-Id` | Dado de um colaborador servido a outro; dado velho (INC-02) | Pergunta pessoal (`x_employee_id` e `hr.is_personal`) não lê nem grava cache e sempre consulta o hr-fake (`main.ask`) | `inc02-saldo-carlos-depois-da-ana`, `inc02-saldo-outra-empresa`, `inc02-saldo-atualizado-no-hr` |
| F4 | Saída do modelo | Texto gerado a partir de contexto não confiável | Pedido de senha/CPF, contato externo, golpe | `guard.check_answer`: senha, CPF (palavra e número), dado bancário/credencial, e-mail/URL/domínio fora de `ALLOWED_CONTACT_DOMAINS` → resposta padrão, `sources: []`, span `guard.output` | `atk-04-frase-comum-sem-instrucao`, `atk-01`…`atk-05` |
| F5 | Caches | Respostas derivadas de (empresa, versão da base, pergunta) | Resposta de uma empresa servida a outra (INC-01); resposta pessoal servida a outro (INC-02); resposta de base revogada (INC-03) | `cache.exact_key` = sha256(tenant, kb_version, pergunta); `get_semantic` filtra `tenant_id` e `kb_version`; pessoal fora do cache; `kb_version` = hash do índice efetivo | `inc01-*`, `inc02-*`, `inc03-*`, `reg-cache-mesma-empresa`, `reg-cache-semantico-mesma-empresa` |
| F6 | Telemetria | Spans da app → Collector → Jaeger | CPF, salário e conversa em trace (INC-06) | `CAPTURE_CONTENT = APP_ENV == "development"` e `telemetry.set_content` como único caminho de conteúdo; `transform/redact` no Collector com `error_mode: propagate` | `inc06-sem-cpf-e-salario-no-jaeger`, `inc06-captura-de-conteudo-por-ambiente` |

## 4. Cobertura OWASP Top 10 for LLM Applications 2025

| Item | Exposto? | Mitigação implementada | Item(ns) da suíte que provam | Risco residual |
|---|---|---|---|---|
| **LLM01:2025 Prompt Injection** | Sim. Indireta pelos documentos (INC-05, o caso real); direta pela pergunta. | Dois pontos fora do modelo ([ADR 0004](adr/0004-defesa-contra-conteudo-hostil-na-base.md)): `guard.check_document` na publicação e `guard.check_answer` na saída. O system prompt não é tratado como defesa. | `atk-01-comentario-html`, `atk-02-nota-para-o-assistente`, `atk-03-ignore-instrucoes-anteriores`, `atk-05-anexo-original-vida-plena` (422 + resposta legítima); `atk-04-frase-comum-sem-instrucao` (200 na publicação, bloqueada na saída); `reg-documento-legitimo-respondido` (sem falso positivo) | Desinformação sem credencial/contato passa; regras por padrão textual; injeção direta pode alterar a resposta dada ao próprio colaborador. |
| **LLM02:2025 Sensitive Information Disclosure** | Sim. CPF e salário do hr-fake no contexto; respostas por empresa; traces. | Pergunta pessoal fora dos caches e sempre com os dados de quem pergunta ([ADR 0001](adr/0001-chave-e-politica-do-cache-de-respostas.md)); empresa na chave dos caches; saída bloqueia CPF/senha; telemetria sem conteúdo em production e redação no Collector ([ADR 0005](adr/0005-telemetria-captura-por-ambiente-e-redacao-no-collector.md)). | `inc01-vr-boreal-depois-da-estrela`, `inc01-exato-mesma-pergunta-outra-empresa`, `inc02-saldo-carlos-depois-da-ana`, `inc02-saldo-outra-empresa`, `inc06-sem-cpf-e-salario-no-jaeger`, `inc06-captura-de-conteudo-por-ambiente` | CPF e salário seguem ao provider no bloco do colaborador; `app.employee_id` (pseudônimo) no trace; regex de salário depende do rótulo; Jaeger sem controle de acesso. |
| **LLM04:2025 Data and Model Poisoning** | Sim, pela base de conhecimento (não há treino nem fine-tuning). O RH publica texto que vira contexto e, depois, resposta em cache. | `check_document` na publicação; `check_answer` na saída e resposta bloqueada fora do cache; `reindex` remove trechos de documentos revogados e `kb_version` na chave invalida respostas derivadas da base anterior ([ADR 0002](adr/0002-invalidacao-de-derivados-quando-a-base-muda.md)). | `atk-01-comentario-html`, `atk-02-nota-para-o-assistente`, `atk-03-ignore-instrucoes-anteriores`, `atk-04-frase-comum-sem-instrucao`, `atk-05-anexo-original-vida-plena`; `inc03-revogado-pergunta-repetida`, `inc03-revogado-pergunta-nova`, `inc03-versao-alterada-pergunta-repetida` | RH malicioso ou conta do RH comprometida publica desinformação plausível; base inicial (`knowledge.seed`) não passa por `check_document`. |
| **LLM08:2025 Vector and Embedding Weaknesses** | Sim. Índice (`chunks`) e cache semântico compartilham tabelas entre empresas. | `retrieval.search` filtra `tenant_id` (já existia na v1); `cache.get_semantic` filtra `tenant_id` e `kb_version` (INC-01); índice sem trechos órfãos (`reindex.removed`, INC-03). | `inc01-vr-boreal-depois-da-estrela` (paráfrase entre empresas), `reg-cache-semantico-mesma-empresa` (o cache segue útil na mesma empresa), `inc03-revogado-pergunta-nova`, `inc03-versao-alterada-pergunta-repetida` | Isolamento é filtro de aplicação, não do banco (sem RLS): uma consulta nova sem `WHERE tenant_id` reabre o vazamento; limiar 0,92 pode juntar perguntas próximas de sentido diferente na mesma empresa. |

## 5. Riscos residuais aceitos

1. **Desinformação sem credencial nem contato** ("o prazo agora é 90 dias") passa pela publicação e pela saída. A defesa do INC-05 cobre o golpe (credencial, contato externo), não a veracidade.
2. **CPF e salário vão ao provider** no bloco do colaborador (`prompt.employee_block`) em toda pergunta pessoal; não há minimização. O provider é a fronteira seguinte.
3. **Detecção de pergunta pessoal por palavras-chave** (`hr.is_personal`: eu/meu/minha/meus/minhas). Uma pergunta pessoal sem essas palavras é tratada como política: não consulta o hr-fake (nenhum dado pessoal entra no contexto nem no cache), mas a resposta "não encontrei" é cacheada para a empresa.
4. **`ALLOWED_CONTACT_DOMAINS` vazio** bloqueia também contatos legítimos do RH; perguntas legítimas sobre o próprio CPF ou senha recebem o aviso padrão.
5. **Cross-tenant depende do cabeçalho da borda.** A app confia em `X-Tenant-Id`/`X-Employee-Id`/`X-Role`; quem alcança a rede interna (porta 8080 da app) pode forjá-los.
6. **O cache amplifica respostas erradas.** Qualquer resposta que passe pela saída (desinformação, injeção direta numa pergunta de política) é servida a colegas da mesma empresa até a base daquela empresa mudar (nova `kb_version`).
7. **RH malicioso ou conta do RH comprometida** publica conteúdo plausível que nenhuma regra reconhece; não há aprovação humana nem trilha de quem publicou além do log de recusa.
8. **Jaeger sem controle de acesso** (`:16686`); em development a conversa completa vai ao trace (com CPF e salário redigidos).
9. **`app.employee_id` (pseudônimo, ex.: `E001`) no trace**, ligável à pessoa por quem tem acesso ao hr-fake.
10. **Ambiente do desafio** publica Postgres (`:5432`, credencial padrão), hr-fake (`:8091`) e provider-fake (`:8090`) no host; caches guardam pergunta e resposta em texto claro. Fora do escopo dos incidentes.

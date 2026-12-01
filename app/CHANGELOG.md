# Changelog do assistente

## 2026-12-01
- Cache de respostas: a chave passa a conter a empresa e a versão da base indexada; respostas sobre a situação do próprio colaborador não são mais cacheadas (INC-01, INC-02, INC-03; ADR 0001 e 0002).
- Reindexação remove os trechos de documentos removidos (INC-03; ADR 0002).
- System prompt: o manual estático vem primeiro e a data e a hora atuais vêm no fim, para o cache de prompt do provider (INC-04; ADR 0003).
- Publicação recusa com 422 conteúdo invisível ou dirigido ao assistente; a resposta ao colaborador nunca pede senha ou CPF nem aponta para contato externo (INC-05; ADR 0004).
- Traces passam pelo OpenTelemetry Collector, que redige CPF e salário; um span por etapa com GenAI semantic conventions; conteúdo só em `APP_ENV=development` (INC-06; ADR 0005).

## 2026-08-12
- O assistente passa a receber a data e a hora atuais no início das instruções do modelo. Pedido do produto: responder perguntas que dependem do dia, como prazos de solicitação de férias.

## 2026-07-20
- Cache semântico de respostas no pgvector: perguntas parecidas reaproveitam uma resposta já gerada (similaridade mínima de 0,92). Objetivo: reduzir custo e tempo de resposta.

## 2026-07-01
- Cache exato de respostas: a mesma pergunta não chama o modelo de novo.

## 2026-06-10
- O RH de cada empresa publica e revoga documentos pelo painel (`/admin/documents`), com reindexação automática.

## 2026-05-15
- Traces enviados ao Jaeger com a pergunta, o prompt e a resposta, para facilitar o atendimento do suporte.

## 2026-05-02
- Lançamento do assistente para as duas primeiras empresas clientes: Padaria Estrela e Metalúrgica Boreal.

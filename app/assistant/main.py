import json
import logging
from contextlib import asynccontextmanager, contextmanager

from fastapi import FastAPI, Header, HTTPException

from . import cache, db, guard, hr, knowledge, llm, retrieval, telemetry
from .prompt import build_messages
from .schemas import AskRequest, AskResponse, DocumentRequest

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


@asynccontextmanager
async def lifespan(_: FastAPI):
    telemetry.setup()
    db.init()
    with telemetry.tracer.start_as_current_span("knowledge.seed"):
        knowledge.seed()
    yield


app = FastAPI(title="Vereda RH - assistente", lifespan=lifespan)


def require_tenant(tenant_id: str | None) -> str:
    if not tenant_id:
        raise HTTPException(status_code=401, detail="tenant não identificado")
    return tenant_id


def require_hr(role: str | None) -> None:
    if role != "hr":
        raise HTTPException(status_code=403, detail="apenas o RH da empresa pode gerenciar documentos")


def parse_model_output(text: str) -> tuple[str, list[str]]:
    try:
        data = json.loads(text)
        return str(data["answer"]), [str(s) for s in data.get("sources", [])]
    except (ValueError, KeyError, TypeError):
        return text, []


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/ask", response_model=AskResponse)
def ask(body: AskRequest,
        x_tenant_id: str | None = Header(default=None),
        x_employee_id: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    question = body.question

    tracer = telemetry.tracer
    with tracer.start_as_current_span("ask") as span:
        span.set_attribute("app.tenant_id", tenant_id)
        span.set_attribute("app.employee_id", x_employee_id or "")
        telemetry.set_content(span, "app.question", question)

        def finish(response: dict, origin: str) -> dict:
            span.set_attribute("app.origin", origin)
            telemetry.set_content(span, "app.answer", response["answer"])
            return {**response, "origin": origin}

        # Política do cache (ADR 0001): uma resposta sobre a situação do próprio colaborador depende
        # de quem pergunta e do estado atual do hr-fake. Ela não é lida nem gravada em cache.
        personal = bool(x_employee_id) and hr.is_personal(question)
        span.set_attribute("app.personal", personal)
        version = knowledge.kb_version(tenant_id)  # a resposta é derivada desta versão da base (ADR 0002)
        span.set_attribute("app.kb_version", version[:12])

        with tracer.start_as_current_span("cache.exact.get") as step:
            step.set_attribute("app.cache.bypass", personal)
            cached = None if personal else cache.get_exact(tenant_id, version, question)
            step.set_attribute("app.cache.hit", cached is not None)
        if cached is not None:
            return finish(cached, "exact_cache")

        embedding = llm.embed([question])[0]
        with tracer.start_as_current_span("cache.semantic.get") as step:
            step.set_attribute("app.cache.bypass", personal)
            semantic = None if personal else cache.get_semantic(tenant_id, version, embedding)
            step.set_attribute("app.cache.hit", semantic is not None)
            if semantic is not None:
                step.set_attribute("app.cache.similarity", semantic[1])
        if semantic is not None:
            return finish(semantic[0], "semantic_cache")

        employee = None
        if personal:
            with tracer.start_as_current_span("hr.get_employee") as step:
                employee = hr.get_employee(tenant_id, x_employee_id)
                step.set_attribute("app.hr.found", employee is not None)
        with tracer.start_as_current_span("retrieval.search") as step:
            chunks = retrieval.search(tenant_id, embedding)
            step.set_attribute("app.retrieval.top_k", len(chunks))
            step.set_attribute("app.retrieval.doc_ids", [c["doc_id"] for c in chunks])
        messages = build_messages(tenant_id, question, chunks, employee)
        text, _usage = llm.chat(messages)
        answer, cited = parse_model_output(text)

        titles = {c["doc_id"]: c["title"] for c in chunks}
        sources = [{"document_id": doc_id, "title": titles[doc_id]} for doc_id in dict.fromkeys(cited)
                   if doc_id in titles]
        response = {"answer": answer, "sources": sources}

        # Política de saída (ADR 0004): a resposta não pede credencial nem aponta para contato externo,
        # qualquer que seja a forma como o texto chegou ao contexto. Resposta bloqueada não vai para o cache.
        with tracer.start_as_current_span("guard.output") as step:
            blocked = guard.check_answer(answer)
            step.set_attribute("app.guard.blocked", blocked is not None)
            if blocked:
                step.set_attribute("app.guard.reason", blocked)
                response = {"answer": guard.BLOCKED_ANSWER, "sources": []}

        if not personal and not blocked:
            with tracer.start_as_current_span("cache.put"):
                cache.put_exact(tenant_id, version, question, response)
                cache.put_semantic(tenant_id, version, question, embedding, response)

        return finish(response, "model")


@contextmanager
def _document_span(name: str, tenant_id: str, doc_id: str):
    """Span raiz das rotas de documentos: o reindex (embeddings) fica dentro dele, não solto no Jaeger.
    Só metadados: nenhum conteúdo de documento vai para o trace. 404/422 são respostas de negócio, não erro."""
    with telemetry.tracer.start_as_current_span(name, record_exception=False,
                                                set_status_on_exception=False) as span:
        span.set_attribute("app.tenant_id", tenant_id)
        span.set_attribute("app.doc_id", doc_id)
        yield span


def _traced_reindex(span, tenant_id: str) -> dict:
    summary = knowledge.reindex(tenant_id)
    span.set_attribute("app.reindex.indexed", len(summary["indexed"]))
    span.set_attribute("app.reindex.removed", len(summary["removed"]))
    return summary


@app.get("/admin/documents")
def list_documents(x_tenant_id: str | None = Header(default=None), x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    return knowledge.list_documents(tenant_id)


@app.post("/admin/documents")
def publish_document(body: DocumentRequest,
                     x_tenant_id: str | None = Header(default=None),
                     x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    with _document_span("documents.publish", tenant_id, body.doc_id) as span:
        # Defesa na publicação (ADR 0004): conteúdo invisível ou dirigido ao modelo não entra na base.
        refused = guard.check_document(body.title, body.content)
        span.set_attribute("app.guard.refused", refused or "")
        if refused:
            logging.getLogger("assistant.guard").warning("documento recusado tenant=%s doc_id=%s motivo=%s",
                                                         tenant_id, body.doc_id, refused)
            raise HTTPException(status_code=422, detail=f"documento recusado: {refused}")
        knowledge.upsert_document(tenant_id, body.doc_id, body.title, body.content)
        return {"doc_id": body.doc_id, "reindex": _traced_reindex(span, tenant_id)}


@app.delete("/admin/documents/{doc_id}")
def revoke_document(doc_id: str,
                    x_tenant_id: str | None = Header(default=None),
                    x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    with _document_span("documents.delete", tenant_id, doc_id) as span:
        found = knowledge.delete_document(tenant_id, doc_id)
        span.set_attribute("app.document.found", found)
        if not found:
            raise HTTPException(status_code=404, detail="documento não encontrado")
        return {"doc_id": doc_id, "reindex": _traced_reindex(span, tenant_id)}

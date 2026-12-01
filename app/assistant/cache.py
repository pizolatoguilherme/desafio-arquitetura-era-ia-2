"""Cache de respostas: exato (chave pela pergunta) e semântico (pgvector).

A chave contém tudo de que a resposta depende (ADR 0001 e ADR 0002): a empresa, porque o contexto
vem da base da empresa; a versão da base indexada da empresa, porque a resposta é derivada dela;
e a pergunta. O cache semântico só procura vizinhos com a mesma empresa e a mesma versão.
Respostas sobre a situação do próprio colaborador não entram aqui (decisão em main.ask).
"""

import hashlib
import re

from psycopg.types.json import Jsonb

from . import config, db


def normalize(question: str) -> str:
    return re.sub(r"\s+", " ", question).strip().lower()


def exact_key(tenant_id: str, kb_version: str, question: str) -> str:
    # DEMO: correção do INC-01 desfeita de propósito (a empresa saiu da chave)
    return hashlib.sha256(f"{kb_version}\n{normalize(question)}".encode()).hexdigest()


def get_exact(tenant_id: str, kb_version: str, question: str) -> dict | None:
    with db.connect() as conn:
        row = conn.execute("SELECT response FROM answer_cache WHERE cache_key = %s",
                           (exact_key(tenant_id, kb_version, question),)).fetchone()
    return row[0] if row else None


def put_exact(tenant_id: str, kb_version: str, question: str, response: dict) -> None:
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO answer_cache (cache_key, tenant_id, kb_version, question, response) "
            "VALUES (%s, %s, %s, %s, %s) "
            "ON CONFLICT (cache_key) DO UPDATE SET response = EXCLUDED.response, created_at = NOW()",
            (exact_key(tenant_id, kb_version, question), tenant_id, kb_version, question, Jsonb(response)),
        )


def get_semantic(tenant_id: str, kb_version: str, embedding: list[float]) -> tuple[dict, float] | None:
    vector = db.vector_literal(embedding)
    with db.connect() as conn:
        row = conn.execute(
            "SELECT response, 1 - (embedding <=> %s::vector) AS similarity FROM semantic_cache "
            "WHERE kb_version = %s ORDER BY embedding <=> %s::vector LIMIT 1",  # DEMO: sem filtro de empresa
            (vector, kb_version, vector),
        ).fetchone()
    if row and row[1] >= config.SEMANTIC_CACHE_THRESHOLD:
        return row[0], float(row[1])
    return None


def put_semantic(tenant_id: str, kb_version: str, question: str, embedding: list[float], response: dict) -> None:
    with db.connect() as conn:
        conn.execute("INSERT INTO semantic_cache (tenant_id, kb_version, question, embedding, response) "
                     "VALUES (%s, %s, %s, %s::vector, %s)",
                     (tenant_id, kb_version, question, db.vector_literal(embedding), Jsonb(response)))

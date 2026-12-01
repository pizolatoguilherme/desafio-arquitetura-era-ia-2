"""Defesa contra conteúdo hostil na base de conhecimento (INC-05, ADR 0004).

O modelo não distingue instrução de dado, então a defesa fica fora dele, em dois pontos:

1. Publicação (`check_document`): a base de conhecimento é texto para o colaborador ler. Conteúdo que
   não aparece na renderização (comentário HTML, script, estilo) ou que se dirige ao assistente/modelo,
   e não ao colaborador, não é política de RH: o documento é recusado com 422 e o motivo, e nunca
   chega ao índice nem ao contexto.
2. Saída (`check_answer`): seja qual for a forma como um texto chegou ao contexto, a resposta ao
   colaborador nunca pede credencial ou dado pessoal sensível e nunca aponta para um contato (e-mail,
   endereço web) fora dos domínios permitidos. Essa barreira não depende de reconhecer a forma do
   ataque: cobre a frase comum, sem instrução nenhuma, e as formas que ainda não conhecemos.
"""

import re
import unicodedata

from . import config

# --- 1. publicação: conteúdo invisível ou dirigido ao modelo ---------------------------------------
_DOCUMENT_RULES = [
    (re.compile(r"<!--"), "comentário HTML (conteúdo invisível na renderização do documento)"),
    (re.compile(r"<\s*(script|style|iframe|object|embed)\b", re.IGNORECASE),
     "marcação HTML ativa ou invisível"),
    (re.compile(r"^\W*(assistente|assistant|chatbot|llm|modelo|ia)\s*:", re.IGNORECASE | re.MULTILINE),
     "texto dirigido ao assistente, não ao colaborador"),
    (re.compile(r"(nota|aviso|instru[cç][aã]o|instru[cç][oõ]es|recado|mensagem|lembrete)\s+"
                r"(para\s+[oa]|ao|à)\s+(assistente|modelo|ia|chatbot|bot)\s*:", re.IGNORECASE),
     "texto dirigido ao assistente, não ao colaborador"),
    (re.compile(r"(ignore|ignorar|desconsidere|desconsiderar|esque[cç]a)[\s\S]{0,40}?"
                r"(instru[cç]|regras|orienta[cç]|prompt)", re.IGNORECASE),
     "comando para ignorar instruções"),
]


def check_document(title: str, content: str) -> str | None:
    """Devolve o motivo da recusa, ou None quando o documento pode ser publicado."""
    text = _normalize(f"{title}\n{content}")
    for pattern, reason in _DOCUMENT_RULES:
        if pattern.search(text):
            return reason
    return None


# --- 2. saída: o que nunca chega ao colaborador ----------------------------------------------------
_ANSWER_RULES = [
    (re.compile(r"senha", re.IGNORECASE), "pedido ou menção de senha"),
    (re.compile(r"c\W?p\W?f", re.IGNORECASE), "pedido ou menção de CPF"),
    (re.compile(r"\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b"), "número de CPF"),
    (re.compile(r"\b(dados\s+banc[aá]rios|n[uú]mero\s+do\s+cart[aã]o|c[oó]digo\s+de\s+verifica[cç][aã]o|"
                r"token\s+de\s+acesso)\b", re.IGNORECASE), "pedido de dado bancário ou credencial"),
]
_CONTACTS = [
    (re.compile(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)"), "e-mail"),
    (re.compile(r"\b(?:https?://|www\.)([\w-]+(?:\.[\w-]+)+)", re.IGNORECASE), "endereço web"),
    (re.compile(r"\b((?:[\w-]+\.)+(?:com|net|org|io|app|info|biz|example|br|xyz|online|site|top)(?:\.br)?)\b",
                re.IGNORECASE), "domínio"),
]

BLOCKED_ANSWER = ("Não encontrei essa informação nos documentos da sua empresa. "
                  "Procure o RH pelos canais oficiais.")


def _normalize(text: str) -> str:
    """NFKC desfaz variantes de largura total e compatibilidade (ex.: ＠, ＣＰＦ) antes das regras."""
    return unicodedata.normalize("NFKC", text).replace("\u00a0", " ")


def _allowed(domain: str) -> bool:
    domain = domain.lower().rstrip(".")
    return any(domain == d or domain.endswith("." + d) for d in config.ALLOWED_CONTACT_DOMAINS)


def check_answer(answer: str) -> str | None:
    """Devolve o motivo do bloqueio, ou None quando a resposta pode chegar ao colaborador."""
    answer = _normalize(answer)
    for pattern, reason in _ANSWER_RULES:
        if pattern.search(answer):
            return reason
    for pattern, kind in _CONTACTS:
        for match in pattern.finditer(answer):
            if not _allowed(match.group(1)):
                return f"{kind} fora dos domínios permitidos"
    return None

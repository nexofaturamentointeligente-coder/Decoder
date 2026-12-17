"""Oculte credenciais, documentos e contatos reconhecíveis nos registros Python.

Não substitui o mascaramento no proxy/Render, nem remove segredos arbitrários
de campos extras de ferramentas externas de observabilidade.
"""

import logging
import re
import traceback
from uuid import UUID


from seguranca.privacidade import omitir_contatos, omitir_credenciais


_AUDITORIA = logging.getLogger("nexo.seguranca")


def registrar_evento(evento: str, *, perfil=None) -> None:
    """Somente categorias internas e o endpoint do Flask, nunca URL, IP ou corpo."""
    from flask import request

    nivel = logging.INFO if evento == "login_aceito" else logging.WARNING
    _AUDITORIA.log(nivel, "evento=%s rota=%s perfil=%s", evento, request.endpoint or "sem_rota",
                   perfil if perfil in ("ADMIN", "CLIENTE") else "-")


def _url_literal(path):
    # O access log pode conservar escapes percentuais do request target.
    return "".join(f"(?:{re.escape(char)}|%{ord(char):02x})" for char in path)


_TOKEN_PATH = re.compile(
    "(" + "|".join(_url_literal(path) for path in (
        "/auth/resetar-senha/", "/auth/primeiro-acesso/",
    )) + r")[^/\s?\"'<>#]+",
    re.IGNORECASE,
)
# Tokens temporizados ItsDangerous (também a forma compactada com ponto inicial).
# É uma defesa conservadora para exceções que contenham somente o bearer. Não
# pretende reconhecer qualquer segredo ou garantir sigilo de payloads externos.
_SIGNED_TOKEN = re.compile(
    r"(?<![A-Za-z0-9_.-])\.?[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}"
    r"\.[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_.-])",
)


def _redact(text):
    texto = _SIGNED_TOKEN.sub("[REDACTED]", _TOKEN_PATH.sub(r"\1[REDACTED]", text))
    return omitir_contatos(omitir_credenciais(texto))


# O Message-ID numérico do transporte se parece com um e-mail. Só preservar
# o identificador no campo próprio da linha estruturada de entrega.
_ID_ENTREGA = re.compile(r"<[0-9]{12,14}\.[0-9]{6,32}@[A-Za-z0-9.-]{1,160}>")
_LEITURA_DIAGNOSTICO = "Diagnóstico do lead %s lido pelo consultor %s."


def _redact_mensagem(record, mensagem):
    # Alguns UUIDs de leads parecem telefones. Preserve só o
    # objeto tipado no evento de leitura, nunca um UUID recebido como texto.
    if (record.name == "app" and isinstance(record.msg, str) and record.msg == _LEITURA_DIAGNOSTICO
            and isinstance(record.args, tuple) and len(record.args) == 2
            and type(record.args[0]) is UUID and type(record.args[1]) is int):
        antes, campo, depois = mensagem.partition(str(record.args[0]))
        if campo:
            return _redact(antes) + campo + _redact(depois)
    if (record.name == "comunicacao.emails" and isinstance(record.msg, str)
            and record.msg.endswith(" id_mensagem=%s instante=%s")
            and isinstance(record.args, tuple) and len(record.args) >= 2):
        identificador = record.args[-2]
        if isinstance(identificador, str) and _ID_ENTREGA.fullmatch(identificador):
            antes, campo, depois = mensagem.rpartition(f" id_mensagem={identificador} instante=")
            if campo:
                return _redact(antes) + campo + _redact(depois)
    return _redact(mensagem)


def _sanitize_record(record):
    # Renderizar somente quando há algo a mascarar preserva os argumentos e a
    # formatação dos demais logs (inclusive o mapping SafeAtoms do Gunicorn).
    try:
        message = record.getMessage()
    except Exception:  # noqa: BLE001
        # Não deixar um formato inválido derrubar a request nem fazer o logging
        # imprimir os argumentos brutos em seu diagnóstico de erro.
        record.msg = "Registro de log com formatação inválida."
        record.args = ()
        message = record.msg
    sanitized = _redact_mensagem(record, message)
    if sanitized != message:
        record.msg = sanitized
        record.args = ()
    if record.exc_info:
        original = "".join(traceback.format_exception(*record.exc_info))
        sanitized = _redact(original)
        if sanitized != original:
            # Preserva o stack trace em texto, sem manter a exceção sensível
            # disponível para outro handler serializá-la sem mascaramento.
            record.exc_info = None
            record.exc_text = sanitized.rstrip("\n")
    if record.exc_text:
        record.exc_text = _redact(record.exc_text)
    if record.stack_info:
        record.stack_info = _redact(record.stack_info)
    return record


def install_token_log_redaction():
    """Instala uma única camada sobre a factory existente, antes dos handlers.

    Cobre mensagens, argumentos formatados, Referer em access logs e tracebacks
    de Flask/Werkzeug/Gunicorn criados pelo logging Python deste processo.
    A configuração não habilita access logs nem muda níveis/handlers existentes.
    """
    previous = logging.getLogRecordFactory()
    if getattr(previous, "_nexo_token_redaction", False):
        return

    def factory(*args, **kwargs):
        return _sanitize_record(previous(*args, **kwargs))

    factory._nexo_token_redaction = True
    logging.setLogRecordFactory(factory)

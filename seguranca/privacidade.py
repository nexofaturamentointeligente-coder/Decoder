"""Minimização de dados reconhecíveis em texto. Não substitui uma lista de campos permitidos."""
import re


_EMAIL = re.compile(r"(?<![\w.+\-])[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+")
_DOCUMENTO = re.compile(
    r"\b\d{2,3}[.\s]?\d{3}[.\s]?\d{3}[/\s]?\d{4}[\-\s]?\d{2}\b"
    r"|\b\d{3}[.\s]?\d{3}[.\s]?\d{3}[\-\s]?\d{2}\b"
)
_TELEFONE = re.compile(r"(?<!\w)(?:\+?55\s?)?\(?\d{2}\)?\s?9?\d{4}[\-\s]?\d{4}\b")
_AUTORIZACAO = re.compile(r"(?i)\b(Bearer|Basic)[ \t]+[^\s,;'\"<>]+")
_CREDENCIAL_URL = re.compile(r"(?i)(\b[a-z][a-z0-9+.-]{1,28}://)[^/@\s:]+:[^/@\s]*@")
_CAMPO_PRIVADO = re.compile(
    r"""(?i)(\b(?:senha(?:_atual|_confirmacao)?|nova_senha|confirma_senha|password|passwd|codigo_admin|"""
    r"""(?:access_|refresh_|csrf_|hf_api_)?token|secret_key|supabase_key|(?:[\w-]{1,32}[-_])?api[-_]key|"""
    r"""mail_password|x-csrftoken|x-csrf-token|session|sessionid)\b['"]?[ \t]*[:=][ \t]*)"""
    r"""(?:"(?:\\.|[^"\\\r\n])*"|'(?:\\.|[^'\\\r\n])*'|[^\s&;,}\]]+)"""
)
_MAPA_ADMIN = re.compile(r"""(?i)(\bNEXO_ADMIN_TOTP_CHAVES\b['"]?[ \t]*[:=][ \t]*)[^\r\n]+""")


def omitir_contatos(texto: str) -> str:
    if "@" in texto:
        texto = _EMAIL.sub("[email]", texto)
    texto = _DOCUMENTO.sub("[documento]", texto)
    return _TELEFONE.sub("[telefone]", texto)


def omitir_credenciais(texto: str) -> str:
    texto = _MAPA_ADMIN.sub(r"\1[REDACTED]", texto)
    texto = _CREDENCIAL_URL.sub(r"\1[REDACTED]@", texto)
    texto = _AUTORIZACAO.sub(r"\1 [REDACTED]", texto)
    return _CAMPO_PRIVADO.sub(r"\1[REDACTED]", texto)

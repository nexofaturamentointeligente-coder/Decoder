"""Segundo fator administrativo obrigatório em produção. RFC 6238, SHA-256, 30 s, 6 dígitos.

Provisionar uma chave independente por administrador no cofre do servidor. As
chaves não vão para app.config (visível nos templates), banco, sessão ou log.
"""
import base64
from datetime import datetime, timezone
import hmac
import json
import os
import re

from flask import current_app


def _mapa_sem_duplicatas(pares):
    if len(dict(pares)) != len(pares):
        raise ValueError
    return dict(pares)


class _Fatores:
    def __init__(self, chaves, obrigatorio):
        self.chaves = chaves
        self.obrigatorio = obrigatorio


def instalar(app):
    """O modo local só afeta contas sem chave em desenvolvimento.
    Em produção, nem a ausência da variável nem o zero permitem entrar apenas
    com senha. A criação do banco pode preceder o provisionamento do primeiro ID.
    """
    modo = os.environ.get("NEXO_ADMIN_TOTP_OBRIGATORIO", "0").strip()
    bruto = os.environ.get("NEXO_ADMIN_TOTP_CHAVES", "").strip()
    chaves = {}
    try:
        if modo not in ("0", "1") or (modo == "1" and not bruto):
            raise ValueError
        if bruto:
            mapa = json.loads(bruto, object_pairs_hook=_mapa_sem_duplicatas)
            if not isinstance(mapa, dict) or not mapa:
                raise ValueError
            for identificador, valor in mapa.items():
                if not re.fullmatch(r"[1-9][0-9]{0,9}", identificador) or int(identificador) > 2147483647:
                    raise ValueError
                if not isinstance(valor, str) or not re.fullmatch(r"[A-Z2-7]{52}(?:====)?", valor):
                    raise ValueError
                chave = base64.b32decode(valor[:52] + "====")
                if base64.b32encode(chave).decode("ascii")[:52] != valor[:52] or chave in chaves.values():
                    raise ValueError
                chaves[int(identificador)] = chave
    except (ValueError, RecursionError):
        raise RuntimeError("Configuração do segundo fator administrativo inválida. Confira o cofre.") from None
    obrigatorio = app.config.get("PRODUCAO_HTTP", False) or modo == "1"
    app.extensions["nexo_totp"] = _Fatores(chaves, obrigatorio)
    app.config["EXIBIR_CODIGO_ADMIN"] = bool(chaves)


def conferir_cobertura():
    """Confere o mapa contra os administradores ativos, sem imprimir IDs ou segredos."""
    import click
    from sqlalchemy import select
    from sqlalchemy.exc import SQLAlchemyError

    from extensions import db
    from models import Usuario

    fatores = current_app.extensions["nexo_totp"]
    if not fatores.obrigatorio:
        raise click.ClickException("Segundo fator global inativo. Selecione a configuração de destino.")
    try:
        admins = set(db.session.scalars(select(Usuario.id_usuario).where(
            Usuario.role == "ADMIN", Usuario.ativo.is_(True), Usuario.id_empresa.is_(None))))
    except SQLAlchemyError:
        raise click.ClickException("Não foi possível conferir as contas. Verifique conexão e migrações.") from None
    if not admins:
        raise click.ClickException("Nenhum administrador ativo. Confira a criação das contas.")
    ids = set(fatores.chaves)
    if ids != admins:
        raise click.ClickException(
            f"Cobertura inválida. Contas sem chave — {len(admins - ids)}. "
            f"Chaves sem administrador ativo — {len(ids - admins)}. Confira os IDs no cofre.")
    click.echo(f"Cobertura verificada para {len(admins)} administrador(es). "
               "Confirme o login e a recuperação de cada conta em homologação.")


def exigido(id_usuario: int) -> bool:
    fatores = current_app.extensions["nexo_totp"]
    return fatores.obrigatorio or id_usuario in fatores.chaves


def agora_utc() -> datetime:
    return datetime.now(timezone.utc)


def inicio_validado(id_usuario: int, codigo: str, instante: datetime) -> datetime | None:
    """Exclusivamente o intervalo atual. O login consome o intervalo no banco."""
    chave = current_app.extensions["nexo_totp"].chaves.get(id_usuario)
    if not chave or not isinstance(codigo, str) or not re.fullmatch(r"[0-9]{6}", codigo):
        return None
    passo = int(instante.timestamp()) // 30
    resumo = hmac.digest(chave, passo.to_bytes(8, "big"), "sha256")
    posicao = resumo[-1] & 0x0F
    numero = int.from_bytes(resumo[posicao:posicao + 4], "big") & 0x7FFFFFFF
    if not hmac.compare_digest(codigo, f"{numero % 1_000_000:06d}"):
        return None
    return datetime.fromtimestamp(passo * 30, timezone.utc)

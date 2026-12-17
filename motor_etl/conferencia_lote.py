"""Conferência financeira interna, sob o mesmo bloqueio da análise e sem commit próprio."""

import hashlib
import json

from sqlalchemy import inspect, select

from extensions import db
from infraestrutura.horario import agora_utc
from models import ConferenciaLote, IndicadorAnalise
from motor_etl import validacao_pdv
from motor_etl.etl_regras import em_centavos


def assinatura(analise, versao):
    """Vincular a tela à empresa, período, versão e conteúdo dos dois envios."""
    arquivos = sorted((u.tipo_relatorio, u.id_upload, u.hash_arquivo, u.data_upload.isoformat())
                      for u in analise.uploads)
    base = (analise.id_empresa, analise.id_analise, analise.periodo_inicio.isoformat(),
            analise.periodo_fim.isoformat(), versao, arquivos)
    return hashlib.sha256(json.dumps(base, separators=(",", ":")).encode()).hexdigest()


def chave_processamento(analise, pdv):
    """Identificador de revisão da tela. Não substitui a autorização nem o CSRF."""
    versao = analise.indicador.versao_processamento if analise.indicador else 0
    base = (assinatura(analise, versao), pdv.informado_em.isoformat() if pdv else None,
            str(pdv.valor_pdv_informado) if pdv else None)
    return hashlib.sha256(json.dumps(base).encode()).hexdigest()


def ja_processado(analise, pdv):
    """Duplicata só existe após uma gravação confirmada para as mesmas entradas."""
    if not analise.indicador or (pdv and pdv.status_validacao == "PENDENTE"):
        return False
    if not all(u.status_processamento == "PROCESSADO" for u in analise.uploads):
        return False
    if not _instalada():
        return False
    versao = analise.indicador.versao_processamento
    registro = db.session.get(ConferenciaLote, (analise.id_analise, versao), populate_existing=True)
    return bool(registro and registro.assinatura == assinatura(analise, versao))


def _instalada():
    return inspect(db.session.connection()).has_table(ConferenciaLote.__tablename__)


def registrar_processamento(analise, resultado):
    # Janela de migração: o cálculo continua disponível, a publicação fica fechada.
    if not _instalada():
        return
    versao = db.session.scalar(select(IndicadorAnalise.versao_processamento)
                               .where(IndicadorAnalise.id_analise == analise.id_analise))
    if versao is None:
        return
    db.session.add(ConferenciaLote(
        id_analise=analise.id_analise, versao=versao, assinatura=assinatura(analise, versao),
        aviso=resultado.telemetria.get("revisao_documentos"),
    ))


def pendencia(analise):
    # Sem um par anexado, não há lote para conferir (relatórios manuais anteriores).
    if not analise.uploads or not analise.indicador or (analise.relatorio and analise.relatorio.publicado):
        return None, None
    if not _instalada():
        return None, "Conferência de compras indisponível. Aplique a migração c48bd7f19e26 e reprocesse."
    versao = analise.indicador.versao_processamento
    registro = db.session.get(ConferenciaLote, (analise.id_analise, versao), populate_existing=True)
    if not registro or registro.assinatura != assinatura(analise, versao):
        return None, "O par atual ainda não passou pela conferência de compras. Reprocesse os dois arquivos."
    if registro.confirmado_em is not None and registro.total_compras == analise.indicador.total_comprado:
        return None, None
    return registro, None


def confirmar(analise, form, id_admin):
    """Retorna o impedimento ou registra a revisão na transação da publicação."""
    registro, motivo = pendencia(analise)
    if not registro:
        return motivo
    if form.get("assinatura_lote") != registro.assinatura:
        return "O lote mudou ou não foi conferido. Reabra o editor e confira os dois arquivos."
    if form.get("confirma_origem") != "1":
        return "Confirme a empresa, filial, período e a identificação de vendas e compras antes de publicar."
    texto = (form.get("total_liquido_compras") or "").strip()
    try:
        # Uma devolução pode tornar as compras do mês negativas.
        informado = (-validacao_pdv.interpretar_valor_digitado(texto[1:]) if texto.startswith("-")
                     else validacao_pdv.interpretar_valor_digitado(texto))
    except validacao_pdv.ValorPdvInvalido:
        return "Informe o total líquido de compras do sistema de origem, em reais e centavos."
    if informado != em_centavos(analise.indicador.total_comprado):
        return "O total líquido de compras diverge do calculado. Confira o fechamento, inclusive os centavos."
    if registro.aviso:
        motivo = " ".join((form.get("justificativa_lote") or "").split())
        if not 12 <= len(motivo) <= 500 or len(motivo.split()) < 2 or "\x00" in motivo:
            return "Justifique a repetição de documento e item em 12 a 500 caracteres, ou corrija o arquivo."
        registro.justificativa = motivo
    registro.total_compras = informado
    registro.id_admin = id_admin
    registro.confirmado_em = agora_utc()
    return None

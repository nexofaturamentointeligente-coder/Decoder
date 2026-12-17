"""Memória do Adaptive Decoder (leiautes, usos e biblioteca global). Só a aplicação web consulta o banco.

Três níveis, nenhum deles dispensa as conferências do motor no uso seguinte:
  1. empresa: os leiautes aprendidos dela (compilador_layout), só dela;
  2. leiaute e origem do PDV: assinatura dos títulos e a origem como hash ("pdv:<16 hex>"), nunca o texto do topo;
  3. biblioteca global (compilador_conhecimento): título feito só de vocabulário do léxico -> campo do ETL, confirmado
     por leiautes CONFIRMADOS de duas ou mais empresas e sem contradição. Nada de valor, nome, produto, documento ou
     texto livre. Só desempata leituras que o título já permite.

preparar() envia ao worker sugestões com tamanho limitado e separa os leiautes por versão e empresa. registrar()
grava a decisão e o vínculo com os bytes do upload na mesma transação. Um mapeamento novo começa provisório.
registrar_recusa() grava a decisão e as invalidações, preservando o envio vigente. Dois arquivos de análises
distintas com evidências fortes por campo e cálculo bem-sucedido podem consolidar o leiaute do decoder. A
biblioteca só oferece associações corroboradas por empresas diferentes. A migração a7c3e9f1b5d8 contém as
quatro tabelas. No PostgreSQL, as travas de transação serializam as gravações na ordem empresa, biblioteca.
A coluna compilador_uso.original é do compilador legado (removido): o decoder nunca a preenche, e o upload novo de um
tipo ainda limpa um original que tenha ficado (_descartar_originais).
"""

import hashlib
import json
import logging
import re
import time
from weakref import WeakKeyDictionary

from sqlalchemy import case, func, inspect, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import aliased

from motor_etl.etl_decoder_contrato import (
    CAMPOS, MAX_CHAVE, MAX_TITULO, OPCIONAIS_VENDAS, VERSAO_PREVIA, assinaturas_normalizadas, chaves_normalizadas,
    plano_valido, versao as versao_decoder,
)
from motor_etl.etl_erros import CODIGO_INFRAESTRUTURA, ETLInputError
from motor_etl.periodos import periodo_do_registro
from extensions import db
from infraestrutura.horario import agora_utc
from models import Analise, CompiladorConhecimento, CompiladorConhecimentoEmpresa, CompiladorLayout, CompiladorUso

logger = logging.getLogger(__name__)

_REVERIFICAR_ESQUEMA_SEGUNDOS = 30
_esquema_por_engine: "WeakKeyDictionary" = WeakKeyDictionary()
# O request.json do processo isolado tem teto de 16 KiB (etl_runtime._run_job): a memória e a biblioteca dividem.
_ORCAMENTO_DA_MEMORIA = 9_000
_ORCAMENTO_DA_BIBLIOTECA = 3_000
_MAX_LEIAUTES = 200
_EMPRESAS_PARA_CONFIRMAR = 2
_CAMPOS = {tipo: frozenset(campos | {"situacao"}) for tipo, campos in CAMPOS.items()}
_BASES = frozenset({"nativo", "titulo", "titulo_fraco"})
_BASES_DO_TITULO = frozenset({"titulo", "titulo_fraco"})   # só estas dizem algo do título (vão à biblioteca)
_RE_SHA256 = re.compile(r"[0-9a-f]{64}")
_RE_CHAVE = re.compile(rf"[a-z0-9 ]{{1,{MAX_CHAVE}}}(?:#[0-9]{{1,4}})?")
_RE_PDV = re.compile(r"pdv:[0-9a-f]{16}")
_MAX_EVIDENCIAS = 262_144
_VIGENTES = ("APROVADO", "CONFIRMADO")
_TABELAS = (CompiladorLayout, CompiladorUso, CompiladorConhecimento, CompiladorConhecimentoEmpresa)


def esquema_disponivel(sessao=None) -> bool:
    """As tabelas da revisão a7c3e9f1b5d8 existem neste banco (como validacao_pdv.esquema_validacao_pdv_
    disponivel: a presença fica fixa por engine; a ausência é reavaliada a cada 30 s)."""
    sessao = sessao or db.session
    engine = sessao.get_bind()
    estado = _esquema_por_engine.get(engine)
    if estado is True:
        return True
    if estado is not None and time.monotonic() - estado < _REVERIFICAR_ESQUEMA_SEGUNDOS:
        return False
    inspetor = inspect(sessao.connection())
    if all(inspetor.has_table(modelo.__tablename__) for modelo in _TABELAS):
        _esquema_por_engine[engine] = True
        return True
    _esquema_por_engine[engine] = time.monotonic()
    return False


def preparar(id_empresa: int, tipo: str, *, id_analise: int | None = None):
    """Pedido obrigatório para o envio de Vendas ou Compras da empresa.
    `id_analise` fica no envelope para registrar_recusa (a análise já conferida pela rota)."""
    if tipo not in _CAMPOS:
        raise ETLInputError("tipo", "Tipo de relatório inválido.")
    if not esquema_disponivel():
        raise ETLInputError(CODIGO_INFRAESTRUTURA, "A memória do decodificador está indisponível para registrar o envio.")
    leiautes = db.session.execute(
        select(CompiladorLayout.id_layout, CompiladorLayout.versao, CompiladorLayout.assinatura,
               CompiladorLayout.assinatura_conjunto, CompiladorLayout.mapeamento, CompiladorLayout.identificacao_pdv)
        .where(CompiladorLayout.id_empresa == id_empresa, CompiladorLayout.tipo_relatorio == tipo,
               CompiladorLayout.estado.in_(_VIGENTES), CompiladorLayout.versao_compilador == versao_decoder())
        .order_by(CompiladorLayout.ultimo_uso_em.desc(), CompiladorLayout.id_layout.desc())
        .limit(_MAX_LEIAUTES)
    ).all()
    memoria, tamanho = [], 0
    for leiaute in leiautes:
        mapa = _mapa_do_leiaute(leiaute)
        if mapa is None:
            continue
        item = {"id": leiaute.id_layout, "versao": leiaute.versao, "assinatura": leiaute.assinatura,
                "assinatura_conjunto": leiaute.assinatura_conjunto, "mapeamento": mapa,
                "identificacao_pdv": leiaute.identificacao_pdv}
        custo = len(json.dumps(item, ensure_ascii=True)) + 2
        if tamanho + custo > _ORCAMENTO_DA_MEMORIA:
            continue
        tamanho += custo
        memoria.append(item)
    pedido = {"tipo": tipo, "memoria": memoria, "biblioteca": _biblioteca(tipo)}
    return {"pedido": pedido, "id_empresa": id_empresa,
            "tipo": tipo, "id_analise": id_analise}


def nome_do_upload(id_analise, tipo, sha, extensao, compilacao):
    """Todos os novos envios têm um plano vinculado ao SHA-256 completo."""
    if not compilacao or compilacao.get("tipo") != tipo or compilacao.get("id_analise") != id_analise:
        raise _erro_vinculo()
    return f"analise_{id_analise}_{tipo}_decoder_{sha}.{extensao}"


def _erro_vinculo():
    return ETLInputError(CODIGO_INFRAESTRUTURA, "Não foi possível conferir o vínculo entre o arquivo e o mapeamento validado.")


def _assinatura_do_vinculo(plano, id_empresa, id_analise, sha_recebido, sha_liberado, recodificadas,
                           campos_conferidos, periodo=None):
    vinculo = [plano, id_empresa, id_analise, sha_recebido, sha_liberado]
    if plano["versao"] != VERSAO_PREVIA:
        vinculo.extend((recodificadas, campos_conferidos))
        if periodo is not None:  # preservar as assinaturas anteriores à conferência do período
            vinculo.append(periodo)
    dados = json.dumps(vinculo,
                       sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(dados.encode()).hexdigest()


def _ler_registro_do_decoder(uso):
    try:
        registro = json.loads(uso.mapeamento)
        plano = registro["plano"]
    except (KeyError, TypeError, ValueError):
        raise _erro_vinculo() from None
    if (not plano_valido(plano, uso.tipo_relatorio) or plano["versao"] != uso.versao_compilador
            or plano["adaptado"] != (uso.decisao == "APROVADO")
            or not isinstance(uso.sha256_original, str) or not _RE_SHA256.fullmatch(uso.sha256_original)):
        raise _erro_vinculo()
    if plano["versao"] == VERSAO_PREVIA and "assinatura_vinculo" not in registro:
        return registro
    if registro.get("assinatura_vinculo") != _assinatura_do_vinculo(
            plano, uso.id_empresa, uso.id_analise, uso.sha256_original, uso.sha256_template, uso.celulas_recodificadas,
            registro.get("campos_conferidos"), registro.get("periodo")):
        raise _erro_vinculo()
    return registro


def _registros_dos_uploads(analise, uploads):
    """Confere os vínculos imutáveis dos arquivos vigentes da análise."""
    for upload in uploads:
        if not re.match(r"^db:analise_\d+_(VENDAS|COMPRAS)_decoder_", upload.caminho_arquivo or ""):
            continue
        tipo, sha = upload.tipo_relatorio, upload.hash_arquivo
        if (upload.id_analise != analise.id_analise or not isinstance(sha, str) or not _RE_SHA256.fullmatch(sha)
                or tipo not in _CAMPOS or not isinstance(upload.extensao_arquivo, str)
                or upload.caminho_arquivo != f"db:analise_{analise.id_analise}_{tipo}_decoder_{sha}.{upload.extensao_arquivo.lower()}"):
            raise _erro_vinculo()
        uso = db.session.scalar(select(CompiladorUso).where(
            CompiladorUso.id_empresa == analise.id_empresa, CompiladorUso.id_analise == analise.id_analise,
            CompiladorUso.tipo_relatorio == tipo, CompiladorUso.sha256_template == sha,
            CompiladorUso.versao_compilador.startswith("decoder "),
            CompiladorUso.decisao.in_(("APROVADO", "NATIVO")),
        ).order_by(CompiladorUso.id_uso.desc()).limit(1))
        if uso is None:
            raise _erro_vinculo()
        registro = _ler_registro_do_decoder(uso)
        yield tipo, sha, registro


def planos_dos_uploads(analise, uploads):
    return {tipo: {"sha256": sha, "plano": registro["plano"]}
            for tipo, sha, registro in _registros_dos_uploads(analise, uploads)}


def periodos_dos_uploads(analise, uploads):
    """Só um uso assinado com o período serve como evidência. Nunca o leiaute compartilhado."""
    return {tipo: periodo_do_registro(registro["periodo"])
            for tipo, _, registro in _registros_dos_uploads(analise, uploads)
            if registro["plano"]["versao"] != VERSAO_PREVIA and "periodo" in registro}


def _biblioteca(tipo: str) -> dict:
    """{título: campo} da biblioteca global: confirmado por duas ou mais empresas e contradito por nenhuma."""
    confirma = func.sum(case((CompiladorConhecimentoEmpresa.papel == "CONFIRMA", 1), else_=0))
    contradiz = func.sum(case((CompiladorConhecimentoEmpresa.papel == "CONTRADIZ", 1), else_=0))
    outro = aliased(CompiladorConhecimento)
    outro_voto = aliased(CompiladorConhecimentoEmpresa)
    concorrente = (select(outro.id_conhecimento)
                   .join(outro_voto, outro_voto.id_conhecimento == outro.id_conhecimento)
                   .where(outro.tipo_relatorio == tipo, outro.titulo == CompiladorConhecimento.titulo,
                          outro.campo != CompiladorConhecimento.campo, outro_voto.papel == "CONFIRMA")
                   .exists())
    linhas = db.session.execute(
        select(CompiladorConhecimento.titulo, CompiladorConhecimento.campo)
        .join(CompiladorConhecimentoEmpresa,
              CompiladorConhecimentoEmpresa.id_conhecimento == CompiladorConhecimento.id_conhecimento)
        .where(CompiladorConhecimento.tipo_relatorio == tipo, ~concorrente)
        .group_by(CompiladorConhecimento.id_conhecimento, CompiladorConhecimento.titulo, CompiladorConhecimento.campo)
        .having(confirma >= _EMPRESAS_PARA_CONFIRMAR, contradiz == 0)
        .order_by(CompiladorConhecimento.titulo)
    ).all()
    biblioteca, tamanho = {}, 0
    campos = _CAMPOS[tipo] | (OPCIONAIS_VENDAS if tipo == "VENDAS" else set())
    for titulo, campo in linhas:
        if campo not in campos or not titulo_generico(titulo):
            continue
        tamanho += len(titulo) + len(campo) + 8
        if tamanho > _ORCAMENTO_DA_BIBLIOTECA:
            break
        biblioteca[titulo] = campo
    return biblioteca


def _texto(valor, limite: int):
    return valor[:limite] if isinstance(valor, str) else None


def _relatorio_conferido(relatorio, tipo: str):
    """O relatório do compilador como o banco o recebe, ou None se algo não tiver a forma esperada."""
    if not isinstance(relatorio, dict) or relatorio.get("decisao") not in ("NATIVO", "APROVADO", "RECUSADO"):
        return None
    invalidar = []
    if not isinstance(relatorio.get("invalidar") or [], list):
        return None
    for item in relatorio.get("invalidar") or []:
        if not isinstance(item, dict) or type(item.get("id")) is not int:
            return None
        invalidar.append((item["id"], _texto(item.get("motivo"), 300) or "contradito pelo conteúdo"))
    recodificadas = relatorio.get("celulas_recodificadas")
    conferido = {"decisao": relatorio["decisao"], "invalidar": invalidar[:10],
                 "versao": _texto(relatorio.get("versao"), 80) or "?",
                 "mensagem": _texto(relatorio.get("mensagem"), 300),
                 # O que vai ao banco: a explicação sem texto de célula (motor.Recusa.registro).
                 "motivo": _texto(relatorio.get("motivo"), 300),
                 "identificacao_pdv": relatorio.get("identificacao_pdv"),
                 "celulas_recodificadas": recodificadas if type(recodificadas) is int and recodificadas >= 0 else None}
    if relatorio["decisao"] != "APROVADO":
        return conferido
    mapeamento, titulos, bases = relatorio.get("mapeamento"), relatorio.get("titulos"), relatorio.get("bases") or {}
    id_layout, pdv = relatorio.get("id_layout"), relatorio.get("identificacao_pdv")
    campos = _CAMPOS[tipo] | (OPCIONAIS_VENDAS if tipo == "VENDAS" else set())
    if (relatorio.get("origem") not in ("MEMORIA", "INVESTIGACAO")
            or (id_layout is not None and type(id_layout) is not int)
            or not all(isinstance(relatorio.get(k), str) and _RE_SHA256.fullmatch(relatorio[k])
                       for k in ("assinatura", "assinatura_conjunto"))
            or not isinstance(mapeamento, dict) or not 0 < len(mapeamento) <= 64
            or not all(isinstance(k, str) and _RE_CHAVE.fullmatch(k) and isinstance(v, str) and v in campos
                       for k, v in mapeamento.items())
            or not isinstance(bases, dict)
            or not all(isinstance(k, str) and k in mapeamento and isinstance(v, str) and v in _BASES
                       for k, v in bases.items())
            or not isinstance(titulos, list) or len(titulos) > 1024
            or not all(isinstance(t, str) and len(t) <= MAX_TITULO for t in titulos)
            or (pdv is not None and not (isinstance(pdv, str) and _RE_PDV.fullmatch(pdv)))):
        return None
    evidencias = relatorio.get("evidencias")
    evidencias = json.dumps(evidencias if isinstance(evidencias, list) else [], ensure_ascii=False)
    if len(evidencias) > _MAX_EVIDENCIAS:
        evidencias = "[]"
    conferido.update(origem=relatorio["origem"], id_layout=id_layout, assinatura=relatorio["assinatura"],
                     assinatura_conjunto=relatorio["assinatura_conjunto"], mapeamento=mapeamento, bases=bases,
                     titulos=json.dumps(titulos, ensure_ascii=False), evidencias=evidencias, identificacao_pdv=pdv)
    return conferido


def _conferir_envelope(compilacao):
    """(relatório conferido, tipo, empresa) ou None se o pedido ou a resposta for inválido."""
    if not isinstance(compilacao, dict) or not isinstance(compilacao.get("pedido"), dict):
        return None
    tipo, id_empresa = compilacao.get("tipo"), compilacao.get("id_empresa")
    if tipo not in _CAMPOS or type(id_empresa) is not int:
        return None
    bruto = compilacao.get("relatorio")
    relatorio = _relatorio_conferido(bruto, tipo)
    if relatorio is not None:
        pedido = compilacao["pedido"]
        pdv = relatorio["identificacao_pdv"]
        oferecidos = {item["id"] for item in pedido.get("memoria", []) if isinstance(item, dict)
                      and type(item.get("id")) is int and item.get("identificacao_pdv") in (None, pdv)}
        if (bruto.get("versao") != versao_decoder() or bruto.get("tipo") != tipo or pedido.get("tipo") != tipo
                or (pdv is not None and not (isinstance(pdv, str) and _RE_PDV.fullmatch(pdv)))
                or relatorio["celulas_recodificadas"] is None
                or any(id_layout not in oferecidos for id_layout, _ in relatorio["invalidar"])):
            return None
        if relatorio["decisao"] != "RECUSADO":
            plano = bruto.get("plano")
            if (not plano_valido(plano, tipo)
                    or plano["versao"] != relatorio["versao"]
                    or plano["adaptado"] != (relatorio["decisao"] == "APROVADO")):
                return None
            relatorio["plano"] = plano
            if "periodo" in bruto:
                periodo_do_registro(bruto["periodo"])
                relatorio["periodo"] = bruto["periodo"]
            if plano["adaptado"]:
                if (bruto.get("assinatura") != plano["assinatura"] or not _associacoes_do_plano(bruto)
                        or (relatorio["origem"] == "MEMORIA" and relatorio["id_layout"] not in oferecidos)):
                    return None
    if relatorio is None:
        if compilacao.get("relatorio") is not None:
            logger.warning("NEXO Universal Compiler: relatório do processo isolado fora do formato (empresa %s).",
                           id_empresa)
        return None
    return relatorio, tipo, id_empresa


def _associacoes_do_plano(relatorio):
    """A prova privada, as assinaturas e o plano usado pelo ETL devem descrever as mesmas colunas."""
    ordem, conjunto, titulos = assinaturas_normalizadas(relatorio["titulos"])
    if (ordem != relatorio["assinatura"] or conjunto != relatorio["assinatura_conjunto"]
            or relatorio.get("linha_cabecalho") != relatorio["plano"]["linha"]
            or set((relatorio.get("bases") or {}).keys()) != relatorio["mapeamento"].keys()):
        return False
    plano = relatorio["plano"]
    chaves = chaves_normalizadas(titulos)
    posicoes = {j: campo for campo, j in plano["mapa"].items() if campo != "lucro"}
    posicoes.update({j: campo for campo, j in plano["opcionais"].items()})
    posicoes.update({j: "situacao" for j in plano["situacao"]})
    return (all(j in chaves for j in posicoes)
            and {chaves[j]: campo for j, campo in posicoes.items()} == relatorio["mapeamento"])


def _travar(nome: str) -> None:
    """Trava consultiva até o fim da transação (pg_advisory_xact_lock, como contract_admin e o Raio-X): duas
    gravações da mesma empresa, ou duas que mexem na biblioteca, esperam uma pela outra em vez de colidir na restrição
    única e perder o registro. Sempre na ordem "empresa:<id>" -> "biblioteca". No SQLite, nada: o banco já serializa
    as escritas."""
    if db.session.get_bind().dialect.name != "postgresql":
        return
    chave = int.from_bytes(hashlib.sha256(f"nexo-compilador:{nome}".encode()).digest()[:8], "big", signed=True)
    db.session.execute(select(func.pg_advisory_xact_lock(chave)))


def _em_savepoint(id_empresa, gravar) -> None:
    db.session.flush()  # pendência do chamador falha aqui, com o erro real, e não como "memória não gravada"
    try:
        with db.session.begin_nested():
            if not esquema_disponivel():
                return
            gravar()
            db.session.flush()
    except SQLAlchemyError as erro:
        _esquema_por_engine.pop(db.session.get_bind(), None)
        logger.warning("NEXO Universal Compiler: memória não gravada (empresa %s): %s.", id_empresa,
                       type(erro).__name__)


def registrar(compilacao, *, id_analise: int, sha256_template: str, tipo: str | None = None) -> None:
    """Grava na transação do upload. Uma falha no plano desfaz também a substituição do arquivo."""
    conferido = _conferir_envelope(compilacao)
    if (conferido is None or conferido[0]["decisao"] == "RECUSADO"
            or compilacao["id_analise"] != id_analise or tipo != compilacao["tipo"]
            or not isinstance(compilacao.get("sha256_original"), str)
            or not _RE_SHA256.fullmatch(compilacao["sha256_original"])
            or not isinstance(sha256_template, str) or not _RE_SHA256.fullmatch(sha256_template)):
        raise _erro_vinculo()
    # Este registro é uma entrada obrigatória no processamento futuro. A rota
    # reverte a troca de arquivo se a gravação ou o commit do plano falhar.
    relatorio, tipo, id_empresa = conferido
    if id_empresa != db.session.scalar(select(Analise.id_empresa).where(Analise.id_analise == id_analise)):
        raise _erro_vinculo()
    _gravar(relatorio, tipo=tipo, id_empresa=id_empresa, id_analise=id_analise,
            sha256_original=compilacao["sha256_original"], sha256_template=sha256_template)
    db.session.flush()


def registrar_recusa(compilacao) -> None:
    """Upload bloqueado pela recusa do compilador, depois do rollback do upload: grava e confirma (commit próprio) a
    recusa, sem o arquivo, e as invalidações que ela trouxe. O upload válido anterior não é tocado. Nunca levanta."""
    conferido = _conferir_envelope(compilacao)
    if conferido is None or conferido[0]["decisao"] != "RECUSADO" or not compilacao.get("id_analise"):
        return
    relatorio, tipo, id_empresa = conferido
    id_analise = compilacao["id_analise"]

    def gravar():
        if id_empresa != db.session.scalar(
                select(Analise.id_empresa).where(Analise.id_analise == id_analise)):
            return
        _travar(f"empresa:{id_empresa}")
        agora = agora_utc()
        _aplicar_invalidacoes(relatorio, tipo=tipo, id_empresa=id_empresa, agora=agora)
        db.session.add(CompiladorUso(
            id_empresa=id_empresa, id_analise=id_analise, tipo_relatorio=tipo, decisao="RECUSADO",
            sha256_original=compilacao.get("sha256_original") or "0" * 64,
            motivo=(relatorio["motivo"] or "relatório recusado")[:300],
            celulas_recodificadas=relatorio["celulas_recodificadas"], versao_compilador=relatorio["versao"],
            criado_em=agora))
    try:
        _em_savepoint(id_empresa, gravar)
        db.session.commit()
    except SQLAlchemyError as erro:
        db.session.rollback()
        logger.warning("NEXO Universal Compiler: recusa não registrada (empresa %s): %s.", id_empresa,
                       type(erro).__name__)


def aviso(compilacao) -> str:
    """Frase do aviso de sucesso do upload quando o decoder reconheceu os títulos (o nativo segue sem frase)."""
    relatorio = (compilacao or {}).get("relatorio") or {}
    if relatorio.get("decisao") != "APROVADO":
        return ""
    return " O NEXO Adaptive Decoder reconheceu os títulos do relatório."


def _vigentes(id_empresa: int, tipo: str, **filtro):
    consulta = select(CompiladorLayout).where(CompiladorLayout.id_empresa == id_empresa,
                                              CompiladorLayout.tipo_relatorio == tipo)
    for coluna, valor in filtro.items():
        consulta = consulta.where(getattr(CompiladorLayout, coluna) == valor)
    return db.session.scalars(consulta.with_for_update()).all()


def _mapa_do_leiaute(leiaute):
    try:
        mapa = json.loads(leiaute.mapeamento)
    except (TypeError, ValueError):
        return None
    return mapa if isinstance(mapa, dict) else None


def _invalidar(leiaute, agora, motivo: str) -> None:
    leiaute.estado, leiaute.invalidado_em, leiaute.motivo_invalidacao = "INVALIDADO", agora, motivo[:300]
    # O que este leiaute ensinou à biblioteca global deixa de valer: a empresa passa a contradizer.
    _contradizer(leiaute, agora)


def _aplicar_invalidacoes(relatorio, *, tipo, id_empresa, agora) -> None:
    for id_layout, motivo in relatorio["invalidar"]:
        for leiaute in _vigentes(id_empresa, tipo, id_layout=id_layout):
            if (leiaute.estado not in _VIGENTES or leiaute.versao_compilador != relatorio["versao"]
                    or leiaute.identificacao_pdv not in (None, relatorio["identificacao_pdv"])):
                continue
            _invalidar(leiaute, agora, motivo)


def _descartar_originais(id_analise: int, tipo: str) -> None:
    """O original guardado é só o do upload vigente do tipo na análise: o upload novo tira os anteriores."""
    db.session.execute(update(CompiladorUso).where(
        CompiladorUso.id_analise == id_analise, CompiladorUso.tipo_relatorio == tipo,
        CompiladorUso.original.is_not(None)).values(original=None))


def _gravar(relatorio: dict, *, tipo: str, id_empresa: int, id_analise: int, sha256_original: str,
            sha256_template: str) -> None:
    _travar(f"empresa:{id_empresa}")
    agora = agora_utc()
    _aplicar_invalidacoes(relatorio, tipo=tipo, id_empresa=id_empresa, agora=agora)
    _descartar_originais(id_analise, tipo)
    leiaute = None
    if relatorio["decisao"] == "APROVADO":
        leiaute = _leiaute_do_uso(relatorio, tipo=tipo, id_empresa=id_empresa, agora=agora)
    aprovado = relatorio["decisao"] == "APROVADO"
    campos_conferidos = aprovado and _evidencias_do_decoder(relatorio)
    registro = {
        "plano": relatorio["plano"],
        "assinatura_vinculo": _assinatura_do_vinculo(relatorio["plano"], id_empresa, id_analise,
                                                     sha256_original, sha256_template,
                                                     relatorio["celulas_recodificadas"], campos_conferidos,
                                                     relatorio.get("periodo")),
        "campos_conferidos": campos_conferidos,
    }
    if "periodo" in relatorio:
        registro["periodo"] = relatorio["periodo"]
    mapeamento_do_uso = json.dumps(registro, ensure_ascii=False)
    db.session.add(CompiladorUso(
        id_empresa=id_empresa, id_analise=id_analise, id_layout=leiaute.id_layout if leiaute else None,
        tipo_relatorio=tipo, decisao=relatorio["decisao"], origem=relatorio["origem"] if aprovado else None,
        sha256_original=sha256_original, sha256_template=sha256_template,
        mapeamento=mapeamento_do_uso,
        celulas_recodificadas=relatorio["celulas_recodificadas"],
        versao_compilador=relatorio["versao"], criado_em=agora,
    ))


def _leiaute_do_uso(relatorio: dict, *, tipo: str, id_empresa: int, agora):
    def mesma_origem(leiaute):
        return "plano" not in relatorio or leiaute.identificacao_pdv == relatorio["identificacao_pdv"]

    leiaute = None
    if relatorio["origem"] == "MEMORIA" and relatorio["id_layout"] is not None:
        leiaute = next((l for l in _vigentes(id_empresa, tipo, id_layout=relatorio["id_layout"])
                        if l.estado in _VIGENTES and l.versao_compilador == relatorio["versao"]
                        and mesma_origem(l) and _mapa_do_leiaute(l) == relatorio["mapeamento"]), None)
    mesma_assinatura = []
    if leiaute is None:
        # Investigado (ou o aprendido saiu durante o envio): o mesmo mapeamento da mesma assinatura só conta o uso;
        # um mapeamento diferente substitui o anterior, com a versão seguinte.
        mesma_assinatura = _vigentes(id_empresa, tipo, assinatura=relatorio["assinatura"])
        for anterior in mesma_assinatura:
            if anterior.versao_compilador != relatorio["versao"] or not mesma_origem(anterior):
                continue
            if anterior.estado in _VIGENTES and _mapa_do_leiaute(anterior) == relatorio["mapeamento"]:
                leiaute = anterior
            elif anterior.estado in _VIGENTES:
                _invalidar(anterior, agora, "substituído por um novo mapeamento da mesma estrutura")
    if leiaute is None:
        leiaute = CompiladorLayout(
            id_empresa=id_empresa, tipo_relatorio=tipo, assinatura=relatorio["assinatura"],
            assinatura_conjunto=relatorio["assinatura_conjunto"], identificacao_pdv=relatorio["identificacao_pdv"],
            titulos=relatorio["titulos"], mapeamento=json.dumps(relatorio["mapeamento"], ensure_ascii=False),
            bases=json.dumps(relatorio["bases"], ensure_ascii=False), evidencias=relatorio["evidencias"],
            versao_compilador=relatorio["versao"],
            versao=max((a.versao for a in mesma_assinatura), default=0) + 1, estado="APROVADO", usos=1,
            criado_em=agora, ultimo_uso_em=agora,
        )
        db.session.add(leiaute)
        db.session.flush()
    else:
        leiaute.usos += 1
        leiaute.ultimo_uso_em = agora
    return leiaute


def _evidencias_do_decoder(relatorio):
    """Só promove um layout se cada associação nova tem título forte e perfil observado naquele envio."""
    titulos = chaves_normalizadas(json.loads(relatorio["titulos"]))
    posicoes = {titulo: j for j, titulo in titulos.items()}
    evidencias = json.loads(relatorio["evidencias"])
    observados = {
        (e.get("campo"), e.get("coluna")) for e in evidencias if isinstance(e, dict)
        and e.get("estado") == "APROVADO" and isinstance(e.get("campo"), str)
        and type(e.get("coluna")) is int and isinstance(e.get("perfil"), dict)
        and type(e["perfil"].get("n")) is int and e["perfil"]["n"] >= 2
    }
    novos = [(titulo, campo) for titulo, campo in relatorio["mapeamento"].items()
             if relatorio["bases"].get(titulo) != "nativo"]
    return bool(novos) and all(
        relatorio["bases"].get(titulo) == "titulo" and (campo, posicoes[titulo]) in observados
        for titulo, campo in novos)


def _repetiu_processamento_conferido(leiaute, uso):
    """Dois arquivos distintos, em análises distintas, com evidência por campo para a mesma versão."""
    try:
        registro = _ler_registro_do_decoder(uso)
    except ETLInputError:
        return False
    if registro.get("campos_conferidos") is not True:
        return False
    try:
        evidencias = json.loads(leiaute.evidencias)
    except (TypeError, ValueError):
        return False  # linha corrompida ou adulterada: sem evidência, e o processamento segue
    if not isinstance(evidencias, list):
        return False
    anterior = next((e for e in evidencias if isinstance(e, dict)
                     and {"sha256_processado_decoder", "sha256_recebido", "id_analise_processada"} <= e.keys()), None)
    if anterior:
        return (anterior["sha256_processado_decoder"] != uso.sha256_template
                and anterior["sha256_recebido"] != uso.sha256_original
                and anterior["id_analise_processada"] != uso.id_analise)
    evidencias.append({"sha256_processado_decoder": uso.sha256_template, "sha256_recebido": uso.sha256_original,
                       "id_analise_processada": uso.id_analise})
    leiaute.evidencias = json.dumps(evidencias, ensure_ascii=False)
    return False


def confirmar_processamento(id_analise: int, uploads, conferencia_pdv=None) -> None:
    """Registra o cálculo bem-sucedido como evidência de aprendizagem na transação do processamento."""
    if not uploads:
        return
    if isinstance(conferencia_pdv, dict) and conferencia_pdv.get("status") == "DIVERGENTE_PDV":
        return

    def gravar():
        agora = agora_utc()
        for upload in uploads:
            if not re.match(r"^db:analise_\d+_(VENDAS|COMPRAS)_decoder_", getattr(upload, "caminho_arquivo", "") or ""):
                continue
            uso = db.session.scalar(
                select(CompiladorUso).where(
                    CompiladorUso.id_analise == id_analise, CompiladorUso.tipo_relatorio == upload.tipo_relatorio,
                    CompiladorUso.sha256_template == upload.hash_arquivo, CompiladorUso.decisao == "APROVADO",
                    CompiladorUso.versao_compilador == versao_decoder())
                .order_by(CompiladorUso.id_uso.desc()).limit(1))
            if uso is None or uso.id_layout is None:
                continue
            _travar(f"empresa:{uso.id_empresa}")
            leiaute = db.session.get(CompiladorLayout, uso.id_layout, with_for_update=True, populate_existing=True)
            if (leiaute is None or leiaute.estado not in _VIGENTES or leiaute.id_empresa != uso.id_empresa
                    or leiaute.tipo_relatorio != uso.tipo_relatorio or leiaute.versao_compilador != uso.versao_compilador):
                continue
            if not _repetiu_processamento_conferido(leiaute, uso):
                continue
            if leiaute.estado == "APROVADO":
                leiaute.estado, leiaute.confirmado_em = "CONFIRMADO", agora
            _confirmar_na_biblioteca(leiaute, agora)
    _em_savepoint(None, gravar)


def titulo_generico(titulo: str) -> bool:
    """Título que pode ir à biblioteca global: só palavras inteiras do vocabulário (ou abreviações dele), sem
    dígito, sem repetição ("#") e curto. Flexão, abreviação gerada e partes não bastam: é por elas que sobrenome
    ("Costa" lido como "costo") e produto ("Leite") passariam."""
    from nexo_compiler import lexico as L
    if not titulo or "#" in titulo or len(titulo) > 120 or any(c.isdigit() for c in titulo):
        return False
    termos = L.tokens_do_titulo(titulo)
    k = L.conhecimento()
    return bool(termos) and any(termo not in k.vazias for termo in termos) and all(
        termo in k.vazias or termo in k.palavras or termo in k.abreviacoes for termo in termos)


def _itens_da_biblioteca(leiaute):
    try:
        bases = json.loads(leiaute.bases or "{}")
    except (TypeError, ValueError):
        bases = {}  # linha corrompida ou adulterada: não ensina nem contradiz nada na biblioteca
    if not isinstance(bases, dict):
        bases = {}
    mapeamento = _mapa_do_leiaute(leiaute) or {}
    return [(titulo, campo) for titulo, campo in mapeamento.items()
            if bases.get(titulo) in _BASES_DO_TITULO and campo != "situacao" and titulo_generico(titulo)]


def _marcar(conhecimento, id_empresa: int, papel: str, agora) -> None:
    vinculo = db.session.get(CompiladorConhecimentoEmpresa, (conhecimento.id_conhecimento, id_empresa),
                             populate_existing=True)
    if vinculo is None:
        db.session.add(CompiladorConhecimentoEmpresa(id_conhecimento=conhecimento.id_conhecimento,
                                                     id_empresa=id_empresa, papel=papel, atualizado_em=agora))
    elif vinculo.papel != papel and not (vinculo.papel == "CONTRADIZ" and papel == "CONFIRMA"):
        vinculo.papel, vinculo.atualizado_em = papel, agora   # contradição não volta a confirmação sozinha
    else:
        return
    conhecimento.versao += 1
    conhecimento.atualizado_em = agora


def _confirmar_na_biblioteca(leiaute, agora) -> None:
    _travar("biblioteca")
    for titulo, campo in _itens_da_biblioteca(leiaute):
        mesmo_titulo = db.session.scalars(select(CompiladorConhecimento).where(
            CompiladorConhecimento.tipo_relatorio == leiaute.tipo_relatorio,
            CompiladorConhecimento.titulo == titulo).with_for_update().execution_options(populate_existing=True)).all()
        item = next((c for c in mesmo_titulo if c.campo == campo), None)
        if item is None:
            item = CompiladorConhecimento(tipo_relatorio=leiaute.tipo_relatorio, titulo=titulo, campo=campo, versao=1,
                                          versao_compilador=leiaute.versao_compilador, criado_em=agora,
                                          atualizado_em=agora)
            db.session.add(item)
            db.session.flush()
            db.session.add(CompiladorConhecimentoEmpresa(id_conhecimento=item.id_conhecimento,
                                                         id_empresa=leiaute.id_empresa, papel="CONFIRMA",
                                                         atualizado_em=agora))
        else:
            _marcar(item, leiaute.id_empresa, "CONFIRMA", agora)
        for outro in mesmo_titulo:
            if outro is not item:  # o mesmo título com outro campo: esta empresa o contradiz
                _marcar(outro, leiaute.id_empresa, "CONTRADIZ", agora)


def _contradizer(leiaute, agora) -> None:
    if leiaute.estado != "INVALIDADO" or not leiaute.bases:
        return
    _travar("biblioteca")
    for titulo, campo in _itens_da_biblioteca(leiaute):
        item = db.session.scalar(select(CompiladorConhecimento).where(
            CompiladorConhecimento.tipo_relatorio == leiaute.tipo_relatorio, CompiladorConhecimento.titulo == titulo,
            CompiladorConhecimento.campo == campo).with_for_update().execution_options(populate_existing=True))
        if item is not None and db.session.get(CompiladorConhecimentoEmpresa,
                                               (item.id_conhecimento, leiaute.id_empresa)) is not None:
            _marcar(item, leiaute.id_empresa, "CONTRADIZ", agora)

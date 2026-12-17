"""
NEXO - Planos e Raio-X de entrada (blueprint `onboarding`)
===========================================================
Rotas (todas exigem login de CLIENTE; o acesso por plano vem de entitlements):
  GET  /onboarding/diagnostico             → Raio-X do PDV: envio e último resultado (raio_x_entrada)
  POST /onboarding/diagnostico             → lê os relatórios e volta ao GET (raio_x_entrada)
  GET  /onboarding/diagnostico/auditoria   → auditoria de custos e de precificação (auditoria_abaixo_custo)
  GET  /onboarding/planos                  → níveis, funcionalidades e como mudar de plano
  GET  /api/onboarding/diagnostico         → último Raio-X em JSON (raio_x_entrada)
  POST /api/onboarding/diagnostico         → lê os relatórios e devolve o Raio-X em JSON, 201
  GET  /api/onboarding/diagnostico/auditoria → auditoria em JSON; 403 com o plano necessário

Regras:
  - O cálculo roda no processo isolado do ETL (raio_x.py); os arquivos não são guardados,
    só o resultado, um por empresa (raio_x_servico.py).
  - O que o plano não libera sai do resultado antes do template e do JSON
    (raio_x_servico.visao): o desfoque da tela é desenho sobre um marcador.
  - Mesma vaga única de upload/processamento das análises (etl_uploads.vaga_de_entrada) e
    limite de 10 envios por hora por usuário, somando a página e a API. Com a vaga ocupada
    (a de entrada ou a do processo isolado, etl_runtime), a API responde 503 com Retry-After
    e a página avisa para enviar de novo; nada é gravado.
"""

from flask import Blueprint, current_app, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy.exc import SQLAlchemyError

from blueprints.cliente import cliente_required
from contratos.contract_policy import ESTADO_ATIVA, obter_situacao_contratual
from comercial import entitlements
from comercial.entitlements import requer_funcionalidade
from motor_etl.etl_erros import ETLInputError
from motor_etl.etl_runtime import memoria_do_raio_x
from nexo_compiler import memoria
from motor_etl.etl_uploads import MENSAGEM_OCUPADO as _MENSAGEM_VAGA, deduzir_cota, vaga_de_entrada
from extensions import chave_limite_usuario, db, limiter
from infraestrutura.horario import BRASILIA, instante_utc
from raio_x import plano_acao
from raio_x import raio_x_regras
from raio_x import raio_x_apresentacao
from raio_x import raio_x_servico
from comunicacao import whatsapp_service

onboarding_bp = Blueprint("onboarding", __name__)

# Página e API somam o mesmo limite: cada envio ocupa o processo isolado por até 2 minutos.
# A recusa por vaga ocupada não gasta a cota (etl_uploads.deduzir_cota).
limite_raio_x = limiter.shared_limit("10 per hour", scope="raio-x", key_func=chave_limite_usuario,
                                     deduct_when=deduzir_cota)

MENSAGEM_OCUPADO = _MENSAGEM_VAGA
# Só na página: depois do redirecionamento o campo de arquivos volta vazio. A API (JSON) usa a de cima.
MENSAGEM_OCUPADO_PAGINA = MENSAGEM_OCUPADO + " Ao tentar de novo, selecione os relatórios outra vez."
ESPERA_SEGUNDOS = 30
# Código do etl_runtime quando a vaga do processo isolado (_ADMISSION) está ocupada: a resposta é
# a mesma da vaga de entrada (etl_uploads._UPLOAD_ADMISSION).
CODIGO_OCUPADO = "busy"


@onboarding_bp.after_request
def _cabecalhos_api(resposta):
    """JSON com dados da empresa: sem cache e sem MIME sniffing, como a API do NexoBot."""
    if request.path.startswith("/api/"):
        resposta.headers["Cache-Control"] = "no-store"
        resposta.headers["X-Content-Type-Options"] = "nosniff"
    return resposta


def _erro_json(mensagem: str, status: int, **extra):
    return jsonify(erro=mensagem, resposta=mensagem, fonte="local", acao=None, destino=None, **extra), status


def _ocupado_json():
    """503 com Retry-After: a fila de espera do cliente. A vaga costuma liberar em segundos
    (no máximo 2 minutos)."""
    resposta, status = _erro_json(MENSAGEM_OCUPADO, 503)
    resposta.headers["Retry-After"] = str(ESPERA_SEGUNDOS)
    return resposta, status


# =====================================================================
# Contexto comum
# =====================================================================
def _plano_info(nivel):
    return None if nivel is None else {"codigo": nivel.codigo, "nome": nivel.nome}


def _recomendacao_atual(bruto: dict, dados) -> dict:
    """A recomendação com as regras e os textos de hoje. raio_x.recomendar é pura e só lê o resultado gravado: o
    Raio-X já gravado também mostra os motivos de 14/11/2026 (custo a confirmar à parte, sem jargão), com a mesma
    contagem de margem negativa da tela, e o plano sugerido continua o mesmo. Se faltar algum campo (Raio-X antigo
    ou JSON editado), fica a recomendação gravada."""
    prata = dados.nivel("PRATA")
    try:
        return raio_x_regras.recomendar(bruto, prata.limite_historico_meses if prata is not None else None)
    except (KeyError, TypeError, ValueError, AttributeError, ZeroDivisionError):
        return bruto["recomendacao"]


def _plano_de_acao(visao: dict, bruto: dict, linha) -> dict | None:
    """O período, o ritmo e o Plano de Ação (12 meses) das duas páginas (Etapa 2, 14/11/2026), cortados na data do
    Raio-X (horário de Brasília). Só leitura do resultado: uma falha aqui (um JSON gravado fora do formato) não
    derruba a página, que abre sem o plano, como abria antes dele."""
    try:
        return plano_acao.preparar(visao, bruto, instante_utc(linha.gerado_em).astimezone(BRASILIA).date())
    except (ArithmeticError, KeyError, TypeError, ValueError, AttributeError) as erro:
        current_app.logger.warning("Plano de Ação não montado (%s).", type(erro).__name__)
        return None


def _evolucao(id_empresa: int, liberadas: frozenset) -> dict | None:
    """O painel Evolução & Conquistas (Etapa 3, 14/11/2026) no Plano de Ação. Só leitura: uma falha aqui (banco ou um
    retrato fora do formato) não derruba a página, que abre sem o painel."""
    try:
        return raio_x_servico.evolucao_da_empresa(id_empresa, liberadas)
    except SQLAlchemyError as erro:
        # Tabela removida ou conexão perdida: desfaz, e as próximas leituras conferem de novo os esquemas.
        current_app.logger.warning("Evolução não montada (%s).", type(erro).__name__)
        try:
            db.session.rollback()
            raio_x_servico.esquecer_fechamentos()
            entitlements.esquecer_esquema_planos()
        except Exception:  # noqa: BLE001 - a página precisa sair mesmo com o banco fora
            pass
    except (ArithmeticError, KeyError, TypeError, ValueError, AttributeError) as erro:
        current_app.logger.warning("Evolução não montada (%s).", type(erro).__name__)
    return None


def _contexto_raio_x(plano: bool = True) -> dict:
    """O último Raio-X da empresa logada, só com o que o plano libera, e os planos envolvidos. `plano`: monta também
    o Plano de Ação (só as páginas o usam; as rotas JSON não)."""
    empresa = current_user.empresa
    dados = entitlements.catalogo()
    liberadas = entitlements.funcionalidades_da_empresa(empresa.id_empresa)
    atual = entitlements.nivel_da_empresa(empresa)
    limite = atual.limite_historico_meses if atual is not None else (
        dados.niveis[0].limite_historico_meses if dados.niveis else None)
    contexto = {
        "empresa": empresa, "plano_atual": atual, "raio_x": None, "linha_raio_x": None, "recomendacao": None,
        "plano_margem": dados.plano_necessario("margem_bruta"),
        "plano_auditoria": dados.plano_necessario("auditoria_abaixo_custo"),
        "plano_precificacao": dados.plano_necessario("alerta_precificacao"),
        "plano_cmv": dados.plano_necessario("diagnostico_cmv"),
        "plano_historico": None, "url_upgrade": entitlements.url_upgrade, "apresentacao": None,
        "plano_acao": None, "evolucao": None,
    }
    registro = raio_x_servico.ultimo(empresa.id_empresa)
    if registro is None:
        return contexto
    linha, bruto = registro
    visao = raio_x_servico.visao(bruto, liberadas, limite)
    recomendacao = _recomendacao_atual(bruto, dados)
    recomendado = dados.nivel(recomendacao["plano"])
    upgrade = (recomendado is not None and atual is not None
               and recomendado.nivel_hierarquico > atual.nivel_hierarquico)
    contexto.update({
        "raio_x": visao, "linha_raio_x": linha,
        # Para leigos (14/11/2026): avisos por impacto, explicações (i) e as linhas das tabelas.
        "apresentacao": raio_x_apresentacao.preparar(visao, linha.arquivos),
        # Etapa 2 (14/11/2026): o período e o ritmo por mês e por ano dos cards, e o Plano de Ação (12 meses). Do
        # resultado sem filtro saem só as datas das fatias, quais relatórios trazem custo e se trazem estoque.
        "plano_acao": _plano_de_acao(visao, bruto, linha) if plano else None,
        "recomendacao": {"plano": recomendado, "motivos": recomendacao["motivos"], "upgrade": upgrade,
                         "url": entitlements.url_upgrade(recomendado) if upgrade else None},
        # O menor plano acima do atual cujo corte, pelo calendário, não esconde nenhum relatório enviado.
        "plano_historico": next((n for n in dados.niveis if atual is not None
                                 and n.nivel_hierarquico > atual.nivel_hierarquico
                                 and raio_x_servico.mostra_todas_as_fatias(bruto["fatias"], n.limite_historico_meses)),
                                None),
    })
    # Etapa 3 (14/11/2026): o painel Evolução & Conquistas, no Plano de Ação das duas páginas.
    if plano and contexto["plano_acao"] is not None:
        contexto["evolucao"] = _evolucao(empresa.id_empresa, liberadas)
    return contexto


def _json_raio_x(contexto: dict) -> dict:
    linha, visao, recomendacao = contexto["linha_raio_x"], contexto["raio_x"], contexto["recomendacao"]
    return {
        "gerado_em": linha.gerado_em.isoformat(),
        "plano_atual": _plano_info(contexto["plano_atual"]),
        "recomendacao": {
            "plano": _plano_info(recomendacao["plano"]), "motivos": recomendacao["motivos"],
            "upgrade": recomendacao["upgrade"], "url_upgrade": recomendacao["url"],
        },
        "resultado": visao,
    }


def _executar_raio_x() -> tuple[int, tuple | None]:
    """Lê os relatórios, confere de novo a assinatura e grava o resultado. Devolve quantos
    arquivos foram lidos e o aviso de WhatsApp a disparar depois da vaga de entrada (ou None).
    Erros de entrada saem como ETLInputError, com mensagem segura."""
    # Até 2 minutos no processo isolado: a transação de leitura da requisição termina antes,
    # sem segurar conexão do pooler; a gravação abre outra, curta, depois.
    id_empresa = current_user.empresa.id_empresa
    # O Raio-X não persiste uploads nem planos. Em bancos antigos, sem memória,
    # continua a identificar os títulos localmente.
    pedido = memoria.preparar(id_empresa, "VENDAS")["pedido"] if memoria.esquema_disponivel() else None
    db.session.rollback()
    with memoria_do_raio_x(pedido):
        resultado, nomes = raio_x_servico.processar_envio(request.files.getlist("arquivos"))
    empresa = current_user.empresa
    if empresa is None or empresa.id_empresa != id_empresa:
        raise ETLInputError("empresa", "O vínculo da empresa mudou durante a leitura. Envie os arquivos novamente.")
    # A leitura pode levar até 2 minutos: a situação da empresa é relida antes de gravar.
    if obter_situacao_contratual(empresa, atualizar=True).estado != ESTADO_ATIVA:
        raise ETLInputError("assinatura_inativa", "A assinatura da empresa não está ativa: o Raio-X não foi "
                            "gravado. Fale com a equipe NEXO pelo Suporte.")
    prata = entitlements.catalogo().nivel("PRATA")
    recomendacao = raio_x_regras.recomendar(resultado, prata.limite_historico_meses if prata is not None else None)
    linha = raio_x_servico.salvar(empresa.id_empresa, current_user.id_usuario, resultado, recomendacao, nomes)
    db.session.commit()
    return len(nomes), _aviso_de_raio_x_pronto(empresa, linha)


def _aviso_de_raio_x_pronto(empresa, linha) -> tuple | None:
    """Os valores do aviso de relatório pronto: o telefone de contato da empresa, quem enviou, a
    empresa e o potencial recuperável que a tela mostra (o plano não o esconde). Lidos logo depois
    do commit; None sem telefone cadastrado. Uma falha aqui nunca derruba o Raio-X já gravado."""
    try:
        telefone = empresa.telefone_contato
        if not telefone:
            return None
        return (telefone, current_user.nome, empresa.nome_fantasia or empresa.razao_social,
                linha.valor_recuperavel)
    except Exception as erro:  # noqa: BLE001 - aviso auxiliar
        db.session.rollback()
        current_app.logger.warning("Aviso por WhatsApp do Raio-X não preparado (%s).", type(erro).__name__)
        return None


def _disparar_aviso_de_raio_x(aviso) -> None:
    """Fora da vaga de entrada: o notificador só entrega o POST à fila de fundo. Nenhuma falha aqui
    (nem ao montar o notificador) muda a resposta do Raio-X já gravado."""
    if not aviso:
        return
    try:
        whatsapp_service.notificador().notificar_relatorio_pronto(*aviso)
    except Exception as erro:  # noqa: BLE001 - aviso auxiliar
        current_app.logger.warning("Aviso por WhatsApp do Raio-X não disparado (%s).", type(erro).__name__)


# =====================================================================
# Páginas
# =====================================================================
@onboarding_bp.route("/onboarding/diagnostico")
@cliente_required
@requer_funcionalidade("raio_x_entrada")
def diagnostico():
    """Raio-X do PDV: formulário de envio e o último resultado, no que o plano libera."""
    return render_template("onboarding/diagnostico.html", max_arquivos=raio_x_regras.MAX_ARQUIVOS,
                           **_contexto_raio_x())


@onboarding_bp.route("/onboarding/diagnostico", methods=["POST"])
@cliente_required
@limite_raio_x
@requer_funcionalidade("raio_x_entrada")
def diagnostico_enviar():
    aviso = None
    with vaga_de_entrada() as livre:
        if not livre:
            flash(MENSAGEM_OCUPADO_PAGINA, "warning")
            return redirect(url_for("onboarding.diagnostico"), 303)
        try:
            quantidade, aviso = _executar_raio_x()
        except ETLInputError as erro:
            db.session.rollback()
            if erro.code == CODIGO_OCUPADO:
                flash(MENSAGEM_OCUPADO_PAGINA, "warning")
            else:
                flash(erro.safe_message, "danger")
        except SQLAlchemyError as erro:
            db.session.rollback()
            current_app.logger.warning("Raio-X não gravado (%s).", type(erro).__name__)
            flash("Não foi possível gravar o Raio-X. Tente novamente.", "danger")
        else:
            # Conta os arquivos enviados: no lote, estoque, lista de preços e compras não são relatórios de vendas.
            flash(f"Raio-X concluído com {quantidade} {'arquivo' if quantidade == 1 else 'arquivos'}.", "success")
    _disparar_aviso_de_raio_x(aviso)
    return redirect(url_for("onboarding.diagnostico"), 303)


@onboarding_bp.route("/onboarding/diagnostico/auditoria")
@cliente_required
@requer_funcionalidade("auditoria_abaixo_custo")
def auditoria():
    """Vendas abaixo do custo, margem por item e precificação desatualizada do último Raio-X."""
    return render_template("onboarding/auditoria.html", **_contexto_raio_x())


@onboarding_bp.route("/onboarding/planos")
@cliente_required
def planos():
    """Os níveis, o que cada um libera e como pedir a mudança de plano (sem preços)."""
    try:
        if not entitlements.esquema_planos_disponivel():
            return render_template("onboarding/planos.html", disponivel=False), 503
        empresa = current_user.empresa
        linhas = entitlements.catalogo_planos()
        atual = entitlements.nivel_da_empresa(empresa)
        assinatura = entitlements.assinatura_da_empresa(empresa)
    except SQLAlchemyError as erro:
        # Esquema removido com o processo no ar (o cache ainda o dava por presente) ou erro
        # passageiro do banco: confere de novo para não dizer "não ativados" a quem tem plano.
        entitlements.registrar_falha_de_banco(erro)
        try:
            ausente = not entitlements.esquema_planos_disponivel()
        except SQLAlchemyError as outro:
            entitlements.registrar_falha_de_banco(outro)
            ausente = False
        return render_template("onboarding/planos.html", disponivel=False,
                               mensagem=None if ausente else entitlements.MENSAGEM_VERIFICACAO), 503
    return render_template("onboarding/planos.html", disponivel=True, linhas=linhas, atual=atual,
                           assinatura=assinatura)


# =====================================================================
# API (JSON)
# =====================================================================
@onboarding_bp.route("/api/onboarding/diagnostico")
@cliente_required
@requer_funcionalidade("raio_x_entrada")
def api_diagnostico():
    contexto = _contexto_raio_x(plano=False)
    if contexto["raio_x"] is None:
        return _erro_json("Nenhum Raio-X foi enviado ainda.", 404)
    return jsonify(_json_raio_x(contexto))


@onboarding_bp.route("/api/onboarding/diagnostico", methods=["POST"])
@cliente_required
@limite_raio_x
@requer_funcionalidade("raio_x_entrada")
def api_diagnostico_enviar():
    aviso = None
    with vaga_de_entrada() as livre:
        if not livre:
            return _ocupado_json()
        try:
            _, aviso = _executar_raio_x()
        except ETLInputError as erro:
            db.session.rollback()
            if erro.code == CODIGO_OCUPADO:
                return _ocupado_json()
            return _erro_json(erro.safe_message, 422, codigo=erro.code)
        except SQLAlchemyError as erro:
            db.session.rollback()
            current_app.logger.warning("Raio-X não gravado (%s).", type(erro).__name__)
            return _erro_json("Não foi possível gravar o Raio-X. Tente novamente.", 503)
    _disparar_aviso_de_raio_x(aviso)
    return jsonify(_json_raio_x(_contexto_raio_x(plano=False))), 201


@onboarding_bp.route("/api/onboarding/diagnostico/auditoria")
@cliente_required
@requer_funcionalidade("auditoria_abaixo_custo")
def api_auditoria():
    contexto = _contexto_raio_x(plano=False)
    if contexto["raio_x"] is None:
        return _erro_json("Nenhum Raio-X foi enviado ainda.", 404)
    visao = contexto["raio_x"]
    return jsonify({
        "gerado_em": contexto["linha_raio_x"].gerado_em.isoformat(),
        "plano_atual": _plano_info(contexto["plano_atual"]),
        "auditoria": visao["auditoria"], "recuperavel": visao["recuperavel"], "protegido": visao["protegido"],
    })

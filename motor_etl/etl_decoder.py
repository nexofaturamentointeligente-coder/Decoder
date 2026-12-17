"""O ETL localiza o cabeçalho, reconcilia as leituras dos títulos e prepara o plano posicional."""
from __future__ import annotations

from collections import Counter
import hashlib
import re

from motor_etl import etl_processor as etl
# A validação comercial usa estes limites pela API pública do decoder.
from motor_etl.etl_decoder_contrato import MAX_CHAVE as MAX_CHAVE, MAX_TITULO as MAX_TITULO, versao
from nexo_compiler import lexico as L, motor as M


def _candidata(linha, anterior=None):
    preenchidos = [(j, v) for j, v in enumerate(linha) if not etl._celula_vazia(v)]
    # O símbolo isolado só completa um título na mesma coluna, nunca um dado ("15%").
    return bool(preenchidos) and all(
        M._celula_titulo(v) or (anterior is not None and str(v).strip() == "%" and M._celula_titulo(anterior[j]))
        for j, v in preenchidos)


def _nota(titulos, tipo, completa):
    campos = set(M._mapa_nativo(titulos, tipo))
    pontos = 0
    for titulo in titulos:
        if not M._celula_titulo(titulo):
            continue
        leitura = M._ler(titulo, tipo, completa)
        if leitura.desconhecidos or leitura.excedido:
            continue
        alvos = [lt for lt in leitura.leituras if lt.classe == L.ALVO]
        campos.update(lt.campo for lt in alvos)
        pontos += max((len(lt.atomos) for lt in alvos), default=0)
    _, valida = M._aliases(tipo)
    return valida(dict.fromkeys(campos)), len(campos), pontos


def _deteccao_nativa(matriz, tipo):
    aliases, valida = M._aliases(tipo)
    try:
        idx, mapa, altura = etl._detectar_cabecalho(matriz, aliases, valida)
    except etl.ETLValidationError:
        return None
    titulos = etl._titulos_plano(matriz, idx, altura)
    datas = etl._datas_do_plano(matriz, idx, altura)
    M._mapa_nativo(titulos, tipo, conferir=True, de_data=datas)
    if ("valor_nf" in mapa
            and not etl._prioridade_titulo("valor_nf", etl._chave_de_medida(titulos[mapa["valor_nf"]]))):
        return None
    # Um total de produtos basta para calcular, mas não deve fazer o leitor
    # perder um título fiscal que só o decoder reconhece ("Valor da nota").
    if tipo == "COMPRAS" and "produtos_total" in mapa and "valor_nf" not in mapa:
        if any(not etl._titulo_de_percentual(t) and etl._RE_TOTAL_DA_NF.fullmatch(etl._norm_chave(t))
               for t in titulos):
            return None
    if M._concorrente_do_lexico(titulos, tipo, mapa, datas):
        return None
    return idx, mapa, altura


def _identificacao_pdv(matriz, idx: int):
    """Origem do relatório sem texto livre: "pdv:" e 16 dígitos do SHA-256 do topo (acima do cabeçalho), sem
    números. Dois relatórios do mesmo sistema têm a mesma origem; o texto (nome da loja, recados) não é guardado."""
    partes = []
    for i in range(min(idx, 10)):
        for v in matriz.iloc[i].tolist():
            if M._celula_titulo(v):
                texto = re.sub(r"[0-9]+", " ", etl._norm_chave(v)).strip()
                if texto:
                    partes.append(texto)
    texto = re.sub(r"\s+", " ", " ".join(partes)).strip()
    return "pdv:" + hashlib.sha256(texto.encode()).hexdigest()[:16] if texto else None


def _cabecalho(matriz, tipo):
    linhas = matriz.iloc[:M._JANELA].values.tolist()
    # Não cortar o "%" do seu título nem unir o cabeçalho à legenda da página anterior.
    com_percentual_abaixo = {
        i for i, linha in enumerate(linhas[:-1])
        if any(str(v).strip() == "%" for v in linhas[i + 1])
        and _candidata(linha) and _candidata(linhas[i + 1], linha)
    }
    candidatas = []
    for i, linha in enumerate(linhas):
        if not _candidata(linha):
            continue
        for altura in (1, 2):
            if i + altura >= len(matriz):
                continue
            if altura == 2 and (i + 1 >= len(linhas) or not _candidata(linhas[i+1], linha)):
                continue
            if i + altura - 1 in com_percentual_abaixo:
                continue
            titulos = etl._titulos_plano(matriz, i, altura)
            if sum(bool(t) for t in titulos) < 2:
                continue
            if altura == 2 and not etl._altura_do_plano_coerente(matriz, i, altura, M._mapa_nativo(titulos, tipo)):
                continue
            nota = _nota(titulos, tipo, False)
            candidatas.append((nota, i, altura, titulos))
    candidatas.sort(key=lambda c: (c[0], -c[2], -c[1]), reverse=True)
    finalistas = [(_nota(ts, tipo, True), i, h, ts) for _, i, h, ts in candidatas[:8]]
    if not finalistas:
        raise M.Recusa("O decodificador não localizou um cabeçalho comercial.")
    finalistas.sort(key=lambda c: (c[0], -c[2], -c[1]), reverse=True)
    nota, i, altura, titulos = finalistas[0]
    if any(n == nota and h == altura and ts != titulos for n, _, h, ts in finalistas[1:]):
        raise M.Recusa("Duas estruturas de cabeçalho diferentes têm a mesma evidência.")
    mapa = M._mapa_nativo(titulos, tipo, conferir=True, de_data=etl._datas_do_plano(matriz, i, altura))
    return i, altura, titulos, mapa


def _layout(memoria, ordem, conjunto, titulos, pdv):
    nao_vazios = [t for t in titulos if t]
    unicos = len(nao_vazios) == len(set(nao_vazios))
    candidatas = [
        m for m in memoria if isinstance(m, dict)
        and m.get("identificacao_pdv") in (pdv, None)
        and (m.get("assinatura") == ordem or (unicos and m.get("assinatura_conjunto") == conjunto))
    ]
    return max(candidatas, key=lambda m: (
        m.get("identificacao_pdv") == pdv, m.get("assinatura") == ordem,
    ), default=None)


def _colunas_investigadas(titulos, tipo, biblioteca):
    colunas = M.analisar_titulos(titulos, tipo)
    for coluna in colunas:
        campo = biblioteca.get(coluna.normalizado)
        if len(coluna.candidatos) > 1 and campo in coluna.candidatos:
            coluna.candidatos = {campo: coluna.candidatos[campo]}
            coluna.pela_biblioteca = True
    return colunas


def _selecionar_opcionais(matriz, proposta, tipo):
    M._opcionais(proposta, tipo)
    if not proposta.opcionais:
        return
    cadastro = etl._colunas_de_cadastro(matriz, proposta.idx, proposta.mapa, proposta.altura)
    contagem = Counter(campo for campo, _ in proposta.opcionais.values())
    proposta.opcionais = {j: (campo, titulo) for j, (campo, titulo) in proposta.opcionais.items()
                          if j not in cadastro.values() and campo not in cadastro and contagem[campo] == 1}


def _plano(tipo, idx, altura, assinatura, mapa, *, adaptado):
    return dict(tipo=tipo, versao=versao(), linha=idx, altura=altura, assinatura=assinatura,
                mapa=mapa, situacao=[], opcionais={}, adaptado=adaptado)


def _decodificar(matriz, pedido, relatorio):
    tipo = pedido["tipo"]
    idx, altura, titulos, nativo = _cabecalho(matriz, tipo)
    ordem, conjunto, norm = M.assinaturas(titulos)
    chaves = M.chaves_das_colunas(titulos)
    pdv = _identificacao_pdv(matriz, idx)
    relatorio["identificacao_pdv"] = pdv
    layout = _layout(pedido.get("memoria") or [], ordem, conjunto, norm, pdv)
    colunas = _colunas_investigadas(titulos, tipo, pedido.get("biblioteca") or {})
    nativo = M._desfazer_alias_de_identidade_parcial(nativo, colunas, tipo)
    proposta = M.Proposta(idx, colunas, altura=altura, direto=True)
    M._montar_mapa(proposta, tipo, nativo, estrito=False)
    _selecionar_opcionais(matriz, proposta, tipo)
    mapa = dict(sorted(proposta.mapa.items(), key=lambda item: item[1]))
    plano = _plano(tipo, idx, altura, ordem, mapa, adaptado=True)
    plano.update(situacao=list(proposta.situacao),
                 opcionais={chave: j for j, (chave, _) in proposta.opcionais.items()})
    mapeamento = {chaves[j]: c for c, j in mapa.items() if c != "lucro"}
    mapeamento.update({chaves[j]: "situacao" for j in proposta.situacao})
    bases = {chaves[j]: proposta.bases[c] for c, j in mapa.items() if c != "lucro"}
    por_indice = proposta.colunas_por_indice()
    for j in proposta.situacao:
        leitura = por_indice[j].candidatos["situacao"]
        bases[chaves[j]] = M.BASE_TITULO if leitura.forte else M.BASE_TITULO_FRACO
    for j, (campo, _) in proposta.opcionais.items():
        mapeamento[chaves[j]] = campo
        bases[chaves[j]] = M.BASE_TITULO
        por_indice[j].campo, por_indice[j].estado = campo, M.APROVADO
    if layout:
        proposta.origem, proposta.id_layout = M.MEMORIA, layout.get("id")
    if layout and layout.get("mapeamento") != mapeamento:
        relatorio["invalidar"].append(dict(id=layout.get("id"), motivo="Correspondência divergente na revalidação do arquivo."))
        proposta.origem, proposta.id_layout = M.INVESTIGACAO, None
        layout = None
    relatorio.update(decisao=M.APROVADO, plano=plano, origem=M.MEMORIA if layout else M.INVESTIGACAO,
                     id_layout=layout.get("id") if layout else None, assinatura=ordem, assinatura_conjunto=conjunto,
                     linha_cabecalho=idx, titulos=norm, mapeamento=mapeamento, mapa=mapa,
                     bases=bases, evidencias=M._fechar(colunas))
    return proposta


def identificar(matriz, pedido):
    """Devolve o plano e o contexto léxico para a validação comercial do ETL."""
    tipo = pedido.get("tipo") if isinstance(pedido, dict) else None
    relatorio = dict(versao=versao(), tipo=tipo, decisao=M.RECUSADO, invalidar=[],
                     celulas_recodificadas=int(matriz.attrs.get("celulas_recodificadas") or 0))
    proposta = None
    try:
        if tipo not in ("VENDAS", "COMPRAS") or matriz.empty:
            raise M.Recusa("Arquivo vazio ou tipo de relatório inválido.")
        with L.orcamento(M.ORCAMENTO_DE_COMBINACOES):
            nativo = _deteccao_nativa(matriz, tipo)
            if nativo is not None:
                idx, mapa, altura = nativo
                ordem, _, _ = M.assinaturas(etl._titulos_plano(matriz, idx, altura))
                relatorio.update(decisao=M.NATIVO, plano=_plano(tipo, idx, altura, ordem, mapa, adaptado=False))
            else:
                proposta = _decodificar(matriz, pedido, relatorio)
    except M.Recusa as erro:
        relatorio.update(mensagem=erro.mensagem[:800], motivo=erro.registro[:300])
    except L.OrcamentoExcedido:
        relatorio.update(mensagem="Os títulos excedem o orçamento de análise semântica.", motivo="Limite de combinações.")
    return relatorio, proposta


def plano_para_leitura(matriz, tipo, *, pedido=None):
    """Leitura sem vínculo persistido (arquivo legado, Raio-X ou Avaliação).

    A matriz é a mesma que o leitor vai consumir. O caminho nativo executa as
    regras no próprio leitor. Um mapa adaptado precisa da conferência comercial
    completa antes de poder selecionar colunas.
    """
    if pedido is not None and pedido.get("tipo") != tipo:
        raise etl.ETLValidationError("Tipo de relatório incompatível com a memória de títulos.")
    relatorio, proposta = identificar(matriz, pedido if pedido is not None else {"tipo": tipo})
    if relatorio["decisao"] == M.NATIVO:
        return relatorio["plano"]
    if proposta is not None:
        from motor_etl.etl_validacao_comercial import validar
        relatorio = validar(matriz, relatorio, proposta)
        if relatorio["decisao"] == M.APROVADO:
            return relatorio["plano"]
    raise etl.ETLValidationError(relatorio.get("mensagem") or "Cabeçalho de relatório não reconhecido.")


def decodificar(matriz, pedido):
    """Devolve a decisão semântica e o plano posicional."""
    relatorio, _ = identificar(matriz, pedido)
    return relatorio

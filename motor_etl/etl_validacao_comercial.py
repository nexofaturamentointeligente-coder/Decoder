"""Validação comercial de um plano já identificado, antes de liberar o upload."""

import math
import re
from collections import Counter
from itertools import accumulate, groupby

import pandas as pd

from motor_etl import etl_decoder, etl_processor as etl
from motor_etl.etl_erros import ETLValidationError, eh_falha_de_infraestrutura
from nexo_compiler import lexico as L, motor as M
from nexo_compiler.motor import (
    MEMORIA, ORCAMENTO_DE_COMBINACOES, Proposta, Recusa, _AMOSTRA, _CAMPOS_DE_IDENTIDADE, _NAO_E_O_TOTAL,
    _QUANTIDADE, _RE_LETRA, _ROTULO_CAMPO, _TOTAL, _UNITARIO, _aplicado, _celula_titulo, _citar,
    _codigo_de_efeito, _descricao_fiscal, _e_ajuste, _e_ajuste_de_valor, _hifen, _ler,
    _numero_do_documento, _rotulo_coluna,
)


# Célula de número para o perfil: começa pelo número (moeda e sinal antes valem) e tem no máximo a unidade depois
# ("2 UN", "R$ 10,50"). O _parse_valor do ETL tira os dígitos de qualquer texto ("Arroz 5kg" daria 5).
_RE_CELULA_NUMERICA = re.compile(r"(?i)^\s*\(?\s*(?:r\$|us\$|\$|€)?\s*[-+−(]?\s*[0-9]")
_RE_CENTAVOS = re.compile(r"[0-9][.,][0-9]{2}\s*\)?$")


def _perfil(matriz, linhas: list, coluna: int) -> dict:
    valores = [matriz.iat[i, coluna] for i in linhas]
    textos = [str(v).strip() for v in valores if not etl._celula_vazia(v)]
    n = len(textos)
    if not n:
        return {"n": 0}
    numeros = [etl._parse_valor(t) if _RE_CELULA_NUMERICA.match(t) and len(M._RE_LETRA.findall(t)) <= 4 else None
               for t in textos]
    validos = [x for x in numeros if x is not None]
    # Centavos escritos ("120,00") contam como valor monetário, mesmo redondo.
    decimais = sum(1 for t, x in zip(textos, numeros)
                   if x is not None and (not float(x).is_integer() or _RE_CENTAVOS.search(t)))
    return {
        "n": n,
        "numero": len(validos) / n,
        "data": sum(1 for t in textos if etl._RE_DATA_COMO_TEXTO.fullmatch(t)) / n,
        "texto": sum(1 for t in textos if len(M._RE_LETRA.findall(t)) >= 2) / n,
        "decimal": decimais / len(validos) if validos else 0.0,
        "longo": sum(1 for t in textos if len(t) > 40) / n,
        "frase": sum(1 for t in textos if len(t.split()) >= 4) / n,
    }


def _confere(perfil_esperado: str, p: dict) -> bool:
    if not p.get("n"):
        return False
    if perfil_esperado == "numero":
        return p["numero"] >= 0.9 and p["data"] < 0.5
    if perfil_esperado == "dinheiro":
        return p["numero"] >= 0.9 and p["data"] < 0.5 and p["decimal"] >= 0.05
    if perfil_esperado == "inteiro":  # contagem: número sem centavos
        return p["numero"] >= 0.9 and p["data"] < 0.5 and p["decimal"] < 0.05
    if perfil_esperado == "texto":
        return p["texto"] >= 0.8 and p["data"] < 0.2 and p["numero"] < 0.5
    if perfil_esperado == "identificador":
        return p["data"] < 0.1 and p["longo"] < 0.1 and p["frase"] < 0.5 and p["decimal"] < 0.1
    if perfil_esperado == "data":
        return p["data"] >= 0.8
    return False


def _descrever_perfil(p: dict) -> str:
    if not p.get("n"):
        return "coluna sem dado"
    return (f"{p['numero']:.0%} números, {p['texto']:.0%} textos, {p['data']:.0%} datas "
            f"em {p['n']} linhas")


def _perfil_da_coluna(matriz, linhas, indice):
    amostra = linhas[:M._AMOSTRA]
    perfil = _perfil(matriz, amostra, indice)
    if not perfil.get("n") and len(linhas) > len(amostra):
        return _perfil(matriz, linhas, indice)
    return perfil


def _conferir_identidade_monetaria(proposta, nativo):
    colunas = proposta.colunas_por_indice()
    for campo in ("produto", "fornecedor"):
        coluna = colunas.get(nativo.get(campo))
        if coluna is not None and _confere("dinheiro", coluna.perfil):
            raise M.Recusa(f"A coluna {M._rotulo_coluna(coluna)} é lida pelo motor do NEXO como {M._ROTULO_CAMPO[campo]} "
                           "(pelo trecho do título), mas traz valores em dinheiro. Não é possível decidir com segurança.")


def _conferir_perfis(matriz, proposta, tipo, linhas):
    for coluna in proposta.colunas:
        coluna.perfil = _perfil_da_coluna(matriz, linhas, coluna.indice)
    _conferir_identidade_monetaria(proposta, proposta.nativo)
    por_indice = proposta.colunas_por_indice()
    for campo, j in proposta.mapa.items():
        if proposta.nativo.get(campo) == j:
            continue
        coluna = por_indice[j]
        esperado = L.conhecimento().campos[tipo][campo]["perfil"]
        perfil = coluna.perfil
        leitura = coluna.candidatos[campo]
        if campo == "codigo" and leitura.nivel == L.EXATO and {"CODIGO", "PRODUTO"} <= leitura.atomos:
            perfil = {**perfil, "frase": 0}
        if esperado and perfil.get("n") and not _confere(esperado, perfil):
            raise Recusa(f"A coluna {_rotulo_coluna(coluna)} tem título de {_ROTULO_CAMPO.get(campo, campo)}, "
                         f"mas o conteúdo não confere ({_descrever_perfil(perfil)}).", contradicao=True)
    perfis = {campo: perfil for campo, _, _, _, perfil in M._OPCIONAIS}
    for j, (campo, _) in proposta.opcionais.items():
        esperado = perfis[campo]
        coluna = por_indice[j]
        if esperado and coluna.perfil.get("n") and not _confere(esperado, coluna.perfil):
            raise Recusa(f"O conteúdo da coluna {_rotulo_coluna(coluna)} não confere com o título.", contradicao=True)


# Rótulos nas linhas dos relatórios, independentes dos aliases de cabeçalho.
_MARCAS_DE_FECHAMENTO = frozenset({
    "total", "totais", "subtotal", "subtot", "subtotais", "subtotales", "soma", "sum",
    "totale", "totaal", "eindtotaal", "summe", "gesamtsumme", "sumatoria",
})
_TOTAL_GERAL = re.compile(r"^(?:total geral|grand total|totale complessivo|eindtotaal|gesamtsumme)$")
_ESCOPO_COMPLETO = re.compile(
    r"^(?:todas? (?:as )?(?:secoes|lojas|categorias)|todos? (?:os )?(?:fornecedores|itens)|all suppliers)$"
)
_TOTAL_ACRESCIDO = frozenset({"acrescido", "acrescida", "recargado", "recargada"})
# Estas palavras nomeiam o próprio total. Qualificadores como líquido, bruto,
# nota, produtos e período continuam distinguindo os conceitos.
_NOMES_DO_VALOR = frozenset({"VALOR", "TOTAL", "FATURAMENTO", "VENDA"})


def conferir_compatibilidade(matriz, tipo, proposta, completos):
    """Confere, nas linhas que o ETL leria, a interpretação dos campos proposta pelo decoder."""
    _conferir_evidencia_do_papel(proposta, tipo, _Numeros(matriz, completos.linhas[:_AMOSTRA]))
    validos = _Numeros(matriz, _linhas_do_etl(matriz, proposta, tipo, completos.linhas))
    _conferir_coerencia(proposta, tipo, validos)
    _conferir_chave(matriz, proposta, tipo, completos)
    _conferir_rodape(matriz, proposta, tipo, completos)
    _conferir_descontos(proposta, tipo, validos)
    _conferir_tipo(proposta, matriz, tipo)
    if tipo == "COMPRAS":
        _conferir_compras(matriz, proposta, completos)
        _conferir_valor_da_compra(proposta)
    _dinheiro_fora_do_mapa(proposta, tipo, validos)


def _conferir_valor_da_compra(proposta) -> None:
    """"Vlr. Compra", "Valor de Compra", "Purchase Value" também são o custo da unidade (INDICADORES_EXECUTIVOS.md,
    seção 5): sem o custo unitário que a coerência confere, o título que não diz o total nem a nota não é o valor
    comprado."""
    coluna = proposta.colunas_por_indice().get(proposta.mapa.get("valor_nf"))
    if coluna is None or "custo_unitario" in proposta.mapa or _diz(coluna, "COMPRAS", {"TOTAL", "NOTA"}):
        return
    raise Recusa(f"A coluna {_rotulo_coluna(coluna)} pode ser o custo da unidade ou o total da compra, e o conteúdo "
                 "não decide sem o custo unitário. Envie o relatório com o total ou o custo unitário de cada item.")


def _preenchida(matriz, linhas, j) -> bool:
    return bool(matriz.iloc[linhas, j].map(lambda v: not etl._celula_vazia(v)).any())


def _numeros(matriz, linhas, j) -> list:
    return [etl._parse_valor(str(v)) for v in matriz.iloc[linhas, j] if not etl._celula_vazia(v)]


def _despesas_da_nota(matriz, proposta, linhas, j):
    """Só reconhecer o acessório se explicar a diferença em cada nota, ao centavo."""
    if not {"fornecedor", "produtos_total", "valor_nf"} <= proposta.mapa.keys():
        return False
    notas = _linhas_do_etl(matriz, proposta, "COMPRAS", linhas)
    valores = _Numeros(matriz, notas)
    produtos = valores.coluna(proposta.mapa["produtos_total"], True)
    despesas = valores.coluna(j, True)
    totais = valores.coluna(proposta.mapa["valor_nf"], True)
    return bool(notas) and all(
        None not in (p, d, t) and d >= 0 and etl.em_centavos(p) + etl.em_centavos(d) == etl.em_centavos(t)
        for p, d, t in zip(produtos, despesas, totais)
    )


def _margem_impressa(matriz, proposta, linhas):
    """Em relatórios impressos, o percentual e o sinal podem vir depois da célula do título."""
    if not {"produto", "valor_venda", "valor_custo"} <= proposta.mapa.keys():
        return set()
    titulos = proposta.colunas_por_indice()
    for coluna in proposta.colunas:
        j = coluna.indice
        if (coluna.normalizado not in {"marg", "margem", "markup"} or not etl._titulo_de_percentual(coluna.titulo)
                or j + 2 >= matriz.shape[1] or j + 1 in titulos or j + 2 in titulos):
            continue
        itens = _linhas_do_etl(matriz, proposta, "VENDAS", linhas)
        if (not itens or _preenchida(matriz, itens, j)
                or not all(str(v).strip() == "%" for v in matriz.iloc[itens, j + 2])):
            continue
        numeros = _Numeros(matriz, itens)
        vendas = numeros.coluna(proposta.mapa["valor_venda"], True)
        custos = numeros.coluna(proposta.mapa["valor_custo"], True)
        percentuais = numeros.coluna(j + 1, False)
        if all(None not in (v, c, p) and c and abs(100 * (v - c) / c - p) <= 0.005001
               for v, c, p in zip(vendas, custos, percentuais)):
            return {j + 1, j + 2}
    return set()


def _linhas_sem_legendas(matriz, proposta, linhas):
    """Preserva dados sem título para a recusa, inclusive fora das linhas com produto."""
    codigo, produto = proposta.mapa.get("codigo"), proposta.mapa["produto"]
    if codigo is None:
        return linhas
    verificar = []
    for i, linha in zip(linhas, matriz.iloc[linhas].itertuples(index=False, name=None)):
        if etl._celula_vazia(linha[produto]):
            if re.fullmatch(r"(?:valor )?total (?:d[eo]s? )?fretes?", etl._norm_chave(linha[codigo])):
                continue
            textos = [v for v in linha if not etl._celula_vazia(v)]
            if len(textos) == 1 and re.search(r"\b(?:relatorio|report|pagina)\b", etl._norm_chave(textos[0])):
                continue
        elif (etl._normalizar_produto(linha[produto]) in etl._NAO_PRODUTOS
              and etl._e_rodape_explicito(linha[codigo])):
            continue
        verificar.append(i)
    return verificar


def _validar_externas(matriz, proposta, tipo, linhas):
    """Confere colunas que ficaram fora do plano adaptado."""
    identificadas = set(proposta.mapa.values()) | set(proposta.opcionais) | set(proposta.situacao)
    if tipo == "VENDAS":
        identificadas.update(etl._colunas_de_cadastro(matriz, proposta.idx, proposta.mapa, proposta.altura).values())
    identificadas.update(_colunas_de_situacao_do_etl(matriz, proposta, tipo))
    for coluna in proposta.colunas:
        if coluna.indice in identificadas or not coluna.perfil.get("n"):
            continue
        # A série e o número da nota impressos com centavos ("1,00") continuam inteiros.
        if (tipo == "COMPRAS" and etl._titulo_de_identidade_nf(coluna.normalizado) and _confere("numero", coluna.perfil)
                and all(x is not None and float(x).is_integer() for x in _numeros(matriz, linhas, coluna.indice))):
            continue
        if (tipo == "COMPRAS" and coluna.normalizado in {"despesa", "despesas"}
                and not etl._titulo_de_percentual(coluna.titulo)
                and _despesas_da_nota(matriz, proposta, linhas, coluna.indice)):
            continue
        # O número da nota ou da venda ("Código da nota", "Cód. transação") não é uma medida; o código do tipo ou da
        # situação da operação ("Cód. Tipo", "Cód. Mov.", "Cód. Sit. NF"), também no título bloqueado ("Cód. Tipo
        # Doc.", "Nº Tipo"), pode marcar a devolução e continua vetado.
        if _confere("numero", coluna.perfil) and not coluna.candidatos and (
                _codigo_de_efeito(coluna.titulo, tipo) if coluna.bloqueios
                else not _numero_do_documento(coluna.titulo, tipo)):
            raise Recusa("Uma coluna numérica preenchida tem significado indeterminado.")
        if coluna.generico:
            raise Recusa("Uma coluna de valor ficou sem papel específico.")
    por_indice = proposta.colunas_por_indice()
    abaixo = list(range(proposta.idx + proposta.altura, len(matriz)))
    margem = _margem_impressa(matriz, proposta, linhas) if tipo == "VENDAS" else set()
    if margem:
        identificadas.update(margem)
        abaixo = _linhas_sem_legendas(matriz, proposta, linhas)
    for j in set(range(matriz.shape[1])) - set(por_indice) - identificadas:
        if not _preenchida(matriz, abaixo, j):
            continue
        raise Recusa("Uma coluna com dados não tem título identificável.")


def _normalizar_serie_monetaria(serie, bruto):
    return etl._converter_serie_monetaria(serie, Counter(), bruto.attrs.get("format") == "csv")


def _termos_de_fechamento(valor):
    termos = L.tokens_do_titulo(str(valor))
    return termos if termos and (termos[0] in _MARCAS_DE_FECHAMENTO or termos[-1] in _MARCAS_DE_FECHAMENTO
                                 or _ESCOPO_COMPLETO.fullmatch(" ".join(termos))) else []


def _fechamento_fiscal(rastreio, i, linha, documentos):
    """Distingue o total impresso na coluna de data de uma nota sem fornecedor."""
    projecao, bruto = rastreio["linhas"], rastreio["bruto"]
    totais = ("produtos_total", "valor_nf")
    if (i != len(projecao) - 1 or not set(totais) <= set(projecao)
            or etl._norm_chave(linha.get("data")) not in {"total geral", "totais geral", "totais gerais"}
            or any(not etl._celula_vazia(bruto.iat[rastreio["inicio"] + i, j]) for j in documentos)):
        return False
    itens = projecao.loc[rastreio["linhas_com_identidade"]]
    if itens.empty:
        return False
    for campo in totais:
        valor = etl._interpretar_monetario(linha[campo])
        valores = _normalizar_serie_monetaria(itens[campo], bruto)
        if valor is None or valores.isna().any() or etl.em_centavos(valores.sum()) != etl.em_centavos(valor):
            return False
    return True


def _conferir_descarte_de_identidade(rastreio, proposta, tipo):
    """Há operação sem identificação suficiente para passar pelos filtros originais."""
    projecao = rastreio["linhas"]
    descartadas = projecao[~projecao.index.isin(rastreio["linhas_com_identidade"])]
    if descartadas.empty:
        return
    bruto, inicio = rastreio["bruto"], rastreio["inicio"]
    numero = _QUANTIDADE[tipo]
    unitario = _UNITARIO[tipo]
    dinheiro = etl._total_explicito(projecao.columns, tipo) or unitario
    valor = _normalizar_serie_monetaria(descartadas[dinheiro], bruto).ne(0)
    documentos = {c.indice for c in proposta.colunas if _diz(c, tipo, {"DOCUMENTO", "NOTA"})}
    for i, linha in descartadas[valor].iterrows():
        chaves = [linha[c] for c in ("fornecedor", "produto") if c in linha]
        produto = etl._normalizar_produto(linha.get("produto"))
        if tipo == "VENDAS" and produto in etl._NAO_PRODUTOS:
            continue  # o ETL mensal exclui taxas, fretes e outros ajustes avulsos
        if etl._efeito_situacao(linha.get("_situacao", ""), tipo) == "CANCELAMENTO":
            continue
        if tipo == "COMPRAS" and all(etl._celula_vazia(chave) for chave in chaves):
            # O montante da nota não é o seu identificador. Exigir as duas somas e nenhum documento.
            ids_fiscais = documentos - {proposta.mapa.get("valor_nf"), proposta.mapa.get("produtos_total")}
            if _fechamento_fiscal(rastreio, i, linha, ids_fiscais):
                continue
        quantidade = etl._interpretar_monetario(linha.get(numero))
        tem_codigo = bool(etl._norm_chave(linha.get("codigo")))
        tem_documento = any(not etl._celula_vazia(bruto.iat[inicio + i, j]) for j in documentos)
        tem_unitario = bool(etl._interpretar_monetario(linha.get(unitario)))
        if any(_termos_de_fechamento(chave) or _parece_rodape(chave) for chave in chaves):
            continue  # descarte de linha marcada explicitamente como agregado
        if tem_codigo or tem_documento or quantidade and (tem_unitario or not any(
                not etl._celula_vazia(chave) and etl._e_rodape_explicito(chave) for chave in chaves)):
            raise Recusa(
                "O tratamento original do ETL descartaria uma linha com valor e evidência de operação. "
                "Confira a identificação dos itens ou fornecedores e o agrupamento no relatório."
            )


def _conferir_fechamentos_ativos(rastreio, quadro, tipo, valor, plano):
    """Compara agregados candidatos com as próprias linhas que já passaram pelo ETL."""
    chaves = [c for c in ("produto", "fornecedor") if c in quadro]
    if not chaves or quadro.empty:
        return
    bruto, projecao = rastreio["bruto"], rastreio["linhas"]
    numero, unitario = _QUANTIDADE[tipo], _UNITARIO[tipo]
    periodo = projecao[~projecao.index.isin(quadro["_linha_validacao"])]
    grupos = set()
    if numero in periodo:
        dados = periodo.loc[periodo[numero].map(etl._celula_vazia)]
        for chave in chaves:
            grupos.update(dados[chave].map(etl._norm_chave))
    rotulos = {c: {v for v in quadro[c].map(etl._norm_chave) if v} for c in chaves}
    escopos = []
    if tipo == "VENDAS":
        cadastro = etl._colunas_de_cadastro(bruto, plano["linha"], plano["mapa"], plano["altura"])
        cadastro.update(plano["opcionais"])
        linhas = rastreio["inicio"] + quadro["_linha_validacao"]
        escopo = [cadastro[c] for c in ("categoria", "unidade") if c in cadastro]
        # O tipo ou a linha do produto agrupa os itens como a categoria ("Total Frios"), sem ser campo opcional.
        escopo += [j for j, titulo in enumerate(etl._titulos_plano(bruto, plano["linha"], plano["altura"]))
                   if j not in escopo and any("TIPO_DO_PRODUTO" in lt.atomos for lt in _ler(titulo, tipo).leituras)]
        for coluna in escopo:
            rotulos_do_escopo = bruto.iloc[linhas.tolist(), coluna].map(etl._norm_chave).tolist()
            escopos.append((rotulos_do_escopo, Counter(rotulos_do_escopo)))
    candidatas = []
    total_ativo = quadro.get("_valor_contabilizado_nf", quadro[valor]).tolist()
    for pos, linha in quadro.iterrows():
        if not linha[valor] or etl._norm_chave(linha.get("codigo")):
            continue
        for chave in chaves:
            identidade = linha[chave]
            termos = _termos_de_fechamento(identidade)
            if not termos and etl._norm_chave(identidade) not in grupos:
                continue
            qualificacao = " ".join(t for t in termos if t not in _MARCAS_DE_FECHAMENTO)
            outra_identidade = any(qualificacao in rotulos[c] for c in chaves) if qualificacao else False
            escopo_da_linha = bool(qualificacao) and any(
                nomes[pos] == qualificacao and frequencias[qualificacao] > 1 for nomes, frequencias in escopos
            )
            if (_parece_rodape(identidade) or _TOTAL_GERAL.fullmatch(" ".join(termos))
                    or _ESCOPO_COMPLETO.fullmatch(" ".join(termos)) or outra_identidade or escopo_da_linha):
                raise Recusa("O ETL somaria uma linha de fechamento como se fosse um item do relatório.")
            if pos not in candidatas:
                candidatas.append(pos)
    if candidatas:
        # Os valores já vêm dos leitores originais, com cancelamentos e devoluções aplicados.
        # A coincidência exige também um rótulo de soma ou um cabeçalho de grupo no próprio arquivo.
        conjunto = set(candidatas)
        linhas = list(range(len(quadro)))
        validas = set(linhas) - conjunto
        vetores = [total_ativo]
        if numero in quadro:
            vetores.append(quadro[numero].tolist())
        if tipo == "VENDAS" and "_devolucao" in quadro:
            validas_sem_devolucao = validas - set(quadro.index[quadro["_devolucao"]])
        else:
            validas_sem_devolucao = validas
        comprovadas = any(_agregados(linhas, ativas, vetores, candidatas)
                         for ativas in (validas, validas_sem_devolucao))
        if not comprovadas and etl._total_explicito(projecao.columns, tipo) is None and unitario in quadro:
            unitarios = _normalizar_serie_monetaria(quadro[unitario], bruto).tolist()
            total_declarado = [unitarios[k] if k in conjunto else v for k, v in enumerate(total_ativo)]
            comprovadas = any(_agregados(linhas, validas, [alternativa, *vetores[1:]], candidatas)
                             for alternativa in (total_declarado, unitarios))
        if comprovadas:
            raise Recusa("O relatório contém um fechamento que o ETL somaria junto com os próprios itens.")

    # O total geral explícito permite a contraprova mesmo quando a tabela dinâmica usa rótulos
    # de grupo sem a palavra "total". Só a duplicação integral é evidência independente.
    coluna_total = etl._total_explicito(projecao.columns, tipo)
    if coluna_total is not None and not ("_situacao" in projecao.columns):
        valores = _normalizar_serie_monetaria(periodo[coluna_total], bruto)
        for chave in chaves:
            fecho = periodo[chave].map(etl._norm_chave).str.fullmatch(_TOTAL_GERAL)
            if any(v and abs(2 * v - sum(total_ativo)) <= 0.005 for v in valores[fecho]):
                raise Recusa("O total geral explícito indica que o ETL somaria itens e agrupamentos em duplicidade.")


def _conferir_totais_ajustados(rastreio, quadro, proposta, valor):
    """Recusa disputa comprovada entre total escolhido e outro total com acréscimo explícito."""
    bruto, inicio = rastreio["bruto"], rastreio["inicio"]
    linhas = quadro["_linha_validacao"] + inicio
    observados = quadro[valor].tolist()
    for coluna in proposta.colunas:
        if coluna.indice in proposta.mapa.values() or not coluna.perfil.get("n"):
            continue
        termos = L.tokens_do_titulo(coluna.titulo)
        if not termos or _e_ajuste(termos[0]):
            continue
        composto = bool(_TOTAL_ACRESCIDO.intersection(termos))
        soma_explicita = "+" in coluna.titulo and any(map(_e_ajuste_de_valor, termos))
        if not (composto or soma_explicita):
            continue
        serie = bruto.iloc[linhas.tolist(), coluna.indice]
        totais = _normalizar_serie_monetaria(serie, bruto)
        if any(not etl._celula_vazia(celula) and abs(abs(a) - abs(b)) > _UM_CENTAVO
               for celula, a, b in zip(serie, totais, observados)):
            raise Recusa("O relatório traz um total com acréscimo diferente do total que o ETL utilizaria. "
                           "Confirme no sistema de origem a coluna a exportar como total da operação.")


def _conferir_plano(matriz, tipo, plano, proposta):
    if proposta is not None and proposta.disputas:
        campo, colunas = next(iter(proposta.disputas.items()))
        raise M._disputa(campo, colunas)
    idx, mapa, altura = etl._deteccao_do_plano(matriz, tipo, plano)
    leitor = etl._vendas_do_bruto if tipo == "VENDAS" else etl._compras_do_bruto
    if not plano["adaptado"]:
        leitor(matriz, "relatório", plano=plano)
        return

    # No plano adaptado, uma segunda linha de títulos não pode entrar como a primeira operação.
    if altura == 1 and etl._altura_do_plano_coerente(matriz, idx, 2, mapa):
        abaixo = matriz.iloc[idx + 1]
        chave = mapa.get("produto") if tipo == "VENDAS" else mapa.get("fornecedor", mapa.get("produto"))
        if (chave is not None and _celula_titulo(abaixo.iloc[chave])
                and etl._norm_chave(abaixo.iloc[chave]) not in etl._CABECALHOS_REPETIDOS
                and any(not etl._celula_vazia(abaixo.iloc[j]) for campo, j in mapa.items()
                        if campo in etl._MEDIDAS_DO_PLANO)):
            raise Recusa("A linha abaixo do cabeçalho continua os títulos das colunas, sem valores de operação: não é "
                         "possível separar o título dos dados com segurança.")

    repetidas = etl._posicoes_cabecalho_repetido(matriz, idx, altura)
    linhas = [i for i in range(idx + altura, len(matriz)) if i not in repetidas]
    titulos = etl._titulos_plano(matriz, idx, altura)
    M._conferir_identidades(proposta, proposta.nativo, tipo)
    M._conferir_faturamento(titulos, proposta.mapa, tipo)
    _conferir_perfis(matriz, proposta, tipo, linhas)
    completos = _Numeros(matriz, linhas)
    conferir_compatibilidade(matriz, tipo, proposta, completos)
    _conferir_situacao(matriz, proposta, tipo, linhas=linhas)
    _conferir_colunas_de_fora(matriz, matriz, proposta, tipo, completos)
    _validar_externas(matriz, proposta, tipo, linhas)
    rastreio = {}
    resultado = leitor(matriz, "relatório", plano=plano, rastreio=rastreio)
    quadro, valor = (resultado, "valor_venda") if tipo == "VENDAS" else resultado
    _conferir_itens_lidos(quadro)
    _conferir_descarte_de_identidade(rastreio, proposta, tipo)
    _conferir_fechamentos_ativos(rastreio, quadro, tipo, valor, plano)
    _conferir_totais_ajustados(rastreio, quadro, proposta, valor)


def validar(matriz, relatorio, proposta):
    """Valida o plano no ETL sem reescrever o mapa, a matriz de origem ou o arquivo."""
    if relatorio.get("plano") is None:
        return {**relatorio, "decisao": "RECUSADO", "validacao_comercial": "RECUSADO"}
    invalidar = list(relatorio["invalidar"])
    try:
        with L.orcamento(ORCAMENTO_DE_COMBINACOES):
            _conferir_plano(matriz, relatorio["tipo"], relatorio["plano"], proposta)
            if proposta is not None and (
                    any(len(t) > etl_decoder.MAX_TITULO for t in relatorio["titulos"])
                    or any(len(k.partition("#")[0]) > etl_decoder.MAX_CHAVE for k in relatorio["mapeamento"])):
                raise Recusa("Um título do cabeçalho é longo demais para o NEXO guardar a leitura do relatório. "
                             "Encurte os títulos das colunas e envie de novo.")
    except Recusa as erro:
        if proposta is not None and proposta.id_layout is not None and erro.contradicao:
            invalidar.append({"id": proposta.id_layout, "motivo": erro.registro[:200]})
        mensagem, motivo = erro.mensagem, erro.registro
    except ETLValidationError as erro:
        if eh_falha_de_infraestrutura(erro):
            raise
        if isinstance(erro, etl.ETLLeiauteAmbiguo) and erro.disputa:
            campo, indices = erro.disputa
            plano = relatorio["plano"]
            titulos = etl._titulos_plano(matriz, plano["linha"], plano["altura"])
            mensagem = M._disputa(campo, [(j, titulos[j]) for j in indices]).mensagem
        elif erro.code in {etl.CODIGO_AMBIGUIDADE_NF, etl.CODIGO_CABECALHO_SOBRE_DADOS, "somatorio_compras"}:
            mensagem = erro.safe_message
        else:
            mensagem = "O ETL recusou a interpretação comercial deste relatório. Confira as colunas essenciais."
        motivo = "Validação comercial do ETL."
    except L.OrcamentoExcedido:
        mensagem = "Os títulos excedem o orçamento da validação comercial."
        motivo = "Limite de combinações."
    else:
        if proposta is not None:
            relatorio = {**relatorio, "evidencias": M._fechar(proposta.colunas)}
        return {**relatorio, "validacao_comercial": "APROVADO"}
    return {**relatorio, "decisao": "RECUSADO", "validacao_comercial": "RECUSADO",
            "mensagem": mensagem[:800], "motivo": motivo[:300], "invalidar": invalidar}


# ---------------------------------------------------------------------------------------------------------------
# Conferências comerciais do plano (vetos): leem as linhas que o ETL usaria; nenhuma atribui papel a coluna.
# ---------------------------------------------------------------------------------------------------------------
_FRACAO_ARITMETICA = 0.9
_MAX_SITUACOES = 2000   # textos distintos de situação conferidos; acima disso a coluna não é situação de linha
_NEGACOES = frozenset({"nao", "sem", "not", "no", "non", "sin", "nunca", "never", "nenhum", "nenhuma"})
# Situação da linha como lista de permissão: o que acontece com a linha (o efeito), o assunto que ela pode ter (a
# própria venda ou compra, a nota, o item) e os títulos de data ou número que o ETL também lê como situação.
_EFEITOS = frozenset({"CANCELAMENTO", "DEVOLUCAO", "TROCA", "BONIFICACAO"})
_ASSUNTOS_DA_LINHA = {
    "VENDAS": frozenset({"VENDA", "NOTA", "DOCUMENTO", "PRODUTO", "OPERACAO", "SITUACAO", "LANCAMENTO"}),
    "COMPRAS": frozenset({"COMPRA", "NOTA", "DOCUMENTO", "FORNECEDOR", "OPERACAO", "SITUACAO", "LANCAMENTO",
                          "ENTRADA"}),
}
_NORMAL_DO_TIPO = {"VENDAS": "VENDA", "COMPRAS": "COMPRA"}
_DATA_OU_NUMERO = frozenset({"DATA", "NUMERO", "HORA", "DOCUMENTO"})
# Rodapé de soma que o filtro do ETL (só em português) não conhece: "Grand total", "Total general".
_PALAVRAS_DE_RODAPE = frozenset({"grand", "general", "geral", "overall", "final", "subtotal", "sub"})
# O particípio diz o total com o desconto, de qualquer tamanho (na queima de estoque o líquido fica abaixo da metade
# do bruto): "Total descontado", "Discounted total", "Importe rebajado". "Valor descontado" também pode ser o próprio
# desconto, e o título não decide.
_TOTAL_DESCONTADO = frozenset({"descontado", "descontada", "descontados", "descontadas", "discounted", "rebajado",
                               "rebajada", "rebajados", "rebajadas"})
# Número que não é dinheiro, mesmo com "desconto" ou "imposto" no título: cupom, tabela, prazo em dias, código, data.
# Só com conteúdo sem centavos (_conferir_descontos): "Desconto do mês" e "Desconto no item" (o "no" é lido como
# número) com centavos são dinheiro.
_NAO_E_DINHEIRO = frozenset({"DOCUMENTO", "TABELA", "DIAS", "NUMERO", "CODIGO", "CONTAGEM", "DATA", "HORA",
                             "VENCIMENTO"})
# Contagem "com desconto", com números inteiros: "Unid. com desconto", "Qtde c/ desconto", "Itens com desconto".
_CONTAGEM_DE_ITENS = frozenset({"QUANTIDADE", "UNITARIO", "CONTAGEM", "NUMERO", "PRODUTO", "CLIENTE", "PEDIDO"})
# Palavras do título de um total: com conteúdo de número inteiro (moeda sem centavos), a coluna ainda pode ser o total.
_PALAVRAS_DE_TOTAL = frozenset({"TOTAL", "VALOR", "LIQUIDO", "BRUTO", "FATURAMENTO", "PAGAMENTO", "PRECO", "FINAL"})
_CAMPOS_DE_DINHEIRO = frozenset({"preco_unitario", "valor_venda", "valor_custo", "custo_unitario", "valor_nf",
                                 "produtos_total"})


class _Numeros:
    """Os números de cada coluna como o ETL os converte (quantidade e dinheiro), calculados uma vez."""

    def __init__(self, matriz, linhas: list):
        self.matriz, self.linhas = matriz, linhas
        self.csv = matriz.attrs.get("format") == "csv"
        self._cache = {}

    def coluna(self, indice: int, dinheiro: bool) -> list:
        chave = (indice, dinheiro)
        if chave not in self._cache:
            serie = self.matriz.iloc[self.linhas, indice].reset_index(drop=True)
            convertida = (etl._converter_serie_monetaria(serie, Counter(), self.csv) if dinheiro
                          else etl._converter_serie(serie))
            self._cache[chave] = [None if x != x else float(x) for x in convertida.tolist()]
        return self._cache[chave]


def _casas(valores: list, minimo: int) -> int:
    """Casas decimais com que a coluna foi escrita: a maior entre as linhas, de `minimo` a 6 (uma linha com 4 casas
    basta para a coluna toda; "0,0100" sozinho conta 2)."""
    casas = minimo
    for x in valores:
        while x is not None and casas < 6 and abs(x - round(x, casas)) > 1e-9:
            casas += 1
    return casas


def _tolerancia(quantidade: float, unitario: float, casas_u: int, casas_q: int) -> float:
    """Diferença aceita entre o total e quantidade × unitário: só o arredondamento. Um centavo do total, meia unidade
    da última casa do unitário por unidade (R$ 0,005 com centavos; R$ 0,00005 com 4 casas) e, com quantidade
    fracionada (quilos), meia unidade da última casa da quantidade sobre o unitário."""
    return (0.01 + 0.5 * 10 ** -casas_u * abs(quantidade)
            + (0.5 * 10 ** -casas_q * abs(unitario) if casas_q else 0.0))


def relacao_total(q: list, u: list, t: list) -> tuple:
    """t ≈ q × u? (confirma, linhas consistentes, linhas comparáveis). Exige 90% das linhas comparáveis e ao menos
    três com quantidade diferente de 0 e de 1 (com quantidade 1 o unitário e o total não se distinguem)."""
    comparaveis = consistentes = informativas = 0
    casas_u, casas_q = _casas(u, 2), _casas(q, 0)
    for a, b, c in zip(q, u, t):
        if a is None or b is None or c is None or (b == 0 and c == 0):
            continue
        comparaveis += 1
        if abs(c - a * b) <= _tolerancia(a, b, casas_u, casas_q):
            consistentes += 1
            if abs(a) not in (0.0, 1.0):
                informativas += 1
    ok = comparaveis >= 3 and informativas >= 3 and consistentes >= _FRACAO_ARITMETICA * comparaveis
    return ok, consistentes, comparaveis


_UM_CENTAVO = 0.01 + 1e-6  # com a folga do ponto flutuante: 20,00 - 1,01 não dá 18,99 exato


def _liquido_do_bruto(bruto: list, liquido: list, proposta: "Proposta", tipo: str, validos: _Numeros,
                      sem=()) -> bool:
    """Em todas as linhas, o líquido é o bruto, ou o bruto menos o desconto (em valor ou percentual) e mais ou menos
    o acréscimo, o frete ou o imposto de colunas identificadas (o outro total pode ser o líquido mais o imposto);
    linha vazia vale zero. A folga é de um centavo: entre dois totais não entra o arredondamento do unitário (com ele,
    o "Montante líquido do ano" passaria pelo do mês com unitário de centavos e quantidade grande). Com o percentual
    escrito com casas decimais, também a da última casa dele; e o percentual aplicado ao unitário arredondado, só na
    forma em que ele acontece: quantidade × (unitário × fator, nas casas do unitário, para baixo ou para cima)."""
    menos, percentual, mais = (([validos.coluna(j, True) for j in grupo]) for grupo in _ajustes(proposta, sem))
    jq, ju = proposta.mapa.get(_QUANTIDADE[tipo]), proposta.mapa.get(_UNITARIO[tipo])
    q, u = (None, None) if None in (jq, ju) else (validos.coluna(jq, False), validos.coluna(ju, True))
    escala = 10 ** _casas(u, 2) if u is not None else None
    meia_casa = sum(0.5 * 10 ** -c for c in (_casas(col, 0) for col in percentual) if c) / 100
    for i, (b, t) in enumerate(zip(bruto, liquido)):
        base, alvo = abs(b or 0.0), abs(t or 0.0)
        if abs(alvo - base) <= _UM_CENTAVO:
            continue
        desconto = sum(abs(col[i] or 0.0) for col in menos)
        acrescimo = sum(abs(col[i] or 0.0) for col in mais)
        fator = 1 - sum(abs(col[i] or 0.0) for col in percentual) / 100
        if not (desconto or acrescimo or fator != 1):
            return False
        em_valor = (base - desconto + acrescimo, base - desconto, base + acrescimo, base - acrescimo,
                    base - desconto - acrescimo)
        em_percentual = (base * fator + acrescimo, base * fator - desconto + acrescimo, base * fator - acrescimo)
        if (any(abs(alvo - e) <= _UM_CENTAVO for e in em_valor)
                or any(abs(alvo - e) <= _UM_CENTAVO + base * meia_casa for e in em_percentual)):
            continue
        if fator != 1 and escala and q[i] and u[i]:
            baixo = math.floor(abs(u[i]) * fator * escala + 1e-9) / escala
            if any(abs(alvo - (abs(q[i]) * x + d)) <= _UM_CENTAVO for x in (baixo, baixo + 1 / escala)
                   for d in (0.0, acrescimo, -acrescimo, -desconto, acrescimo - desconto)):
                continue
        return False
    return True


def _ajustes(proposta: Proposta, sem=()) -> tuple:
    """Colunas fora do mapa que o título diz, com força e só isso, desconto (subtrai, em valor ou percentual) ou
    acréscimo, frete e imposto (somam), com conteúdo numérico: as diferenças legítimas entre o total e quantidade ×
    unitário. O total "com" ou "sem" o ajuste (_aplicado) não entra; o "<algo> - <ajuste>" (_hifen) entra e é
    conferido em _dinheiro_fora_do_mapa. `sem`: colunas deixadas de fora (_necessaria)."""
    usadas = set(proposta.mapa.values()) | set(proposta.situacao) | set(sem)
    menos, percentual, mais = [], [], []
    for coluna in proposta.colunas:
        if (coluna.indice in usadas or not coluna.bloqueios or not _confere("numero", coluna.perfil)
                or _aplicado(coluna.titulo)):
            continue
        fortes = set().union(*(lt.bloqueios_fortes for lt in coluna.bloqueios))
        if fortes == {"DESCONTO"}:
            menos.append(coluna.indice)
        elif fortes == {"DESCONTO", "PERCENTUAL"}:
            percentual.append(coluna.indice)
        elif fortes and fortes <= {"ACRESCIMO", "FRETE", "IMPOSTO"}:
            mais.append(coluna.indice)
    return menos, percentual, mais


def _total_fiscal_explicito(proposta, campo):
    coluna = proposta.colunas_por_indice().get(proposta.mapa.get(campo))
    return campo == "valor_nf" and coluna is not None and etl._RE_TOTAL_DA_NF.fullmatch(coluna.normalizado)


def _conferir_coerencia(proposta: Proposta, tipo: str, completos: _Numeros, sem=()) -> None:
    """Com quantidade, unitário e total no mapa, TODAS as linhas têm de fechar: total ≈ quantidade × unitário, ou a
    diferença explicada por coluna identificada de desconto, acréscimo, frete ou imposto, ou pelo arredondamento do
    unitário. Não basta a soma bater: uma linha sem explicação muda o indicador do produto e a Curva ABC, e o
    relatório é recusado. Nas compras o total é o que o ETL usa (o dos produtos antes do da nota). O leiaute
    aprendido só é contradito quando a maioria das linhas não fecha (uma linha com o preço mudado no caixa não o
    invalida). `sem`: colunas de ajuste deixadas de fora (_necessaria)."""
    mapa = proposta.mapa
    total = etl._total_explicito(mapa, tipo)
    jq, ju, jt = mapa.get(_QUANTIDADE[tipo]), mapa.get(_UNITARIO[tipo]), mapa.get(total)
    if None in (jq, ju, jt) or _total_fiscal_explicito(proposta, total):
        return
    q, u, t = completos.coluna(jq, False), completos.coluna(ju, True), completos.coluna(jt, True)
    menos, percentual, mais = (([completos.coluna(j, True) for j in grupo]) for grupo in _ajustes(proposta, sem))
    casas_u, casas_q = _casas(u, 2), _casas(q, 0)
    incoerentes = comparaveis = 0
    falhas = []  # (linha, quantidade × unitário, total, folga) das que não fecham
    situacoes = None
    if proposta.direto and any(a and b and c == 0 for a, b, c in zip(q, u, t)):
        outro = etl._RE_COLUNA_DE_OUTRO_ASSUNTO_NAS_COMPRAS if tipo == "COMPRAS" else None
        situacoes = etl._situacao_das_linhas(
            completos.matriz, proposta.idx, mapa, proposta.altura, outro, adicionais=proposta.situacao,
        )
    for i, (a, b, c) in enumerate(zip(q, u, t)):
        if a is None or b is None or c is None or (not proposta.direto and c == 0):
            continue
        if c == 0 and situacoes is not None:
            texto = situacoes[completos.linhas[i] - proposta.idx - proposta.altura]
            if etl._efeito_situacao(texto, tipo) in {"CANCELAMENTO", "BONIFICACAO"}:
                continue
        comparaveis += 1
        base, alvo, tolerancia = abs(a * b), abs(c), _tolerancia(a, b, casas_u, casas_q)
        if abs(alvo - base) <= tolerancia:
            continue
        desconto = sum(abs(col[i] or 0.0) for col in menos)
        acrescimo = sum(abs(col[i] or 0.0) for col in mais)
        fator = 1 - sum(abs(col[i] or 0.0) for col in percentual) / 100
        # As mesmas do desempate (_liquido_do_bruto): também o bruto menos o imposto (o preço com o IVA incluído) e
        # menos o desconto e o imposto (a DRE).
        explicacoes = (base - desconto + acrescimo, base - desconto, base + acrescimo, base - acrescimo,
                       base - desconto - acrescimo, base * fator + acrescimo, base * fator - desconto + acrescimo,
                       base * fator - acrescimo)
        if (menos or mais or percentual) and any(abs(alvo - e) <= tolerancia for e in explicacoes):
            continue
        incoerentes += 1
        falhas.append((i, base, alvo, tolerancia))
    if not sem:
        proposta.coerencia = {"comparaveis": comparaveis, "incoerentes": incoerentes}
    if incoerentes:
        por_indice = proposta.colunas_por_indice()
        rotulo = _rotulo_coluna(por_indice[jt]) if jt in por_indice else "o total"
        raise Recusa(f"Em {incoerentes} de {comparaveis} linhas, {rotulo} não fecha com quantidade × unitário, e "
                     "nenhuma coluna de desconto, acréscimo, frete ou imposto explica a diferença. O faturamento "
                     "por produto e a Curva ABC sairiam errados; confira as colunas do relatório.",
                     contradicao=(proposta.origem == MEMORIA and comparaveis >= 3 and 2 * incoerentes > comparaveis
                                  and not _explicada_de_fora(proposta, completos, falhas)))


def _explicada_de_fora(proposta: Proposta, completos: _Numeros, falhas: list) -> bool:
    """Uma coluna numérica fora do mapa fecha a diferença em todas as linhas que não fecham (total = quantidade ×
    unitário ± ela): é o desconto ou o acréscimo que o compilador não lê ("Desconto promocional", "Desconto/
    Acréscimo", zerados no mês aprendido). Falta a leitura do ajuste; o leiaute não está errado e não é invalidado."""
    usadas = set(proposta.mapa.values()) | set(proposta.situacao)
    for coluna in proposta.colunas:
        if coluna.indice in usadas or not _confere("numero", coluna.perfil):
            continue
        y = completos.coluna(coluna.indice, True)
        if all(abs(abs(alvo - base) - abs(y[i] or 0.0)) <= folga for i, base, alvo, folga in falhas):
            return True
    return False


def _conferir_evidencia_do_papel(proposta: Proposta, tipo: str, numeros: _Numeros) -> None:
    """Corrobora o papel de títulos fracos ou invertidos pela relação entre colunas observadas."""
    mapa = proposta.mapa
    total = etl._total_explicito(mapa, tipo) if proposta.direto else _TOTAL[tipo]
    jq, ju, jt = mapa.get(_QUANTIDADE[tipo]), mapa.get(_UNITARIO[tipo]), mapa.get(total)
    por_indice = {c.indice: c for c in proposta.colunas}
    direta = False
    if None not in (jq, ju, jt) and not _total_fiscal_explicito(proposta, total):
        q, u, t = numeros.coluna(jq, False), numeros.coluna(ju, True), numeros.coluna(jt, True)
        direta, invertida = relacao_total(q, u, t)[0], relacao_total(q, t, u)[0]
        if invertida and not direta:
            raise Recusa("O preço unitário e o total da linha parecem trocados: o conteúdo mostra "
                         f"{_rotulo_coluna(por_indice[jt]) if jt in por_indice else 'o total'} × quantidade = "
                         f"{_rotulo_coluna(por_indice[ju]) if ju in por_indice else 'o unitário'}.",
                         contradicao=True)
    confirmaveis = (_QUANTIDADE[tipo], _UNITARIO[tipo], total)
    for campo, j in mapa.items():
        coluna = por_indice.get(j)
        if (coluna is None or campo in _CAMPOS_DE_IDENTIDADE or proposta.nativo.get(campo) == j
                or (coluna.nivel not in L.FRACOS and not coluna.pela_biblioteca) or (campo in confirmaveis and direta)):
            continue
        como = "pela biblioteca global, entre várias leituras do título," if coluna.pela_biblioteca else \
            "só por semelhança do título,"
        raise Recusa(f"A coluna {_rotulo_coluna(coluna)} foi reconhecida como {_ROTULO_CAMPO[campo]} {como} e o "
                     "conteúdo não confirma (sem a relação quantidade × unitário = total).")


def _conferir_tipo(proposta: Proposta, matriz, tipo: str) -> None:
    """Relatório de compras enviado como vendas, ou o contrário: as recusas do próprio ETL, aplicadas aos títulos
    originais (no template eles já são os canônicos), e o vocabulário de compra ou de venda que o ETL não conhece
    ("aquisição", "purchase", "comercializadas"). Fornecedor ou cliente sozinhos não decidem: o relatório de vendas
    por produto pode ter a coluna do fornecedor."""
    try:
        if tipo == "VENDAS":
            etl._recusar_relatorio_de_compras(matriz, proposta.idx, proposta.altura, proposta.mapa, "enviado")
        else:
            etl._recusar_relatorio_de_vendas_nas_compras(matriz, proposta.idx, proposta.altura, "enviado")
    except etl.ETLValidationError:
        atomos = {"COMPRA"} if tipo == "VENDAS" else {"VENDA"}
    else:
        atomos = set()
        linhas_do_topo = [matriz.iloc[i].tolist() for i in range(min(proposta.idx, 10))]
        for v in [c.titulo for c in proposta.colunas] + [v for linha in linhas_do_topo for v in linha]:
            if _celula_titulo(v):
                for lt in _ler(v, tipo, False).leituras:
                    if lt.forte:
                        atomos |= lt.atomos
    vendas = {"VENDA", "FATURAMENTO"}
    if tipo == "VENDAS" and "COMPRA" in atomos and not atomos & vendas:
        raise Recusa("O relatório parece ser de compras (os títulos falam em compra ou aquisição, e não em venda). "
                     "Envie-o no campo de compras.")
    if tipo == "COMPRAS" and atomos & vendas and not atomos & {"COMPRA", "FORNECEDOR", "RAZAO_SOCIAL", "NOTA"}:
        raise Recusa("O relatório parece ser de vendas (os títulos falam em venda, e não em compra ou fornecedor). "
                     "Envie-o no campo de vendas.")


def _efeito_no_etl(texto: str, tipo: str) -> set:
    """O que o ETL faz com a linha que traz este texto de situação (as mesmas regras e a mesma ordem de
    _aplicar_situacao_das_vendas e _consolidar_compras): {"CANCELAMENTO"}, {"DEVOLUCAO"}, {"BONIFICACAO"} ou {}."""
    efeito = etl._efeito_situacao(texto, tipo)
    return {efeito} if efeito else set()


def _papel_do_termo(termo: str, tipo: str) -> str:
    """O que a palavra é numa situação de linha: "normal" ("Concluída", "Paga", a própria venda ou compra),
    "assunto" (a nota, o item, a operação), um efeito ("CANCELAMENTO"...), "vazia", "outro" assunto ou
    "desconhecida". Só palavra inteira ou flexão: abreviação e grafia parecida não decidem o que acontece com o
    dinheiro."""
    k = L.conhecimento()
    if termo in k.situacoes_normais:
        return "normal"
    atomos = set()
    for opcao in L.opcoes_do_termo(termo, False):
        if opcao.via in ("palavra", "flexao"):
            atomos |= opcao.atomos
    efeitos = atomos & _EFEITOS
    if efeitos:
        return "+".join(sorted(efeitos))
    if _NORMAL_DO_TIPO[tipo] in atomos:
        return "normal"
    if atomos and atomos <= _ASSUNTOS_DA_LINHA[tipo]:
        return "assunto"
    if atomos:
        return "outro"
    return "vazia" if termo in k.vazias else "desconhecida"


def _sentido_da_celula(texto: str, tipo: str, estrito: bool) -> tuple:
    """(efeitos que a célula de situação diz, motivo da recusa ou None). Lista de permissão: cada palavra tem de ser
    a linha normal, o assunto da própria linha ou o que aconteceu com ela, e a negação só desfaz a palavra seguinte
    (como o ETL, que só lê "NAO"/"SEM" logo antes da marca). `estrito=False` (coluna de data ou número que o ETL
    também lê como situação): célula sem palavra de efeito não diz nada; quem confere é o efeito no ETL."""
    papeis, numero, negar = [], False, False
    for termo in L.tokens_do_titulo(texto):
        if termo in _NEGACOES:
            negar = True
            continue
        if termo.isdigit():
            numero = True
            continue
        papel = _papel_do_termo(termo, tipo)
        if papel == "vazia":
            continue
        papeis.append((papel, negar))
        negar = False
    efeitos_ditos = [p for p, negado in papeis if p.isupper() and not negado]
    if not estrito and not any(p.isupper() for p, _ in papeis):
        return set(), None
    if not papeis:
        return set(), (None if not estrito and not numero else
                       "traz só número ou código, sem dizer se a linha é normal, cancelada ou devolvida")
    if negar:
        return set(), "termina com uma negação sem dizer o que ela nega"
    for papel, negado in papeis:
        if papel == "desconhecida":
            return set(), "traz palavra que o decoder não conhece numa situação de linha"
        if papel == "outro":
            return set(), "fala de outro assunto (não da própria linha), e o efeito sobre a linha não é claro"
        if negado and papel in ("normal", "assunto"):
            return set(), "nega a situação normal, sem dizer o que aconteceu com a linha"
    if not efeitos_ditos and not any(p in ("normal", "assunto") or negado for p, negado in papeis):
        return set(), "não diz se a linha é normal, cancelada ou devolvida"
    if efeitos_ditos and numero:
        return set(), ("traz número junto do cancelamento ou da devolução (pode ser parcial), e o motor do NEXO "
                       "aplicaria o efeito à linha inteira")
    dito = set().union(*(set(p.split("+")) for p in efeitos_ditos))
    if len(efeitos_ditos) > 1 and not (len(efeitos_ditos) == 2 and len(dito) == 2 and "CANCELAMENTO" in dito
                                       and dito & {"DEVOLUCAO", "TROCA"}):
        return set(), ("traz mais de um efeito na mesma linha (por exemplo, um cancelamento desfeito), e não se sabe "
                       "qual vale")
    return dito, None


def _como_o_etl(dito: set, tipo: str) -> set:
    if "CANCELAMENTO" in dito:
        return {"CANCELAMENTO"}  # o cancelamento vale antes de tudo, como no ETL ("devolução cancelada")
    if tipo == "VENDAS" and "TROCA" in dito:
        return (dito - {"TROCA"}) | {"DEVOLUCAO"}  # o ETL de vendas trata a troca como devolução
    return set(dito)


def _efeito_diferente(dito: set, efeito: set):
    if dito == efeito:
        return None
    rotulo = L.conhecimento().rotulo
    faltam = dito - efeito
    if faltam:
        return (f"diz {', '.join(rotulo[a] for a in sorted(faltam))}, mas o motor do NEXO não aplicaria esse efeito "
                "à linha")
    return f"o motor do NEXO aplicaria {', '.join(rotulo[a] for a in sorted(efeito))} a uma linha que não diz isso"


def _colunas_de_situacao_do_etl(template, proposta: Proposta, tipo: str) -> list:
    """As colunas que o ETL lê como situação no template (as mesmas regras de etl._situacao_das_linhas)."""
    outro = etl._RE_COLUNA_DE_OUTRO_ASSUNTO_NAS_COMPRAS if tipo == "COMPRAS" else None
    nativas = etl._indices_situacao(template, proposta.idx, proposta.mapa, proposta.altura, outro)
    return sorted(set(nativas) | set(proposta.situacao))


def _especie_da_coluna(coluna, tipo: str) -> str:
    """"outro" (título de outro assunto que o ETL lê como situação: "Payment status", "Order status"), "numero"
    (data ou número: "Data movimentação", "Nº movimento") ou "situacao"."""
    if coluna is None:
        return "situacao"
    k = L.conhecimento()
    atomos = set().union(*(lt.atomos for lt in _ler(coluna.titulo, tipo).leituras))
    if {a for a in atomos if k.papel.get(a) == "bloqueio"} - _EFEITOS - _ASSUNTOS_DA_LINHA[tipo] - _DATA_OU_NUMERO:
        return "outro"
    return "numero" if atomos & _DATA_OU_NUMERO else "situacao"


def _conferir_situacao(template, proposta: Proposta, tipo: str, *, linhas=None) -> None:
    """Todas as linhas de situação do template, lidas como o ETL as lê (as colunas que ele escolhe): em cada
    linha, o que as células dizem (lista de permissão, _sentido_da_celula) tem de ser exatamente o efeito que o ETL
    aplica ao texto da linha. A coluna de outro assunto que o ETL lê como situação ("Payment status") não diz nada
    da linha: se o ETL tirar efeito dela, recusa. O sinal das linhas também tem de combinar com o efeito: a linha
    cancelada negativa é o estorno de uma venda que continua no relatório, e devolução ou troca com valores
    positivos e negativos não se separa (o ETL deixa todas negativas). Senão o faturamento sairia errado."""
    colunas = _colunas_de_situacao_do_etl(template, proposta, tipo)
    if not colunas:
        return
    por_indice = proposta.colunas_por_indice()
    especie = {j: _especie_da_coluna(por_indice.get(j), tipo) for j in colunas}
    if linhas is None:
        linhas = list(range(proposta.idx + proposta.altura, len(template)))
    bloco = template.iloc[linhas, colunas].itertuples(index=False, name=None)
    textos = [[None if pd.isna(v) else etl._norm_chave(v).upper() for v in linha] for linha in bloco]
    # Célula sem letra em coluna de data ou número não diz nada (e não conta como texto distinto).
    distintos = {tuple(t if t and (especie[j] != "numero" or _RE_LETRA.search(t)) else "" for j, t in zip(colunas, linha))
                 for linha in textos}
    distintos.discard(tuple("" for _ in colunas))
    if len(distintos) > _MAX_SITUACOES:
        raise Recusa(f"A coluna de situação tem {len(distintos)} textos diferentes; não é uma situação de linha que "
                     "o decoder consiga conferir.")
    sentidos, efeitos = {}, {}
    for linha in textos:
        juntado = " ".join(t for t in linha if t is not None)
        if juntado not in efeitos:
            efeitos[juntado] = _efeito_no_etl(juntado, tipo)
        dito = set()
        for j, texto in zip(colunas, linha):
            if not texto or not texto.strip() or especie[j] == "outro":
                continue
            if (j, texto) not in sentidos:
                sentidos[(j, texto)] = _sentido_da_celula(texto, tipo, especie[j] == "situacao")
            efeito, motivo = sentidos[(j, texto)]
            if motivo:
                raise Recusa(f"A coluna de situação traz {_citar(texto.capitalize(), 30)}: {motivo}. O faturamento sairia "
                             "errado. Use Cancelada, Devolução, Troca ou Bonificação, ou Normal, nessa coluna.",
                             registro=f"Uma linha da coluna de situação {motivo}.")
            dito |= efeito
        motivo = _efeito_diferente(_como_o_etl(dito, tipo), efeitos[juntado])
        if motivo:
            outras = [por_indice[j].titulo[:40] for j in colunas if especie[j] == "outro" and j in por_indice]
            if outras and not dito and efeitos[juntado]:
                motivo = (f"a coluna {_citar(outras[0])} é de outro assunto, mas o motor do NEXO a lê como situação da "
                          "linha e tiraria efeito dela")
            raise Recusa(f"A situação da linha {_citar(juntado.capitalize(), 30)} {motivo}. O faturamento sairia errado.",
                         registro=f"Uma linha de situação: {motivo}.")
    _conferir_sinal(template, proposta, tipo, linhas, [efeitos[" ".join(t for t in linha if t is not None)]
                                                      for linha in textos])


def _conferir_sinal(template, proposta: Proposta, tipo: str, linhas: list, efeitos: list) -> None:
    mapa = proposta.mapa
    campo = etl._total_explicito(mapa, tipo) or next(
        (c for c in (_UNITARIO[tipo], _QUANTIDADE[tipo]) if c in mapa), None,
    )
    if campo is None or not any(efeitos):
        return
    valores = _Numeros(template, linhas).coluna(mapa[campo], campo != _QUANTIDADE[tipo])
    if any("CANCELAMENTO" in e and v is not None and v < 0 for e, v in zip(efeitos, valores)):
        raise Recusa("Há linha cancelada com valor negativo: é o estorno lançado à parte de uma linha que continua no "
                     "relatório, e o motor do NEXO tiraria só o estorno. O faturamento sairia errado.")
    if len({v > 0 for e, v in zip(efeitos, valores) if "DEVOLUCAO" in e and v}) > 1:
        raise Recusa("As linhas de devolução ou troca têm valores positivos e negativos (a peça devolvida e a "
                     "entregue?); o motor do NEXO deixaria todas negativas. O faturamento sairia errado.")


def _conferir_itens_lidos(df) -> None:
    """Confere as identidades remanescentes depois que o próprio ETL aplicou os filtros de linha."""
    if df is None or len(df) == 0:
        raise Recusa("A validação comercial não encontrou nenhuma linha de produto.")
    # O filtro de rodapé do ETL só conhece português: "Grand total" e "Total general" entrariam como produto ou
    # fornecedor e somariam o relatório duas vezes.
    for chave in ("fornecedor", "produto"):
        if chave in df.columns and any(_parece_rodape(v) for v in df[chave].dropna().astype(str).unique()):
            raise Recusa(f"Uma linha com {_ROTULO_CAMPO[chave]} de rodapé de soma (total geral em outro idioma) "
                         "seria somada pelo motor do NEXO como se fosse um item. O total sairia em dobro; tire o "
                         "rodapé ou envie o relatório sem ele.")


def _parece_rodape(valor: str) -> bool:
    """Só palavras de total ("Grand total", "Total general", "Sum", "Overall Result"), sem nome de item ou
    fornecedor."""
    k = L.conhecimento()
    termos = [t for t in L.tokens_do_titulo(valor) if not t.isdigit() and t not in k.vazias]
    if not termos or not all(_palavra_de_soma(t) or t in _PALAVRAS_DE_RODAPE for t in termos):
        return False
    return any(map(_palavra_de_soma, termos))


_RE_EFEITO_CACHE = {}


def _re_palavras_de_efeito():
    """Palavras inteiras (e abreviações de 4 letras ou mais) de cancelamento, devolução, troca e bonificação."""
    k = L.conhecimento()
    if k.versao not in _RE_EFEITO_CACHE:
        formas = {p for p, atomos in k.palavras.items() if set(atomos) & _EFEITOS}
        formas |= {a for a, atomos in k.abreviacoes.items() if set(atomos) & _EFEITOS and len(a) >= 4}
        _RE_EFEITO_CACHE[k.versao] = re.compile(
            r"\b(?:" + "|".join(sorted(map(re.escape, formas), key=len, reverse=True)) + r")\b")
    return _RE_EFEITO_CACHE[k.versao]


def _conferir_colunas_de_fora(matriz, template, proposta: Proposta, tipo: str, completos: _Numeros) -> None:
    """Nenhuma coluna que fica fora do que o ETL lê pode dizer o que aconteceu com a linha: a coluna-marca
    ("Cancelado" S/N, "Item cancelado", "Valor devolvido") e a coluna que ninguém lê com cancelamento, devolução,
    troca ou bonificação nos valores ("Observação", "Tipo de entrada") são recusadas. O ETL somaria essas linhas
    como venda ou compra normal."""
    fora = (set(proposta.mapa.values()) | set(proposta.situacao) | set(proposta.opcionais)
            | set(_colunas_de_situacao_do_etl(template, proposta, tipo)))
    if proposta.direto and tipo == "VENDAS":
        fora.update(etl._colunas_de_cadastro(matriz, proposta.idx, proposta.mapa, proposta.altura).values())
    por_indice = proposta.colunas_por_indice()
    efeito = _re_palavras_de_efeito()
    for j in range(matriz.shape[1]):
        if j in fora:
            continue
        valores = [v for v in matriz.iloc[completos.linhas, j].tolist() if not etl._celula_vazia(v)]
        if not valores:
            continue
        coluna = por_indice.get(j)
        if coluna is not None:
            if (proposta.direto and etl._RE_COLUNA_SITUACAO.search(coluna.normalizado)
                    and etl._RE_COLUNA_DE_OUTRO_ASSUNTO.search(coluna.normalizado)):
                # O título identifica explicitamente o pagamento, entrega ou outro sujeito.
                continue
            atomos = set().union(*(lt.atomos for lt in _ler(coluna.titulo, tipo).leituras))
            if atomos & _EFEITOS:
                rotulos = ", ".join(sorted(L.conhecimento().rotulo[a] for a in atomos & _EFEITOS))
                raise Recusa(f"A coluna {_rotulo_coluna(coluna)} marca {rotulos} nas linhas, e o motor do NEXO não a "
                             "leria: essas linhas entrariam como normais. Use uma coluna de situação (Cancelada, "
                             "Devolução, Troca ou Normal).")
        if any(efeito.search(etl._norm_chave(v)) for v in set(map(str, valores))):
            nome = _rotulo_coluna(coluna) if coluna is not None else f"sem título (a {j + 1}ª)"
            raise Recusa(f"A coluna {nome} traz cancelamento, devolução, troca ou bonificação em algumas linhas, e o "
                         "motor do NEXO não a leria: essas linhas entrariam como normais. Use uma coluna de situação.")
    # A descrição solta que o ETL lê como produto ao lado da descrição da nota ou do documento pode ser a da operação
    # ("Venda", "Devolução"): a devolução escrita nela entraria como venda.
    j = proposta.mapa.get("produto")
    coluna = por_indice.get(j)
    if coluna is not None and _atomos_do_titulo(coluna, tipo) == {"DESCRICAO"} and any(
            c.indice != j and _descricao_fiscal(a := _atomos_do_titulo(c, tipo)) and a & {"NOTA", "DOCUMENTO"}
            for c in proposta.colunas):
        valores = {str(v) for v in matriz.iloc[completos.linhas, j].tolist() if not etl._celula_vazia(v)}
        if any(efeito.search(etl._norm_chave(v)) for v in valores):
            raise Recusa(f"A coluna {_rotulo_coluna(coluna)}, lida como produto ao lado da descrição da nota, traz "
                         "cancelamento, devolução, troca ou bonificação em algumas linhas: essas linhas entrariam "
                         "como venda ou compra normal.")


def _atomos_do_titulo(coluna, tipo: str) -> set:
    return set().union(*(lt.atomos for lt in _ler(coluna.titulo, tipo).leituras))


def _diz(coluna, tipo: str, atomos: set) -> bool:
    return any(lt.atomos & atomos for lt in _ler(coluna.titulo, tipo).leituras)


_DOCUMENTO_DA_NOTA = frozenset({"NOTA", "DOCUMENTO", "NUMERO", "PEDIDO"})
_MEDIDA = frozenset({"QUANTIDADE", "VALOR", "TOTAL", "PRECO", "CUSTO", "UNITARIO", "PESO"})
# Nomeiam a nota sem dizer o documento: o lançamento, a transação, a compra, a entrada, a remessa ("Cód. Transação",
# "Lançamento", "Cód. Compra", "Goods Receipt", "Remisión"). A categoria, a marca ou a loja não: juntam os sabores de
# mesmo preço de notas diferentes.
_DA_NOTA = _DOCUMENTO_DA_NOTA | {"ENTRADA", "CODIGO", "COMPRA", "LANCAMENTO", "EMISSAO", "OPERACAO", "PRODUTO"}


def _agrupadores_da_nota(proposta: Proposta, usadas: set):
    """As colunas que podem agrupar os itens de uma nota, e se o título diz o documento (estrito): o documento sem
    medida nem produto no título ("Nº NF", "Pedido"; não "Cant. Pedida", "Valor IPI", "Nº Item"). Agrupam sem ser
    estritas a data, o título desconhecido ("Controle", "Lote", "Série/NF", "Comprobante") e o que nomeia a nota sem
    dizer o documento ("Cód. Transação", "Lançamento", "Goods Receipt", "Nº NF Produtos"); o título desconhecido ou
    que diz só a entrada agrupa de novo sem o dia (estrito None: a entrega da mesma nota em dias diferentes); por fim,
    o fornecedor sozinho (None)."""
    data = proposta.mapa.get("data")
    for coluna in proposta.colunas:
        if coluna.indice == data:
            yield coluna, False
        elif coluna.indice in usadas or _diz(coluna, "COMPRAS", _MEDIDA):
            continue
        elif _diz(coluna, "COMPRAS", _DOCUMENTO_DA_NOTA) and not _diz(coluna, "COMPRAS", {"PRODUTO"}):
            yield coluna, True
        elif all(lt.atomos <= _DA_NOTA and ("PRODUTO" not in lt.atomos or lt.atomos & {"NOTA", "DOCUMENTO", "ENTRADA"})
                 for lt in _ler(coluna.titulo, "COMPRAS").leituras):  # o produto só ao lado da nota: não "Nº Item"
            yield coluna, False
            if all(lt.atomos <= {"ENTRADA"} for lt in _ler(coluna.titulo, "COMPRAS").leituras):
                yield coluna, None
    yield None, False


_RE_DIA = re.compile(r"\d{1,4}[./-]\d{1,2}[./-]\d{1,4}")  # o dia em qualquer grafia, sem a hora


def _conferir_compras(matriz, proposta: Proposta, completos: _Numeros) -> None:
    """Nas compras, o que o ETL faria com o relatório que a coerência por linha não vê (o dinheiro numa coluna que o
    compilador não lê, "Subtotal" ou "Net goods value", fica com _dinheiro_fora_do_mapa, que vale para os dois tipos):
    - item com valor e sem fornecedor (o fornecedor só na primeira linha do grupo): o ETL descartaria a linha;
    - o valor da nota repetido em cada item da mesma nota: o ETL o somaria uma vez por item."""
    mapa = proposta.mapa
    usadas = set(mapa.values()) | set(proposta.situacao)
    if "fornecedor" in mapa and "produto" in mapa:
        jf, jp = mapa["fornecedor"], mapa["produto"]
        quantias = [completos.coluna(j, j not in (mapa.get("qtde_comprada"),))
                    for c, j in mapa.items() if c in _CAMPOS_DE_DINHEIRO or c == "qtde_comprada"]
        fornecedores = matriz.iloc[completos.linhas, jf].tolist()
        produtos = matriz.iloc[completos.linhas, jp].tolist()
        sem_fornecedor = [i for i, (f, p) in enumerate(zip(fornecedores, produtos))
                          if etl._celula_vazia(f) and not etl._celula_vazia(p) and any(q[i] for q in quantias)]
        # O subtotal por fornecedor ("Subtotal", "Total do fornecedor" na coluna do item): o ETL o descarta, como deve.
        sem_unitario = _sem_unitario(proposta, "COMPRAS", completos)
        somas = [i for i in sem_fornecedor if sem_unitario(i) and _diz_total(produtos[i])]
        cita = _cita(matriz, completos.linhas, proposta, lambda k: str(produtos[k]))
        agregados = _agregados(completos.linhas, set(_linhas_do_etl(matriz, proposta, "COMPRAS", completos.linhas)),
                               quantias, somas, cita, exigir_rotulo=True) if somas else set()
        if any(i not in agregados for i in sem_fornecedor):
            raise Recusa("Há itens com quantidade ou valor e sem fornecedor (o fornecedor só na primeira linha do "
                         "grupo?): o motor do NEXO descartaria essas linhas. Preencha o fornecedor em todas as "
                         "linhas.")
    total = etl._total_explicito(mapa, "COMPRAS")
    if _total_fiscal_explicito(proposta, total):
        return  # A leitura do ETL resolve o total por nota ou sinaliza a identificação insuficiente.
    item = mapa.get("produto", mapa.get("codigo"))  # o item pelo nome ou, sem ele, pelo código
    if total and item is not None:
        valor = completos.coluna(mapa[total], True)
        fornecedores = (matriz.iloc[completos.linhas, mapa["fornecedor"]].tolist()
                        if proposta.direto and "fornecedor" in mapa else [None] * len(valor))
        # Com quantidade e unitário a coerência já provou o total de cada linha (_conferir_coerencia), e dois itens da
        # mesma nota com o mesmo total ali são coincidência. Para os demais títulos, mantém a análise original
        # de possíveis totais da nota em colunas cujo título não os declara de forma explícita.
        por_indice = proposta.colunas_por_indice()
        da_nota = mapa[total] in por_indice and _diz(por_indice[mapa[total]], "COMPRAS", {"NOTA"})
        jq, ju = mapa.get("qtde_comprada"), mapa.get("custo_unitario")
        provados = ([q is not None and u is not None
                     for q, u in zip(completos.coluna(jq, False), completos.coluna(ju, True))]
                    if (total == "produtos_total" or not da_nota) and jq is not None and ju is not None
                    else [False] * len(valor))
        quantidades = completos.coluna(jq, False) if jq is not None else [None] * len(valor)
        produtos = [etl._norm_chave(p) for p in matriz.iloc[completos.linhas, item].tolist()]
        # O dia, sem a hora e na grafia que for ("02/12/2026 10:11", "2026-12-02", "02.12.2026 10:11"); a data em
        # branco é a da linha de cima (o relatório que só escreve a data quando ela muda).
        datas = ([None if etl._celula_vazia(x) else etl.data_da_linha(x) or (_RE_DIA.match(str(x).strip())
                                                                              or [etl._norm_chave(x)])[0]
                  for x in matriz.iloc[completos.linhas, mapa["data"]].tolist()] if "data" in mapa
                 else [None] * len(valor))
        datas = list(accumulate(datas, lambda acima, dia: dia or acima))
        for coluna, estrito in _agrupadores_da_nota(proposta, usadas):
            documentos = (matriz.iloc[completos.linhas, coluna.indice].tolist() if coluna is not None
                          else ["*"] * len(valor))
            sem_dia = estrito is None  # a segunda passada do título desconhecido ou de entrada, sem o dia
            grupos = {}
            for f, d, dia, v, q, p, provado in zip(fornecedores, documentos, datas, valor, quantidades, produtos,
                                                   provados):
                if v and not provado and not etl._celula_vazia(d):
                    # Nos outros, itens de dias diferentes são de notas diferentes, e com o título do total que diz a
                    # nota cada valor é uma nota: duas notas do fornecedor no mesmo dia não se misturam.
                    k = (etl._norm_chave(f), etl._norm_chave(d))
                    chave = k if estrito or sem_dia else (*k, dia, v if da_nota else None)
                    grupos.setdefault(chave, []).append((v, q, p))
            itens = [g for g in grupos.values() if len(g) > 1]
            if estrito:
                repetido = any(len({v for v, _, _ in g}) < len(g) for g in itens)
            else:
                # O título não diz o documento ("Controle", "Lançamento", a data, o fornecedor), e o grupo pode juntar
                # notas: o valor da nota repetido faz de cada grupo sequências de dois ou mais itens seguidos com o
                # mesmo valor (um grupo com um valor avulso tem o valor de cada item). É o valor da nota quando o título
                # do total diz a nota e uma sequência junta produtos diferentes, ou, com mais de dois itens, quando a
                # quantidade muda numa sequência ou o total é o valor da compra ("Valor total", "Importe") e a sequência
                # junta produtos diferentes, ou quando duas sequências juntam produtos diferentes e uma tem três ou mais
                # itens ("Total Produtos"; dois pares de sabores do mesmo preço passam). Três ou mais itens seguidos com
                # o mesmo valor, produtos diferentes e quantidades diferentes (ou o valor da compra, "Valor total")
                # bastam, mesmo com uma nota de um item só no grupo (o valor dela é o do item nos dois leiautes). As
                # notas intercaladas, sem sequência, passam.
                sequencias = [list(s) for g in itens for _, s in groupby(g, key=lambda item: item[0])]
                diferentes = [s for s in sequencias if len({p for _, _, p in s}) > 1]
                repetido = bool(itens) and (any(len(s) > 2 and len({p for _, _, p in s}) > 1 and (
                    total == "valor_nf" or len({q for _, q, _ in s if q is not None}) > 1) for s in sequencias)
                                            or all(len(s) > 1 for s in sequencias) and (
                    da_nota and bool(diferentes)
                    or sum(map(len, itens)) > 2 and any(len({q for _, q, _ in s if q is not None}) > 1
                                                        or total == "valor_nf" and len({p for _, _, p in s}) > 1
                                                        for s in sequencias)
                    or len(diferentes) > 1 and any(len(s) > 2 for s in diferentes)))
            if repetido:
                rotulo = _rotulo_coluna(coluna) if coluna is not None else "mesmo fornecedor"
                raise Recusa(f"O valor da nota se repete nos itens da mesma nota ({rotulo}): o motor "
                             "do NEXO o somaria uma vez por item. Envie o relatório por nota ou com o valor de cada "
                             "item.")


def _linhas_do_etl(matriz, proposta: Proposta, tipo: str, linhas: list) -> list:
    """As linhas que o ETL soma (etl._filtrar_linhas_validas): sem a chave vazia, o rodapé ("Total geral") e o
    cabeçalho repetido; nas compras por item com fornecedor, também sem o total na coluna do produto
    ("Distribuidora A;SUBTOTAL;15;170,00", etl._compras_do_bruto). A coerência converte os números só delas, como o
    ETL, que tira o rodapé antes de converter (com o rodapé, "1.500" pode virar 1.500,00 aqui e 1,50 no ETL)."""
    if not ({"produto", "fornecedor"} & proposta.mapa.keys()):
        return linhas
    df = etl._construir_df_canonico(matriz, proposta.idx, proposta.mapa, proposta.altura)
    df["_linha_origem"] = range(proposta.idx + proposta.altura, len(matriz))
    df = etl._linhas_filtradas_do_relatorio(df, tipo)
    if tipo == "VENDAS":
        # O cálculo exclui ajustes avulsos como "Descontos:" da lista de produtos.
        # Uma linha de fechamento com esse rótulo não pode entrar na prova de soma em dobro.
        nomes = df["produto"].map(etl._normalizar_produto)
        df = df[etl._nomes_de_produto_validos(nomes)]
    aceitas = set(df["_linha_origem"])
    return [i for i in linhas if i in aceitas]


def _q_vezes_u(proposta: Proposta, tipo: str, validos: _Numeros):
    jq, ju = proposta.mapa.get(_QUANTIDADE[tipo]), proposta.mapa.get(_UNITARIO[tipo])
    if jq is None or ju is None:
        return None
    return [None if a is None or b is None else a * b
            for a, b in zip(validos.coluna(jq, False), validos.coluna(ju, True))]


def _perto(y, r, a=None, b=None, casas=None) -> bool:
    """O mesmo valor na linha (vazio vale zero): até meio centavo; contra quantidade × unitário, o arredondamento."""
    folga = _tolerancia(a or 0.0, b or 0.0, *casas) if casas else 0.005
    return abs((y or 0.0) - (r or 0.0)) <= folga


def _dinheiro_fora_do_mapa(proposta: Proposta, tipo: str, validos: _Numeros, so=None) -> None:
    """Coluna de dinheiro que ninguém lê pode ser o total de verdade ("Total com desconto", "Valor final", "Total a
    pagar", "Net goods value"): o ETL somaria outro número (o bruto, quantidade × unitário, o valor da nota) e o
    relatório sairia aprovado com o faturamento errado. Só passa a coluna que o título diz ser outra coisa (desconto,
    frete, imposto, comissão, margem, custo nas vendas, venda nas compras...) e não o total "com" ou "sem" ela, ou que
    traz em cada linha o mesmo valor de uma coluna de dinheiro do mapa (o total que o ETL usa entre elas) ou de
    quantidade × unitário, com o total do mapa vindo dela pelos ajustes identificados, ao centavo. A de título
    "<algo> - <ajuste>" (_hifen) passa só se o conteúdo provar que é o ajuste (_necessaria)."""
    k = L.conhecimento()
    mapa = proposta.mapa
    outros = _NAO_E_O_TOTAL | set(k.bloqueio_por_tipo[tipo]) | ({"CUSTO"} if tipo == "VENDAS" else set())
    usadas = set(mapa.values()) | set(proposta.situacao) | set(proposta.opcionais)
    referencias = [validos.coluna(j, True) for c, j in mapa.items() if c in _CAMPOS_DE_DINHEIRO]
    jt = mapa.get(etl._total_explicito(mapa, tipo))
    total = validos.coluna(jt, True) if jt is not None else None
    produto = _q_vezes_u(proposta, tipo, validos)
    if produto is not None:
        q, u = validos.coluna(mapa[_QUANTIDADE[tipo]], False), validos.coluna(mapa[_UNITARIO[tipo]], True)
        # Sem total no mapa, o ETL soma quantidade × unitário: a coluna tem de ser ela ao meio centavo (a folga do
        # arredondamento do unitário passa de R$ 240 por linha com 48.000 unidades a R$ 0,04).
        casas = (_casas(u, 2), _casas(q, 0)) if total is not None else None
    jq = mapa.get(_QUANTIDADE[tipo])
    quantidade = validos.coluna(jq, False) if jq is not None else None

    def contagem(j):  # a contagem "com desconto" não passa da quantidade da linha; o unitário com desconto passa
        return quantidade is None or all(abs(a or 0.0) <= abs(b or 0.0)
                                         for a, b in zip(validos.coluna(j, True), quantidade))
    for coluna in proposta.colunas:
        if coluna.indice in usadas or coluna.candidatos or coluna.generico or so is not None and coluna.indice not in so:
            continue
        leituras = _ler(coluna.titulo, tipo).leituras
        atomos = set().union(*(lt.atomos for lt in leituras)) if leituras else set()
        aplicado = _aplicado(coluna.titulo) or _hifen(coluna.titulo)
        # O total "com" ou "sem" o ajuste também com números inteiros ("Vendas com desconto" sem centavos); a
        # contagem não ("Unid. com desconto"), mas o unitário ou o pedido com desconto em moeda inteira sim
        # ("Unitário c/ desconto": 45 com 2 unidades).
        if not (_confere("dinheiro", coluna.perfil)
                or (_confere("numero", coluna.perfil)
                    and (atomos & _PALAVRAS_DE_TOTAL
                         or (aplicado and not (atomos & _CONTAGEM_DE_ITENS and contagem(coluna.indice)))))):
            continue
        if atomos & outros and not aplicado:
            continue
        y = validos.coluna(coluna.indice, True)
        if not any(y):
            continue  # sem valor nas linhas que o ETL soma: não muda o total
        if any(all(_perto(a, b) for a, b in zip(y, r)) for r in referencias):
            continue
        # Quantidade × unitário: o total do mapa tem de vir dela pelos ajustes, ao centavo (o "Montante do mês" ao lado
        # do "Montante líquido do ano" é outro total, mesmo dentro do arredondamento do unitário), e o total sem o
        # ajuste não fica abaixo do total usado ("Sales minus VAT" = quantidade × unitário, com o imposto no total).
        if (produto is not None and all(_perto(a, b, q[i], u[i], casas) for i, (a, b) in enumerate(zip(y, produto)))
                and (total is None or (_liquido_do_bruto(y, total, proposta, tipo, validos) and not (
                    aplicado and any(abs(c or 0.0) - abs(a or 0.0) > _UM_CENTAVO for a, c in zip(y, total)))))):
            continue
        if _hifen(coluna.titulo) and _necessaria(proposta, tipo, validos, coluna.indice):
            continue
        raise Recusa(f"A coluna {_rotulo_coluna(coluna)} traz valores em dinheiro que não são o total que o motor do "
                     "NEXO usaria, nem quantidade × unitário, e o título não diz o que são (pode ser o total líquido, "
                     "com desconto ou a pagar). O faturamento poderia sair errado; não é possível decidir com "
                     "segurança.")


_RE_SOMA = re.compile(r"(?i)tot|som|sum|amount|import|mont|quantia|cifra|aggregat|result|ergebnis|acumul|consolid")
# Rótulos de soma que o léxico não lê como total: o "Result" e o "Overall Result" do SAP, "Somatório", "Acumulado".
# Ficam fora do léxico: lá, "Resultado" seria lido como o valor da venda no título de uma coluna (o lucro da DRE).
_ROTULOS_DE_SOMA = frozenset({"result", "results", "resultado", "resultados", "ergebnis", "gesamtergebnis", "somas",
                              "somatorio", "somatoria", "sumatoria", "sumatorio", "sumas", "sums", "subtotais",
                              "subtotales", "subtotals", "acumulado", "consolidado"})


# Complementos de rótulos genéricos na coluna do fornecedor. O vocabulário geral
# de impressão também contém nomes comerciais possíveis e seria amplo demais aqui.
_GRUPOS_DE_COMPRAS = frozenset({
    "store", "supplier", "vendor", "group", "invoice", "purchases", "branch", "items",
    "loja", "fornecedor", "fornecedores", "grupo", "nota", "fiscal", "compras", "filial",
    "produtos", "itens", "mercadorias", "categoria", "departamento", "periodo", "dia", "mes",
})


def _palavra_de_soma(termo: str) -> bool:
    k = L.conhecimento()
    return (termo == "subtotal" or termo in _ROTULOS_DE_SOMA or "TOTAL" in k.palavras.get(termo, ())
            or "TOTAL" in k.abreviacoes.get(termo, ()))


def _diz_total(texto) -> bool:
    """O rótulo tem palavra de soma ("Total Mercearia", "Store total", "Subtotal", "Soma", "Overall Result"): pode ser
    o subtotal do grupo ou o total geral."""
    return bool(_RE_SOMA.search(str(texto))) and any(map(_palavra_de_soma, L.tokens_do_titulo(texto)))


def _cita(matriz, linhas: list, proposta: Proposta | None, rotulo):
    """cita(p, m): o rótulo da posição p não é o da própria linha m, e as palavras dele que não são de soma estão na
    linha m ou nos títulos das colunas ("Total Martins Comércio S.A." abaixo da nota da Martins, "Supplier total").
    A soma de uma linha só, sem isso, pode ser outra nota do mesmo valor, ou a venda ou a compra repetida sem a chave
    de um produto com a palavra no nome ("Colgate Total 12" vendido de novo): o rótulo feito só de palavras do rótulo
    da linha m não cita, salvo com uma palavra de soma a mais ("Total Colgate Total 12")."""
    k = L.conhecimento()
    nomes = (c.titulo for c in proposta.colunas) if proposta is not None else matriz.columns
    titulos = set(L.tokens_do_titulo(" ".join(nomes)))

    def cita(p, m):
        termos, dela = L.tokens_do_titulo(rotulo(p)), L.tokens_do_titulo(rotulo(m))
        if set(termos) <= set(dela) and not any(map(_palavra_de_soma, Counter(termos) - Counter(dela))):
            return False
        resto = {t for t in termos if not t.isdigit() and t not in k.vazias and not _palavra_de_soma(t)
                 and t not in _PALAVRAS_DE_RODAPE}
        return resto <= titulos | set(L.tokens_do_titulo(" ".join(map(str, matriz.iloc[linhas[m]].tolist()))))
    return cita


def _sem_unitario(proposta: Proposta, tipo: str, completos: _Numeros):
    """sem(k): a posição k não traz unitário (o subtotal e o rodapé não têm; a linha com unitário é item)."""
    ju = proposta.mapa.get(_UNITARIO[tipo])
    unitario = completos.coluna(ju, True) if ju is not None else None
    return lambda k: unitario is None or not unitario[k]


def _agregados(linhas: list, validas: set, numeros: list, candidatas: list, cita=None, folgas=None,
               *, exigir_rotulo=False) -> set:
    """Das posições candidatas (na ordem de `linhas`), as de agregado: cada número da linha é a soma das linhas que o
    ETL mantém no bloco contíguo logo acima, no logo abaixo ou em todas (o subtotal do grupo e o total geral), até
    meio centavo (mais folgas[c][p] na coluna c, quando dada). Bloco de uma linha só, só com cita(p, m) (_cita):
    senão seria a venda ou a nota repetida sem a chave."""
    n = len(linhas)
    mantida = [i in validas for i in linhas]
    acumulados = []
    for col in numeros:
        soma = [0.0]
        for m in range(n):
            soma.append(soma[-1] + ((col[m] or 0.0) if mantida[m] else 0.0))
        acumulados.append(soma)
    contagem = [0]
    for m in range(n):
        contagem.append(contagem[-1] + mantida[m])
    acima, inicio = [], 0
    for m in range(n):
        acima.append(inicio)  # o bloco acima de m: posições inicio..m-1
        if not mantida[m]:
            inicio = m + 1
    abaixo, fim = [n] * n, n
    for m in range(n - 1, -1, -1):
        abaixo[m] = fim  # o bloco abaixo de m: posições m+1..fim-1
        if not mantida[m]:
            fim = m
    folga = 0.005 + 1e-9 * n
    extras = folgas or [None] * len(numeros)
    achadas = set()
    for p in candidatas:
        for a, b in ((acima[p], p), (p + 1, abaixo[p]), (0, n)):
            dentro = mantida[p] and a <= p < b  # a própria linha, mantida, não entra na soma
            tamanho = contagem[b] - contagem[a] - dentro
            if tamanho < 1 or (tamanho == 1 and not (cita and cita(p, next(
                    m for m in range(a, b) if mantida[m] and m != p)))):
                continue
            # Descartar um item exige que o rótulo identifique o grupo independentemente da soma.
            # Conferir as bordas mantém o custo limitado mesmo para muitos subtotais.
            if exigir_rotulo and tamanho > 1:
                primeiro = next(m for m in range(a, b) if mantida[m] and m != p)
                ultimo = next(m for m in range(b - 1, a - 1, -1) if mantida[m] and m != p)
                if not (cita(p, primeiro) and cita(p, ultimo)):
                    continue
            if all(not col[p] or abs(col[p] - (soma[b] - soma[a] - (col[p] if dentro else 0.0)))
                   <= folga + (extra[p] if extra else 0.0) for col, soma, extra in zip(numeros, acumulados, extras)):
                achadas.add(p)
                break
    return achadas


def conferir_somas_de_fornecedor(quadro, valor, bruto):
    """No caminho nativo, confira as compras líquidas que o filtro de rodapé manteve.
    Não descarte notas de mesmo valor nem use o nome comercial como prova de soma.
    """
    if "fornecedor" not in quadro or quadro.empty:
        return
    nomes = quadro["fornecedor"].astype(str).tolist()
    operacao = [c for c in ("data", "codigo", "produto", "custo_unitario") if c in quadro]
    candidatas = [i for i, nome in enumerate(nomes)
                  if _diz_total(nome) and quadro.at[i, valor]
                  and all(etl._celula_vazia(quadro.at[i, c]) for c in operacao)]
    if not candidatas:
        return
    linhas = list(range(len(quadro)))
    numeros = [quadro.get("_valor_contabilizado_nf", quadro[valor]).tolist()]
    if valor != "valor_nf" and "valor_nf" in quadro:
        numeros.append(_normalizar_serie_monetaria(quadro["valor_nf"], bruto).tolist())
    if "qtde_comprada" in quadro:
        numeros.append(quadro["qtde_comprada"].tolist())
    cita = _cita(quadro, linhas, None, nomes.__getitem__)
    ativas = set(linhas)
    if (any(_parece_rodape(nomes[i]) for i in candidatas)
            or _agregados(linhas, ativas, numeros, candidatas, cita)
            or _agregados(linhas, ativas - set(candidatas), numeros, candidatas, cita)):
        raise ETLValidationError(
            "Uma linha de somatório seria contabilizada como compra. Retire o subtotal ou o rodapé e reenvie.",
            "somatorio_compras",
        )


def _conferir_chave(matriz, proposta: Proposta, tipo: str, completos: _Numeros) -> None:
    """Outra coluna também lida como a chave do ETL (o produto; nas compras, o fornecedor quando há): o ETL descarta a
    linha em que a coluna escolhida está vazia. Se a outra traz a chave nessa linha, com valor, o faturamento sairia
    menor (vale para a investigação e para a memória). Não contam a linha só com quantidade (o componente do kit: o
    total não muda) e o agregado com palavra de soma na outra coluna, cujos números são a soma de um bloco das linhas
    mantidas (o subtotal do grupo e o total geral: o ETL os descarta, como deve)."""
    mapa = proposta.mapa
    campo = "fornecedor" if tipo == "COMPRAS" and "fornecedor" in mapa else "produto"
    if campo not in mapa:
        return
    outras = [c for c in proposta.colunas if c.indice != mapa[campo] and campo in c.candidatos]
    if not outras:
        return
    validas = set(_linhas_do_etl(matriz, proposta, tipo, completos.linhas))
    dinheiro = [completos.coluna(j, True) for c, j in mapa.items() if c in _CAMPOS_DE_DINHEIRO]
    numeros = dinheiro + ([completos.coluna(mapa[_QUANTIDADE[tipo]], False)] if _QUANTIDADE[tipo] in mapa else [])
    escolhida = proposta.colunas_por_indice().get(mapa[campo])
    sem_unitario = _sem_unitario(proposta, tipo, completos)
    for outra in outras:
        com_ela = set(_linhas_do_etl(matriz, Proposta(proposta.idx, [], mapa={**mapa, campo: outra.indice}, altura=proposta.altura), tipo,
                                     completos.linhas))
        perdidas = [k for k, i in enumerate(completos.linhas)
                    if i in com_ela and i not in validas and any(col[k] for col in dinheiro)
                    and not _parece_rodape(str(matriz.iat[i, outra.indice]))]
        somas = [k for k in perdidas if sem_unitario(k) and _diz_total(matriz.iat[completos.linhas[k], outra.indice])]
        cita = _cita(matriz, completos.linhas, proposta,
                     lambda k, j=outra.indice: str(matriz.iat[completos.linhas[k], j]))
        agregados = _agregados(completos.linhas, validas, numeros, somas, cita, exigir_rotulo=proposta.direto) if somas else set()
        if any(k not in agregados for k in perdidas):
            raise Recusa(f"Há linhas com valor sem {_ROTULO_CAMPO[campo]} na coluna "
                         f"{_rotulo_coluna(escolhida) if escolhida else 'escolhida'}, mas com ele em "
                         f"{_rotulo_coluna(outra)}: o motor do NEXO descartaria essas linhas e o total sairia "
                         "menor. Não é possível decidir com segurança.")


def _conferir_rodape(matriz, proposta: Proposta, tipo: str, completos: _Numeros) -> None:
    """Subtotal ou rodapé que o ETL mantém e somaria como item: o total sairia em dobro (vale para a investigação e
    para a memória). É recusada a linha com palavra de soma em qualquer coluna ("Store total" e "Total Mercearia" na
    chave, "Subtotal" no código ou numa coluna de nível que o compilador não lê, com o grupo no produto):
    - cujos números são a soma de um bloco das linhas mantidas, com ou sem os outros subtotais no meio (sem o
      unitário, porque o preço médio do rodapé não é soma; sem coluna de total, com quantidade × unitário, na folga
      do preço médio arredondado);
    - ou que, sem unitário, só traz o rótulo e os números: vazia onde os itens trazem texto (código, data, documento,
      situação), com a palavra de soma em qualquer lugar do rótulo; sem essas colunas, no começo ou no fim dele (o
      rodapé que não fecha: a linha cancelada, a devolução, o centavo; nas compras por nota, a nota cancelada).
      Na coluna de fornecedor, um nome comercial com SUM ou TOTAL exige também uma lacuna típica de rodapé ou a
      confirmação da soma. Uma única nota do mesmo valor só comprova a soma quando o rótulo cita a nota.
    Também, sem olhar o rótulo, a linha sem unitário cujos números são a soma de todas as outras mantidas ("Todas as
    lojas"): com quantidade e valor, num relatório de cinco linhas ou mais; só com um número, de dez ou mais."""
    mapa = proposta.mapa
    campo = "fornecedor" if tipo == "COMPRAS" and "fornecedor" in mapa else "produto"
    if campo not in mapa:
        return
    linhas = completos.linhas
    validas = set(_linhas_do_etl(matriz, proposta, tipo, linhas))
    ju, jq = mapa.get(_UNITARIO[tipo]), mapa.get(_QUANTIDADE[tipo])
    dinheiro = [completos.coluna(j, True) for c, j in mapa.items() if c in _CAMPOS_DE_DINHEIRO]
    numeros = [completos.coluna(j, True) for c, j in mapa.items() if c in _CAMPOS_DE_DINHEIRO and j != ju]
    folgas = [None] * len(numeros)
    if jq is not None:
        q = completos.coluna(jq, False)
        if ju is not None and not numeros:
            u = completos.coluna(ju, True)
            numeros.append([None if a is None or b is None else a * b for a, b in zip(q, u)])
            folgas.append([0.01 + 0.5 * 10 ** -_casas(u, 2) * abs(a or 0.0) for a in q])
        numeros.append(q)
        folgas.append(None)
    sem_unitario = _sem_unitario(proposta, tipo, completos)
    mantidas = [k for k, i in enumerate(linhas) if i in validas]
    totais = [sum(col[k] or 0.0 for k in mantidas) for col in numeros]
    for k in mantidas:
        cheios = [(col[k], t) for col, t in zip(numeros, totais) if col[k]]
        if (sem_unitario(k) and any(col[k] for col in dinheiro)
                and ((len(cheios) >= 2 and len(mantidas) >= 5) or len(mantidas) >= 10)
                and all(abs(2 * v - t) <= 0.005 + 1e-9 * len(linhas) for v, t in cheios)):
            raise Recusa("Uma linha sem unitário traz a soma de todas as outras (o total geral, com um rótulo que o "
                         "filtro de rodapé do motor do NEXO não conhece): ela seria somada como se fosse um item, e o "
                         "total sairia em dobro. Tire o rodapé ou envie o relatório sem ele.")
    marcadas = set()
    for j in range(matriz.shape[1]):
        marcadas.update(k for k, v in enumerate(matriz.iloc[linhas, j].tolist()) if isinstance(v, str) and _diz_total(v))
    somas = [k for k in mantidas if k in marcadas and any(col[k] for col in dinheiro)]
    if not somas:
        return
    rotulos = sorted({mapa[c] for c in ("codigo", "produto", "fornecedor") if c in mapa}
                     | {c.indice for c in proposta.colunas if campo in c.candidatos})
    # O que separa o item do rodapé é o texto fora do rótulo e da chave (código, data, documento, situação): os
    # números (os do mapa e as outras colunas numéricas) o rodapé também traz.
    numericas = ({j for c, j in mapa.items() if c in _CAMPOS_DE_DINHEIRO or c == _QUANTIDADE[tipo]}
                 | {c.indice for c in proposta.colunas
                    if c.indice not in mapa.values() and _confere("numero", c.perfil)})
    texto = [x for x in range(matriz.shape[1]) if x not in numericas and x != mapa[campo]]
    posicoes_soma = set(somas)
    itens = [linhas[k] for k in mantidas if k not in posicoes_soma]
    cheias = set()  # as colunas de texto que os itens trazem (90% ou mais)
    for x in texto if itens else ():
        coluna = matriz.iloc[itens, x]
        if (coluna.notna() & (coluna.astype(str).str.strip() != "")).mean() >= 0.9:
            cheias.add(x)
    k_ = L.conhecimento()

    fornecedor = mapa.get("fornecedor") if tipo == "COMPRAS" else None
    if fornecedor is not None:
        cita_fornecedor = _cita(matriz, linhas, proposta, lambda k: str(matriz.iat[linhas[k], fornecedor]))

    def rodape(k):
        i = linhas[k]
        for j in rotulos:
            termos = [t for t in L.tokens_do_titulo(str(matriz.iat[i, j])) if not t.isdigit() and t not in k_.vazias]
            if j == fornecedor and not (cheias - {j}):
                # Um rótulo genérico ("Store total", "Supplier sum") ainda é suspeito por si só.
                # Uma identidade distinta continua sujeita à prova de soma em _agregados.
                if any(not _palavra_de_soma(t) and t not in _PALAVRAS_DE_RODAPE
                       and t not in _GRUPOS_DE_COMPRAS for t in termos):
                    continue
            if (any(map(_palavra_de_soma, termos))
                    and all(etl._celula_vazia(matriz.iat[i, x]) for x in texto if x != j)
                    and (cheias - {j} or _palavra_de_soma(termos[0]) or _palavra_de_soma(termos[-1]))):
                return True
        return False

    def bloco(p, m):
        """Bloco de uma linha: só a linha sem unitário, com a palavra de soma no rótulo (código, produto, fornecedor),
        num texto que a outra linha não repete (a venda repetida de um item da marca "Total" é item; a palavra de
        soma numa observação, "Pagamento total", não faz da linha um subtotal)."""
        i, h = linhas[p], linhas[m]
        return sem_unitario(p) and any(isinstance(matriz.iat[i, x], str) and _diz_total(matriz.iat[i, x])
                                       and matriz.iat[i, x] != matriz.iat[h, x]
                                       and (x != fornecedor or cita_fornecedor(p, m)) for x in rotulos)
    sem_os_outros = validas - {linhas[k] for k in somas}
    if (any(rodape(k) for k in somas if sem_unitario(k))
            or _agregados(linhas, validas, numeros, somas, bloco, folgas)
            or _agregados(linhas, sem_os_outros, numeros, somas, bloco, folgas)):
        raise Recusa("Uma linha com rótulo de soma traz a soma de outras linhas ou, sem unitário, só o rótulo e os "
                     "números (subtotal ou total geral que o filtro de rodapé do motor do NEXO não conhece): ela "
                     "seria somada como se fosse um item, e o total sairia em dobro. Tire o subtotal ou o rodapé, ou "
                     "envie o relatório sem ele.")


def _necessaria(proposta: Proposta, tipo: str, validos: _Numeros, j: int) -> bool:
    """A coluna de ajuste explica a diferença do total, ao centavo: sem ela, a coerência recusa. Senão ela pode ser o
    total com ou sem o ajuste, e o título não decide."""
    try:
        _conferir_coerencia(proposta, tipo, validos, sem=(j,))
    except Recusa:
        return True
    return False


def _conferir_descontos(proposta: Proposta, tipo: str, validos: _Numeros) -> None:
    """Coluna que o título diz ser desconto ou imposto em valor, até por grafia próxima, e que é o total com ele: pelo
    particípio ("Total descontado", "Discounted total", "Importe rebajado") ou porque, na maioria das linhas com
    valor, chega à metade do total. O ETL somaria o outro total. O desconto que explica o total (_ajustes) se mede
    contra o bruto da linha (o maior entre o total e quantidade × unitário); o ajuste que explica a diferença ao centavo
    (_necessaria) é o ajuste, de qualquer tamanho. Quantidade × unitário entra sem o
    acréscimo, o frete e o imposto da linha: com o IVA no unitário, eles passam do total pelo imposto, e o "Desconto"
    que traz o líquido ficaria abaixo da metade. Cupom, tabela e prazo de desconto sem centavos não são dinheiro; o
    particípio vale sempre ("Total descontado do mês")."""
    total = etl._total_explicito(proposta.mapa, tipo)
    jt = proposta.mapa.get(total)
    produto = _q_vezes_u(proposta, tipo, validos)
    referencia = validos.coluna(jt, True) if jt is not None else produto
    if referencia is None:
        return
    menos, _, mais = _ajustes(proposta)
    outros = [produto] if produto is not None else []
    acrescimos = [validos.coluna(j, True) for j in mais]
    bruto = [max([abs(r or 0.0)] + [abs(v[i]) - sum(abs(a[i] or 0.0) for a in acrescimos) for v in outros if v[i]])
             for i, r in enumerate(referencia)]
    usadas = set(proposta.mapa.values()) | set(proposta.situacao)
    for coluna in proposta.colunas:
        atomos = set().union(*(lt.atomos for lt in coluna.bloqueios))
        conceito = atomos & {"DESCONTO", "IMPOSTO"}
        participio = "DESCONTO" in conceito and _TOTAL_DESCONTADO.intersection(L.tokens_do_titulo(coluna.titulo))
        if (coluna.indice in usadas or not conceito or "PERCENTUAL" in atomos
                or (atomos & _NAO_E_DINHEIRO and not participio and not _confere("dinheiro", coluna.perfil))
                or not _confere("numero", coluna.perfil) or _aplicado(coluna.titulo) or _hifen(coluna.titulo)):
            continue
        y = validos.coluna(coluna.indice, True)
        if all(_perto(a, b) for a, b in zip(y, referencia)):
            continue  # repete o total (o mês sem desconto): não muda o faturamento
        if coluna.indice in (*menos, *mais) and _necessaria(proposta, tipo, validos, coluna.indice):
            continue
        pares = [(abs(d), r) for d, r in zip(y, bruto if coluna.indice in menos else map(abs, referencia)) if d and r]
        if pares and (participio or 2 * sum(d >= 0.5 * r for d, r in pares) > len(pares)):
            raise Recusa(f"A coluna {_rotulo_coluna(coluna)} é lida como "
                         f"{'desconto' if 'DESCONTO' in conceito else 'imposto'}, mas "
                         + ("o título diz o total com o desconto" if participio else
                            "na maioria das linhas chega à metade do total ou passa dela")
                         + ": pode ser o total com o ajuste (o líquido), que o motor do NEXO não usaria. O "
                         "faturamento poderia sair errado; não é possível decidir com segurança.")

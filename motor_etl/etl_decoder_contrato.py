"""Plano posicional mensal compartilhado pela aplicação e pelo worker isolado."""

import hashlib
import re
from collections import Counter

from nexo_compiler.lexico import conhecimento


VERSAO_PREVIA = "decoder 1.0 / 2026.12.06-1/2026.12.05-4"
# Tetos da memória: o título de uma coluna lida cabe em compilador_conhecimento.titulo; os do cabeçalho, no registro.
MAX_CHAVE = 120
MAX_TITULO = 200
_VERSAO_REGRAS = "decoder 1.2 / "
_RE_VERSAO_COMPATIVEL = re.compile(r"decoder 1\.[12] / [a-zA-Z0-9._-]{1,30}/[a-zA-Z0-9._-]{1,30}")


def versao():
    return _VERSAO_REGRAS + conhecimento().versao


def exige_revalidacao(versao_plano):
    """A assinatura e o histórico antigos continuam válidos. Reconfira a escolha dos campos ao reler."""
    return not versao_plano.startswith(_VERSAO_REGRAS)


def versao_compativel(versao_plano):
    """O ETL lê o plano validado, mesmo que a edição do léxico tenha mudado desde o upload."""
    return isinstance(versao_plano, str) and (
        versao_plano == VERSAO_PREVIA or _RE_VERSAO_COMPATIVEL.fullmatch(versao_plano) is not None
    )


def assinaturas_normalizadas(titulos):
    """Assinaturas compatíveis com a memória já existente, na ordem e por conjunto."""
    titulos = list(titulos)
    while titulos and not titulos[-1]:
        titulos.pop()
    ordem = hashlib.sha256("\x1f".join(titulos).encode()).hexdigest()
    conjunto = hashlib.sha256("\x1f".join(sorted(filter(None, titulos))).encode()).hexdigest()
    return ordem, conjunto, titulos


def chaves_normalizadas(titulos):
    """Chave da memória por posição. Títulos repetidos recebem o índice da ocorrência."""
    repetidos = Counter(titulos)
    vistos = Counter()
    chaves = {}
    for j, titulo in enumerate(titulos):
        chaves[j] = titulo if repetidos[titulo] == 1 else f"{titulo}#{vistos[titulo]}"
        vistos[titulo] += 1
    return chaves


CAMPOS = {
    "VENDAS": {"codigo", "produto", "estoque", "valor_custo", "valor_venda", "preco_unitario", "quantidade", "lucro"},
    "COMPRAS": {"codigo", "data", "fornecedor", "produtos_total", "valor_nf", "custo_unitario", "produto",
                "qtde_comprada"},
}
OPCIONAIS_VENDAS = {"data", "desconto", "documento", "categoria", "unidade", "hora"}


def plano_valido(plano, tipo, largura=1024):
    """Valida a estrutura do reconhecimento antes de acessar posições na matriz."""
    if not isinstance(tipo, str) or tipo not in CAMPOS or not isinstance(plano, dict) or plano.keys() != {
        "tipo", "versao", "linha", "altura", "mapa", "situacao", "opcionais", "assinatura", "adaptado"
    }:
        return False
    mapa, extras, situacao = plano["mapa"], plano["opcionais"], plano["situacao"]
    if (plano["tipo"] != tipo or not versao_compativel(plano["versao"]) or type(plano["adaptado"]) is not bool
            or type(plano["linha"]) is not int or not 0 <= plano["linha"] < 100
            or type(plano["altura"]) is not int
            or plano["altura"] not in ((1, 2) if plano["adaptado"] else (1, 2, 3))
            or not isinstance(plano["assinatura"], str) or not re.fullmatch("[0-9a-f]{64}", plano["assinatura"])
            or not isinstance(mapa, dict) or not mapa or not mapa.keys() <= CAMPOS[tipo]
            or not isinstance(extras, dict) or not extras.keys() <= (OPCIONAIS_VENDAS if tipo == "VENDAS" else set())
            or not isinstance(situacao, list) or len(situacao) > largura
            or (not plano["adaptado"] and (extras or situacao))):
        return False
    posicoes = [*mapa.values(), *extras.values(), *situacao]
    return (all(type(j) is int and 0 <= j < largura for j in posicoes)
            and len(posicoes) == len(set(posicoes)))


"""
NEXO - Faturamento Inteligente | Síntese executiva em semáforos (5W2H)
======================================================================
Converte os KPIs honestos da análise (indicador_analise + Curva ABC) em
"Cards de Indicadores de Risco" — o Sistema de Semáforos que substitui a
muralha de texto na devolutiva ao cliente.

Cada card é DERIVADO DO DADO (não de texto manual de IA) e segue a estrutura
administrativa 5W2H reduzida ao essencial:
    - "O que fazer"  (ação direta)
    - "Por que fazer" (justificativa curta)

Níveis (cores):
    critico      -> Vermelho  (ruptura / descompasso relevante)
    atencao      -> Amarelo   (descompasso moderado / dependência)
    oportunidade -> Verde     (concentração observada)

REGRA INEGOCIÁVEL (espelha o etl_processor): nenhum card afirma lucro, margem,
CMV ou rentabilidade. Trabalhamos só com faturamento, volume comprado e o
descasamento estimado entre compras e vendas (Pressão de Estoque).
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import NamedTuple

# Alertas de diferença entre fluxos monetários, como fração do faturamento.
PRESSAO_CRITICA = 0.15
PRESSAO_ATENCAO = 0.05


class Leitura(NamedTuple):
    sinal: str
    titulo: str
    motivo: str


def leitura_fluxos(vendas, compras, saldo):
    """Uma única interpretação para os cartões, gráfico e rascunho."""
    insuficiente = Leitura("indisponível", "Dados insuficientes", "Confira os dois totais e o período de origem.")
    try:
        v, c, d = (Decimal(str(valor)) for valor in (vendas, compras, saldo))
        if not all(n.is_finite() for n in (v, c, d)) or c - v != d:
            return insuficiente
    except (InvalidOperation, ValueError, TypeError):
        return insuficiente
    if not v and not c:
        return Leitura("zero", "Totais zerados", "Não há movimento líquido para avaliar a relação entre os fluxos.")
    if not d:
        return Leitura("zero", "Equilíbrio", "Os totais de compras e vendas são iguais em reais.")
    if d > 0:
        return Leitura("positivo", "Compras acima das vendas", "As compras líquidas superaram as vendas em reais.")
    return Leitura("negativo", "Vendas acima das compras", "As vendas superaram as compras líquidas em reais.")


def _f(valor) -> float:
    """Converte Decimal/None para float seguro."""
    try:
        return float(valor) if valor is not None else 0.0
    except (TypeError, ValueError):
        return 0.0


def gerar_semaforos(indicador, curva_abc=None) -> list[dict]:
    """
    Recebe um IndicadorAnalise (ou None) e, opcionalmente, a lista de
    ProdutoCurvaABC da análise. Devolve uma lista de cards-semáforo:

        {"nivel": "critico"|"atencao"|"oportunidade"|"info",
         "titulo": str, "o_que_fazer": str, "por_que": str}

    Sem indicador, devolve lista vazia (o template cai no estado "sem dados").
    """
    if indicador is None:
        return []

    leitura = leitura_fluxos(indicador.faturamento_total, getattr(indicador, "total_comprado", None),
                             indicador.saldo_estimado_compras_vendas)
    faturamento = _f(indicador.faturamento_total)
    saldo = _f(indicador.saldo_estimado_compras_vendas)
    sem_base = leitura.sinal == "indisponível" or faturamento <= 0
    ratio = saldo / faturamento if faturamento > 0 else 0
    nivel = "critico" if ratio > PRESSAO_CRITICA else "atencao" if ratio > PRESSAO_ATENCAO else "info"
    cards = [{
        "nivel": "atencao" if sem_base else nivel,
        "titulo": leitura.titulo,
        "o_que_fazer": ("Conferir os arquivos de vendas e compras e as devoluções antes de planejar reposição."
                        if sem_base else "Conferir prazos de recebimento, pagamentos e saldo físico antes de repor."),
        "por_que": leitura.motivo + (" Para medir giro, confira estoques e custos." if not sem_base else ""),
    }]
    if sem_base:
        return cards

    # Maior diferença em unidades, sem inferir saldo físico.
    nome_parado = indicador.produto_maior_saldo_parado_nome
    saldo_parado = _f(indicador.saldo_estimado_parado)
    if nome_parado and saldo_parado > 0:
        quantidade = f"{saldo_parado:,.3f}".rstrip("0").rstrip(".").translate(str.maketrans(".,", ",."))
        cards.append({
            "nivel": "atencao",
            "titulo": "Maior diferença em unidades",
            "o_que_fazer": f"Conferir o saldo físico de “{nome_parado}” antes de decidir sobre a reposição.",
            "por_que": f"As compras superaram as vendas em {quantidade} unidades no período.",
        })

    # --- 3. Concentração de faturamento na Classe A (Pareto) ---------------
    if curva_abc:
        classe_a = [p for p in curva_abc if p.classe_abc == "A"]
        if classe_a:
            n_a = len(classe_a)
            perc_a = sum(_f(p.percentual_individual) for p in classe_a)
            cards.append({
                "nivel": "oportunidade",
                "titulo": "Produtos estratégicos (Classe A)",
                "o_que_fazer": "Blindar o abastecimento e a precificação dos "
                               f"{n_a} produto(s) Classe A.",
                "por_que": f"Eles concentram ~{perc_a:.0f}% do faturamento "
                           "(Princípio de Pareto) — ruptura neles dói no caixa.",
            })

    return cards

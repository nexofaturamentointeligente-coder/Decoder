"""Período dos indicadores da análise. A cobertura contratual continua exigindo
todo o intervalo do cadastro e dos dados (contratos.contract_policy)."""

from calendar import monthrange
from datetime import date
import hashlib
import re

from motor_etl.etl_erros import ETLValidationError


def assinatura_cnpj(valor):
    """Identificador só para confronto no processo pai. Não registrar o documento no log."""
    reduzido = re.sub(r"[\s./-]", "", str(valor or "")).upper()
    return hashlib.sha256(reduzido.encode()).hexdigest()


def conferir_origem(analise, dados):
    documento = dados.get("empresa")
    if documento and documento != assinatura_cnpj(analise.empresa.cnpj):
        raise ETLValidationError("O CNPJ indicado no arquivo não pertence à empresa da análise.", "empresa_divergente")
    limites = dados.get("movimento")
    if limites:
        inicio, fim = periodo_do_registro(limites)
        if inicio < analise.periodo_inicio or fim > analise.periodo_fim:
            raise ETLValidationError(
                "Há movimentação fora do período cadastrado. Confira a empresa e as datas dos dois relatórios.",
                "movimento_fora_do_periodo",
            )


def conciliar_periodos(vendas, compras):
    """Compara os dois limites inclusivos. Um arquivo sem declaração não inventa datas."""
    if vendas and compras and vendas != compras:
        raise ETLValidationError(
            "Vendas e Compras têm períodos incompatíveis. Envie os dois relatórios "
            "com as mesmas datas de início e fim.", code="periodos_incompativeis",
        )
    return vendas or compras


def intervalo_valido(inicio, fim):
    return (inicio is None and fim is None) or (
        inicio is not None and fim is not None and inicio <= fim
    )


def periodo_do_registro(datas):
    """[] indica cabeçalho sem período. A ausência do campo identifica um uso legado."""
    if datas == []:
        return None
    if isinstance(datas, list) and len(datas) == 2 and all(isinstance(d, str) for d in datas):
        try:
            inicio, fim = map(date.fromisoformat, datas)
        except ValueError as erro:
            raise ETLValidationError("Data inválida no registro do arquivo.", "periodo_invalido") from erro
        if intervalo_valido(inicio, fim) and datas == [inicio.isoformat(), fim.isoformat()]:
            return inicio, fim
    raise ETLValidationError("Período inválido no registro do arquivo.", "periodo_invalido")


def validar_competencia(inicio, fim, mes, ano, tipo, quinzena, *, calendario_proprio=False):
    """O mês de encerramento identifica a competência. Validar antes do INSERT."""
    if not inicio or not fim or inicio > fim:
        return "Informe um intervalo válido."
    if (fim.year, fim.month) != (ano, mes):
        return "O mês e o ano de referência devem coincidir com o encerramento do período cadastrado."
    ultimo = monthrange(ano, mes)[1]
    if tipo == "QUINZENAL":
        if quinzena not in (1, 2) or (inicio.year, inicio.month) != (ano, mes):
            return "A quinzena deve pertencer a um único mês."
        limites = (1, 15) if quinzena == 1 else (16, ultimo)
        if inicio.day < limites[0] or fim.day > limites[1]:
            return f"A {quinzena}ª quinzena deve ficar entre os dias {limites[0]} e {limites[1]}."
    else:
        limites = (1, ultimo)
    if (inicio.day, fim.day) != limites and not calendario_proprio:
        return "Confira as datas. Para um intervalo parcial, confirme o calendário próprio da empresa."
    return None


def divergencia_cadastro(analise, inicio, fim):
    """A mesma trava antes de gravar indicadores e ao publicar, inclusive no acervo."""
    # Em acervos acumulados existem referências históricas de abertura.
    # Preservar esses rótulos. Dentro de um mês não pode haver duas leituras.
    a, b = analise.periodo_inicio, analise.periodo_fim
    if a and b and (a.year, a.month) == (b.year, b.month) and hasattr(analise, "tipo_analise"):
        erro = validar_competencia(a, b, analise.mes_referencia, analise.ano_referencia, analise.tipo_analise,
                                   getattr(analise, "quinzena_referencia", None), calendario_proprio=True)
        if erro:
            return erro
    if inicio is None and fim is None:
        return None
    if not intervalo_valido(inicio, fim) or (inicio, fim) != (analise.periodo_inicio, analise.periodo_fim):
        return ("O período identificado nos relatórios diverge do período cadastrado na análise. "
                "Confira as datas de início e fim e processe os arquivos na análise correspondente.")
    return None


def periodo_da_base(analise):
    indicador = getattr(analise, "indicador", None)
    inicio = getattr(indicador, "periodo_base_inicio", None)
    fim = getattr(indicador, "periodo_base_fim", None)
    return inicio, fim


def periodo_efetivo(analise):
    """Datas para exibição, inclusive de publicações antigas com cadastro divergente."""
    inicio, fim = periodo_da_base(analise)
    if inicio is not None and intervalo_valido(inicio, fim):
        return inicio, fim
    return analise.periodo_inicio, analise.periodo_fim


def referencia_periodo(analise, *, cadastro=False):
    # A consulta resumida do PDV também recebe referências só com mês e ano.
    if not hasattr(analise, "periodo_inicio") and not hasattr(analise, "periodo_fim"):
        return f"{analise.mes_referencia:02d}/{analise.ano_referencia}"
    inicio, fim = (analise.periodo_inicio, analise.periodo_fim) if cadastro else periodo_efetivo(analise)
    primeiro, ultimo = inicio.strftime("%m/%Y"), fim.strftime("%m/%Y")
    return primeiro if primeiro == ultimo else f"{primeiro} a {ultimo}"


def tipo_periodo(analise, *, cadastro=False):
    inicio, fim = (analise.periodo_inicio, analise.periodo_fim) if cadastro else periodo_efetivo(analise)
    if (inicio.year, inicio.month) != (fim.year, fim.month):
        return "Acumulada"
    return "Quinzenal" if analise.tipo_analise == "QUINZENAL" else "Mensal"

"""Mapeamento léxico-semântico de títulos para os campos do ETL.

Recebe os textos das colunas e o tipo do relatório. A localização do cabeçalho,
a leitura dos dados e a confirmação do plano pertencem à integração do ETL.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
import re

from motor_etl import etl_processor as etl
from motor_etl.etl_decoder_contrato import CAMPOS, assinaturas_normalizadas
from nexo_compiler import lexico as L

NATIVO, APROVADO, INVESTIGANDO, RECUSADO, IGNORADA = "NATIVO", "APROVADO", "INVESTIGANDO", "RECUSADO", "IGNORADA"
MEMORIA, INVESTIGACAO = "MEMORIA", "INVESTIGACAO"

_JANELA = 100           # linhas em que o cabeçalho é procurado (a mesma do ETL)
_AMOSTRA = 2000         # tamanho da amostra da validação comercial do ETL
_MAX_TITULO = 80
# Combinações de leituras do léxico numa compilação (lexico.orcamento), sem contar o que já estava no cache. O teto
# por título não basta: 512 títulos no teto (4.096 cada) levavam a validação ao prazo de 120 s. Os 216 relatórios
# legítimos medidos gastam no máximo 46; 100 mil é cerca de 5 s no pior caso. Acima disso, recusa.
ORCAMENTO_DE_COMBINACOES = 100_000
# Base de evidência de cada campo aprovado (vai para a memória): o que precisa ser reconfirmado a cada uso.
BASE_NATIVA, BASE_TITULO, BASE_TITULO_FRACO = "nativo", "titulo", "titulo_fraco"
# "Valor com desconto", "Venda s/ desconto": o valor antes ou depois do desconto, não o desconto.
_DESCONTO_APLICADO = frozenset({"com", "sem", "c", "s", "with", "without", "con", "sin", "apos", "after", "antes",
                                "before"})
# "Valor menos desconto", "Sales minus VAT", "Total ex-IVA", "Excl. VAT", "Menos impostos": o total sem o ajuste, por
# extenso. No começo do título ou depois de um termo que não é ajuste ("Imposto ex-ICMS" é o imposto), e antes de um
# ajuste de valor ("Total ex. anterior" é o do exercício anterior).
_MENOS_POR_EXTENSO = frozenset({"menos", "minus", "less", "ex", "excl", "excluding", "deduzido", "deduzida",
                                "deduzidos", "deduzidas", "deducido", "deducida", "deducted", "abatido", "abatida"})
_AJUSTES_DE_VALOR = frozenset({"DESCONTO", "IMPOSTO", "FRETE", "ACRESCIMO", "ENTREGA", "COMISSAO"})
# Conceitos que não são o total da linha: a coluna de dinheiro que o título diz ser um deles (e não "com" ou "sem"
# ele) não disputa o faturamento (_dinheiro_fora_do_mapa). Mais os do outro tipo de relatório e, nas vendas, o custo.
_NAO_E_O_TOTAL = frozenset({"DESCONTO", "PERCENTUAL", "ACRESCIMO", "FRETE", "ENTREGA", "IMPOSTO", "COMISSAO", "MARGEM",
                            "LUCRO", "META", "TABELA", "MINIMO", "MAXIMO", "CONTAGEM", "ESTOQUE", "PESO", "SALDO",
                            "PERDA", "ANTERIOR", "ULTIMO"})
_CAMPOS_DE_IDENTIDADE = frozenset({"codigo", "produto", "fornecedor", "data"})
# O valor da nota e o total dos produtos são o total da linha que o ETL usa nas compras (_total_explicito).
_TOTAIS_DA_COMPRA = frozenset({"valor_nf", "produtos_total"})
_QUANTIDADE = {"VENDAS": "quantidade", "COMPRAS": "qtde_comprada"}
_UNITARIO = {"VENDAS": "preco_unitario", "COMPRAS": "custo_unitario"}
_TOTAL = {"VENDAS": "valor_venda", "COMPRAS": "valor_nf"}
_ROTULO_CAMPO = {"codigo": "código do produto", "produto": "produto", "quantidade": "quantidade vendida",
                 "preco_unitario": "preço unitário", "valor_venda": "valor total da venda",
                 "valor_custo": "custo total", "estoque": "estoque", "data": "data", "fornecedor": "fornecedor",
                 "produtos_total": "total dos produtos", "valor_nf": "valor total da compra",
                 "custo_unitario": "custo unitário", "qtde_comprada": "quantidade comprada",
                 "situacao": "situação da linha", "generico": "valor"}
_RE_LETRA = re.compile(r"[^\W\d_]")


@dataclass
class Coluna:
    indice: int
    titulo: str
    normalizado: str
    estado: str = INVESTIGANDO
    campo: str | None = None
    candidatos: dict = field(default_factory=dict)   # campo -> Leitura do título
    lidos: set = field(default_factory=set)          # campos que o título diz com evidência forte
    generico: object = None                           # valor sem papel definido
    bloqueios: list = field(default_factory=list)     # leituras de significado incompatível
    desconhecidos: list = field(default_factory=list)
    perfil: dict = field(default_factory=dict)
    pela_biblioteca: bool = False
    nivel: str | None = None
    explicacao: str = ""
    motivo: str = ""

    @property
    def ambigua(self) -> bool:
        return bool(self.bloqueios) and bool(self.candidatos or self.generico)

    def evidencia(self) -> dict:
        return {"coluna": self.indice, "titulo": self.titulo[:_MAX_TITULO], "estado": self.estado,
                "campo": self.campo, "nivel": self.nivel, "explicacao": self.explicacao[:400],
                "motivo": self.motivo[:300], "perfil": {k: round(v, 3) if isinstance(v, float) else v
                                                        for k, v in self.perfil.items()}}


class Recusa(Exception):
    """Decisão de recusa com a explicação para o usuário. `contradicao`: a evidência contradiz um mapeamento
    memorizado (o leiaute aprendido é invalidado). `registro`: a explicação sem texto de célula, a que vai ao banco
    (a mensagem pode citar o valor ao próprio usuário)."""

    def __init__(self, mensagem: str, *, contradicao: bool = False, registro: str | None = None):
        super().__init__(mensagem)
        self.mensagem = mensagem
        self.contradicao = contradicao
        self.registro = _sem_citacao(registro or mensagem)


# O que vem do arquivo (título, valor de célula, texto do topo) vai entre aspas simples nas mensagens (_citar); o
# registro que vai ao banco troca cada citação por reticências.
_RE_CITACAO = re.compile(r"'[^']*'")


def _citar(texto, tamanho: int = 40) -> str:
    return "'" + str(texto)[:tamanho].replace("'", "’") + "'"


def _sem_citacao(texto: str) -> str:
    return _RE_CITACAO.sub("'…'", texto)


# ---------------------------------------------------------------------------------------------------------------
# Utilidades sobre os textos dos títulos
# ---------------------------------------------------------------------------------------------------------------
def _aliases(tipo):
    return (etl.ALIAS_VENDAS, etl._validar_vendas) if tipo == "VENDAS" else (etl.ALIAS_COMPRAS, etl._validar_compras)


def _disputa(campo, linhas):
    titulos = ", ".join(f"{j + 1} ({_citar(t)})" for j, t in linhas[:4])
    return Recusa(f"As colunas {titulos} disputam o campo {_ROTULO_CAMPO.get(campo, campo)}. "
                  "Identifique a coluna da operação antes de reenviar.")


def _mapa_nativo(linha: list, tipo: str, *, conferir=False, de_data=None) -> dict:
    """O mapa que o ETL faria desta linha como cabeçalho de uma linha (as mesmas regras de _detectar_cabecalho)."""
    aliases, _ = _aliases(tipo)
    titulos = [etl._chave_de_medida(v) for v in linha]
    percentuais = frozenset(j for j, v in enumerate(linha) if etl._titulo_de_percentual(v))
    if de_data is None:
        de_data = etl._colunas_de_data(titulos)
    conflitos = {}
    mapa = etl._mapear_cabecalho(titulos, aliases, etl._reserva_de(aliases), percentuais, de_data,
                                 conflitos=conflitos if conferir else None)
    for campo, indices in conflitos.items():
        nomes = {etl._norm_chave(linha[j]) for j in indices}
        # O leitor já confere esses sinônimos linha a linha e dá orientação
        # própria quando os títulos monetários são idênticos.
        if tipo == "VENDAS" and (
                (campo == "valor_venda" and nomes <= etl._TOTAIS_DE_VENDA)
                or (campo in etl._CAMPOS_SEM_TITULO_REPETIDO and len(nomes) == 1)):
            continue
        raise _disputa(campo, [(j, linha[j]) for j in indices])
    return mapa


def _celula_titulo(valor) -> bool:
    if etl._celula_vazia(valor):
        return False
    texto = str(valor).strip()
    return (len(texto) <= _MAX_TITULO and bool(_RE_LETRA.search(texto))
            and not etl._RE_DATA_COMO_TEXTO.fullmatch(texto))


def _ler(celula, tipo: str, completa: bool = True):
    return L.ler_titulo(str(celula).strip(), tipo, completa, etl._titulo_de_percentual(celula))


def _conceitos_medida(titulo, tipo, campo):
    if _celula_titulo(titulo):
        for leitura in _ler(titulo, tipo, False).leituras:
            if leitura.campo == campo and leitura.forte:
                return leitura.atomos
    return ()


def _forca_medida(titulo, tipo, campo):
    return etl._prioridade_titulo(campo, etl._chave_de_medida(titulo), _conceitos_medida(titulo, tipo, campo))


def _concorrente_do_lexico(titulos, tipo, mapa, de_data):
    """Um mapa completo pode ter deixado de fora uma medida explícita de outro vocabulário."""
    ocupadas = set(mapa.values()) | de_data
    for j, titulo in enumerate(titulos):
        if j in ocupadas or not _celula_titulo(titulo) or etl._titulo_de_percentual(titulo):
            continue
        chave = etl._chave_de_medida(titulo)
        for leitura in _ler(titulo, tipo, False).leituras:
            campo = leitura.campo
            if not leitura.forte or campo not in etl._CAMPOS_NUMERICOS:
                continue
            if campo == "produtos_total" and campo not in mapa and "valor_nf" in mapa:
                return True
            if campo not in mapa or campo in _mapa_nativo([titulo], tipo):
                continue
            if etl._prioridade_titulo(campo, chave, leitura.atomos) >= _forca_medida(titulos[mapa[campo]], tipo, campo):
                return True
    return False


_RE_DA_VENDA = re.compile(r"\b(?:da venda|de la venta)\b")


def _codigo_de_documento(titulo, tipo: str) -> bool:
    """O título diz o código da nota, da operação, do lançamento ou da venda ("Código da nota", "Cód. transação",
    "Código da venda"): o identificador do documento, nem o do produto nem uma medida. "Cód. Venda" e "EAN Venda", com
    os átomos de "Código da venda", não entram."""
    atomos = set().union(*(lt.atomos for lt in _ler(titulo, tipo).leituras))
    return "CODIGO" in atomos and "PRODUTO" not in atomos and bool(
        atomos & {"NOTA", "OPERACAO", "LANCAMENTO"} or _RE_DA_VENDA.search(etl._norm_chave(titulo)))


_RE_TRANSACAO = re.compile(r"\b(?:transacao|transacoes|transaccion|transacciones|transaction|transactions)\b")
_RE_TIPO_DA_OPERACAO = re.compile(r"\b(?:tipo|tipos|tp|type|types|mov|movto|movimento|movimentacao|movimiento"
                                  r"|movement|nat|natureza|naturaleza|nature|historico|oper|op|operacao|operacion"
                                  r"|operation|operacoes|historicos)\b")


_RE_TIPO = re.compile(r"\b(?:tipo|tipos|tp|type|types|nat|natureza|naturaleza|nature|historico|historicos)\b")


# A operação do próprio relatório não é outro sujeito: "Cód. NF Entrada" nas compras, "Nº Tipo Venda" nas vendas.
_DA_OPERACAO = {"VENDAS": frozenset({"VENDA"}), "COMPRAS": frozenset({"COMPRA", "ENTRADA"})}


def _palavras_lidas(titulo, tipo: str):
    """Os termos do título, os átomos e o título normalizado seguido das palavras que o léxico leu nele: o título colado
    ou abreviado ("CodTipoNF" = cod tipo nf, "CODHISTORICO" = cod + historico) diz o mesmo que o escrito por extenso.
    Na palavra grudada, também a palavra de onde vem cada pedaço ("CODTIPTRANSACAO": tip = tipo; "Mvto": mv =
    movimento)."""
    leitura = _ler(titulo, tipo)
    trilha = [o for lt in leitura.leituras for o in lt.trilha]
    origens = [x.lido_como for o in trilha if o.via == "segmentacao" for p in o.lido_como.split("+")
               for _, xs in L._pecas_de(p) for x in xs]
    lidas = " ".join([etl._norm_chave(titulo), *(o.lido_como.replace("+", " ") for o in trilha), *origens])
    return L.tokens_do_titulo(str(titulo)), set().union(*(lt.atomos for lt in leitura.leituras)), lidas


def _numero_do_documento(titulo, tipo: str) -> bool:
    """O título diz só o código e o documento: o número da nota, do lançamento ou registro, da transação ou da venda
    ("Código da nota", "Cód. Registro", "Cód. transação", "Código da venda"), coluna numérica que não é medida. O código
    do tipo da operação ("Cód. Tipo", "Cód. Mov.", "CodTipoNF", "Type Code"), da situação ("Cód. Sit. NF", "Invoice
    State Code"), fiscal ("Cód. Fiscal NF") ou de entrada e saída ("Cód. E/S NF") pode marcar a devolução ou o
    cancelamento: não é número de documento. A letra solta só vale no "NF-e". Nas compras, a nota de entrada ou da
    compra ("Cód. NF Entrada") é o documento."""
    termos, atomos, lidas = _palavras_lidas(titulo, tipo)
    normal = etl._norm_chave(titulo)
    soltas = [t for i, t in enumerate(termos) if len(t) == 1 and t.isalpha()
              and not (t == "e" and i and termos[i - 1].startswith("nf"))]
    return ("CODIGO" in atomos and not soltas
            and atomos <= {"CODIGO", "NOTA", "LANCAMENTO", "OPERACAO", "VENDA"} | _DA_OPERACAO.get(tipo, frozenset())
            and not _RE_TIPO_DA_OPERACAO.search(lidas)
            and bool(atomos & {"NOTA", "LANCAMENTO"} or _RE_DA_VENDA.search(normal) or _RE_TRANSACAO.search(lidas)))


def _codigo_de_efeito(titulo, tipo: str) -> bool:
    """O título bloqueado diz o tipo ou a situação da operação ou do documento, sem outro sujeito ("Cód. Tipo Doc.",
    "Nº Tipo", "Cód. Sit. Doc."; não "Nº Transação", "Nº Operação", "Tipo de Pagamento"): o código pode marcar a
    devolução ou o cancelamento. A operação do próprio relatório e o qualificador neutro não mudam isso ("Nº Tipo
    Venda", "Cód. Sit. Doc. Compra", "Nº Sit. Atual")."""
    _, atomos, lidas = _palavras_lidas(titulo, tipo)
    neutros = {a for a, papel in L.conhecimento().papel.items() if papel == "neutro"}
    atomos = atomos - _DA_OPERACAO.get(tipo, frozenset()) - neutros
    return (bool(atomos) and atomos <= {"CODIGO", "NUMERO", "DOCUMENTO", "NOTA", "OPERACAO", "SITUACAO", "LANCAMENTO"}
            and ("SITUACAO" in atomos or "OPERACAO" in atomos and bool(_RE_TIPO.search(lidas))))


def _titulos_normalizados(linha: list) -> list:
    return [etl._norm_chave(v) for v in linha]


def assinaturas(linha: list) -> tuple:
    """Assinatura estrutural (títulos na ordem) e de conjunto (títulos ordenados: aceita colunas reordenadas)."""
    return assinaturas_normalizadas(_titulos_normalizados(linha))


def chaves_das_colunas(linha: list) -> dict:
    """{coluna: chave} da memória: o título normalizado e, quando ele se repete na linha, a ocorrência ("valor#1")."""
    titulos = _titulos_normalizados(linha)
    repetidos = Counter(titulos)
    vistos = Counter()
    chaves = {}
    for j, titulo in enumerate(titulos):
        chaves[j] = titulo if repetidos[titulo] == 1 else f"{titulo}#{vistos[titulo]}"
        vistos[titulo] += 1
    return chaves


def _avaliar_coluna(coluna: Coluna, leitura) -> None:
    k = L.conhecimento()
    if leitura.desconhecidos:
        coluna.estado, coluna.desconhecidos = IGNORADA, list(leitura.desconhecidos)
        coluna.motivo = "termo desconhecido: " + ", ".join(f"'{t}'" for t in leitura.desconhecidos)
        return
    if leitura.excedido:
        coluna.estado, coluna.motivo = IGNORADA, "o título admite leituras demais para decidir"
        return
    for lt in leitura.leituras:
        if lt.classe in (L.ALVO, L.AUX):
            if lt.forte:
                coluna.lidos.add(lt.campo)
            atual = coluna.candidatos.get(lt.campo)
            if atual is None or L.PESO[lt.nivel] > L.PESO[atual.nivel]:
                coluna.candidatos[lt.campo] = lt
        elif lt.classe == L.GENERICO:
            coluna.generico = coluna.generico or lt
        elif lt.classe == L.BLOQUEADO:
            coluna.bloqueios.append(lt)
    melhor = max([*coluna.candidatos.values(), coluna.generico, *coluna.bloqueios],
                 key=lambda lt: L.PESO[lt.nivel] if lt else -1, default=None)
    if melhor is not None:
        coluna.explicacao = L.explicar(melhor)
        coluna.nivel = melhor.nivel
    if coluna.ambigua:
        rotulos = sorted({k.rotulo[a] for lt in coluna.bloqueios for a in lt.bloqueios_fortes})
        coluna.motivo = ("o título também pode ser " + ", ".join(rotulos)
                         + "; a coluna não é usada")
        coluna.estado = IGNORADA
        coluna.candidatos, coluna.generico = {}, None
    elif coluna.bloqueios and not coluna.candidatos and not coluna.generico:
        rotulos = sorted({k.rotulo[a] for lt in coluna.bloqueios
                          for a in (lt.bloqueios_fortes or lt.atomos) if k.papel[a] != "neutro"})
        coluna.estado, coluna.motivo = IGNORADA, "é " + ", ".join(rotulos) + ", não campo do ETL"
    elif len(coluna.candidatos) > 1:
        coluna.estado, coluna.motivo = IGNORADA, "o título admite mais de um campo"
    elif not coluna.candidatos and not coluna.generico:
        coluna.estado, coluna.motivo = IGNORADA, "títulos conhecidos que não formam campo do ETL"

def _cobre_obrigatorios(campos: set, generico: bool, tipo: str) -> bool:
    if tipo == "VENDAS":
        return {"produto", "quantidade"} <= campos and bool(generico or {"valor_venda", "preco_unitario"} & campos)
    return bool({"fornecedor", "produto"} & campos) and bool(
        generico or {"valor_nf", "produtos_total"} & campos or {"custo_unitario", "qtde_comprada"} <= campos)


def analisar_titulos(titulos: list[str], tipo: str) -> list[Coluna]:
    """Reúne as leituras possíveis dos textos, preservando a posição de cada coluna."""
    colunas = []
    for indice, texto in enumerate(titulos):
        if _celula_titulo(texto):
            coluna = Coluna(indice, texto.strip(), etl._norm_chave(texto))
            _avaliar_coluna(coluna, _ler(texto, tipo))
            colunas.append(coluna)
    return colunas


# ---------------------------------------------------------------------------------------------------------------
# Mapa proposto pelos títulos
# ---------------------------------------------------------------------------------------------------------------
@dataclass
class Proposta:
    idx: int
    colunas: list
    mapa: dict = field(default_factory=dict)        # campo -> coluna (o do ETL nativo mais o do decoder)
    nativo: dict = field(default_factory=dict)       # o que o ETL já lia nesta linha (não é renomeado)
    situacao: list = field(default_factory=list)     # colunas renomeadas para "Situação"
    origem: str = INVESTIGACAO
    id_layout: int | None = None
    bases: dict = field(default_factory=dict)        # campo -> base de evidência (nativo, título forte ou fraco)
    opcionais: dict = field(default_factory=dict)    # coluna -> título do ETL de um campo opcional (data, desconto...)
    coerencia: dict = field(default_factory=dict)    # linhas comparáveis e incoerentes (sem valores)
    disputas: dict = field(default_factory=dict)     # ambiguidades sem critério de desempate

    altura: int = 1
    direto: bool = False

    def colunas_por_indice(self) -> dict:
        return {c.indice: c for c in self.colunas}


def _fechar(colunas: list) -> list:
    """A trilha de evidências: coluna que ficou sem decisão (o relatório foi decidido antes) não é usada."""
    for coluna in colunas:
        if coluna.estado == INVESTIGANDO:
            coluna.estado = IGNORADA
    return [coluna.evidencia() for coluna in colunas[:200]]


def _rotulo_coluna(coluna: Coluna) -> str:
    return _citar(coluna.titulo)


def _sem_papel(colunas: list) -> "Recusa":
    sujeito = ("A coluna {} traz" if len(colunas) == 1 else "As colunas {} trazem").format(
        ", ".join(_rotulo_coluna(c) for c in colunas[:4]))
    return Recusa(f"{sujeito} valores sem papel definido no título (unitário, total ou custo). Não é possível "
                  "decidir com segurança.")


def _montar_mapa(proposta: Proposta, tipo: str, nativo: dict, *, estrito=True) -> None:
    """Completa o mapa nativo com as correspondências inequívocas dos títulos."""
    por_indice = {c.indice: c for c in proposta.colunas}
    for campo, j in nativo.items():
        coluna = por_indice.get(j)
        if not estrito or coluna is None or campo == "lucro":
            continue
        # Um alias parcial pode coincidir com uma identidade. O título que o decoder lê
        # como outro campo, mesmo sem o conteúdo confirmar, ou como valor numa coluna de identidade, é conflito.
        outro = ([c for c in coluna.candidatos if c != campo] or ([] if campo in coluna.lidos else sorted(coluna.lidos))
                 or (["generico"] if coluna.generico and campo in _CAMPOS_DE_IDENTIDADE else []))
        if campo in _TOTAIS_DA_COMPRA and set(outro) <= _TOTAIS_DA_COMPRA:
            outro = []  # "Montante total comprado por artigo": o mesmo total; a leitura nativa fica
        if campo not in coluna.candidatos and (coluna.bloqueios or outro):
            leitura = (", ".join(_ROTULO_CAMPO.get(c, c) for c in outro) if outro else coluna.motivo)
            raise Recusa(f"A coluna {_rotulo_coluna(coluna)} é lida pelo motor do NEXO como "
                         f"{_ROTULO_CAMPO.get(campo, campo)}, mas o decoder a reconhece de outra forma "
                         f"({leitura}). Não é possível decidir com segurança.")
    proposta.nativo = dict(nativo)
    mapa = dict(nativo)
    propostas = defaultdict(list)
    for coluna in proposta.colunas:
        if coluna.indice in nativo.values():
            coluna.campo = next(c for c, j in nativo.items() if j == coluna.indice)
            coluna.estado = APROVADO
            continue
        if len(coluna.candidatos) == 1 and not coluna.generico:
            propostas[next(iter(coluna.candidatos))].append(coluna)
    for campo, disputa in propostas.items():
        if campo == "situacao":
            continue
        if campo in etl._CAMPOS_NUMERICOS and not estrito:
            concorrentes = [c for c in disputa if c.candidatos[campo].forte]
            if campo in mapa and mapa[campo] in por_indice:
                concorrentes.append(por_indice[mapa[campo]])
            if len(concorrentes) > 1:
                conceitos = {c.indice: _conceitos_medida(c.titulo, tipo, campo) for c in concorrentes}
                candidatos = [(c.indice, etl._chave_de_medida(c.titulo)) for c in concorrentes]
                melhores = etl._preferidas(campo, candidatos, conceitos)
                if len(melhores) > 1:
                    proposta.disputas[campo] = [(j, por_indice[j].titulo) for j in melhores]
                elif melhores and mapa.get(campo) != melhores[0]:
                    if campo in mapa:
                        anterior = por_indice[mapa.pop(campo)]
                        anterior.campo, anterior.estado = None, IGNORADA
                    disputa = [por_indice[melhores[0]]]
        if campo in mapa:
            if not estrito or campo in _CAMPOS_DE_IDENTIDADE:
                for coluna in disputa:
                    coluna.estado, coluna.motivo = IGNORADA, f"o {_ROTULO_CAMPO[campo]} já vem de outra coluna"
                continue
            raise Recusa(f"As colunas {_rotulo_coluna(por_indice[mapa[campo]]) if mapa[campo] in por_indice else ''}"
                         f" e {', '.join(_rotulo_coluna(c) for c in disputa)} disputam o campo "
                         f"{_ROTULO_CAMPO.get(campo, campo)}.")
        if len(disputa) > 1:
            if not estrito:
                for coluna in disputa:
                    coluna.estado, coluna.motivo = IGNORADA, "mais de uma coluna indica este campo"
                continue
            raise Recusa(f"As colunas {', '.join(_rotulo_coluna(c) for c in disputa)} disputam o campo "
                         f"{_ROTULO_CAMPO.get(campo, campo)} e o título não separa uma delas.")
        mapa[campo] = disputa[0].indice
        disputa[0].campo, disputa[0].estado = campo, APROVADO
    proposta.mapa = mapa
    for campo, j in mapa.items():
        coluna = por_indice.get(j)
        if nativo.get(campo) == j or coluna is None:
            proposta.bases[campo] = BASE_NATIVA
        else:
            lt = coluna.candidatos.get(campo)
            proposta.bases[campo] = BASE_TITULO if lt is not None and lt.forte else BASE_TITULO_FRACO
    # Valor sem papel no título ("Valor", "Value", "Vlr") ou que o título deixa entre unitário e total: o conteúdo não
    # atribui papel (o ETL também não lê "Valor" sozinho, RESERVA_VENDAS).
    pendentes = [c for c in proposta.colunas if c.estado != APROVADO and (c.generico or len(c.candidatos) > 1)
                 and set(c.candidatos) <= {_TOTAL[tipo], _UNITARIO[tipo]}]
    if estrito and pendentes:
        raise _sem_papel(pendentes)
    proposta.situacao = [c.indice for c in proposta.colunas
                         if c.estado != APROVADO and set(c.candidatos) == {"situacao"} and not c.generico
                         and not _situacao_nativa(c.normalizado)]
    usadas = set(mapa.values())
    for coluna in proposta.colunas:
        if coluna.indice in proposta.situacao:
            coluna.campo, coluna.estado = "situacao", APROVADO
        elif coluna.indice not in usadas and _situacao_nativa(coluna.normalizado):
            coluna.campo, coluna.estado = "situacao", APROVADO
            coluna.motivo = "o ETL já lê esta coluna como situação da linha"


# Campos cuja coluna, quando o título os diz com força, não pode sumir em silêncio: o ETL calcularia sem ela (o total
# dos produtos passa à frente do valor da nota; sem o total, a venda vira quantidade × unitário).
_CAMPOS_QUE_NAO_SOMEM = frozenset({"quantidade", "preco_unitario", "valor_venda", "valor_custo", "produtos_total",
                                   "valor_nf", "custo_unitario", "qtde_comprada"})


def _situacao_nativa(titulo_norm: str) -> bool:
    return bool(etl._RE_COLUNA_SITUACAO.search(titulo_norm)) and not etl._RE_COLUNA_DE_OUTRO_ASSUNTO.search(titulo_norm)


_CONECTORES = frozenset({"of", "de", "do", "da", "dos", "das", "del"})
_RE_MENOS = re.compile(r"\s(?:-|−|\(-\))\s")


def _e_ajuste(termo: str) -> bool:
    return any(o.atomos & _NAO_E_O_TOTAL for o in L.opcoes_do_termo(termo, False))


def _e_ajuste_de_valor(termo: str) -> bool:
    return any(o.atomos & _AJUSTES_DE_VALOR for o in L.opcoes_do_termo(termo, False))


def _aplicado(titulo: str) -> bool:
    """"Total com desconto", "Valor s/ desc.", "Total c/ frete", "Total after discount", "Net of discount",
    "Montante líquido de impostos", "Sales minus VAT", "Total ex-IVA": o valor com (ou sem) o desconto, o frete ou o
    imposto, e não o desconto, o frete ou o imposto. A palavra vem antes do ajuste; o "líquido de" e o "menos" por
    extenso, no começo do título ("Excl. VAT", "Menos impostos") ou depois de um termo que não é ajuste ("Desconto s/
    venda", "Desconto líquido", "Net discount", "Frete líquido de impostos" e "Imposto ex-ICMS" são o ajuste). O
    "<algo> - <ajuste>" fica com _hifen."""
    termos = L.tokens_do_titulo(str(titulo))
    exige = None  # o ajuste que tem de vir depois da palavra
    for i, termo in enumerate(termos):
        if termo in _DESCONTO_APLICADO:
            exige = exige or _e_ajuste
        elif termos[i + 1:i + 2] and termos[i + 1] in _CONECTORES and any(
                "LIQUIDO" in o.atomos for o in L.opcoes_do_termo(termo, False)):
            if not any(map(_e_ajuste, termos[:i])):
                exige = exige or _e_ajuste
        elif termo in _MENOS_POR_EXTENSO:
            if not any(map(_e_ajuste, termos[:i])):
                exige = exige or _e_ajuste_de_valor
        elif exige is not None and exige(termo):
            return True
    return False


def _hifen(titulo: str) -> bool:
    """"Total - desconto", "NF - IPI", "Venda - Desconto": o total sem o ajuste, ou o grupo e o ajuste (título de
    exportação de BI), e o título não decide. A validação comercial do ETL só aceita a coluna como ajuste quando,
    sem ela, a coerência não fecha (etl_validacao_comercial._necessaria). "Desconto - R$" é o desconto."""
    texto = str(titulo)
    menos = _RE_MENOS.search(texto)
    return bool(menos and not any(map(_e_ajuste, L.tokens_do_titulo(texto[:menos.start()])))
                and any(map(_e_ajuste, L.tokens_do_titulo(texto[menos.end():]))))


def _obrigatorios(proposta: Proposta, tipo: str) -> None:
    _, valida = _aliases(tipo)
    if valida(proposta.mapa):
        return
    faltam = []
    mapa = proposta.mapa
    if tipo == "VENDAS":
        faltam += [c for c in ("produto", "quantidade") if c not in mapa]
        if not {"valor_venda", "preco_unitario"} & mapa.keys():
            faltam.append("valor_venda")
    else:
        if not {"fornecedor", "produto"} & mapa.keys():
            faltam.append("produto")
        if not ({"valor_nf", "produtos_total"} & mapa.keys() or {"custo_unitario", "qtde_comprada"} <= mapa.keys()):
            faltam.append("valor_nf")
    nomes = ", ".join(_ROTULO_CAMPO[c] for c in faltam)
    duvidas = [f"{_rotulo_coluna(c)}: {c.motivo}" for c in proposta.colunas if c.estado == IGNORADA and c.motivo]
    raise Recusa(f"O decoder não identificou com segurança: {nomes}."
                 + (" Colunas sem leitura segura — " + "; ".join(duvidas[:4]) + "." if duvidas else ""))


# ---------------------------------------------------------------------------------------------------------------
# Campos opcionais das vendas
# ---------------------------------------------------------------------------------------------------------------
# Campos opcionais das vendas que o ETL lê pelo título inteiro (_colunas_de_cadastro): o conceito exigido, os
# qualificadores que o título pode ter, o título que o ETL reconhece e o perfil do conteúdo (None: qualquer).
_OPCIONAIS = (("data", {"DATA"}, {"VENDA", "EMISSAO", "NOTA", "DOCUMENTO", "LANCAMENTO", "OPERACAO"}, "Data", "data"),
              ("desconto", {"DESCONTO"}, {"VALOR", "TOTAL", "VENDA"}, "Desconto", "numero"),
              ("documento", {"DOCUMENTO"}, {"NUMERO", "VENDA", "NOTA"}, "Documento", "identificador"),
              ("categoria", {"CATEGORIA"}, {"PRODUTO"}, "Categoria", "texto"),
              ("unidade", {"LOJA"}, {"NOME"}, "Loja", None),
              ("hora", {"HORA"}, {"VENDA", "EMISSAO"}, "Hora", None))


def _opcionais(proposta: Proposta, tipo: str) -> None:
    """Colunas opcionais das vendas com título que o ETL não reconhece ("Date of sale", "Discount", "Receipt",
    "Category", "Store"): ganham o título que ele reconhece, para os dados chegarem à leitura de cadastro como
    chegariam no relatório nativo. O que o ETL já reconhece no título original fica como está."""
    if tipo != "VENDAS":
        return
    usadas = set(proposta.mapa.values()) | set(proposta.situacao)
    for coluna in proposta.colunas:
        # O título que o ETL já lê como situação da linha ("Data movimentação") não é renomeado: o ETL deixaria de
        # ler a situação (a cancelada voltaria ao faturamento).
        if coluna.indice in usadas or _situacao_nativa(coluna.normalizado):
            continue
        fortes = [lt for lt in _ler(coluna.titulo, tipo).leituras if lt.forte]
        atomos = set().union(*(lt.atomos for lt in fortes)) if fortes else set()
        aplicado = _aplicado(coluna.titulo) or _hifen(coluna.titulo)
        for chave, exigidos, qualificadores, titulo, _ in _OPCIONAIS:
            if (exigidos <= atomos and atomos - exigidos <= qualificadores
                    and not (chave == "desconto" and aplicado)):
                proposta.opcionais[coluna.indice] = (chave, titulo)
                break


_PERIODO_ACUMULADO = re.compile(r"\b(?:ytd|mtd|anual|annual|year|ano|yearly|acumulad[oa]|anterior|previous)\b")
_TRIBUTO = re.compile(r"\b(?:tributavel|tributario|imponible|taxable|excluido|exclusive|excl|vat|iva|icms)\b")
# "Receitas financeiras", "Financial income": valor financeiro do relatório que não é o faturamento das vendas.
_RECEITA_FINANCEIRA = re.compile(
    r"\b(?:(?:receitas?|rendimentos?|ingresos?|rendimientos?)\s+(?:financeir[oa]s?|financier[oa]s?)"
    r"|financial\s+(?:income|revenues?))\b"
)


def _conferir_faturamento(titulos, mapa, tipo):
    j = mapa.get("valor_venda") if tipo == "VENDAS" else None
    if j is not None and _RECEITA_FINANCEIRA.search(etl._norm_chave(titulos[j])):
        raise Recusa("A coluna escolhida descreve receitas financeiras. Confira o total de vendas informado.")


# A descrição do item na nota, com o qualificador da própria descrição ("Descrição Completa NF", "Descrição NF Venda");
# não a da operação ou da situação ("Descrição Operação NF") nem a do documento qualificado ("Descrição do Doc. Fiscal").
_DA_DESCRICAO_NA_NOTA = frozenset({"DESCRICAO", "NOTA", "COMPLETO", "COMERCIAL", "FISICO", "VENDA", "ENTRADA",
                                   "EMISSAO", "UNITARIO"})


def _descricao_fiscal(atomos) -> bool:
    """A descrição do item no documento fiscal ("Descrição NF", "Descrição Cupom", "Descrição Completa NF")."""
    return "DESCRICAO" in atomos and (atomos <= {"DESCRICAO", "NOTA", "DOCUMENTO"}
                                      or "NOTA" in atomos and atomos <= _DA_DESCRICAO_NA_NOTA)


# O produto com o qualificador da nota, da venda ou da compra ("Produto NF", "Produto Vendido"); não o grupo, a marca
# ou o tipo do produto.
_DO_PRODUTO_NA_NOTA = frozenset({"PRODUTO", "DESCRICAO", "NOME", "NOTA", "DOCUMENTO", "VENDA", "COMPRA", "ENTRADA",
                                 "FATURAMENTO"})
_RE_SERVICO = re.compile(r"\bserv(?:ico|icos)?\b")


def _le_o_produto(coluna, tipo) -> bool:
    """A coluna lê o produto: tem a leitura do produto ou diz o produto com o qualificador da
    nota ("Produto NF", "Produto Vendido") ou é o produto ou serviço que só o ETL lê ("Produto/Serviço"). "Origem
    Mercadoria", "Produto Controlado" não contam."""
    if "produto" in coluna.candidatos:
        return True
    leituras = _ler(coluna.titulo, tipo).leituras
    return (any("PRODUTO" in lt.atomos and lt.atomos <= _DO_PRODUTO_NA_NOTA for lt in leituras) if leituras
            else _mapa_nativo([coluna.titulo], tipo) == {"produto": 0}
            and bool(_RE_SERVICO.search(coluna.normalizado)))


def _identidade_de_outro_sujeito(coluna, tipo, colunas=()):
    """O título nomeia a loja, o fornecedor, o cliente, a marca ("Marca do produto", "Produtor") ou um cadastro, o
    decoder o bloqueia sem ler campo nenhum ("Código do pedido", "Código do vendedor") ou ele nomeia a nota, a
    operação, a situação, o lançamento ou o código da nota ou da venda, e não o produto ("Cód. transação", "Descrição
    da situação", "Código da nota", "Código da venda"). A descrição do produto no documento fiscal ("Descrição NF",
    "Descrição Cupom") fica com o ETL quando nenhuma outra coluna lê o produto; ao lado de "Produto", "Descrição do
    documento" é o documento. "Cód. Venda" (nos átomos, igual a "EAN Venda") fica com o ETL."""
    atomos = set().union(*(l.atomos for l in _ler(coluna.titulo, tipo).leituras))
    fiscal = _descricao_fiscal(atomos) and not any(c.indice != coluna.indice and _le_o_produto(c, tipo)
                                                    for c in colunas)
    documento = "PRODUTO" not in atomos and not fiscal and (atomos & {"NOTA", "OPERACAO", "SITUACAO", "LANCAMENTO"}
                                                            or _codigo_de_documento(coluna.titulo, tipo))
    return bool(atomos & {"LOJA", "FORNECEDOR", "CLIENTE", "MARCA"}
                or (coluna.bloqueios and not coluna.candidatos and not fiscal)
                or (documento and not coluna.candidatos) or etl._RE_TITULO_DE_CADASTRO.search(coluna.normalizado))


def _desfazer_alias_de_identidade_parcial(nativo, colunas, tipo):
    """Um alias parcial de identidade cede a dois títulos fortes e distintos: o da própria coluna, que diz outra
    identidade ou uma medida ("Unidades das mercadorias adquiridas" é quantidade), e o de outra coluna, que diz o
    campo de identidade ("Designações dos produtos"). O código ou o produto tirado de uma coluna de outro sujeito
    ("Código da loja") cede antes, também à coluna que o ETL deu a outro alias de identidade ("Referência da
    mercadoria" lida como produto); esse alias cede na volta seguinte. Sem substituta única, nada cede."""
    campos = {"codigo", "produto", "fornecedor"}
    por_indice = {c.indice: c for c in colunas}
    dono = {j: campo for campo, j in nativo.items()}
    mapa = dict(nativo)
    outros_sujeitos = set()
    for campo in ("codigo", "produto"):
        coluna = por_indice.get(nativo.get(campo))
        if coluna is None or not _identidade_de_outro_sujeito(coluna, tipo, colunas):
            continue
        outros_sujeitos.add(campo)
        # A descrição fiscal ("Descrição NF") só cede ao nome do produto ("Produto"), não à descrição solta, que pode
        # ser a da natureza, do CFOP ou da seção: sem substituta, recusa.
        fiscal = campo == "produto" and _descricao_fiscal(
            set().union(*(l.atomos for l in _ler(coluna.titulo, tipo).leituras)))
        substitutas = [c for c in colunas if (c.indice not in dono or dono[c.indice] in campos)
                       and c.indice != coluna.indice and not c.bloqueios and set(c.candidatos) == {campo}
                       and (c.candidatos[campo].forte or "PRODUTO" in c.candidatos[campo].atomos)
                       and (not fiscal or "PRODUTO" in c.candidatos[campo].atomos)]
        if len(substitutas) == 1:
            del mapa[campo]
    for campo, indice in nativo.items():
        coluna = por_indice.get(indice)
        if campo not in campos or campo not in mapa or campo in outros_sujeitos or coluna is None \
                or len(coluna.candidatos) != 1:
            continue
        substitutas = [c for c in colunas if c.indice not in nativo.values() and not c.bloqueios
                       and set(c.candidatos) == {campo} and c.candidatos[campo].forte]
        outro, leitura = next(iter(coluna.candidatos.items()))
        if (len(substitutas) == 1 and outro != campo and (outro in campos or outro in _CAMPOS_QUE_NAO_SOMEM)
                and outro not in mapa and leitura.forte):
            del mapa[campo]
    return mapa


def _conferir_identidades(proposta, nativo, tipo):
    for c in proposta.colunas:
        if c.indice not in (nativo.get("codigo"), nativo.get("produto")):
            continue
        if _identidade_de_outro_sujeito(c, tipo, proposta.colunas):
            raise Recusa("O código ou nome atribuído ao produto identifica outro sujeito ou documento (estabelecimento, "
                           "fornecedor, cadastro, marca, pedido, nota, venda, operação, situação ou vendedor).")


def _conflitos(proposta, nativo, tipo):
    donos = dict(nativo)
    genericos = sum(bool(c.generico) for c in proposta.colunas)
    for c in proposta.colunas:
        if (c.lidos or c.generico) and (
                _PERIODO_ACUMULADO.search(c.normalizado) or _TRIBUTO.search(c.normalizado)):
            raise Recusa("O período acumulado ou a base tributária do valor precisa ser distinguido do total da operação.")
        for campo in c.candidatos:
            if campo == "situacao":
                continue
            outro = donos.setdefault(campo, c.indice)
            if outro != c.indice:
                raise Recusa("Duas colunas disputam o mesmo campo do relatório.")
        if c.generico and (c.candidatos or genericos > 1):
            raise Recusa("Os títulos monetários permitem mais de uma atribuição a unitário ou total.")


def mapear_titulos(titulos: list[str], tipo: str) -> Proposta:
    """Propõe posições pelos títulos. Recusa se a identidade de um campo necessário ficar em aberto."""
    if tipo not in CAMPOS:
        raise Recusa("O tipo do relatório deve ser VENDAS ou COMPRAS.")
    colunas = analisar_titulos(titulos, tipo)
    nativo = _desfazer_alias_de_identidade_parcial(_mapa_nativo(titulos, tipo, conferir=True), colunas, tipo)
    proposta = Proposta(0, colunas, direto=True)
    _conferir_identidades(proposta, nativo, tipo)
    _conflitos(proposta, nativo, tipo)
    _montar_mapa(proposta, tipo, nativo)
    _obrigatorios(proposta, tipo)
    _conferir_faturamento(titulos, proposta.mapa, tipo)
    _opcionais(proposta, tipo)
    return proposta

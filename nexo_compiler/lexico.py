"""Leitura léxico-semântica de títulos de coluna (Etapas 02 e 03 do NEXO Universal Compiler).

Determinística, local e sem IA: dicionários da ontologia curada (conhecimento/ontologia.json) e o subconjunto das
WordNets abertas (conhecimento/lexico_bases.json), normalização Unicode, separação de palavras grudadas
("QTDVND"), abreviações curadas e geradas pelo esqueleto consonantal da palavra ("vnd" de "venda"), correção
ortográfica por semelhança (difflib) e regras de combinação de conceitos por campo do ETL.

O título vira uma ou mais LEITURAS. Cada leitura é uma combinação de conceitos (átomos) classificada como:
  ALVO      — forma um campo do ETL (quantidade, preço unitário...);
  GENERICO  — dinheiro sem papel definido ("Valor"): o título não diz se é total ou unitário, e o decoder recusa;
  AUX       — coluna auxiliar que o ETL lê pelo título (situação: cancelamento, devolução, troca);
  BLOQUEADO — conceito conhecido que não é campo (desconto, estoque mínimo, código do cliente ou, nas compras, do
              fornecedor...);
  NENHUM    — palavras conhecidas que não formam campo.
Título com palavra desconhecida não tem leitura: o compilador não adivinha.
"""

from contextlib import contextmanager
from dataclasses import dataclass, field
import difflib
from functools import lru_cache
from itertools import product
import json
import math
from pathlib import Path
import re
import threading
import unicodedata

PASTA = Path(__file__).resolve().parent / "conhecimento"

# Níveis de evidência do título, do mais forte para o mais fraco. Os três últimos são "fracos": a leitura só vale
# com a confirmação do conteúdo (similaridade sozinha nunca aprova). RELACAO: forma que vem só do Onto.PT (base
# construída automaticamente) ou de uma relação curada entre synsets, e não da semente nem de um synset revisado.
EXATO, SINONIMO, ABREVIACAO, ABREVIACAO_GERADA, RELACAO, ORTOGRAFIA = (
    "EXATO", "SINONIMO", "ABREVIACAO", "ABREVIACAO_GERADA", "RELACAO", "ORTOGRAFIA")
PESO = {EXATO: 4, SINONIMO: 3, ABREVIACAO: 3, ABREVIACAO_GERADA: 2, RELACAO: 2, ORTOGRAFIA: 1}
FRACOS = frozenset({ABREVIACAO_GERADA, RELACAO, ORTOGRAFIA})

ALVO, GENERICO, AUX, BLOQUEADO, NENHUM = "ALVO", "GENERICO", "AUX", "BLOQUEADO", "NENHUM"

_VOGAIS = frozenset("aeiouy")
_MAX_LEITURAS = 64
# Teto de combinações de leituras de termo visitadas por título (e por palavra grudada): acima dele o título fica
# sem leitura, como um termo desconhecido. Sem o teto, "pr pr pr ..." visitaria k^n combinações.
_MAX_COMBINACOES = 4096
_MAX_SEGMENTO = 20
_CORTE_ORTOGRAFIA = 0.85
_CORTE_ORTOGRAFIA_COM_SEGMENTACAO = 0.92
_UNIDADES_CONTADAS = frozenset({"unidades", "units", "pecas", "pieces", "piezas"})
_OPERACAO_DE_QUANTIDADE = {"VENDAS": "VENDA", "COMPRAS": "COMPRA"}
# Na compra, "valor dos produtos" é o montante das mercadorias da linha.
# A expressão completa distingue a medida do nome, do código e do preço
# unitário do produto. O leitor nativo usa a mesma regra sobre a chave normalizada.
_QUALIFICADOR_TOTAL = r"(?:liquid[oa]|liq|brut[oa])"
_TOTAL_PRODUTOS = re.compile(
    rf"(?:total|(?:valor|vlr|vr|vl|montante)(?: total)?)(?: {_QUALIFICADOR_TOTAL})? "
    r"(?:d[aeo]s? )?(?P<objeto>produtos?|mercadorias?|prods?|mercs?|mercads?)"
    rf"(?: {_QUALIFICADOR_TOTAL}| (?:com|sem) (?:descontos?|impostos?))?(?: r| rs| brl| reais)?"
)


def total_de_produtos(titulo_normalizado: str) -> bool:
    titulo = _TOTAL_PRODUTOS.fullmatch(titulo_normalizado)
    if not titulo:
        return False
    # No singular, "valor do produto" também pode ser o preço de uma unidade.
    return titulo["objeto"] not in ("produto", "mercadoria") or "total" in titulo_normalizado.split()


_PARTICIPIO_COMERCIAL = re.compile(r"(?:vendid|comercializad|comprad|adquirid)[oa]s?|sold|purchased|bought")
# Perfil esperado do conteúdo de alguns bloqueios: a leitura bloqueada cai quando o conteúdo a contradiz
# ("Desc." com nomes de produto não é desconto).
_PERFIL_DO_BLOQUEIO = {"DESCONTO": "numero", "PERCENTUAL": "numero", "MARGEM": "numero", "LUCRO": "numero",
                       "IMPOSTO": "numero", "FRETE": "numero", "COMISSAO": "numero", "ACRESCIMO": "numero",
                       "CONTAGEM": "inteiro"}

# Orçamento de combinações de uma compilação inteira (todos os títulos e palavras grudadas lidos, sem os que já
# estavam no cache): o teto por título não basta, porque 128 colunas x 100 linhas de títulos no teto levariam a
# validação ao prazo do processo isolado. Passou do orçamento, o relatório é recusado (OrcamentoExcedido).
_ORCAMENTO = threading.local()


class OrcamentoExcedido(Exception):
    """Os títulos do relatório pedem mais leituras do que o orçamento de uma compilação."""


@contextmanager
def orcamento(combinacoes: int):
    anterior = getattr(_ORCAMENTO, "restante", None)
    _ORCAMENTO.restante = combinacoes
    try:
        yield
    finally:
        _ORCAMENTO.restante = anterior


def _gastar(combinacoes: int) -> None:
    restante = getattr(_ORCAMENTO, "restante", None)
    if restante is None:
        return
    _ORCAMENTO.restante = restante - combinacoes
    if _ORCAMENTO.restante < 0:
        raise OrcamentoExcedido()


def sem_acento(texto: str) -> str:
    texto = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", texto))
    return "".join(c for c in texto if not unicodedata.combining(c))


def esqueleto(palavra: str) -> str:
    """Primeira letra e as consoantes seguintes: a forma usual de abreviar ("valor" -> "vlr")."""
    return palavra[:1] + "".join(c for c in palavra[1:] if c not in _VOGAIS)


_RE_NUMERO_ABREVIADO = re.compile(r"\b[Nn]\s*[º°o]\s*\.?(?=[\s\W]|$)|#")
_RE_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])")
_RE_LETRA_DIGITO = re.compile(r"(?<=[a-z])(?=\d)|(?<=\d)(?=[a-z])")


def tokens_do_titulo(bruto) -> list:
    """Normalização Unicode e separação em palavras: "Nº", "N°" e "#" viram "numero"; "ProductCode" vira
    "product code"; acentos, pontuação e caixa saem."""
    if bruto is None:
        return []
    texto = _RE_NUMERO_ABREVIADO.sub(" numero ", str(bruto))
    texto = _RE_CAMEL.sub(" ", texto)
    texto = sem_acento(texto).lower()
    texto = re.sub(r"[^a-z0-9]+", " ", texto)
    texto = _RE_LETRA_DIGITO.sub(" ", texto)
    return texto.split()


@dataclass(frozen=True)
class Opcao:
    """Uma forma de ler um termo do título."""
    atomos: frozenset
    nivel: str
    via: str          # palavra, flexao, abreviacao, abreviacao_gerada, segmentacao, ortografia, expressao
    termo: str        # o termo como veio no título
    lido_como: str    # a palavra ou as partes reconhecidas
    fonte: str = ""   # proveniência: ontologia NEXO e/ou synset da base aberta


@dataclass(frozen=True)
class Leitura:
    classe: str
    campo: str | None
    nivel: str
    atomos: frozenset
    bloqueios_fortes: frozenset
    trilha: tuple

    @property
    def forte(self) -> bool:
        return self.nivel not in FRACOS


@dataclass
class LeituraTitulo:
    bruto: str
    normalizado: str
    desconhecidos: list = field(default_factory=list)
    leituras: list = field(default_factory=list)
    excedido: bool = False     # combinações demais: sem leitura (_MAX_COMBINACOES)


class Conhecimento:
    def __init__(self, ontologia: dict, bases: dict):
        self.versao = f"{ontologia['versao']}/{bases.get('versao_ontologia', '-')}"
        self.papel = {a: d["papel"] for a, d in ontologia["atomos"].items()}
        self.rotulo = {a: d.get("rotulo", a.lower()) for a, d in ontologia["atomos"].items()}
        self.vazias = frozenset(ontologia["palavras_vazias"])
        self.campos = ontologia["campos"]
        self.genericos = ontologia["genericos"]
        self.auxiliares = ontologia["auxiliares"]
        self.bloqueio_por_tipo = {t: frozenset(v) for t, v in ontologia["bloqueio_por_tipo"].items()}
        self.bloqueio_por_combinacao = {t: tuple(frozenset(c) for c in v)
                                        for t, v in ontologia.get("bloqueio_por_combinacao", {}).items()}
        self.dominio = {t: frozenset(v) for t, v in ontologia["dominio"].items()}
        self.titulos_canonicos = ontologia["titulos_canonicos"]
        # palavra -> {átomo: (nível, fonte)}
        self.palavras: dict = {}
        for atomo, dados in ontologia["atomos"].items():
            for idioma in ("pt", "en", "es"):
                for palavra in dados.get(idioma, []):
                    self.palavras.setdefault(palavra, {})[atomo] = (EXATO, "ontologia NEXO")
        for atomo, idiomas in bases.get("atomos", {}).items():
            for formas in idiomas.values():
                for forma, origens in formas.items():
                    nivel, fonte = self.palavras.get(forma, {}).get(atomo, (_nivel_da_base(origens), ""))
                    fonte = ", ".join(filter(None, [fonte, *origens]))
                    self.palavras.setdefault(forma, {})[atomo] = (nivel, fonte)
        self.abreviacoes: dict = {}
        for atomo, dados in ontologia["atomos"].items():
            for abreviacao in dados.get("abrev", []):
                self.abreviacoes.setdefault(abreviacao, set()).add(atomo)
        for abreviacao, atomos in ontologia.get("ambiguas", {}).items():
            self.abreviacoes.setdefault(abreviacao, set()).update(atomos)
        # expressão -> (átomo, nível, fonte): as da semente e as de várias palavras das bases ("amount of money").
        self.expressoes = {tuple(m.split()): (atomo, EXATO, "ontologia NEXO")
                           for atomo, d in ontologia["atomos"].items() for m in d.get("multi", [])}
        # A expressão das bases não pode esconder uma palavra que muda a classe do título: "objecto posto a venda"
        # apagaria o "venda" que bloqueia o título nas compras.
        bloqueantes = ({a for a, p in self.papel.items() if p == "bloqueio"}
                       | set().union(*self.bloqueio_por_tipo.values()))
        for atomo, idiomas in bases.get("expressoes", {}).items():
            for formas in idiomas.values():
                for forma, origens in formas.items():
                    if any(set(self.palavras.get(p, {})) & (bloqueantes - {atomo}) for p in forma.split()):
                        continue
                    self.expressoes.setdefault(tuple(forma.split()), (atomo, _nivel_da_base(origens), ", ".join(origens)))
        self.situacoes_normais = frozenset(p for idioma in ontologia.get("situacoes_normais", {}).values()
                                           for p in idioma)
        # Abreviações geradas: só de palavras de conceitos "alvo" (um bloqueio nunca nasce de hipótese).
        # prefixo -> {átomo: (aderência, palavra)}; aderência 2 = esqueleto inteiro, 1 = prefixo.
        self.geradas: dict = {}
        # A forma fraca das bases (RELACAO, só do Onto.PT) não gera hipótese: nem abreviação, nem correção ortográfica
        # ("quantia" faria "Quantida" virar dinheiro).
        for palavra, atomos in self.palavras.items():
            alvos = [a for a in atomos if self.papel[a] == "alvo" and atomos[a][0] != RELACAO]
            if not alvos or len(palavra) < 3:
                continue
            formas = {}
            esq = esqueleto(palavra)
            for n in range(2, len(esq) + 1):
                formas[esq[:n]] = max(formas.get(esq[:n], 0), 2 if n == len(esq) else 1)
            for n in range(3, len(palavra)):
                formas[palavra[:n]] = max(formas.get(palavra[:n], 0), 1)
            for forma, aderencia in formas.items():
                destino = self.geradas.setdefault(forma, {})
                for atomo in alvos:
                    if aderencia > destino.get(atomo, (0, ""))[0]:
                        destino[atomo] = (aderencia, palavra)
        # A palavra exata não é destino de correção: "finalizado" (concluído) não vira a finalizadora (o pagamento).
        exatas = set(ontologia.get("palavras_exatas", ()))
        self.vocabulario = sorted(p for p, atomos in self.palavras.items()
                                  if len(p) >= 4 and p not in exatas
                                  and any(nivel != RELACAO for nivel, _ in atomos.values()))

    def conhecido(self, termo: str) -> bool:
        return termo in self.palavras or termo in self.abreviacoes or termo in self.vazias


def _nivel_da_base(origens) -> str:
    """Forma que só as bases trazem: SINONIMO quando está num synset revisado do OpenWordNet (own-pt, own-en);
    RELACAO (fraca) quando vem só do Onto.PT, cujos synsets são induzidos automaticamente de relações entre
    palavras: em quantidade ou dinheiro, só fica com a corroboração da validação comercial do ETL
    (etl_validacao_comercial._conferir_evidencia_do_papel)."""
    return SINONIMO if any(o.startswith("own-") for o in origens) else RELACAO


@lru_cache(maxsize=1)
def conhecimento() -> Conhecimento:
    ontologia = json.loads((PASTA / "ontologia.json").read_text(encoding="utf-8"))
    caminho = PASTA / "lexico_bases.json"
    bases = json.loads(caminho.read_text(encoding="utf-8")) if caminho.exists() else {}
    return Conhecimento(ontologia, bases)


# ---------------------------------------------------------------------------------------------------------------
# Termo a termo
# ---------------------------------------------------------------------------------------------------------------
_VAZIA = Opcao(frozenset(), EXATO, "vazia", "", "")


def _da_palavra(termo: str, palavra: str, via: str) -> tuple:
    k = conhecimento()
    return tuple(Opcao(frozenset({atomo}), nivel, via, termo, palavra, fonte)
                 for atomo, (nivel, fonte) in sorted(k.palavras[palavra].items()))


def _flexao(termo: str):
    """Plural e flexões simples ("codigos", "devolucoes", "totais") lidos pela forma da ontologia."""
    k = conhecimento()
    for sufixo, troca in (("oes", "ao"), ("aes", "ao"), ("ais", "al"), ("eis", "el"), ("res", "r"), ("es", ""),
                          ("s", ""), ("as", "o"), ("a", "o")):
        if termo.endswith(sufixo) and len(termo) - len(sufixo) >= 3:
            base = termo[: len(termo) - len(sufixo)] + troca
            if base in k.palavras:
                return base
    return None


def _geradas(termo: str) -> tuple:
    k = conhecimento()
    if not (2 <= len(termo) <= 5) or not termo.isalpha():
        return ()
    candidatos = k.geradas.get(termo, {})
    if not candidatos:
        return ()
    melhor = max(aderencia for aderencia, _ in candidatos.values())
    return tuple(Opcao(frozenset({atomo}), ABREVIACAO_GERADA, "abreviacao_gerada", termo, palavra)
                 for atomo, (aderencia, palavra) in sorted(candidatos.items()) if aderencia == melhor)


def _pecas_de(trecho: str) -> list:
    """As formas de ler um pedaço de palavra grudada, com o custo de cada uma (menor é melhor)."""
    k = conhecimento()
    if (trecho in k.palavras and len(trecho) >= 2
            and any(nivel != RELACAO for nivel, _ in k.palavras[trecho].values())):
        return [(1.0, _da_palavra(trecho, trecho, "palavra"))]
    if trecho in k.abreviacoes:
        return [(1.0, tuple(Opcao(frozenset({a}), ABREVIACAO, "abreviacao", trecho, trecho)
                            for a in sorted(k.abreviacoes[trecho])))]
    if trecho in k.vazias and len(trecho) >= 2:
        return [(1.75, (_VAZIA,))]
    geradas = _geradas(trecho) if len(trecho) <= 4 else ()
    return [(1.5, geradas)] if geradas else []


def _segmentar(termo: str) -> tuple:
    """Palavra grudada ("qtdvnd", "precounitario", "cdpr"): partição de menor custo em pedaços conhecidos
    (programação dinâmica). Cada pedaço vira uma opção; a leitura do termo é o produto delas."""
    n = len(termo)
    melhor: list = [None] * (n + 1)
    melhor[0] = (0.0, [])
    for fim in range(1, n + 1):
        for inicio in range(max(0, fim - _MAX_SEGMENTO), fim - 1):
            if melhor[inicio] is None:
                continue
            for custo, opcoes in _pecas_de(termo[inicio:fim]):
                total = melhor[inicio][0] + custo
                if melhor[fim] is None or total < melhor[fim][0]:
                    melhor[fim] = (total, melhor[inicio][1] + [opcoes])
    if melhor[n] is None or len(melhor[n][1]) < 2:
        return ()
    pecas = melhor[n][1]
    if math.prod(len(p) for p in pecas) > _MAX_COMBINACOES:
        return ()
    _gastar(math.prod(len(p) for p in pecas))
    resultado = []
    for combinacao in product(*pecas):
        partes = [o for o in combinacao if o.via != "vazia"]
        if not partes:
            continue
        nivel = min((o.nivel for o in partes), key=PESO.get)
        resultado.append(Opcao(frozenset().union(*(o.atomos for o in partes)), nivel, "segmentacao", termo,
                               "+".join(o.termo for o in partes)))
        if len(resultado) >= _MAX_LEITURAS:
            break
    return tuple(resultado)


def _ortografia(termo: str, corte: float = _CORTE_ORTOGRAFIA) -> tuple:
    """Erro de digitação: a palavra mais parecida, se for única e bem parecida (difflib, corte 0,85)."""
    k = conhecimento()
    if len(termo) < 5 or not termo.isalpha():
        return ()
    parecidas = difflib.get_close_matches(termo, k.vocabulario, n=3, cutoff=_CORTE_ORTOGRAFIA)
    if not parecidas:
        return ()
    razoes = [(difflib.SequenceMatcher(None, termo, p).ratio(), p) for p in parecidas]
    razoes.sort(reverse=True)
    melhor, palavra = razoes[0]
    if melhor < corte:
        return ()
    for razao, outra in razoes[1:]:
        if melhor - razao < 0.03 and set(k.palavras[outra]) != set(k.palavras[palavra]):
            return ()  # duas correções igualmente boas para conceitos diferentes: não decide
    return tuple(Opcao(o.atomos, ORTOGRAFIA, "ortografia", termo, palavra, o.fonte)
                 for o in _da_palavra(termo, palavra, "ortografia"))


@lru_cache(maxsize=8192)
def opcoes_do_termo(termo: str, completa: bool = True) -> tuple:
    """Formas de ler um termo; () quando ele é desconhecido. `completa=False` pula a correção ortográfica
    (varredura barata das linhas candidatas a cabeçalho)."""
    k = conhecimento()
    if termo in k.vazias or termo.isdigit() or len(termo) == 1:
        return (_VAZIA,)
    if termo in k.palavras:
        return _da_palavra(termo, termo, "palavra")
    if termo in k.abreviacoes:
        return tuple(Opcao(frozenset({a}), ABREVIACAO, "abreviacao", termo, termo)
                     for a in sorted(k.abreviacoes[termo]))
    base = _flexao(termo)
    if base:
        return _da_palavra(termo, base, "flexao")
    opcoes = _geradas(termo) + (_segmentar(termo) if len(termo) >= 4 else ())
    if not completa:
        return opcoes
    if not opcoes:
        return _ortografia(termo)
    if all(opcao.nivel in FRACOS or _sobrou_palavra_vazia(opcao) for opcao in opcoes):
        # Uma grafia quase inteira pode ser mais informativa do que pedaços abreviados.
        return _ortografia(termo, _CORTE_ORTOGRAFIA_COM_SEGMENTACAO) or opcoes
    return opcoes


def _sobrou_palavra_vazia(opcao: Opcao) -> bool:
    """Palavra partida com uma palavra vazia no meio ou no fim ("unidaddes" = "unidad" + "des"): a grafia próxima
    ("unidades") pode ler melhor; "valordavenda" continua lido em pedaços, porque não tem grafia próxima."""
    return opcao.via == "segmentacao" and len(opcao.lido_como.replace("+", "")) < len(opcao.termo)


# ---------------------------------------------------------------------------------------------------------------
# Título inteiro
# ---------------------------------------------------------------------------------------------------------------
def _satisfaz(regra: dict, atomos: frozenset) -> bool:
    requer = [frozenset(r) for r in regra["requer"]]
    contextuais = (termo for termo, contexto in regra.get("qualificadores", {}).items()
                   if frozenset(contexto) <= atomos)
    permitidos = frozenset(regra.get("permite", ())).union(*requer, contextuais)
    return any(r <= atomos for r in requer) and atomos <= permitidos


def classificar(atomos: frozenset, tipo: str) -> tuple:
    """(classe, campos) de uma combinação de conceitos para o tipo de relatório."""
    k = conhecimento()
    campos = tuple(c for c, regra in k.campos[tipo].items() if _satisfaz(regra, atomos))
    if campos:
        return ALVO, campos
    if _satisfaz(k.genericos[tipo], atomos):
        return GENERICO, ("generico",)
    for nome, regra in k.auxiliares.items():
        if _satisfaz(regra, atomos):
            return AUX, (nome,)
    bloqueios = {a for a in atomos if k.papel[a] == "bloqueio"} | (atomos & k.bloqueio_por_tipo[tipo])
    if bloqueios or any(combinacao <= atomos for combinacao in k.bloqueio_por_combinacao.get(tipo, ())):
        return BLOQUEADO, ()
    return NENHUM, ()


def _juntar_expressoes(tokens: list) -> list:
    """Expressões de mais de uma palavra ("razao social", "nota fiscal") viram um termo só."""
    k = conhecimento()
    saida, i = [], 0
    while i < len(tokens):
        if (i + 2 < len(tokens) and tokens[i + 1] in ("de", "of") and tokens[i + 2] in _UNIDADES_CONTADAS
                and "NUMERO" in k.palavras.get(tokens[i], {})):
            trecho = " ".join(tokens[i:i + 3])
            saida.append(("expressao", trecho, ("QUANTIDADE", EXATO, "contagem explícita de unidades")))
            i += 3
            continue
        for tamanho in (4, 3, 2):
            trecho = tuple(tokens[i:i + tamanho])
            if len(trecho) == tamanho and trecho in k.expressoes:
                saida.append(("expressao", " ".join(trecho), k.expressoes[trecho]))
                i += tamanho
                break
        else:
            saida.append(("termo", tokens[i], None))
            i += 1
    return saida


def _unidades_abreviadas(termo: str, seguinte: str, tipo: str) -> tuple:
    """Um prefixo ambíguo de unidade pede operação explícita e corroboração pelo layout."""
    abreviacoes = conhecimento().abreviacoes
    if "UNITARIO" not in abreviacoes.get(termo, ()):
        return ()
    # "Unit sale" pode indicar a unidade comercial, ao passo que "unit sold" conta unidades vendidas.
    if seguinte not in abreviacoes and not _PARTICIPIO_COMERCIAL.fullmatch(seguinte):
        return ()
    operacao = {_OPERACAO_DE_QUANTIDADE[tipo]}
    leituras = opcoes_do_termo(seguinte, False)
    if not leituras or any(leitura.atomos != operacao or leitura.nivel in FRACOS for leitura in leituras):
        return ()
    return tuple(opcao for opcao in _geradas(termo) if opcao.atomos == {"QUANTIDADE"})


# Termos depois dos quais o "for" final é o fornecedor abreviado ("Cód. For.", "Nome For.", "Prod. For.").
_IDENTIDADES_ANTES_DO_FOR = frozenset({"CODIGO", "NOME", "DESCRICAO", "RAZAO_SOCIAL", "PRODUTO"})


@lru_cache(maxsize=4096)
def ler_titulo(bruto: str, tipo: str, completa: bool = True, percentual: bool = False) -> LeituraTitulo:
    """As leituras possíveis do título para o tipo de relatório (VENDAS ou COMPRAS)."""
    k = conhecimento()
    tokens = tokens_do_titulo(bruto)
    resultado = LeituraTitulo(bruto=str(bruto), normalizado=" ".join(tokens))
    por_termo = []
    entradas = _juntar_expressoes(tokens)
    for indice, (especie, termo, expressao) in enumerate(entradas):
        if especie == "expressao":
            atomo, nivel, fonte = expressao
            por_termo.append((Opcao(frozenset({atomo}), nivel, "expressao", termo, termo, fonte),))
            continue
        opcoes = opcoes_do_termo(termo, completa)
        if indice == len(entradas) - 1 and termo in k.vazias and termo in k.abreviacoes:
            # A preposição pede complemento. No fim do título, sozinho ou depois do código, do nome ou do produto, "for"
            # é o fornecedor abreviado ("For.", "Cód. For.", "CodFor"); depois de outro termo o título fica incompleto
            # ("Sold For", "Price for") e não tem leitura.
            opcoes = (tuple(Opcao(frozenset({a}), ABREVIACAO, "abreviacao", termo, termo)
                            for a in sorted(k.abreviacoes[termo]))
                      if not por_termo or any(o.atomos & _IDENTIDADES_ANTES_DO_FOR for o in por_termo[-1]) else ())
        if indice + 1 < len(entradas) and entradas[indice + 1][0] == "termo":
            opcoes += _unidades_abreviadas(termo, entradas[indice + 1][1], tipo)
        if not opcoes:
            resultado.desconhecidos.append(termo)
        por_termo.append(opcoes)
    if percentual:
        por_termo.append((Opcao(frozenset({"PERCENTUAL"}), EXATO, "simbolo", "%", "percentual"),))
    if resultado.desconhecidos or not any(o.atomos for opcoes in por_termo for o in opcoes):
        return resultado
    if math.prod(len(opcoes) for opcoes in por_termo) > _MAX_COMBINACOES:
        resultado.excedido = True
        return resultado
    _gastar(math.prod(len(opcoes) for opcoes in por_termo))
    vistas = {}
    for combinacao in product(*por_termo):
        partes = [o for o in combinacao if o.atomos]
        atomos = frozenset().union(*(o.atomos for o in partes))
        nivel = min((o.nivel for o in partes), key=PESO.get)
        fortes = frozenset(a for o in partes if o.nivel not in FRACOS for a in o.atomos
                           if k.papel[a] == "bloqueio" or a in k.bloqueio_por_tipo[tipo])
        classe, campos = classificar(atomos, tipo)
        if (tipo == "COMPRAS" and not percentual and "PRODUTO" in atomos
                and atomos & {"VALOR", "TOTAL"} and total_de_produtos(resultado.normalizado)):
            classe, campos = ALVO, ("produtos_total",)
        for campo in campos or (None,):
            leitura = Leitura(classe, campo, nivel, atomos, fortes, tuple(partes))
            chave = (classe, campo, atomos)
            if chave not in vistas or PESO[nivel] > PESO[vistas[chave].nivel]:
                vistas[chave] = leitura
        if len(vistas) >= _MAX_LEITURAS:
            break
    leituras = list(vistas.values())
    # Coerência: a hipótese de abreviação gerada que não forma campo nenhum não disputa com a que forma.
    if any(l.classe in (ALVO, GENERICO, AUX) for l in leituras):
        leituras = [l for l in leituras if l.classe in (ALVO, GENERICO, AUX)
                    or (l.classe == BLOQUEADO and l.bloqueios_fortes)]
    resultado.leituras = sorted(leituras, key=lambda l: (-PESO[l.nivel], l.classe, l.campo or ""))
    return resultado


def perfil_do_bloqueio(leitura: Leitura):
    """O perfil de conteúdo que o bloqueio pressupõe, quando todos os bloqueios fortes da leitura têm um."""
    perfis = {_PERFIL_DO_BLOQUEIO.get(a) for a in leitura.bloqueios_fortes}
    return perfis.pop() if len(perfis) == 1 and None not in perfis else None


def explicar(leitura: Leitura) -> str:
    """Trilha legível da leitura: como cada termo foi reconhecido."""
    k = conhecimento()
    partes = []
    for o in leitura.trilha:
        conceitos = " + ".join(k.rotulo[a] for a in sorted(o.atomos))
        if o.via in ("palavra", "expressao", "simbolo"):
            partes.append(f"'{o.termo}' = {conceitos}")
        elif o.via == "flexao":
            partes.append(f"'{o.termo}' (flexão de '{o.lido_como}') = {conceitos}")
        elif o.via == "abreviacao":
            partes.append(f"'{o.termo}' (abreviação) = {conceitos}")
        elif o.via == "abreviacao_gerada":
            partes.append(f"'{o.termo}' (abreviação de '{o.lido_como}') = {conceitos}")
        elif o.via == "segmentacao":
            partes.append(f"'{o.termo}' (separado em {o.lido_como}) = {conceitos}")
        elif o.via == "ortografia":
            partes.append(f"'{o.termo}' (grafia próxima de '{o.lido_como}') = {conceitos}")
        if o.fonte and o.fonte != "ontologia NEXO":
            partes[-1] += f" [{o.fonte}]"
    return "; ".join(partes)

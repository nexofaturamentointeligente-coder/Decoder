"""Reconhecimento de títulos do NEXO (nexo_compiler): léxico, bases locais, documentação e biblioteca.

Os componentes que o Adaptive Decoder usa para ler títulos (etl_decoder): sinônimos, abreviações (curadas e geradas),
palavras grudadas, ortografia, outros idiomas, bloqueios, bases OpenWordNet-PT/EN e Onto.PT sem rede, custo limitado
e o filtro de títulos que podem ir à biblioteca global. Tudo sintético; nenhuma planilha de cliente.
"""

import json
import time
import unittest
from unittest.mock import patch

from tests.deploy_support import ROOT, ensure_test_environment

ensure_test_environment()

from motor_etl import etl_processor  # noqa: E402
from nexo_compiler import lexico, memoria  # noqa: E402


def _primeira(titulo, tipo):
    leituras = lexico.ler_titulo(titulo, tipo).leituras
    return leituras[0] if leituras else None


class LeituraDeTitulosTests(unittest.TestCase):
    def test_exemplos_da_especificacao_e_outros_idiomas(self):
        casos = [("CDPR", "VENDAS", "codigo"), ("Identificador do artigo", "VENDAS", "codigo"),
                 ("Designação da mercadoria", "VENDAS", "produto"), ("Designação", "VENDAS", "produto"),
                 ("QTDVND", "VENDAS", "quantidade"), ("Unidades comercializadas", "VENDAS", "quantidade"),
                 ("Montante da aquisição", "COMPRAS", "valor_nf"), ("Product Code", "VENDAS", "codigo"),
                 ("ProductCode", "VENDAS", "codigo"), ("Unit Price", "VENDAS", "preco_unitario"),
                 ("Precio unitario", "VENDAS", "preco_unitario"), ("Importe total", "VENDAS", "valor_venda"),
                 ("Cantidad vendida", "VENDAS", "quantidade"), ("Qty on hand", "VENDAS", "estoque"),
                 ("Razão social", "COMPRAS", "fornecedor"), ("Preço de custo", "COMPRAS", "custo_unitario"),
                 ("Preço total", "COMPRAS", "valor_nf"), ("Total dos produtos", "COMPRAS", "produtos_total")]
        for titulo, tipo, campo in casos:
            with self.subTest(titulo=titulo, tipo=tipo):
                leitura = _primeira(titulo, tipo)
                self.assertIsNotNone(leitura)
                self.assertEqual((leitura.classe, leitura.campo), (lexico.ALVO, campo), lexico.explicar(leitura))

    def test_compostos_identidades_e_grafia_da_etapa_09(self):
        # "Código do fornecedor" nas compras é conhecido e não é campo (nem código do produto); "Nome identificador"
        # é nome; "Unidaddes" é a grafia próxima de "unidades" (fraca: o ETL ainda pede corroboração); "operação de
        # compra" é a compra, mas tipo, transação ou movimentação de compra não são o total da linha.
        casos = [("Quantidade líquida adquirida", "COMPRAS", lexico.ALVO, "qtde_comprada", lexico.EXATO),
                 ("Nome identificador do artigo", "COMPRAS", lexico.ALVO, "produto", lexico.EXATO),
                 ("Identificador do artigo", "COMPRAS", lexico.ALVO, "codigo", lexico.EXATO),
                 ("Código do fornecedor", "COMPRAS", lexico.BLOQUEADO, None, lexico.EXATO),
                 ("Razão social do fornecedor", "COMPRAS", lexico.ALVO, "fornecedor", lexico.EXATO),
                 ("Unidaddes Adquiridas", "COMPRAS", lexico.ALVO, "qtde_comprada", lexico.ORTOGRAFIA),
                 ("valordavenda", "VENDAS", lexico.ALVO, "valor_venda", lexico.EXATO),
                 ("Custo total da operação de compra", "COMPRAS", lexico.ALVO, "valor_nf", lexico.EXATO),
                 ("Total da operação", "COMPRAS", lexico.NENHUM, None, lexico.EXATO),
                 ("Custo total por tipo de compra", "COMPRAS", lexico.NENHUM, None, lexico.EXATO),
                 ("Custo total da transação", "COMPRAS", lexico.NENHUM, None, lexico.EXATO)]
        for titulo, tipo, classe, campo, nivel in casos:
            with self.subTest(titulo=titulo):
                leitura = _primeira(titulo, tipo)
                self.assertEqual((leitura.classe, leitura.campo, leitura.nivel), (classe, campo, nivel),
                                 lexico.explicar(leitura))

    def test_fornecedor_abreviado_e_produtor_nao_sao_o_produto(self):
        # "for" no fim do título é o fornecedor abreviado ("Cód. For."); no meio, a preposição inglesa. "Produtor" é
        # quem produziu a mercadoria (como o fabricante), não a grafia próxima de "produto".
        casos = [("CodFor", "VENDAS", lexico.BLOQUEADO, None, lexico.ABREVIACAO),
                 ("Cód. For.", "COMPRAS", lexico.BLOQUEADO, None, lexico.ABREVIACAO),
                 ("Nome For.", "COMPRAS", lexico.ALVO, "fornecedor", lexico.ABREVIACAO),
                 ("Produtor", "VENDAS", lexico.BLOQUEADO, None, lexico.EXATO),
                 ("Código do produtor", "COMPRAS", lexico.BLOQUEADO, None, lexico.EXATO)]
        for titulo, tipo, classe, campo, nivel in casos:
            with self.subTest(titulo=titulo):
                leitura = _primeira(titulo, tipo)
                self.assertEqual((leitura.classe, leitura.campo, leitura.nivel), (classe, campo, nivel),
                                 lexico.explicar(leitura))
        ingles = _primeira("Amount paid for the purchased article", "COMPRAS")
        self.assertNotIn("FORNECEDOR", ingles.atomos, lexico.explicar(ingles))
        # Sozinho, "For." é o fornecedor; depois de outro termo o título fica incompleto ("Sold For" é o valor vendido).
        self.assertEqual((_primeira("For.", "COMPRAS").classe, _primeira("For.", "COMPRAS").campo),
                         (lexico.ALVO, "fornecedor"))
        for titulo in ("Sold For", "Price for", "Qtd For"):
            with self.subTest(titulo=titulo):
                self.assertEqual(lexico.ler_titulo(titulo, "VENDAS").leituras, [])
        # "Albarán" (a guia de remessa) é documento, não "bar" de código de barras no meio da palavra.
        self.assertFalse([lt for lt in lexico.ler_titulo("Albarán", "COMPRAS").leituras if lt.campo == "codigo"])
        # A finalizadora (a forma de pagamento), o tipo ou a linha do produto e o histórico (o lançamento) não são o
        # nome do produto, também no masculino, no plural, abreviados ou com erro de digitação.
        for titulo, atomo in (("Descrição Finalizadora", "PAGAMENTO"), ("Tipo de Produto", "TIPO_DO_PRODUTO"),
                              ("Linha do produto", "TIPO_DO_PRODUTO"), ("Histórico", "LANCAMENTO"),
                              ("Finalizador", "PAGAMENTO"), ("Descrição Finalizadores", "PAGAMENTO"),
                              ("Finalisadora", "PAGAMENTO"), ("Tipos de Produto", "TIPO_DO_PRODUTO"),
                              ("Tp. Produto", "TIPO_DO_PRODUTO"), ("Linha de Produtos", "TIPO_DO_PRODUTO"),
                              ("Tipo de Mercadoria", "TIPO_DO_PRODUTO")):
            with self.subTest(titulo=titulo):
                leitura = _primeira(titulo, "VENDAS")
                self.assertEqual((leitura.campo, atomo in leitura.atomos), (None, True), lexico.explicar(leitura))

    def test_montante_da_aquisicao_so_vale_no_contexto_de_compra(self):
        self.assertFalse([lt for lt in lexico.ler_titulo("Montante da aquisição", "VENDAS").leituras
                          if lt.classe == lexico.ALVO])

    def test_bloqueios_tiram_o_titulo_do_campo(self):
        for titulo in ("Estoque mínimo", "Quantidade devolvida", "Código do cliente", "Nº do item", "Qtd. Emb.",
                       "% Valor Total", "Valor do desconto", "Qtd. cancelada", "Preço de compra"):
            with self.subTest(titulo=titulo):
                leituras = lexico.ler_titulo(titulo, "VENDAS", True, etl_processor._titulo_de_percentual(titulo))
                self.assertFalse([lt for lt in leituras.leituras if lt.classe == lexico.ALVO],
                                 [lexico.explicar(lt) for lt in leituras.leituras])

    def test_desconhecido_ambiguo_e_ortografia(self):
        self.assertEqual(lexico.ler_titulo("QDPR", "VENDAS").desconhecidos, ["qdpr"])
        quantidae = _primeira("Quantidae", "VENDAS")
        self.assertEqual((quantidae.campo, quantidae.nivel), ("quantidade", lexico.ORTOGRAFIA))
        self.assertEqual(_primeira("Valor", "VENDAS").classe, lexico.GENERICO)
        desc = {lt.classe for lt in lexico.ler_titulo("Desc.", "VENDAS").leituras}
        self.assertEqual(desc, {lexico.ALVO, lexico.BLOQUEADO})  # descrição ou desconto: o conteúdo decide
        # "Finalizado" (concluído) não é corrigido para a finalizadora (o pagamento), também com "s", com erro de
        # digitação ou em outra forma do verbo.
        for titulo in ("Total Finalizado", "Vendas Finalizadas", "Total Finalisado", "Finalizdo", "Finalizar",
                       "Finalizando", "Finalizações", "Finalizaram"):
            self.assertEqual(lexico.ler_titulo(titulo, "VENDAS").leituras, [], titulo)

    def test_bases_locais_com_licenca_e_sem_rede(self):
        bases = json.loads((ROOT / "nexo_compiler" / "conhecimento" / "lexico_bases.json").read_text("utf-8"))
        self.assertEqual(set(bases["fontes"]), {"own-pt", "own-en", "ontopt"})
        self.assertTrue(all(fonte["licenca"].startswith("CC BY") and len(fonte["sha256"]) == 64
                            for fonte in bases["fontes"].values()))
        self.assertTrue(bases["lacunas"])
        lexico.conhecimento.cache_clear()
        lexico.opcoes_do_termo.cache_clear()
        lexico.ler_titulo.cache_clear()
        with patch("socket.socket.connect", side_effect=AssertionError("rede")), \
                patch("socket.create_connection", side_effect=AssertionError("rede")):
            self.assertEqual(_primeira("Designação da mercadoria", "VENDAS").campo, "produto")


class F08LexicoTests(unittest.TestCase):
    def test_unidades_comercializadas_grudadas(self):
        campos = {lt.campo for lt in lexico.ler_titulo("UNIDADESCOMERCIALIZADAS", "VENDAS").leituras}
        self.assertIn("quantidade", campos)

    def test_ablacao_as_bases_acrescentam_leituras_que_a_semente_nao_tem(self):
        ontologia = json.loads((lexico.PASTA / "ontologia.json").read_text(encoding="utf-8"))
        bases = json.loads((lexico.PASTA / "lexico_bases.json").read_text(encoding="utf-8"))
        com, sem = lexico.Conhecimento(ontologia, bases), lexico.Conhecimento(ontologia, {})
        novas = set(com.palavras) - set(sem.palavras)
        self.assertTrue({"importancia", "quantia", "cifra"} <= novas, sorted(novas)[:40])
        expressoes = set(com.expressoes) - set(sem.expressoes)
        self.assertIn(("amount", "of", "money"), expressoes)


class F11LimitesTests(unittest.TestCase):
    def test_titulo_com_muitas_leituras_por_termo_tem_custo_limitado(self):
        lexico.ler_titulo.cache_clear()
        titulo = " ".join(["pr"] * 26)
        inicio = time.perf_counter()
        lexico.ler_titulo(titulo, "VENDAS")
        self.assertLess(time.perf_counter() - inicio, 2.0)


class F12DocumentacaoTests(unittest.TestCase):
    def test_atribuicoes_descrevem_o_peso_real_do_onto_pt(self):
        texto = (ROOT / "nexo_compiler" / "ATRIBUICOES.md").read_text(encoding="utf-8")
        self.assertIn("RELACAO", texto)

    def test_forma_so_do_onto_pt_e_evidencia_fraca(self):
        k = lexico.conhecimento()
        nivel, fonte = k.palavras["cifra"]["TOTAL"]
        self.assertIn("ontopt", fonte)
        self.assertIn(nivel, lexico.FRACOS)


class TituloGenericoTests(unittest.TestCase):
    def test_sobrenome_e_produto_nao_vao_a_biblioteca(self):
        for titulo in ("Total Costa", "Valor Leite", "Preto", "Presunto"):
            with self.subTest(titulo=titulo):
                self.assertFalse(memoria.titulo_generico(titulo))
        for titulo in ("Identificador do artigo", "Unidades comercializadas", "Valor total"):
            with self.subTest(titulo=titulo):
                self.assertTrue(memoria.titulo_generico(titulo))


class BasesLexicaisTests(unittest.TestCase):
    def test_expressao_das_bases_nao_apaga_a_palavra_que_bloqueia(self):
        leitura = lexico.ler_titulo("Total do objecto posto à venda", "COMPRAS")
        self.assertFalse([lt for lt in leitura.leituras if "VENDA" not in lt.atomos])

    def test_forma_fraca_das_bases_nao_gera_hipotese(self):
        for termo in ("quantida", "quantiade", "qua"):
            with self.subTest(termo=termo):
                atomos = set().union(*(o.atomos for o in lexico.opcoes_do_termo(termo)))
                self.assertNotIn("TOTAL", atomos)

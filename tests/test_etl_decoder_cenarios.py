"""Cenários ponta a ponta do Adaptive Decoder: títulos variados de VENDAS e COMPRAS até os KPIs do ETL, com o
decoder do motor, a proteção do upload (a recusa e a memória indisponível preservam o
arquivo vigente) e a memória persistida (a segunda análise reaproveita o leiaute aprendido). Também os casos que a
triagem de produção (security_gatekeeper.triar com o pedido do decoder) precisa decidir como o ETL: o corpus ERP,
a coluna "Estado", o valor da nota repetido, as recusas seguras e os leiautes nativos com colunas sem papel.
Dados sintéticos."""

import contextlib
import csv
from datetime import date
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from openpyxl import Workbook
from sqlalchemy import select

from tests.deploy_support import AUDIT_TMP, ROOT, DeployTestCase, ensure_test_environment
from tests.etl_equivalence_support import write_csv, write_xlsx
from tests import leiautes_erp_support as erp

ensure_test_environment()

from models import Analise, CompiladorLayout, CompiladorUso, IndicadorAnalise, ProdutoCurvaABC, UploadRelatorio  # noqa: E402
from motor_etl import etl_decoder, etl_processor as etl, security_gatekeeper as baia  # noqa: E402
from motor_etl.etl_decoder_contrato import MAX_CHAVE  # noqa: E402
from motor_etl.etl_erros import ETLInputError  # noqa: E402
from motor_etl.etl_inputs import read_raw  # noqa: E402
from motor_etl.etl_limits import ETLLimits, using_limits  # noqa: E402
from motor_etl.etl_runtime import planos_do_calculo, run_calculation, run_validation  # noqa: E402
from motor_etl.etl_validacao_comercial import validar  # noqa: E402
from infraestrutura import storage  # noqa: E402
from nexo_compiler import memoria  # noqa: E402

VENDAS = [("001", "Chá preto 1kg", 4, "40,00"), ("002", "Caneca fosca", 1, "15,00"),
          ("003", "Concha média", 3, "18,00"), ("004", "Pote de vidro", 2, "12,00")]
COMPRAS = [("Distribuidor A", "Chá preto 1kg", 7, "140,00"), ("Distribuidor B", "Caneca fosca", 2, "20,00"),
           ("Distribuidor C", "Concha média", 3, "24,00")]
V_NATIVO = ("Código", "Produto", "Quantidade", "Valor total")
C_NATIVO = ("Fornecedor", "Produto", "Qtde comprada", "Total mercadorias")
V_TITULOS = {  # abreviações, sinônimos, caixa, acentos e outros idiomas
    "abreviado": ("CDPR", "DSMC", "QNTVND", "MNTVD"),
    "abreviado_pontuado": ("Cód.", "Descr. Prod.", "Qtd. Vend.", "Vl. Total"),
    "sinonimos": ("Identificador do artigo", "Designação do item", "Unidades comercializadas", "Montante das vendas"),
    "maiusculo_sem_acento": ("IDENTIFICADOR DO ARTIGO", "DESIGNACAO DO ITEM", "UNIDADES COMERCIALIZADAS",
                             "MONTANTE DAS VENDAS"),
    "minusculo": ("identificador do artigo", "designação do item", "unidades comercializadas", "montante das vendas"),
    "ingles": ("Product Code", "Item description", "Qty sold", "Sales amount"),
    "espanhol": ("Código del artículo", "Descripción del producto", "Unidades comercializadas", "Importe de las ventas"),
}
C_TITULOS = {
    "ingles": ("Supplier", "Item description", "Unidades adquiridas", "Total mercadorias"),
    "sinonimos": ("Razão social do fornecedor", "Designação do item", "Unidades adquiridas", "Montante da aquisição"),
    "maiusculo_sem_acento": ("RAZAO SOCIAL DO FORNECEDOR", "DESIGNACAO DO ITEM", "UNIDADES ADQUIRIDAS",
                             "MONTANTE DA AQUISICAO"),
    "minusculo": ("razão social do fornecedor", "designação do item", "unidades adquiridas", "montante da aquisição"),
}
ORDENS = ((0, 1, 2, 3), (3, 2, 1, 0), (2, 0, 3, 1))


def _linhas(titulos, dados, ordem=(0, 1, 2, 3)):
    return [tuple(linha[i] for i in ordem) for linha in (titulos, *dados)]


def _csv(linhas):
    return "".join(";".join(str(c) for c in linha) + "\n" for linha in linhas).encode("utf-8")


class TitulosVariadosAteOsKpisTests(unittest.TestCase):
    """identificar -> validação comercial -> ETL com o plano: os mesmos KPIs do leiaute nativo."""

    def setUp(self):
        AUDIT_TMP.mkdir(exist_ok=True)
        self.pasta = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="decoder-cenarios-", dir=AUDIT_TMP)))
        self.limites = ETLLimits()
        self.enterContext(using_limits(self.limites))
        self.v0 = str(write_csv(self.pasta / "v0.csv", [V_NATIVO, *VENDAS]))
        self.c0 = str(write_csv(self.pasta / "c0.csv", [C_NATIVO, *COMPRAS]))
        self.referencia = etl._calcular_kpis_local(self.v0, self.c0)

    def plano(self, caminho, tipo, decisao="APROVADO"):
        bruto = read_raw(str(caminho), self.limites)
        relatorio = validar(bruto, *etl_decoder.identificar(bruto, {"tipo": tipo, "memoria": [], "biblioteca": {}}))
        self.assertEqual(relatorio["decisao"], decisao, relatorio.get("mensagem"))
        return relatorio.get("plano")  # a recusa na identificação não traz plano

    def test_vendas_e_compras_com_titulos_variados_e_ordem_trocada_dao_os_kpis_do_nativo(self):
        self.assertEqual((self.referencia.kpis["faturamento_total"], self.referencia.kpis["total_comprado"]), (85, 184))
        nativos = {"VENDAS": self.plano(self.v0, "VENDAS", "NATIVO"), "COMPRAS": self.plano(self.c0, "COMPRAS", "NATIVO")}
        for tipo, variantes, dados in (("VENDAS", V_TITULOS, VENDAS), ("COMPRAS", C_TITULOS, COMPRAS)):
            for nome, titulos in variantes.items():
                for ordem in ORDENS:
                    for extensao in ("csv", "xlsx"):
                        with self.subTest(tipo=tipo, titulos=nome, ordem=ordem, extensao=extensao):
                            caminho = self.pasta / f"{tipo}-{nome}-{''.join(map(str, ordem))}.{extensao}"
                            linhas = _linhas(titulos, dados, ordem)
                            (write_csv(caminho, linhas) if extensao == "csv"
                             else write_xlsx(caminho, [("Dados", [list(l) for l in linhas])]))
                            planos = dict(nativos, **{tipo: self.plano(caminho, tipo)})
                            arquivos = (str(caminho), self.c0) if tipo == "VENDAS" else (self.v0, str(caminho))
                            resultado = etl._calcular_kpis_local(*arquivos, planos=planos)
                            # A telemetria guarda a ordem das colunas; o dinheiro, a curva e os alertas não mudam.
                            self.assertEqual((resultado.sucesso, resultado.kpis, resultado.alertas),
                                             (True, self.referencia.kpis, self.referencia.alertas))

    def test_titulo_fraco_ou_ambiguo_e_recusado_sem_plano(self):
        for tipo, titulos, dados in (("COMPRAS", ("Fornec.", "Descr. Prod.", "Qtd. Compr.", "Vl. Total"), COMPRAS),
                                     ("VENDAS", ("AA", "BB", "CC", "DD"), VENDAS)):
            with self.subTest(tipo=tipo, titulos=titulos):
                caminho = write_csv(self.pasta / f"fraco-{tipo}.csv", _linhas(titulos, dados))
                self.plano(caminho, tipo, "RECUSADO")

    def test_processo_isolado_com_titulos_em_caixa_alta_sem_acento(self):
        vendas = write_csv(self.pasta / "vendas.csv", _linhas(V_TITULOS["maiusculo_sem_acento"], VENDAS, (2, 0, 3, 1)))
        compras = write_xlsx(self.pasta / "compras.xlsx",
                             [("Compras", [list(l) for l in _linhas(C_TITULOS["maiusculo_sem_acento"], COMPRAS, (3, 2, 1, 0))])])
        planos = {}
        for tipo, caminho in (("VENDAS", vendas), ("COMPRAS", compras)):
            triagem = run_validation(str(caminho), caminho.suffix, self.limites,
                                     compilador={"tipo": tipo, "memoria": [], "biblioteca": {}})
            self.assertEqual((triagem["liberado"], triagem["compilador"]["decisao"]), ("original", "APROVADO"), triagem)
            planos[tipo] = {"sha256": triagem["sha256_liberado"], "plano": triagem["compilador"]["plano"]}
        with planos_do_calculo(planos):
            resultado = run_calculation(str(vendas), str(compras), self.limites)
        referencia = run_calculation(self.v0, self.c0, self.limites)
        self.assertEqual((resultado.kpis, resultado.alertas), (referencia.kpis, referencia.alertas))


# Linhas do relatório por sentido da coluna; cada caso escolhe os títulos. O oráculo é o mesmo dado sob os títulos
# que o ETL já lê (só os sentidos que viram campo do ETL).
LINHAS_VENDA = [  # código, produto, quantidade, unitário, desconto, estoque
    ("1001", "Arroz Tipo 1 5kg", 12, 24.90, 0.00, 35), ("1002", "Feijão Carioca 1kg", 20, 8.49, 2.00, 2),
    ("1003", "Café Torrado 500g", 7, 17.90, 0.00, 14), ("1004", "Açúcar Cristal 5kg", 9, 21.35, 1.50, 50),
    ("1005", "Óleo de Soja 900ml", 15, 7.29, 0.00, 8), ("1006", "Leite Integral 1L", 30, 4.99, 0.00, 120),
]
LINHAS_COMPRA = [  # fornecedor, código, produto, quantidade, custo unitário, desconto
    ("Distribuidora Alfa Ltda", "1001", "Arroz Tipo 1 5kg", 40, 17.10, 0.00),
    ("Distribuidora Alfa Ltda", "1002", "Feijão Carioca 1kg", 60, 5.80, 3.00),
    ("Café Bom Dia S.A.", "1003", "Café Torrado 500g", 24, 12.35, 0.00),
    ("Atacadão Beta", "1004", "Açúcar Cristal 5kg", 30, 14.60, 0.00),
    ("Atacadão Beta", "1005", "Óleo de Soja 900ml", 48, 5.10, 2.40),
]
ORACULO = {
    "VENDAS": {"cod": "Código", "prod": "Produto", "qtd": "Quantidade", "unit": "Preço unitário",
               "total": "Valor total", "estoque": "Estoque"},
    "COMPRAS": {"forn": "Fornecedor", "cod": "Código", "prod": "Produto", "qtd": "Qtde comprada",
                "unit": "Custo unitário", "total": "Valor total"},
}


def _sentidos(tipo, desconto):
    if tipo == "VENDAS":
        for i, (cod, prod, q, u, d, est) in enumerate(LINHAS_VENDA):
            d = d if desconto else 0.0
            bruto = round(q * u + 1e-9, 2)
            yield dict(seq=i + 1, cod=cod, prod=prod, qtd=q, unit=u, bruto=bruto, desc=d,
                       total=round(bruto - d + 1e-9, 2), estoque=est, qtd_estoque=est)
    else:
        for i, (forn, cod, prod, q, c, d) in enumerate(LINHAS_COMPRA):
            d = d if desconto else 0.0
            bruto = round(q * c + 1e-9, 2)
            yield dict(seq=i + 1, forn=forn, cod=cod, prod=prod, qtd=q, unit=c, bruto=bruto, desc=d,
                       total=round(bruto - d + 1e-9, 2), estoque=q // 2 + 3, qtd_pedida=q + 5)


def _texto_br(valor):
    if isinstance(valor, float):
        return f"{valor:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return str(valor)


def _gravar(caminho, linhas):
    if caminho.suffix == ".csv":
        with caminho.open("w", encoding="utf-8", newline="") as saida:
            csv.writer(saida, delimiter=";", lineterminator="\n").writerows(
                [[_texto_br(v) for v in linha] for linha in linhas])
    else:
        livro = Workbook()
        for linha in linhas:
            livro.active.append(list(linha))
        livro.save(caminho)
        livro.close()
    return caminho


class TriagemDeProducaoTests(unittest.TestCase):
    """A triagem do upload com o decoder (a mesma do processo isolado) e o ETL com o plano dela."""

    def setUp(self):
        AUDIT_TMP.mkdir(exist_ok=True)
        self.pasta = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="decoder-triagem-", dir=AUDIT_TMP)))
        self.limites = ETLLimits()
        self.enterContext(using_limits(self.limites))
        self.vendas = _gravar(self.pasta / "vendas.csv", [V_NATIVO, *VENDAS])
        self.compras = _gravar(self.pasta / "compras.csv", [C_NATIVO, *COMPRAS])

    def triar(self, caminho, tipo):
        triagem = baia.triar(str(caminho), caminho.suffix, self.limites,
                             {"tipo": tipo, "memoria": [], "biblioteca": {}})
        return triagem["compilador"]

    def kpis(self, caminho, tipo, plano=None):
        par = (caminho, self.compras) if tipo == "VENDAS" else (self.vendas, caminho)
        resultado = etl._calcular_kpis_local(str(par[0]), str(par[1]), planos={tipo: plano} if plano else None)
        return resultado.kpis, resultado.alertas

    def caso(self, nome, tipo, colunas, extensao, desconto=True):
        dados = list(_sentidos(tipo, desconto))
        teste = [[t for t, _ in colunas], *[[d[s] for _, s in colunas] for d in dados]]
        oraculo = [(i, ORACULO[tipo][s]) for i, (_, s) in enumerate(colunas) if s in ORACULO[tipo]]
        referencia = [[t for _, t in oraculo], *[[linha[i] for i, _ in oraculo] for linha in teste[1:]]]
        return (_gravar(self.pasta / f"{nome}.{extensao}", teste),
                _gravar(self.pasta / f"{nome}-oraculo.{extensao}", referencia))

    def test_corpus_erp_com_plano_validado_da_o_resultado_da_leitura_direta(self):
        """Onde o ETL lê o relatório, o decoder fica no NATIVO e o cálculo não muda; onde o ETL recusa, ele também."""
        lidos = set()
        casos = [*((nome, "VENDAS", f) for nome, f in erp.RELATORIOS.items()),
                 *((nome, "COMPRAS", f) for nome, f in erp.AUXILIARES.items())]
        for nome, tipo, fabrica in casos:
            linhas, mesclas, formatos, _verdade = fabrica()
            for extensao in ("csv", "xlsx"):
                with self.subTest(relatorio=nome, tipo=tipo, extensao=extensao):
                    caminho = self.pasta / f"erp-{nome}.{extensao}"
                    (erp.gravar_csv(linhas, formatos, caminho) if extensao == "csv"
                     else erp.gravar_xlsx(linhas, mesclas, formatos, caminho))
                    try:
                        direto = self.kpis(caminho, tipo)
                    except ETLInputError:
                        direto = None
                    relatorio = self.triar(caminho, tipo)
                    if direto is None:
                        self.assertEqual(relatorio["decisao"], "RECUSADO", relatorio)
                        continue
                    lidos.add(nome)
                    self.assertEqual(relatorio["decisao"], "NATIVO", relatorio.get("mensagem"))
                    self.assertEqual(self.kpis(caminho, tipo, relatorio["plano"]), direto)
        self.assertLessEqual({"por_produto", "posicao_de_compras"}, lidos)

    def test_coluna_estado_em_relatorio_nativo_mantem_o_total_do_etl(self):
        compras = {  # (conteúdo, total comprado)
            "uf": ("Fornecedor;Cidade;Estado;Valor NF\nDistribuidora A;Goiânia;GO;100,00\nDistribuidora A;Goiânia;GO;100,00\n"
                   "Atacado B;São Paulo;SP;50,00\n", 250),
            "uf_item": ("Fornecedor;Produto;Estado;Qtde;Valor Total\nDistribuidora A;Arroz;GO;2;100,00\n"
                        "Distribuidora A;Feijão;GO;2;100,00\n", 200),
            "nome_da_uf": ("Fornecedor;Estado;Valor NF\nDistribuidora A;Goiás;100,00\nAtacado B;São Paulo;50,00\n"
                           "Import C;Exterior;30,00\n", 180),
            "situacao": ("Fornecedor;Estado;Valor NF\nDistribuidora A;Normal;100,00\nDistribuidora B;Normal;100,00\n"
                         "Atacado B;Cancelada;50,00\n", 250),
            "uf_e_situacao": ("Fornecedor;Estado;Valor NF\nDistribuidora A;GO;100,00\nAtacado B;Cancelada;50,00\n",
                              150),
        }
        for nome, (conteudo, total) in compras.items():
            with self.subTest(caso=nome):
                caminho = self.pasta / f"estado-{nome}.csv"
                caminho.write_bytes(conteudo.encode())
                relatorio = self.triar(caminho, "COMPRAS")
                self.assertEqual(relatorio["decisao"], "NATIVO", relatorio.get("mensagem"))
                nativo = self.kpis(caminho, "COMPRAS")
                self.assertEqual(nativo[0]["total_comprado"], total)
                self.assertEqual(self.kpis(caminho, "COMPRAS", relatorio["plano"]), nativo)
        caminho = self.pasta / "estado-vendas.csv"
        caminho.write_bytes("Código;Produto;Estado;Quantidade;Valor Total\n001;Arroz;GO;2;21,00\n002;Feijão;SP;3;24,00\n"
                            .encode())
        self.assertEqual(self.triar(caminho, "VENDAS")["decisao"], "NATIVO")

    def test_valor_nf_repetido_sem_identidade_da_nota_soma_como_a_versao_original(self):
        """Duas notas do mesmo fornecedor com o mesmo valor, sem número, série ou chave: nada prova que é uma nota
        só, e o ETL soma as duas (250), na leitura direta e com plano persistido. O indício só vale no leiaute adaptado."""
        for nome, conteudo in (
                ("sem_data", "Fornecedor;Valor NF\nDistribuidora A;100,00\nDistribuidora A;100,00\nAtacado B;50,00\n"),
                ("com_data", "Fornecedor;Data;Valor NF\nDistribuidora A;05/01/2026;100,00\n"
                             "Distribuidora A;12/01/2026;100,00\nAtacado B;12/01/2026;50,00\n")):
            with self.subTest(caso=nome):
                caminho = self.pasta / f"nf-{nome}.csv"
                caminho.write_bytes(conteudo.encode())
                relatorio = self.triar(caminho, "COMPRAS")
                self.assertEqual(relatorio["decisao"], "NATIVO", relatorio.get("mensagem"))
                self.assertEqual(self.kpis(caminho, "COMPRAS")[0]["total_comprado"], 250)
                self.assertEqual(self.kpis(caminho, "COMPRAS", relatorio["plano"])[0]["total_comprado"], 250)

    def test_ambiguidade_em_plano_adaptado_e_prioridade_do_mapa_nativo(self):
        unitario = "pode ser o custo da unidade ou o total da compra"
        casos = [
            # "Valor da compra" sem custo unitário: com o custo da unidade nele, o ETL somaria o unitário como total.
            ("vlr-compra", "COMPRAS", [("Fornecedor", "forn"), ("Produto", "prod"), ("Qtd", "qtd"),
                                       ("Vlr. Compra", "unit")], False, unitario),
            ("valor-compra", "COMPRAS", [("Fornecedor", "forn"), ("Código", "cod"), ("Produto", "prod"),
                                         ("Quantidade", "qtd"), ("Valor Compra", "unit")], False, unitario),
            # O mapa do ETL fica com a primeira coluna, e outra, fora dele, diz o campo com mais força.
            ("qtde-estoque-e-vendida", "VENDAS", [("Código", "cod"), ("Produto", "prod"), ("Qtde", "qtd_estoque"),
                                                  ("Qtde Vendida", "qtd"), ("Vl Unit", "unit"), ("Vl Total", "total")],
             False, None),
            ("qtde-pedida-e-comprada", "COMPRAS", [("Fornecedor", "forn"), ("Produto", "prod"), ("Qtde", "qtd_pedida"),
                                                   ("Qtde Comprada", "qtd"), ("Custo Unit.", "unit"),
                                                   ("Total", "total")], False, None),
            ("qtde-pedida-antes", "COMPRAS", [("Fornecedor", "forn"), ("Produto", "prod"), ("Qtde Pedida", "qtd_pedida"),
                                              ("Qtde", "qtd"), ("Custo Unit.", "unit"), ("Desconto", "desc"),
                                              ("Total", "total")], True, None),
            ("produto-com-codigo", "VENDAS", [("Produto", "cod"), ("Descrição", "prod"), ("Qtd", "qtd"),
                                              ("Vl Unit", "unit"), ("Vl Total", "total")], False, None),
        ]
        for nome, tipo, colunas, desconto, mensagem in casos:
            for extensao in ("csv", "xlsx"):
                with self.subTest(caso=nome, extensao=extensao):
                    caminho, _oraculo = self.caso(nome, tipo, colunas, extensao, desconto)
                    relatorio = self.triar(caminho, tipo)
                    if mensagem is None:
                        self.assertEqual(relatorio["decisao"], "NATIVO", relatorio)
                        self.assertEqual(self.kpis(caminho, tipo, relatorio["plano"]), self.kpis(caminho, tipo))
                    else:
                        self.assertEqual(relatorio["decisao"], "RECUSADO", relatorio)
                        self.assertIn(mensagem, relatorio["mensagem"])

    def test_leiaute_nativo_com_colunas_sem_papel_no_etl_e_aceito_com_os_kpis_do_oraculo(self):
        casos = [  # numeração das linhas, bruto e desconto ao lado do líquido, estoque nas compras
            ("seq", "VENDAS", [("Seq", "seq"), ("Código", "cod"), ("Produto", "prod"), ("Qtd", "qtd"),
                               ("Vl Unit", "unit"), ("Vl Total", "total")], False),
            ("item-seq", "VENDAS", [("Item", "seq"), ("Código", "cod"), ("Descrição", "prod"), ("Qtd", "qtd"),
                                    ("Vl. Unit", "unit"), ("Vl. Total", "total")], False),
            ("total-bruto", "VENDAS", [("Código", "cod"), ("Produto", "prod"), ("Qtd", "qtd"), ("Vl Unit", "unit"),
                                       ("Total Bruto", "bruto"), ("Desconto", "desc"), ("Total Líquido", "total")], True),
            ("valor-bruto-venda", "VENDAS", [("Código", "cod"), ("Produto", "prod"), ("Qtd", "qtd"), ("Vl Unit", "unit"),
                                             ("Valor Bruto", "bruto"), ("Desconto", "desc"),
                                             ("Valor Líquido", "total")], True),
            ("item-seq-compra", "COMPRAS", [("Item", "seq"), ("Fornecedor", "forn"), ("Produto", "prod"), ("Qtd", "qtd"),
                                            ("Custo Unit.", "unit"), ("Total", "total")], False),
            ("estoque-atual", "COMPRAS", [("Fornecedor", "forn"), ("Produto", "prod"), ("Qtd", "qtd"),
                                          ("Custo Unit.", "unit"), ("Total", "total"), ("Estoque Atual", "estoque")],
             False),
            ("estoque-compra", "COMPRAS", [("Fornecedor", "forn"), ("Produto", "prod"), ("Estoque", "estoque"),
                                           ("Qtd", "qtd"), ("Custo Unit.", "unit"), ("Desconto", "desc"),
                                           ("Total", "total")], True),
            ("valor-bruto-compra", "COMPRAS", [("Fornecedor", "forn"), ("Produto", "prod"), ("Qtd", "qtd"),
                                               ("Custo Unit.", "unit"), ("Valor Bruto", "bruto"), ("Desconto", "desc"),
                                               ("Valor Total", "total")], True),
        ]
        for nome, tipo, colunas, desconto in casos:
            for extensao in ("csv", "xlsx"):
                with self.subTest(caso=nome, extensao=extensao):
                    caminho, oraculo = self.caso(nome, tipo, colunas, extensao, desconto)
                    relatorio = self.triar(caminho, tipo)
                    self.assertIn(relatorio["decisao"], ("NATIVO", "APROVADO"), relatorio.get("mensagem"))
                    self.assertEqual(self.kpis(caminho, tipo, relatorio["plano"]), self.kpis(oraculo, tipo))

    def test_titulo_acima_do_teto_da_memoria_e_recusado_com_orientacao(self):
        # A memória só guarda a chave dentro do teto; o decoder recusa antes, com a orientação.
        self.assertTrue(memoria._RE_CHAVE.fullmatch("a" * MAX_CHAVE))
        self.assertIsNone(memoria._RE_CHAVE.fullmatch("a" * (MAX_CHAVE + 1)))
        caminho = _gravar(self.pasta / "longo.csv", _linhas(V_TITULOS["abreviado"], VENDAS))
        self.assertEqual(self.triar(caminho, "VENDAS")["decisao"], "APROVADO")
        with patch.object(etl_decoder, "MAX_CHAVE", 3):
            relatorio = self.triar(caminho, "VENDAS")
        self.assertEqual(relatorio["decisao"], "RECUSADO")
        self.assertIn("Encurte os títulos das colunas", relatorio["mensagem"])


class FluxoComDecoderTests(DeployTestCase):
    """Rotas reais, SQLite migrado e o processo isolado, com revalidação do plano no processamento."""

    def setUp(self):
        super().setUp()
        self.analises = self.fixtures()
        self.login("admin-test@example.invalid")

    def enviar(self, id_analise, tipo, conteudo, nome="relatorio.csv"):
        caminho = f"/admin/analise/{id_analise}/upload"
        resposta = self.client.post(caminho, content_type="multipart/form-data", data={
            "csrf_token": self.csrf_token(caminho), "tipo_relatorio": tipo, "valor_pdv_informado": "85,00",
            "arquivo": (io.BytesIO(conteudo), nome)})
        self.assertEqual(resposta.status_code, 302)
        self.db.session.expire_all()
        with self.client.session_transaction() as sessao:
            return [str(mensagem) for _categoria, mensagem in sessao.get("_flashes", ())]

    def processar(self, id_analise, status=200):
        resposta = self.client.post(f"/admin/analise/{id_analise}/processar",
                                    data={"csrf_token": self.csrf_token("/admin/dashboard")})
        self.assertEqual(resposta.status_code, status)
        self.db.session.expire_all()

    def upload(self, id_analise, tipo):
        return self.db.session.scalars(select(UploadRelatorio).filter_by(id_analise=id_analise, tipo_relatorio=tipo)).one()

    def usos(self, id_analise, tipo):
        return self.db.session.scalars(select(CompiladorUso).filter_by(id_analise=id_analise, tipo_relatorio=tipo)
                                       .order_by(CompiladorUso.id_uso)).all()

    def kpis(self, id_analise):
        kpi = self.db.session.scalars(select(IndicadorAnalise).filter_by(id_analise=id_analise)).one()
        abc = self.db.session.scalars(select(ProdutoCurvaABC.produto_nome).filter_by(id_analise=id_analise)
                                      .order_by(ProdutoCurvaABC.posicao_ranking)).all()
        return round(kpi.faturamento_total * 100), round(kpi.total_comprado * 100), kpi.produto_mais_vendido_nome, abc

    def nova_analise(self, mes):
        primeira = self.analises[0]
        analise = Analise(id_empresa=primeira.id_empresa, id_plano_referencia=primeira.id_plano_referencia,
                          id_usuario_admin_responsavel=self.admin_id, periodo_inicio=date(2026, mes, 1),
                          periodo_fim=date(2026, mes, 28), mes_referencia=mes, ano_referencia=2026, tipo_analise="MENSAL")
        self.db.session.add(analise)
        self.db.session.commit()
        return analise.id_analise

    ESPERADO = (8500, 18400, "Chá preto 1kg", ["Chá preto 1kg", "Concha média", "Caneca fosca", "Pote de vidro"])

    def test_titulos_variados_ate_os_kpis_e_a_segunda_analise_reusa_o_leiaute_aprendido(self):
        primeira = self.analises[0].id_analise
        self.enviar(primeira, "VENDAS", _csv(_linhas(V_TITULOS["sinonimos"], VENDAS)))
        self.enviar(primeira, "COMPRAS", _csv(_linhas(C_TITULOS["ingles"], COMPRAS)))
        for tipo in ("VENDAS", "COMPRAS"):
            [uso] = self.usos(primeira, tipo)
            self.assertEqual((uso.decisao, uso.origem), ("APROVADO", "INVESTIGACAO"))
        self.processar(primeira)
        self.assertEqual(self.kpis(primeira), self.ESPERADO)
        leiaute_vendas = self.usos(primeira, "VENDAS")[0].id_layout

        # Outra competência da mesma empresa, mesmos títulos em outra ordem: a memória persistida responde.
        segunda = self.nova_analise(2)
        self.enviar(segunda, "VENDAS", _csv(_linhas(V_TITULOS["sinonimos"], VENDAS, (2, 0, 3, 1))))
        self.enviar(segunda, "COMPRAS", _csv(_linhas(C_TITULOS["ingles"], COMPRAS, (3, 2, 1, 0))))
        [uso] = self.usos(segunda, "VENDAS")
        self.assertEqual((uso.decisao, uso.origem, uso.id_layout), ("APROVADO", "MEMORIA", leiaute_vendas))
        self.assertEqual(self.usos(segunda, "COMPRAS")[0].origem, "MEMORIA")
        self.processar(segunda)
        self.assertEqual(self.kpis(segunda), self.ESPERADO)
        # Dois arquivos distintos, processados em análises distintas: o leiaute deixa de ser provisório.
        self.assertEqual(self.db.session.get(CompiladorLayout, leiaute_vendas).estado, "CONFIRMADO")

    def test_periodo_sem_movimento_nao_invalida_o_leiaute_aprendido(self):
        analise = self.analises[0].id_analise
        vendas = _csv(_linhas(V_TITULOS["abreviado"], VENDAS))
        self.enviar(analise, "VENDAS", vendas)
        [uso] = self.usos(analise, "VENDAS")
        vigente = self.upload(analise, "VENDAS").caminho_arquivo
        # O mesmo cabeçalho só com a linha de total: a orientação do ETL, não uma contradição do leiaute aprendido.
        avisos = self.enviar(analise, "VENDAS", _csv([V_TITULOS["abreviado"], ("", "TOTAL GERAL", 0, "0,00")]))
        self.assertTrue(any("nenhuma linha de dados" in aviso for aviso in avisos), avisos)
        leiaute = self.db.session.get(CompiladorLayout, uso.id_layout)
        self.assertEqual((leiaute.estado, leiaute.invalidado_em), ("APROVADO", None))
        self.assertEqual(self.upload(analise, "VENDAS").caminho_arquivo, vigente)
        self.assertEqual(storage.obter(vigente[3:]).conteudo, vendas)

    def test_nativo_preservado_na_recusa_e_equivalente_a_abreviacoes(self):
        analise = self.analises[0].id_analise
        nativo = _csv(_linhas(V_NATIVO, VENDAS))
        self.enviar(analise, "VENDAS", nativo)
        self.assertEqual([u.decisao for u in self.usos(analise, "VENDAS")], ["NATIVO"])
        vigente = self.upload(analise, "VENDAS").caminho_arquivo
        # Recusa do decoder: o arquivo vigente fica e a recusa é registrada.
        self.enviar(analise, "VENDAS", _csv(_linhas(("AA", "BB", "CC", "DD"), VENDAS)))
        self.assertEqual(self.upload(analise, "VENDAS").caminho_arquivo, vigente)
        self.assertEqual(storage.obter(vigente[3:]).conteudo, nativo)
        self.assertEqual([u.decisao for u in self.usos(analise, "VENDAS")], ["NATIVO", "RECUSADO"])
        # Sem bytes, a triagem física recusa antes de consultar o decoder.
        self.enviar(analise, "VENDAS", b"")
        self.assertEqual(self.upload(analise, "VENDAS").caminho_arquivo, vigente)
        self.assertEqual(len(self.usos(analise, "VENDAS")), 2)
        # Apenas títulos abreviados, sem operações, chegam ao decoder. A recusa deve
        # ser auditável sem substituir os bytes nem o plano do arquivo nativo.
        self.enviar(analise, "VENDAS", _csv([V_TITULOS["abreviado"]]))
        self.assertEqual(self.upload(analise, "VENDAS").caminho_arquivo, vigente)
        self.assertEqual(storage.obter(vigente[3:]).conteudo, nativo)
        self.assertEqual([u.decisao for u in self.usos(analise, "VENDAS")], ["NATIVO", "RECUSADO", "RECUSADO"])
        self.enviar(analise, "COMPRAS", _csv(_linhas(C_NATIVO, COMPRAS)))
        self.processar(analise)
        original = self.kpis(analise)
        self.assertEqual(original, self.ESPERADO)
        abreviado = _csv(_linhas(V_TITULOS["abreviado"], VENDAS, (2, 0, 3, 1)))
        self.enviar(analise, "VENDAS", abreviado)
        novo = self.upload(analise, "VENDAS").caminho_arquivo
        self.assertNotEqual(novo, vigente)
        self.assertEqual(storage.obter(novo[3:]).conteudo, abreviado)
        self.assertEqual(self.usos(analise, "VENDAS")[-1].decisao, "APROVADO")
        self.processar(analise)
        self.assertEqual(self.kpis(analise), original)

    def test_sem_as_tabelas_da_memoria_o_upload_e_recusado_e_o_vigente_fica(self):
        from flask_migrate import downgrade, upgrade
        analise = self.analises[0].id_analise
        nativo = _csv(_linhas(V_NATIVO, VENDAS))
        self.enviar(analise, "VENDAS", nativo)
        vigente = self.upload(analise, "VENDAS").caminho_arquivo
        self.db.session.execute(CompiladorUso.__table__.delete())
        self.db.session.commit()
        self.db.session.remove()
        silencio = contextlib.ExitStack()
        silencio.enter_context(contextlib.redirect_stdout(io.StringIO()))
        silencio.enter_context(contextlib.redirect_stderr(io.StringIO()))
        silencio.enter_context(patch("logging.config.fileConfig"))
        with silencio:
            downgrade(directory=str(ROOT / "migrations"), revision="d3f5b7a9c1e2")
        self.addCleanup(lambda: upgrade(directory=str(ROOT / "migrations"), revision="head"))
        memoria._esquema_por_engine.clear()
        avisos = self.enviar(analise, "VENDAS", _csv(_linhas(V_TITULOS["sinonimos"], VENDAS)))
        self.assertTrue(any("memória do decodificador está indisponível" in aviso for aviso in avisos), avisos)
        self.assertEqual(self.upload(analise, "VENDAS").caminho_arquivo, vigente)
        self.assertEqual(storage.obter(vigente[3:]).conteudo, nativo)


if __name__ == "__main__":
    unittest.main()

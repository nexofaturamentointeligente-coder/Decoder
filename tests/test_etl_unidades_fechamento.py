"""Relatórios inteiramente sintéticos. O gabarito usa só contagens e centavos inteiros."""
from dataclasses import dataclass
from decimal import Decimal
from itertools import product
from pathlib import Path
import tempfile
import unittest
from xml.etree import ElementTree
from zipfile import ZipFile

from motor_etl import etl_decoder, etl_processor as etl
from tests.etl_equivalence_support import write_csv, write_xlsx


_TITULOS = ["Produto", "Quantidade", "Valor total"]
_COMPRAS = [["Fornecedor", "Valor produtos", "Valor NF"], ["Papelaria", 15, 16], ["Loja", 35, 36]]
_PARCELAS = (10, 29, 101, 1057)
_VOLUMES = (100, 250, 500, 1000)


def _soma_sequencial(n, centavos):
    acumulado = 0.0
    for _ in range(n):
        acumulado += centavos / 100
    return acumulado


def _parcelas(n, centavos, total):
    itens = [[f"Item {i}", 1, centavos / 100] for i in range(n)]
    return [_TITULOS, *itens, ["Total geral", n, total]]


def _impresso(qtd, inverter, vazio, repetir, moeda):
    cab = ["Código", "Produto", qtd, "Valor total", "Custo", "Margem", "Lucro", "Estoque"]
    partes = ["", "", "vendida", "", "", "%", moeda, ""]
    itens = [["001", "Tinta", 1, 12.34, 6, 10, 6.34, 5],
             ["002", "Caneta", 2, 43.21, 15, 12, 28.21, 9]]
    colunas = [1, 0, 7, 4, 3, 5, 6, 2] if inverter else list(range(len(cab)))

    def ordenar(linha):
        valores = [linha[j] for j in colunas]
        if vazio:
            valores.insert(2, None)
        return valores

    bloco = [ordenar(cab), ordenar(partes)]
    return [*bloco, ordenar(itens[0]), *(bloco if repetir else []), ordenar(itens[1])]


@dataclass
class Caso:
    grupo: str
    chave: str
    linhas: list
    registros: int
    centavos: int
    motivo: str = ""
    linha: int = 0


def matriz():
    for qtd, inverter, vazio, repetir in product(("Qtde.", "Quant.", "Qtd.", "Quantidade"), (0, 1), (0, 1), (0, 1)):
        chave = f"{qtd}-{inverter}{vazio}{repetir}"
        for grupo, moeda in (("sem_unidade", ""), ("com_real", "R$")):
            yield Caso(grupo, chave, _impresso(qtd, inverter, vazio, repetir, moeda), 2, 5555)
    for n, c in product(_VOLUMES, (*_PARCELAS, 5, 77, 127, 444)):
        total = n * c
        chave = f"{n}x{c}"
        yield Caso("exato", chave, _parcelas(n, c, total / 100), n, total)
        if c not in _PARCELAS:
            continue
        yield Caso("soma", chave, _parcelas(n, c, _soma_sequencial(n, c)), n, total)
        for grupo, delta in (("a_menos", -1), ("a_mais", 1)):
            yield Caso(grupo, chave, _parcelas(n, c, (total + delta) / 100), n, total, "total_vendas", n + 2)
        linhas = _parcelas(n, c, total / 100)
        posicao = n // 2
        linhas[posicao][0] = None
        yield Caso("sem_produto", chave, linhas, n, total, "linha_incompleta", posicao + 1)


def _numero_gravado(arquivo, endereco):
    with ZipFile(arquivo) as pacote:
        raiz = ElementTree.fromstring(pacote.read("xl/worksheets/sheet1.xml"))
    celula = raiz.find(f".//{{*}}c[@r='{endereco}']")
    if celula is None or celula.get("t", "n") != "n":
        raise AssertionError(f"Faltou o total numérico em {endereco}")
    return celula.findtext("{*}v")


def _paginado(qtd, blocos, n, centavos):
    topo = ["Código", "Nome do produto", *([None] * 7), qtd, "Total Venda", None,
            "Total Custo", "Margem", None, None, "Lucro", "Estoque"]
    partes = [None] * 9 + ["vendida", "R$", None, "(R$)", "%", None, None, "R$", "Un."]
    linhas = [["Relatório de vendas por produto"], *([[]] * 11)]
    origens = []
    for pagina in range(blocos):
        linhas.extend([topo, partes])
        for i in range(n * pagina // blocos, n * (pagina + 1) // blocos):
            total = centavos // n + int(i < centavos % n)
            origens.append(len(linhas) + 1)
            linhas.append([f"{i:05}", "Nome do produto" if i == 0 else f"Cor {i}",
                           *([None] * 7), 2, total / 100, None, 10, 30, None, None, 3, 5])
            linhas.append([])
    linhas.append(["Total geral", *([None] * 9), centavos / 100])
    return linhas, origens


class ImportacaoMensalTests(unittest.TestCase):
    def setUp(self):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.base = Path(pasta.name)
        self.vendas = self.base / "vendas.xlsx"
        self.compras = write_xlsx(self.base / "compras.xlsx", [("Compras", _COMPRAS)])

    def processar(self, caso, medidas):
        write_xlsx(self.vendas, [("Vendas", caso.linhas)])
        if caso.grupo == "soma":
            gravado = _numero_gravado(self.vendas, f"C{caso.registros + 2}")
            relido = etl._ler_bruto(str(self.vendas)).iat[-1, -1]
            medidas.update(gravado=gravado, relido=str(relido))
            # O leitor tipado pode devolver a grafia mais curta do mesmo float.
            self.assertEqual(float(relido), float(gravado))
            self.assertNotEqual(Decimal(str(relido)) * 100, caso.centavos)
            self.assertNotEqual(Decimal(gravado) * 100, caso.centavos)
            if caso.chave == "100x29":
                self.assertEqual(Decimal(gravado), Decimal("28.99999999999994"))
        resultado = etl._calcular_kpis_local(str(self.vendas), str(self.compras))
        medidas.update(registros=resultado.telemetria["linhas_vendas"],
                       vendas=str(resultado.kpis["faturamento_total"]),
                       compras=str(resultado.kpis["total_comprado"]),
                       pressao=str(resultado.kpis["saldo_estimado_compras_vendas"]))
        self.assertEqual(medidas["registros"], caso.registros)
        self.assertEqual(Decimal(medidas["vendas"]) * 100, caso.centavos)
        self.assertEqual(Decimal(medidas["compras"]) * 100, 5000)
        self.assertEqual(Decimal(medidas["pressao"]) * 100, 5000 - caso.centavos)

    def conferir(self, caso, medidas):
        try:
            self.processar(caso, medidas)
        except etl.ETLValidationError as erro:
            medidas.update(motivo=erro.code, mensagem=str(erro))
            if not caso.motivo:
                raise
            self.assertEqual(erro.code, caso.motivo)
            self.assertRegex(str(erro), rf"^VENDAS, linha {caso.linha}(?:\.| \()")
            self.assertIn("produto" if caso.motivo == "linha_incompleta" else "total declarado", str(erro))
        else:
            self.assertFalse(caso.motivo, "O leitor aceitou uma entrada inválida")

    def test_matriz_de_160_importacoes(self):
        vistos = set()
        for caso in matriz():
            with self.subTest(grupo=caso.grupo, caso=caso.chave):
                chave = caso.grupo, caso.chave
                self.assertNotIn(chave, vistos)
                vistos.add(chave)
                self.conferir(caso, {})
        self.assertEqual(len(vistos), 160)

    def test_volumes_adicionais(self):
        for n, c in product((50, 5000), _PARCELAS):
            with self.subTest(parcelas=n, centavos=c):
                caso = Caso("soma", f"{n}x{c}", _parcelas(n, c, _soma_sequencial(n, c)), n, n * c)
                self.conferir(caso, {})

    def test_paginados_completos_preservam_mapa_e_origem(self):
        for qtd, blocos, n, total in (("Quant.", 10, 347, 8464157), ("Qtd.", 9, 326, 10510394)):
            with self.subTest(titulo=qtd, blocos=blocos):
                linhas, origens = _paginado(qtd, blocos, n, total)
                self.conferir(Caso("paginado", qtd, linhas, n, total), {})
                bruto = etl._ler_bruto(str(self.vendas))
                plano = etl_decoder.plano_para_leitura(bruto, "VENDAS")
                i = plano["linha"]
                self.assertEqual((bruto.attrs["_origem"][i], plano["altura"]), (13, 2))
                self.assertEqual(len(etl._posicoes_cabecalho_repetido(bruto, i, 2)), 2 * (blocos - 1))
                itens = etl._vendas_do_bruto(bruto, "paginado", mensal=True, plano=plano)
                filtrado = etl._sem_reimpressoes(bruto, i, plano["altura"])
                self.assertEqual(list(filtrado.attrs["_origem"][i + 2:-1]), origens)
                self.assertEqual(itens["codigo"].tolist(), [f"{j:05}" for j in range(n)])
                self.assertEqual(itens["produto"].iloc[0], "Nome do produto")
                self.assertEqual(itens["quantidade"].tolist(), [2] * n)
                self.assertEqual(itens["estoque"].tolist(), [5] * n)
                self.assertEqual(itens["valor_custo"].tolist(), [10] * n)
                self.assertNotIn("lucro", itens)
                self.assertEqual([Decimal(str(v)) * 100 for v in itens["valor_venda"]],
                                 [total // n + int(j < total % n) for j in range(n)])

    def test_unidades_compativeis_exigem_complemento_independente(self):
        for real, un in (("R $", "un"), (" ( R$ ) ", "(un.)"), ("BRL", "kg"), ("R$", "unidades")):
            with self.subTest(moeda=real, unidade=un):
                topo = ["Produto", "Quantidade", "Valor total", "Margem", "Lucro", "Estoque"]
                abaixo = ["", "vendida", real, "(%)", real, un]
                linhas = [topo, abaixo, ["Tinta", 1, 10, 40, 4, 3]]
                self.conferir(Caso("unidade", real, linhas, 1, 1000), {})
                abaixo[1] = ""
                write_xlsx(self.vendas, [("Vendas", linhas)])
                bruto = etl._ler_bruto(str(self.vendas))
                self.assertEqual(etl_decoder.plano_para_leitura(bruto, "VENDAS")["altura"], 1)

    def test_movimento_nao_pode_ser_absorvido_nem_reimpresso(self):
        topo = ["Produto", "Qtd.", "Valor total", "Lucro"]
        baixo = ["", "vendida", "", "R$"]
        for linha in (["", 1, 20, ""], ["", "vendida", 20, "R$"], ["", "vendida", "", 5]):
            for inicio in ([topo], [topo, baixo, ["Lápis", 1, 10, 5], topo]):
                with self.subTest(parcial=linha, posicao=len(inicio) + 1):
                    linhas = [*inicio, linha, ["Tinta", 2, 150, 20]]
                    self.conferir(Caso("incompleta", "", linhas, 1, 15000,
                                       "linha_incompleta", len(inicio) + 1), {})

    def test_unidades_incompativeis_e_moeda_estrangeira_nao_autorizam_a_continuacao(self):
        topo = ["Produto", "Quantidade", "Valor total", "Lucro", "Estoque", "Margem"]
        for coluna, valor in ((2, "US$"), (3, "US$"), (3, "kg"), (2, "un."), (4, "R$"), (5, "R$")):
            with self.subTest(coluna=coluna, unidade=valor):
                parte = ["", "vendida", "", "", "", ""]
                parte[coluna] = valor
                linhas = [topo, parte, ["Tinta", 2, 30, 1, 5, 10]]
                write_xlsx(self.vendas, [("Vendas", linhas)])
                with self.assertRaisesRegex(etl.ETLValidationError, "linha 2"):
                    etl._calcular_kpis_local(str(self.vendas), str(self.compras))

    def test_coluna_de_lucro_margem_ou_dolar_nao_e_receita_em_reais(self):
        for nome in ("Valor total US$", "Valor total (USD)", "Lucro valor total", "Margem valor total"):
            with self.subTest(titulo=nome):
                linhas = [["Produto", "Qtd", nome], ["Lixa", 2, 13]]
                write_xlsx(self.vendas, [("Vendas", linhas)])
                with self.assertRaisesRegex(etl.ETLValidationError, "faturamento|moeda|interpretação comercial"):
                    etl._calcular_kpis_local(str(self.vendas), str(self.compras))

    def test_soma_so_e_reconhecida_quando_reproduzivel_e_em_planilha(self):
        repetido = _soma_sequencial(100, 29)
        for total, csv in ((repetido, True), (28.9999999999999, False), (29.00000000000006, False)):
            with self.subTest(total=total, csv=csv):
                linhas = _parcelas(100, 29, total)
                if csv:
                    arquivo = write_csv(self.base / "texto.csv", linhas)
                else:
                    arquivo = write_xlsx(self.vendas, [("Vendas", linhas)])
                with self.assertRaisesRegex(etl.ETLValidationError, "VENDAS, linha 102"):
                    etl._calcular_kpis_local(str(arquivo), str(self.compras))

    def test_compras_com_soma_sequencial_nao_confundem_valor_fiscal(self):
        for total in (_soma_sequencial(100, 29), 29.01):
            with self.subTest(total=total):
                linhas = [_COMPRAS[0], *[[f"Loja {i}", 0.29, 0.35] for i in range(100)],
                          ["Total geral", total, 35]]
                write_xlsx(self.compras, [("Compras", linhas)])
                write_xlsx(self.vendas, [("Vendas", _parcelas(2, 100, 2))])
                if total == 29.01:
                    with self.assertRaisesRegex(etl.ETLValidationError, "COMPRAS, linha 102"):
                        etl._calcular_kpis_local(str(self.vendas), str(self.compras))
                else:
                    op = etl._calcular_kpis_local(str(self.vendas), str(self.compras))
                    self.assertEqual(op.kpis["total_comprado"], 29)

"""Relatórios de impressão, com dados sintéticos e sem arquivos externos."""
import unittest

import pandas as pd

from motor_etl import etl_decoder, etl_processor as etl, etl_validacao_comercial


def _ler(linhas, tipo):
    matriz = pd.DataFrame(linhas, dtype=object)
    relatorio, proposta = etl_decoder.identificar(matriz, {"tipo": tipo})
    validado = etl_validacao_comercial.validar(matriz, relatorio, proposta)
    if validado["decisao"] == "RECUSADO":
        raise etl.ETLValidationError(validado["mensagem"])
    leitor = etl._vendas_do_bruto if tipo == "VENDAS" else etl._compras_do_bruto
    return leitor(matriz, "exemplo.xlsx", plano=validado["plano"])


def _impresso():
    titulos = [
        ["SKU", "Item description", "", "Qty", "Sales", "Total", "Markup", "", "", "Profit", "Stock"],
        ["", "", "", "sold", "amount", "cost", "%", "", "", "", ""],
    ]
    return [
        *titulos, ["0001", "Caneca azul", "", "2", "15.00", "10.00", "", "50.00", "%", "5.00", "4"],
        ["", "", "Loja local - Relatório de vendas"],
        *titulos, ["0002", "Caneca verde", "", "3", "25.00", "20.00", "", "25.00", "%", "5.00", "-1"],
        ["Totais:", "Descontos:", "1.50", "", "40.00", "30.00", "", "33,33%", "", "10.00"],
    ]


def _notas():
    return [
        ["Data da", "Invoice", "Series", "Supplier", "Total", "Despesas", "Valor"],
        ["compra", "No.", "", "", "mercadorias", "", "NF"],
        ["2024-02-01", "0011", "1", "Casa Azul", "19.90", "1.30", "21.20"],
        ["2024-02-29", "0012", "2", "Tintas Prisma SUM", "30.10", "2.70", "32.80"],
        ["Totais geral", "", "", "", "50.00", "", "54.00"],
    ]


class CabecalhoCompostoMensalTests(unittest.TestCase):
    def test_terceira_parte_de_medida_repetida_e_linha_parcial(self):
        topo = [["Produto", "Qtd.", "Valor"], ["", "Vendida", "Total"]]
        itens = [["Tinta A", 2, 100], ["Tinta B", 3, 150]]
        for termo in ("Venda", "Líquido"):
            with self.subTest(termo=termo):
                cab = [*topo, ["", "", termo]]
                linhas = [*cab, itens[0], *cab, itens[1]]
                plano = etl_decoder.plano_para_leitura(pd.DataFrame(linhas), "VENDAS")
                self.assertEqual(plano["altura"], 3)
                self.assertEqual(_ler(linhas, "VENDAS")["valor_venda"].tolist(), [100, 150])
        for parcial in (["", "", "inválido"], ["", "", 20], ["Tinta C", "", "Venda"]):
            with self.subTest(parcial=parcial), self.assertRaisesRegex(etl.ETLValidationError, "linha 3"):
                matriz = pd.DataFrame([*topo, parcial, *itens])
                etl._vendas_do_bruto(matriz, "controle", mensal=True)

    def test_plano_de_tres_linhas_nao_pode_encobrir_venda_mesmo_com_assinatura(self):
        from motor_etl.etl_decoder_contrato import assinaturas_normalizadas, plano_valido

        matriz = pd.DataFrame([["Produto", "Qtd.", "Valor"], ["", "Vendida", "Total"],
                               ["Tinta A", 2, 100], ["Tinta B", 3, 150]])
        plano = etl_decoder.plano_para_leitura(matriz, "VENDAS")
        titulos = etl._titulos_plano(matriz, 0, 3)
        assinatura, _, _ = assinaturas_normalizadas([etl._norm_chave(t) for t in titulos])
        forjado = dict(plano, altura=3, assinatura=assinatura)
        self.assertFalse(plano_valido(dict(forjado, adaptado=True), "VENDAS"))
        with self.assertRaises(etl.ETLValidationError):
            etl._deteccao_do_plano(matriz, "VENDAS", forjado)

    def test_medidas_compostas_pelo_mesmo_plano_nativo_e_pelo_decoder(self):
        vendas = ["Produto", "Quantidade", "Valor total"]
        compras = ["Fornecedor", "Valor NF"]
        for topo, coluna, parte in [
            (["Produto", "Qtd.", "Valor total"], 1, "Vendida"),
            (vendas, 1, "Comercializada"),
            (["Produto", "Quantidade", "Valor"], 2, "Total"),
            (["Produto", "Quantidade", "Total"], 2, "Líquido"),
            (["Produto", "Quantidade", "Preço"], 2, "Unitário"),
            (vendas + ["Custo"], 3, "Médio"),
            (vendas + ["Saldo"], 3, "Estoque"),
            (compras + ["Valor"], 2, "Produtos"),
            (["Fornecedor", "Valor Produtos", "Valor"], 2, "NF"),
            (vendas + ["Desconto"], 3, "%"),
            (vendas + ["Estoque"], 3, "Atual"),
        ]:
            with self.subTest(topo=topo, parte=parte):
                segunda = [""] * len(topo)
                segunda[coluna] = parte
                matriz = pd.DataFrame([topo, segunda, ["Nome", "1", "10", "2"][:len(topo)]])
                tipo = "COMPRAS" if topo[0] == "Fornecedor" else "VENDAS"
                plano = etl_decoder.plano_para_leitura(matriz, tipo)
                self.assertEqual((plano["linha"], plano["altura"]), (0, 2))
                self.assertEqual(etl._deteccao_do_plano(matriz, tipo, plano)[2], 2)
                self.assertIn(parte, etl._titulos_plano(matriz, 0, 2)[coluna])

    def test_identidade_dividida_e_liquido_qualificado_preservam_a_primeira_venda(self):
        for identidade, complemento in (("Descrição", "do produto"), ("Produto", "")):
            with self.subTest(identidade=identidade):
                matriz = pd.DataFrame([
                    ["Código", identidade, "Qtd.", "Valor total", "Valor"],
                    ["do produto", complemento, "vendida", "", "Líquido"],
                    ["01", "Tinta", "1", "10", "8"], ["02", "Caneta", "1", "5", "4"],
                ])
                plano = etl_decoder.plano_para_leitura(matriz, "VENDAS")
                self.assertEqual((plano["altura"], plano["mapa"]["valor_venda"]), (2, 4))
                itens = etl._vendas_do_bruto(matriz, "controle", plano=plano, mensal=True)
                self.assertEqual(list(itens["valor_venda"]), [8, 4])

    def test_nove_blocos_sem_perder_origem_nem_primeiro_item(self):
        import tempfile
        from pathlib import Path
        from tests.etl_equivalence_support import write_xlsx

        cab = [["Produto", *([None] * 8), "Qtd.", "Valor total"], [*([None] * 9), "vendida"]]
        linhas = [[] for _ in range(12)]
        for i in range(9):
            linhas.extend([*cab, [f"Item {i}", *([None] * 8), 2, 10]])
        with tempfile.TemporaryDirectory() as pasta:
            arquivo = write_xlsx(Path(pasta) / "paginado.xlsx", [("Vendas", linhas)])
            matriz = etl._ler_bruto(str(arquivo))
        self.assertEqual(etl_decoder.plano_para_leitura(matriz, "VENDAS")["altura"], 2)
        self.assertEqual(len(etl._posicoes_cabecalho_repetido(matriz, 0, 2)), 16)
        vendas = etl._vendas_do_bruto(matriz, "controle", mensal=True)
        sem_cab = etl._sem_reimpressoes(matriz, 0, 2)
        self.assertEqual(list(sem_cab.attrs["_origem"][2:]), list(range(15, 40, 3)))
        self.assertEqual(list(vendas["produto"]), [f"Item {i}" for i in range(9)])
        self.assertEqual(vendas["valor_venda"].sum(), 90)
        matriz.iat[-1, 0] = ""
        with self.assertRaisesRegex(etl.ETLValidationError, "linha 39"):
            etl._vendas_do_bruto(matriz, "controle", mensal=True)

    def test_primeiro_item_parcial_nao_completa_o_titulo(self):
        cab = ["Produto", "Quantidade", "Valor total"]
        for tipo in ("VENDAS", "COMPRAS"):
            for linha in (["", "2", "5"], ["Produto", "", "5"], ["Estoque", "2", ""],
                          ["", "inválida", ""], ["", "desconto", ""]):
                with self.subTest(tipo=tipo, linha=linha):
                    matriz = pd.DataFrame([cab, linha, ["Tinta", "1", "10"]])
                    plano = etl_decoder.plano_para_leitura(matriz, tipo)
                    self.assertEqual(plano["altura"], 1)
                    leitor = etl._vendas_do_bruto if tipo == "VENDAS" else etl._compras_do_bruto
                    with self.assertRaisesRegex(etl.ETLValidationError, "linha 2"):
                        leitor(matriz, "controle", plano=plano, mensal=True)


class RelatoriosPaginadosTests(unittest.TestCase):
    def test_reimpressao_nativa_exige_bloco_inteiro_e_preserva_item_com_nome_do_titulo(self):
        topo = ["Código", "Descrição do item", "Qtd.", "Valor", "Custo", "Saldo"]
        abaixo = ["", "", "vend.", "venda", "total", "atual"]
        itens = _ler([topo, abaixo, ["01", "Lápis", "3", "6", "3", "1"], topo, abaixo,
                      ["02", "Descrição do item", "1", "9", "4", "3"]], "VENDAS")
        self.assertEqual(itens["codigo"].tolist(), ["01", "02"])
        self.assertEqual(itens["valor_venda"].sum(), 15)

    def test_saldo_sobre_estoque_completa_cabecalho_sem_deslocar_venda(self):
        itens = _ler([["Ref", "Descrição", "Quant.", "Total", "Custo", "Saldo"],
                      ["", "", "vendida", "líquido", "total", "estoque"],
                      ["001", "Tinta", "1.5", "32.10", "20", "-3"]], "VENDAS")
        self.assertEqual(itens["estoque"].tolist(), [-3])
        self.assertEqual(itens["valor_venda"].tolist(), [32.1])

    def test_primeiro_item_com_valor_e_nome_estoque_nao_vira_titulo(self):
        itens = _ler([["Produto", "Quantidade", "Valor venda", "Saldo"],
                      ["Estoque", "1", "19.90", "estoque"],
                      ["Alicate", "2", "20", "4"]], "VENDAS")
        self.assertEqual(itens["produto"].tolist(), ["Estoque", "Alicate"])
        self.assertNotIn("estoque", itens)

    def test_percentual_em_linha_separada_preserva_venda_custo_estoque_e_codigo(self):
        itens = _ler(_impresso(), "VENDAS")
        self.assertEqual(itens["codigo"].tolist(), ["0001", "0002"])
        self.assertEqual(itens["valor_venda"].tolist(), [15, 25])
        self.assertEqual(itens["valor_custo"].tolist(), [10, 20])
        self.assertEqual(itens["estoque"].tolist(), [4, -1])

    def test_titulos_abreviados_e_compostos(self):
        for nomes, complementos in [
            (["CDPR", "DSMC", "QNTVND", "MNTVD", "CMV"], ["", "", ""]),
            (["Ref.", "Designação do item", "Unidades", "Montante", "Custo"], ["vendidas", "das vendas", "total"]),
            (["Cód.", "Descr. Prod.", "Quant.", "Vl.", "CMV"], ["vend.", "total", "total"]),
        ]:
            with self.subTest(cabecalho=nomes):
                linhas = _impresso()
                linhas[0][:2], linhas[0][3:6] = nomes[:2], nomes[2:]
                linhas[0][6], linhas[0][9], linhas[0][10] = "Margem", "Lucro", "Estoque"
                linhas[1][3:6], linhas[1][9] = complementos, "atual"
                self.assertEqual(_ler(linhas, "VENDAS")["valor_venda"].sum(), 40)

    def test_coluna_sem_titulo_ou_percentual_incoerente_continua_bloqueado(self):
        for coluna, valor in [(2, "99.90"), (7, "49.98"), (8, "R$")]:
            with self.subTest(coluna=coluna):
                linhas = _impresso()
                linhas[2][coluna] = valor
                with self.assertRaises(etl.ETLValidationError):
                    _ler(linhas, "VENDAS")

    def test_valor_sem_titulo_na_quebra_de_pagina_nao_vira_legenda(self):
        linhas = _impresso()
        linhas[3][2] = "120.00"
        with self.assertRaises(etl.ETLValidationError):
            _ler(linhas, "VENDAS")

    def test_serie_e_total_de_produtos_separado_do_total_fiscal(self):
        for serie in ("Sér.", "Series", "Série"):
            with self.subTest(serie=serie):
                linhas = _notas()
                linhas[0][2] = serie
                itens, coluna = _ler(linhas, "COMPRAS")
                self.assertEqual(coluna, "produtos_total")
                self.assertEqual(itens[coluna].tolist(), [19.9, 30.1])
                self.assertEqual(itens["fornecedor"].tolist(), ["Casa Azul", "Tintas Prisma SUM"])

    def test_despesas_devem_conferir_nota_por_nota_mesmo_quando_o_total_bate(self):
        linhas = _notas()
        linhas[2][5], linhas[3][5] = "1.29", "2.71"
        with self.assertRaises(etl.ETLValidationError):
            _ler(linhas, "COMPRAS")

    def test_fechamento_indevido_nao_encobre_documento_ou_divergencia(self):
        for indice, valor in [(0, "2024-02-29"), (1, "0013"), (4, "49.99"), (6, "54.01")]:
            with self.subTest(indice=indice):
                linhas = _notas()
                linhas[-1][indice] = valor
                with self.assertRaises(etl.ETLValidationError):
                    _ler(linhas, "COMPRAS")

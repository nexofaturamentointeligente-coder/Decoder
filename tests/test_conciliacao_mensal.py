"""Controle independente de valor, quantidade e identidade nos pares comerciais."""
import tempfile
import unittest
from pathlib import Path

from motor_etl.etl_processor import ETLValidationError, _calcular_kpis_local
from tests.etl_equivalence_support import write_csv, write_xlsx


class ParMensal(unittest.TestCase):
    TIT = ["Produto", "Quantidade", "Valor total"]
    V = [TIT, ["Tinta A", 10, 1000], ["Tinta B", 5, 500], ["Tinta C", 2, 200]]
    C = [TIT, ["Tinta A", 15, 900], ["Tinta B", 8, 400], ["Tinta C", 5, 300]]

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)

    def calcular(self, vendas=None, compras=None):
        def caminho(lado, dados):
            if isinstance(dados, Path):
                return str(dados)
            return str(write_csv(self.base / (lado + ".csv"), dados))
        return _calcular_kpis_local(caminho("vendas", vendas or self.V), caminho("compras", compras or self.C))


class FechamentoMonetarioTests(ParMensal):
    def test_rodape_csv_usa_os_mesmos_separadores_da_coluna(self):
        for lado, kpi in (("vendas", "faturamento_total"), ("compras", "total_comprado")):
            for a, b, total, esperado in (
                ("5.20", "5.30", "10.500", 10.50),
                ("1,000.00", "9,500.00", "10,500", 10500),
                ("1.000,00", "9.500,00", "10.500", 10500),
                ("5000.20", "5499.80", "10.500", None),
            ):
                with self.subTest(lado=lado, a=a, b=b, total=total):
                    linhas = [self.TIT, ["A", 1, a], ["B", 1, b], ["Total geral", 2, total]]
                    if esperado is None:
                        with self.assertRaisesRegex(ETLValidationError, "linha 4"):
                            self.calcular(**{lado: linhas})
                    else:
                        self.assertEqual(self.calcular(**{lado: linhas}).kpis[kpi], esperado)

    def test_residuo_binario_nao_autoriza_fracao_real_nem_centavo(self):
        for valor in (60097.8600000001, "60097,8600000001", 60097.86, 60097.87, 60097.85,
                      60097.864, 60097.865, 60097.86000001, "inválido", 10**12):
            with self.subTest(valor=valor):
                linhas = [self.TIT, ["A", 1, 60000], ["B", 1, 97.86], ["Total geral", 2, valor]]
                arquivo = write_xlsx(self.base / "controle.xlsx", [("Vendas", linhas)])
                if valor in (60097.8600000001, "60097,8600000001", 60097.86):
                    self.assertEqual(self.calcular(vendas=arquivo).kpis["faturamento_total"], 60097.86)
                else:
                    with self.assertRaisesRegex(ETLValidationError, "VENDAS, linha 4"):
                        self.calcular(vendas=arquivo)

    def test_copia_neutralizada_mantem_linha_fisica_do_fechamento(self):
        from motor_etl.etl_limits import get_limits
        from motor_etl.etl_processor import _ler_bruto
        from motor_etl.security_gatekeeper import _copia_conferida

        linhas = [[], self.TIT, ["Tinta", 1, 10], [], [], ["Total geral", 1, 10.01]]
        original = write_xlsx(self.base / "antes.xlsx", [("Vendas", linhas)])
        copia = self.base / "depois.xlsx"
        lida, motivo = _copia_conferida(_ler_bruto(str(original)), "xlsx", original, copia, get_limits())
        self.assertIsNone(motivo)
        self.assertEqual(lida.attrs["_origem"], (2, 3, 6))
        with self.assertRaisesRegex(ETLValidationError, "VENDAS, linha 6"):
            self.calcular(vendas=copia)


class LiderancaTests(ParMensal):
    def test_lider_comum_e_distinto(self):
        for qa, qb, lider_un in [(10, 5, "Tinta A"), (5, 10, "Tinta B")]:
            with self.subTest(qa=qa):
                k = self.calcular([self.TIT, ["Tinta A", qa, 1000], ["Tinta B", qb, 500]]).kpis
                self.assertEqual(k["produto_mais_vendido_nome"], lider_un)
                self.assertEqual(k["produto_maior_faturamento_nome"], "Tinta A")
                self.assertEqual(k["produto_maior_faturamento_valor"], 1000)
                self.assertEqual(k["curva_abc"]["produtos"][0]["nome"], "Tinta A")

    def test_unico_e_empate_independem_da_ordem(self):
        for dados in [[["A", 1, 10]], [["Z", 9, 10], ["A", 1, 10]], [["A", 1, 10], ["Z", 9, 10]]]:
            with self.subTest(dados=dados):
                k = self.calcular([self.TIT, *dados]).kpis
                self.assertEqual(k["produto_maior_faturamento_nome"], "A")
                self.assertEqual(k["curva_abc"]["produtos"][0]["nome"], "A")


class EstornoTests(ParMensal):
    def test_devolve_uma_vez_com_ou_sem_operacao(self):
        for op, q, v in [(None, -2, -200), ("Devolução de compra", -2, -200),
                         ("Devolução de compra", 2, 200), ("Devolução de compra", -2, 200)]:
            with self.subTest(operacao=op, quantidade=q, valor=v):
                compras = [self.TIT, *self.C[1:3], ["Tinta C", 5, 500], ["Tinta C", q, v]]
                if op:
                    compras = [linha + [marca] for linha, marca in
                               zip(compras, ["Operação", "Compra", "Compra", "Compra", op])]
                r = self.calcular(compras=compras)
                self.assertEqual(r.kpis["total_comprado"], 1600)
                self.assertEqual(r.kpis["saldo_estimado_compras_vendas"], -100)
                resumo = r.telemetria["compras_consolidacao"]
                self.assertEqual(resumo["valor_devolucoes"], 200)
                self.assertEqual(resumo["linhas_devolucao"], 1)
                self.assertEqual(resumo.get("estornos_por_sinal", 0), int(op is None))

    def test_sinal_sem_explicacao_pede_revisao(self):
        for dados in [[*self.C, ["Tinta C", 2, -200]], [*self.C, ["Tinta C", -2, 200]],
                      [["Fornecedor", "Valor NF"], ["Fornecedor A", 900], ["Fornecedor B", -200]],
                      [[*self.TIT, "Operação"], ["Tinta B", 2, 300, "Compra"], ["Tinta C", -2, -200, "Compra"]]]:
            with self.subTest(dados=dados), self.assertRaisesRegex(ETLValidationError, "Sinais"):
                self.calcular(compras=dados)


class LinhaParcialTests(ParMensal):
    def test_nao_publica_item_sem_nome_ou_sem_valor(self):
        for lado in ("compras", "vendas"):
            for nome, valor in (("", 400), ("-", 400), ("Tinta B", ""), ("Tinta B", "invalido"),
                                ("Tinta B", "N/D"), ("Tinta B", "-")):
                linhas = [self.TIT, self.C[1], [], self.TIT, [nome, 8, valor], self.C[3]]
                with self.subTest(lado=lado, nome=nome, valor=valor):
                    with self.assertRaisesRegex(ETLValidationError, lado.upper() + ", linha 5") as erro:
                        self.calcular(**{lado: linhas})
                    self.assertEqual(erro.exception.code, "linha_incompleta")
                    self.assertNotIn("Tinta", str(erro.exception))
                    if not nome:
                        self.assertIn("R$ 400,00", str(erro.exception))

    def test_fornecedor_faltante_e_valor_unitario_invalido(self):
        for dados in [[["Fornecedor", "Valor NF"], ["A", 50], ["", 100], ["B", 90]],
                      [["Produto", "Quantidade", "Custo unitário"], ["A", 2, 25], ["B", 8, "?"], ["C", 2, 45]]]:
            with self.subTest(dados=dados), self.assertRaisesRegex(ETLValidationError, "COMPRAS, linha 3"):
                self.calcular(compras=dados)

    def test_identidade_igual_ao_rotulo_com_valor_e_movimento(self):
        cab = ["Fornecedor", "total_compra"]
        k = self.calcular([self.TIT, ["Produto", 1, 1501], self.TIT],
                          [cab, ["Fornecedor", "801,00"], cab]).kpis
        self.assertEqual(k["faturamento_total"], 1501)
        self.assertEqual(k["total_comprado"], 801)

    def test_branco_titulo_zero_real_e_reimpressao(self):
        compras = [self.TIT, self.C[1], [], ["PINTURAS", "", ""], self.TIT, ["Tinta D", 3, 0], *self.C[2:]]
        self.assertEqual(self.calcular(compras=compras).kpis["total_comprado"], 1600)


class AbasTests(ParMensal):
    def test_nao_omite_parcela_nem_soma_resumo_ao_detalhe(self):
        from openpyxl import load_workbook

        for extra in [[self.TIT, self.C[3]], self.C, [["Produto", "Total"], ["TOTAL", 1600]]]:
            for inverter in [False, True]:
                abas = [("Parte", extra), ("Itens", self.C)]
                if inverter:
                    abas.reverse()
                arquivo = write_xlsx(self.base / "compra.xlsx", abas)
                if inverter:
                    livro = load_workbook(arquivo)
                    livro["Parte"].sheet_state = "hidden"
                    livro.save(arquivo)
                    livro.close()
                with self.subTest(extra=extra, inverter=inverter):
                    with self.assertRaises(ETLValidationError) as erro:
                        self.calcular(compras=arquivo)
                    self.assertEqual(erro.exception.code, "abas_ambiguas")
                    if inverter:
                        self.assertIn("2 oculta", str(erro.exception))

    def test_capa_mais_longa_e_folha_vazia_nao_ocultam_dados(self):
        from motor_etl.etl_processor import _ler_bruto

        arquivo = write_xlsx(self.base / "venda.xlsx",
                             [("Capa", [["Manual"]] * 22), ("Vazia", []), ("Dados", self.V)])
        self.assertEqual(_ler_bruto(str(arquivo)).attrs["aba"], 3)
        self.assertEqual(self.calcular(vendas=arquivo).kpis["faturamento_total"], 1700)

    def test_nao_silencia_segunda_tabela_xls_e_xml(self):
        from tests import xls_support
        from tests.planilha_xml_support import aba, celula, linha, livro

        pasta = xls_support.Pasta()
        xml = []
        for nome in ("Lote A", "Lote B"):
            planilha = pasta.aba(nome)
            for i, dados in enumerate(self.C):
                for j, valor in enumerate(dados):
                    planilha.por(i, j, valor)
            xml.append(aba(*(linha(*map(celula, dados)) for dados in self.C), nome=nome))
        for ext, conteudo in [("xls", pasta.arquivo().dados), ("xml", livro(*xml).encode())]:
            arquivo = self.base / ("itens." + ext)
            arquivo.write_bytes(conteudo)
            with self.subTest(ext=ext), self.assertRaisesRegex(ETLValidationError, "Mais de uma tabela"):
                self.calcular(compras=arquivo)


class SomenteValoresTests(ParMensal):
    def test_valor_real_e_formula_com_ou_sem_cache(self):
        from motor_etl.etl_erros import ETLInputError
        from motor_etl.etl_limits import get_limits
        from motor_etl.security_gatekeeper import triar

        for conteudo, cache in [(900, None), ("=15*60", 900), ("=15*60", 0), ("=15*60", None), ("#DIV/0!", None)]:
            with self.subTest(conteudo=conteudo, cache=cache):
                arquivo = write_xlsx(self.base / "compras.xlsx",
                                     [("Itens", [self.TIT, ["Tinta A", 15, conteudo], *self.C[2:]])],
                                     cached_values=None if cache is None else {"xl/worksheets/sheet1.xml": {"C2": cache}})
                if conteudo == 900:
                    self.assertEqual(self.calcular(compras=arquivo).kpis["total_comprado"], 1600)
                    continue
                antes = arquivo.read_bytes()
                with self.assertRaisesRegex(ETLInputError, "só com valores"):
                    triar(arquivo, ".xlsx", get_limits())
                self.assertEqual(arquivo.read_bytes(), antes)
                self.assertFalse((self.base / "liberado.xlsx").exists())
                with self.assertRaises(ETLValidationError) as erro:
                    self.calcular(compras=arquivo)
                self.assertEqual(erro.exception.code, "somente_valores")

    def test_xls_e_xml_nao_convertem_cache_em_movimento(self):
        from tests import xls_support
        from tests.planilha_xml_support import aba, celula, linha, livro

        pasta = xls_support.Pasta()
        pasta.aba("Dados").bruto(xls_support.formula(0, 0, 17))
        xml = livro(aba(linha(celula(17, formula="=10+10"))))
        for ext, dados in [("xls", pasta.arquivo().dados), ("xml", xml.encode())]:
            arquivo = self.base / ("compras." + ext)
            arquivo.write_bytes(dados)
            with self.subTest(ext=ext), self.assertRaisesRegex(ETLValidationError, "só com valores"):
                self.calcular(compras=arquivo)


class DescontoTests(ParMensal):
    def test_desconto_do_item_unitario_percentual_e_preco_liquido(self):
        for preco, titulo, valores, esperado in [
            ("Preço unitário", "Desconto", [100, 50, 20], 1700),
            ("Preço unitário", "Desconto unitário", [10, 10, 10], 1700),
            ("Preço unitário", "Desconto por unidade", [10, 10, 10], 1700),
            ("Preço unitário", "Desc. (%)", [10, 10, 10], 1683),
            ("Preço unitário", "Desconto", ["10%", "10%", "10%"], 1683),
            ("Preço unitário líquido", "Desconto", [100, 50, 20], 1870),
            ("Preço unitário", "Desconto", ["", 0, 20], 1850),
        ]:
            linhas = [["Produto", "Quantidade", preco, titulo],
                      *[[nome, q, 110, d] for (nome, q, _), d in zip(self.V[1:], valores)]]
            for lado, chave in [("vendas", "faturamento_total"), ("compras", "total_comprado")]:
                with self.subTest(lado=lado, titulo=titulo, valores=valores, preco=preco):
                    self.assertAlmostEqual(self.calcular(**{lado: linhas}).kpis[chave], esperado)

    def test_total_explicito_prevalece_sem_descontar_duas_vezes(self):
        linhas = [[*self.TIT, "Preço unitário", "Desconto"],
                  *[[nome, q, valor, 110, q * 10] for nome, q, valor in self.V[1:]]]
        kpis = self.calcular(linhas, linhas).kpis
        self.assertEqual(kpis["faturamento_total"], 1700)
        self.assertEqual(kpis["total_comprado"], 1700)

    def test_percentual_formatado_no_excel(self):
        from openpyxl import load_workbook

        linhas = [["Produto", "Quantidade", "Preço unitário", "Desconto %"], ["Café", 10, 100, 0.1]]
        arquivo = write_xlsx(self.base / "desconto.xlsx", [("Itens", linhas)])
        livro = load_workbook(arquivo)
        livro.active["D2"].number_format = "0.00%"
        livro.save(arquivo)
        livro.close()
        self.assertEqual(self.calcular(vendas=arquivo).kpis["faturamento_total"], 900)

    def test_acima_do_bruto_sinal_duvidoso_e_descontos_concorrentes_pedem_revisao(self):
        for extras, valores in [(["Desconto"], [301]), (["Desconto"], [-5]), (["Desconto %"], [110]),
                                (["Desconto", "Desconto unitário"], [15, 5]), (["Desconto"], ["inválido"])]:
            linhas = [["Produto", "Quantidade", "Preço unitário", *extras], ["A", 3, 100, *valores]]
            with self.subTest(valores=valores), self.assertRaises(ETLValidationError):
                self.calcular(compras=linhas)


class QuantidadeMensalTests(ParMensal):
    def test_falta_texto_e_sinal_contraditorio_nao_viram_zero(self):
        for lado, item in [("compras", self.C), ("vendas", self.V)]:
            for qtd in ["", "cinco", "lote 5", "2x3", "1/0", "31/02/2026", "-", -5]:
                linhas = [item[0], [item[1][0], qtd, item[1][2]], *item[2:]]
                with self.subTest(lado=lado, qtd=qtd), self.assertRaises(ETLValidationError) as erro:
                    self.calcular(**{lado: linhas})
                self.assertIn(erro.exception.code, {"linha_incompleta", "sinal_compra"})

    def test_saldos_nomeados_fracao_e_zero_explicito(self):
        for qtd, nome, saldo in [(15, "Tinta A", 5), ("15 1/2 kg", "Tinta A", 5.5),
                                ("1,55E+01", "Tinta A", 5.5), (0, "Tinta B", 3)]:
            with self.subTest(qtd=qtd):
                k = self.calcular(compras=[self.TIT, ["Tinta A", qtd, 900], *self.C[2:]]).kpis
                self.assertEqual(k["produto_maior_saldo_parado_nome"], nome)
                self.assertEqual(k["saldo_estimado_parado"], saldo)

    def test_nota_sem_itens_nao_inventa_saldo(self):
        r = self.calcular(compras=[["Fornecedor", "Valor NF"], ["A", 1600]])
        self.assertEqual(r.kpis["total_comprado"], 1600)
        self.assertIsNone(r.kpis["saldo_estimado_parado"])
        self.assertIsNone(r.kpis["produto_maior_saldo_parado_nome"])


class IdentidadeMensalTests(ParMensal):
    def test_colisao_de_nome_separa_codigos_inclusive_zeros(self):
        for titulo in ("Código", "SKU", "Cód. Produto"):
            for codigo in ("002", "1", "0-01"):
                dados = [[titulo, *self.TIT], ["001", "Pó A", 1, 50], [codigo, "Po-A", 2, 60]]
                compras = [[titulo, *self.TIT], ["001", "Pó A", 6, 30], [codigo, "Po-A", 3, 10]]
                with self.subTest(titulo=titulo, codigo=codigo):
                    k = self.calcular(dados, compras).kpis
                    self.assertEqual(k["faturamento_total"], 110)
                    self.assertEqual([i["faturamento"] for i in k["curva_abc"]["produtos"]], [60, 50])
                    self.assertEqual(k["produto_maior_faturamento_nome"], f"Po-A [{codigo}]")
                    self.assertEqual(k["produto_maior_saldo_parado_nome"], "Pó A [001]")
                    self.assertEqual(k["saldo_estimado_parado"], 5)

    def test_agrupa_alias_legitimo_e_preserva_embalagem(self):
        for codigo in (False, True):
            linhas = [["Código", *self.TIT], ["001", "Pó A 1L", 1, 50],
                      ["001", "PO-A 1L", 2, 60], ["002", "Pó A 10L", 5, 80]]
            if not codigo:
                linhas = [r[1:] for r in linhas]
            with self.subTest(codigo=codigo):
                abc = self.calcular(vendas=linhas).kpis["curva_abc"]["produtos"]
                self.assertEqual([(p["faturamento"], p["quantidade"]) for p in abc], [(110, 3), (80, 5)])

    def test_conflitos_de_identidade_exigem_correspondencia(self):
        cab = ["Código", *self.TIT]
        vendas = [cab, ["001", "Pó A", 1, 50], ["002", "Po-A", 2, 60]]
        for v, c in [(vendas, [self.TIT, ["Pó A", 3, 30]]),
                     (vendas, [cab, ["001", "Pó B", 3, 30]]), (vendas, [cab, ["003", "Pó A", 3, 30]])]:
            with self.subTest(compras=c), self.assertRaises(ETLValidationError) as erro:
                self.calcular(v, c)
            self.assertEqual(erro.exception.code, "identidade_produto")


class ConferenciaDeDocumentosTests(ParMensal):
    def test_lacunas_reordenacao_e_reimpressao_preservam_documentos(self):
        import pandas as pd
        from motor_etl.etl_inputs import _trim
        from motor_etl.etl_processor import _compras_do_bruto

        cab = [None, "Recebimento", None, "Nº NF", "Fornecedor", "Item", None, "Valor produtos", None]
        item = [None, "01", None, "123", "Loja", "1", None, "50", None]
        bruto = pd.DataFrame([cab, item, [None] * len(cab), cab, item], index=[1, 3, 4, 7, 10])
        matriz = _trim(bruto)
        self.assertEqual(list(matriz.columns), list(range(5)))
        self.assertEqual(matriz.attrs["_origem"], (2, 4, 8, 11))
        matriz.attrs["_origem"] = (3, 5, 9, 12)
        for ordem in ([0, 1, 2, 3, 4], [1, 3, 2, 4, 0]):
            for campo, valor in ((None, None), (0, "02"), (1, "124"), (3, "2")):
                with self.subTest(ordem=ordem, campo=campo):
                    dados = matriz.copy()
                    if campo is not None:
                        dados.iat[-1, campo] = valor
                    dados = dados.iloc[:, ordem].set_axis([8, 11, 29, 42, 75], axis=1)
                    dados.index = [10, 20, 30, 40]
                    for versao in (dados, _trim(dados)):
                        df, coluna = _compras_do_bruto(versao, "compras", mensal=True)
                        self.assertEqual(df[coluna].sum(), 100)
                        if campo is None:
                            self.assertIn("linhas 5, 12", df.attrs["repeticao"])
                        else:
                            self.assertNotIn("repeticao", df.attrs)

    def test_xlsx_lacunas_codigos_e_ausencia_de_documento(self):
        cab = [None, "Código", None, "Produto", "Quantidade", None, "Valor total", "Cupom", None]
        item = [None, "01", None, "Tinta", 1, None, 25, "C1", None]
        for codigo, documento, repetida in (("01", True, True), ("02", True, False), ("01", False, False)):
            with self.subTest(codigo=codigo, documento=documento):
                linhas = [cab, item, [], [None, codigo, *item[2:]]]
                if not documento:
                    linhas = [linha[:7] for linha in linhas]
                vendas = write_xlsx(self.base / "vendas.xlsx", [("Dados", linhas)])
                resultado = self.calcular(vendas=vendas)
                self.assertEqual(resultado.kpis["faturamento_total"], 50)
                self.assertEqual("revisao_documentos" in resultado.telemetria, repetida)
                if repetida:
                    self.assertIn("linhas 2, 4", resultado.telemetria["revisao_documentos"])

    def test_rodape_de_vendas_divergente_nao_e_ignorado(self):
        for valor in [1800, "1.699,99", 0, "inválido"]:
            with self.subTest(valor=valor), self.assertRaisesRegex(ETLValidationError, "VENDAS, linha 5") as erro:
                self.calcular(vendas=[*self.V, ["Total geral", 17, valor]])
            self.assertEqual(erro.exception.code, "total_vendas")

    def test_conferencia_de_vendas_ignora_parciais_e_respeita_devolucao(self):
        itens = [*self.V, ["SUBTOTAL", 17, 1700], ["Tinta C", -1, -50]]
        for rotulo in ("Total geral", "TOTAL GERAL DAS VENDAS", "TOTAL DO PERÍODO"):
            with self.subTest(rotulo=rotulo):
                r = self.calcular(vendas=[*itens, [rotulo, 16, "1.650,00"]])
                self.assertEqual(r.kpis["faturamento_total"], 1650)
                with self.assertRaisesRegex(ETLValidationError, "VENDAS, linha 7"):
                    self.calcular(vendas=[*itens, [rotulo, 16, "1.700,00"]])

    def test_fechamento_antes_de_devolucao_exige_operacao_explicita(self):
        linhas = [[*self.TIT, "Situação"], ["Tinta A", 10, 1000, "Concluída"],
                  ["Tinta A", 1, 100, "Devolução"], ["Tinta B", 3, 40, "Cancelada"]]
        r = self.calcular(vendas=[*linhas, ["Total geral", 10, 1000]])
        self.assertEqual(r.kpis["faturamento_total"], 900)
        self.assertIn("antes das devoluções", " ".join(r.alertas))
        for rotulo, valor in [("Total geral", 1040), ("Total líquido", 1000), ("Total geral", "1.000,01")]:
            with self.subTest(rotulo=rotulo, valor=valor), self.assertRaises(ETLValidationError):
                self.calcular(vendas=[*linhas, [rotulo, 10, valor]])

    def test_fechamento_liquido_compara_centavos_e_desconsidera_subtotal(self):
        itens = [*self.C, ["SUBTOTAL", 28, 1600], ["Tinta C", -1, -30]]
        valido = [*itens, ["Total geral", 27, "1.570,00"]]
        self.assertEqual(self.calcular(compras=valido).kpis["total_comprado"], 1570)
        for errado in ["1.569,99", 1800, "inconsistente"]:
            with self.subTest(errado=errado), self.assertRaisesRegex(ETLValidationError, "COMPRAS, linha 7") as erro:
                self.calcular(compras=[*itens, ["Total geral", 27, errado]])
            self.assertEqual(erro.exception.code, "total_compras")

    def test_revisao_da_mesma_nota_item_sem_apagar_recebimento(self):
        cab = [*self.TIT, "Nº NF", "Item", "Série", "Fornecedor", "Recebimento"]
        base = ["Tinta A", 10, 1000, "100", "1", "A", "Loja", "01"]
        r = self.calcular(compras=[cab, base, base])
        self.assertEqual(r.kpis["total_comprado"], 2000)
        self.assertIn("linhas 2, 3", r.telemetria["revisao_documentos"])
        for j, valor in [(3, "105"), (4, "2"), (5, "B"), (6, "Loja B"), (7, "02")]:
            outra = base.copy()
            outra[j] = valor
            with self.subTest(j=j):
                r = self.calcular(compras=[cab, base, outra])
                self.assertEqual(r.kpis["total_comprado"], 2000)
                self.assertNotIn("revisao_documentos", r.telemetria)

    def test_revisao_de_cupom_e_venda_repetida_sem_numero(self):
        cab = [*self.TIT, "Cupom", "Item"]
        venda = ["Tinta A", 10, 1000, "100", "1"]
        r = self.calcular(vendas=[cab, venda, venda])
        self.assertIn("VENDAS", r.telemetria["revisao_documentos"])
        r = self.calcular(vendas=[*self.V, self.V[1]])
        self.assertNotIn("revisao_documentos", r.telemetria)


class OrigemTests(ParMensal):
    def test_arquivo_sem_direcao_pede_revisao_e_nao_inverte_sozinho(self):
        for vendas, compras, receita in [(self.V, self.C, 1700), (self.C, self.V, 1600)]:
            r = self.calcular(vendas=vendas, compras=compras)
            self.assertIn("títulos genéricos", " ".join(r.alertas))
            self.assertEqual(r.kpis["faturamento_total"], receita)
        com_titulo = self.calcular(vendas=[["Relatório de Vendas por Produto"], *self.V],
                                  compras=[["Relatório de Compras"], *self.C])
        self.assertNotIn("títulos genéricos", " ".join(com_titulo.alertas))

    def test_empresa_filial_e_documento_conflitantes(self):
        for a, b in [("Empresa: Unidade Alfa", "Empresa: Unidade Beta"), ("Filial: 01", "Filial: 02"),
                     ("CNPJ: 11.222.333/0001-81", "CNPJ da empresa: 04.252.011/0001-10")]:
            with self.subTest(a=a), self.assertRaises(ETLValidationError) as erro:
                self.calcular([[a], *self.V], [[b], *self.C])
            self.assertEqual(erro.exception.code, "empresa_divergente")

    def test_cnpj_confere_sem_expor_identificador_e_sem_inferir_pelo_produto(self):
        from types import SimpleNamespace

        from motor_etl.periodos import conferir_origem

        v = [["Empresa: Marca"], ["CNPJ", "11.222.333/0001-81"], *self.V]
        c = [["Empresa: Nome comercial"], ["CNPJ: 11222333000181"], self.TIT, ["Empresa: Outra", 1, 90]]
        r = self.calcular(v, c)
        dados = r.telemetria["controle_origem"]
        self.assertNotIn("11222333", str(dados))
        cadastro = SimpleNamespace(empresa=SimpleNamespace(cnpj="11222333000181"))
        conferir_origem(cadastro, dados)
        cadastro.empresa.cnpj = "04252011000110"
        with self.assertRaisesRegex(ETLValidationError, "empresa"):
            conferir_origem(cadastro, dados)

    def test_calendario_e_limites_das_operacoes(self):
        for lado in ("compras", "vendas"):
            for dia in ("31/02/2026", "2025-02-29", "31/13/2024", "01/01/2025"):
                dados = [["Período: 01/02/2024 a 29/02/2024"], [*self.TIT, "Data"], ["A", 1, 20, dia]]
                with self.subTest(lado=lado, data=dia), self.assertRaises(ETLValidationError):
                    self.calcular(**{lado: dados})
        dados = [[*self.TIT, "Data da venda"], ["A", 1, 20, "29/02/2024"]]
        origem = self.calcular(vendas=dados).telemetria["controle_origem"]
        self.assertEqual(origem["movimento"], ["2024-02-29", "2024-02-29"])

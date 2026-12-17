"""Gabaritos sintéticos independentes do dicionário de títulos e do total informado no PDV."""
from hashlib import sha256
import itertools
import json
from pathlib import Path
import random
import tempfile
from types import SimpleNamespace
import unittest

import pandas as pd
from sqlalchemy import select

from motor_etl import etl_decoder, etl_processor as etl
from motor_etl.etl_decoder_contrato import assinaturas_normalizadas, versao
from motor_etl.etl_erros import ETLInputError
from motor_etl.etl_runtime import planos_do_calculo, run_calculation
from motor_etl.etl_validacao_comercial import validar
from tests.deploy_support import DeployTestCase
from tests.etl_equivalence_support import write_csv, write_xlsx


VENDAS = [["Produto", "Quantidade vendida", "Valor total"], ["Caneca", 2, 100], ["Pincel", 5, 50]]
COMPRAS = [["Fornecedor", "Total produtos", "Valor NF"], ["Alfa", 100, 120], ["Beta", 50, 69]]


def ordenar(linhas, ordem):
    return [[linha[i] for i in ordem] for linha in linhas]


class PrioridadeTitulosTests(unittest.TestCase):
    def setUp(self):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.base = Path(pasta.name)

    def arquivo(self, tipo, linhas, formato="csv"):
        caminho = self.base / f"{tipo}.{formato}"
        if formato == "xlsx":
            write_xlsx(caminho, [(tipo, linhas)])
        else:
            write_csv(caminho, linhas)
        return str(caminho)

    def plano(self, caminho, tipo):
        bruto = etl._ler_bruto(caminho)
        plano = etl_decoder.plano_para_leitura(bruto, tipo)
        self.assertEqual(len(set(plano["mapa"].values())), len(plano["mapa"]))
        return bruto, plano

    def conferir_kpis(self, vendas, compras):
        resultado = etl._calcular_kpis_local(vendas, compras)
        k = resultado.kpis
        self.assertEqual([k["faturamento_total"], k["total_comprado"], k["saldo_estimado_compras_vendas"]],
                         [150, 150, 0])
        self.assertEqual((k["produto_mais_vendido_nome"], k["produto_mais_vendido_quantidade"]), ("Pincel", 5))
        self.assertEqual((k["produto_maior_faturamento_nome"], k["produto_maior_faturamento_valor"]), ("Caneca", 100))
        self.assertEqual([resultado.telemetria[c] for c in ("linhas_vendas", "linhas_compras")], [2, 2])
        self.assertEqual(resultado.telemetria["coluna_valor_compras"], "produtos_total")

    def test_mercadorias_e_nota_separadas_em_uma_ou_duas_linhas(self):
        vendas = self.arquivo("VENDAS", VENDAS)
        mercadorias = ("Valor dos Produtos", "Total dos Produtos", "Total das mercadorias",
                       "Vr Total Produtos", "Vlr. total das mercadorias")
        for merc, nota, altura, inverter in itertools.product(
                mercadorias, ("Valor NF", "Valor da nota", "Total da NF"), (1, 2), (False, True)):
            with self.subTest(mercadorias=merc, nota=nota, altura=altura, inverter=inverter):
                cab = [["Fornecedor", merc, nota]]
                if altura == 2:
                    a, b = merc.rsplit(" ", 1), nota.rsplit(" ", 1)
                    cab = [["Fornecedor", a[0], b[0]], ["", a[1], b[1]]]
                ordem = [0, 2, 1] if inverter else [0, 1, 2]
                linhas = ordenar(cab + COMPRAS[1:], ordem)
                caminho = self.arquivo("COMPRAS", linhas, "xlsx" if altura == 2 else "csv")
                bruto, plano = self.plano(caminho, "COMPRAS")
                self.assertEqual(plano["altura"], altura)
                self.assertEqual(plano["mapa"], {"fornecedor": 0, "produtos_total": ordem.index(1),
                                                "valor_nf": ordem.index(2)})
                if nota == "Valor da nota":
                    self.assertTrue(plano["adaptado"])
                itens, campo = etl._compras_do_bruto(bruto, "compras", plano=plano, mensal=True)
                self.assertEqual(campo, "produtos_total")
                self.assertEqual(itens[campo].tolist(), [100, 50])
                self.assertEqual([float(v) for v in itens["valor_nf"]], [120, 69])
                self.conferir_kpis(vendas, caminho)

    def test_total_qualificado_de_mercadorias_preserva_a_nota_fiscal(self):
        for titulo, ordem in itertools.product(
                ("Valor líquido dos produtos", "Total das mercadorias líquido", "Vr. Total do produto",
                 "Total do produto", "Total líquido dos produtos", "Valor total dos produtos líquido",
                 "Valor dos prod.", "Total das mercad.", "Valor das mercadorias com desconto"),
                ((0, 1, 2), (0, 2, 1))):
            with self.subTest(titulo=titulo, ordem=ordem):
                linhas = [["Fornecedor", titulo, "Valor NF"], *COMPRAS[1:]]
                compras = self.arquivo("COMPRAS", ordenar(linhas, ordem))
                bruto, plano = self.plano(compras, "COMPRAS")
                itens, campo = etl._compras_do_bruto(bruto, "compras", plano=plano, mensal=True)
                self.assertEqual((campo, itens[campo].tolist()), ("produtos_total", [100, 50]))
                self.assertEqual([float(v) for v in itens["valor_nf"]], [120, 69])

    def test_total_de_mercadorias_ausente_ou_invalido_nao_cede_a_nota(self):
        for valor, ordem in itertools.product(("", "inválido"), ((0, 1, 2), (0, 2, 1))):
            with self.subTest(valor=valor, ordem=ordem):
                linhas = [["Fornecedor", "Valor dos produtos", "Valor NF"], ["Alfa", 100, 120], ["Beta", valor, 69]]
                compras = self.arquivo("COMPRAS", ordenar(linhas, ordem))
                with self.assertRaisesRegex(etl.ETLValidationError, "linha 3"):
                    etl._calcular_kpis_local(self.arquivo("VENDAS", VENDAS), compras)

    def test_compras_liquidas_nao_descontam_duas_vezes(self):
        linhas = [["Fornecedor", "Total bruto dos produtos", "Desconto", "Valor líquido dos produtos", "Valor NF"],
                  ["Alfa", 110, 10, 100, 120], ["Beta", 52, 2, 50, 69]]
        for ordem in ((0, 1, 2, 3, 4), (0, 4, 3, 2, 1)):
            with self.subTest(ordem=ordem):
                compras = self.arquivo("COMPRAS", ordenar(linhas, ordem))
                bruto, plano = self.plano(compras, "COMPRAS")
                self.assertEqual(plano["mapa"]["produtos_total"], ordem.index(3))
                self.assertEqual(plano["mapa"]["valor_nf"], ordem.index(4))
                itens, campo = etl._compras_do_bruto(bruto, "compras", plano=plano, mensal=True)
                self.assertEqual(itens[campo].tolist(), [100, 50])

    def test_nota_sozinha_e_custo_unitario_por_item_continuam_validos(self):
        nf = [["Fornecedor", "Valor da nota"], ["Alfa", 120], ["Beta", 69]]
        por_item = [["Produto", "Qtde comprada", "Valor unitário"], ["Caneca", 4, 25], ["Pincel", 5, 10]]
        for linhas, nome, valores in ((nf, "valor_nf", [120, 69]), (por_item, "valor_total_compra", [100, 50])):
            with self.subTest(campo=nome):
                itens, campo = etl.carregar_compras(self.arquivo("COMPRAS", linhas))
                self.assertEqual(campo, nome)
                self.assertEqual(itens[campo].tolist(), valores)

    def test_venda_estoque_e_receita_independem_da_ordem(self):
        gerador = random.Random(407)
        compras = self.arquivo("COMPRAS", COMPRAS)
        titulos = ["Produto", "Qtde vendida", "Valor total", "Estoque atual", "Quantidade pedida",
                   "Qtd. reservada", "Quantidade comprada", "Estoque mínimo", "Estoque máximo",
                   "Estoque reservado", "Valor total de impostos", "Faturamento anterior",
                   "Valor total de custo", "Comissão", "Lucro", "Valor total (%)"]
        linhas = [titulos, ["Caneca", 2, 100, 8, 30, 31, 32, 10, 35, 6, 30, 240, 45, 9, 46, 67],
                  ["Pincel", 5, 50, 15, 4, 3, 2, 2, 23, 3, 20, 50, 16, 4, 30, 33]]
        for n in range(16):
            ordem = list(range(len(titulos)))
            gerador.shuffle(ordem)
            with self.subTest(ordem=ordem):
                vendas = self.arquivo("VENDAS", ordenar(linhas, ordem), "csv" if n % 2 else "xlsx")
                bruto, plano = self.plano(vendas, "VENDAS")
                self.assertFalse(plano["adaptado"])
                itens = etl._vendas_do_bruto(bruto, "vendas", plano=plano, mensal=True)
                for campo, j in (("produto", 0), ("quantidade", 1), ("valor_venda", 2), ("estoque", 3),
                                 ("valor_custo", 12)):
                    self.assertEqual(plano["mapa"][campo], ordem.index(j))
                    self.assertEqual(itens[campo].tolist(), [linha[j] for linha in linhas[1:]])
                self.conferir_kpis(vendas, compras)

    def test_vendida_explicita_do_lexico_vence_generica_nativa(self):
        titulos = ("Qty sold", "Unidades comercializadas", "QNTVND", "Quant. vendida",
                   "Quantidade vendida do produto")
        compras = self.arquivo("COMPRAS", COMPRAS)
        for titulo, ordem in itertools.product(titulos, ((0, 1, 2, 3), (2, 0, 1, 3))):
            with self.subTest(titulo=titulo, ordem=ordem):
                linhas = [["Produto", "Quantidade", titulo, "Valor total"],
                          ["Caneca", 30, 2, 100], ["Pincel", 4, 5, 50]]
                vendas = self.arquivo("VENDAS", ordenar(linhas, ordem))
                _, plano = self.plano(vendas, "VENDAS")
                self.assertEqual(plano["mapa"]["produto"], ordem.index(0))
                self.assertEqual(plano["mapa"]["quantidade"], ordem.index(2))
                self.conferir_kpis(vendas, compras)

    def test_titulo_monetario_tem_precedencia_sobre_total_isolado(self):
        for ordem in ((0, 1, 2), (0, 2, 1)):
            for titulo in ("Vlr. Total", "Vl Total", "Vr. Total"):
                with self.subTest(titulo=titulo, ordem=ordem):
                    linhas = [["Fornecedor", titulo, "Total"], ["Produtos Alfa", 100, "Produtos"], ["Beta", 50, ""]]
                    arquivo = self.arquivo("COMPRAS", ordenar(linhas, ordem))
                    _, plano = self.plano(arquivo, "COMPRAS")
                    self.assertEqual((plano["altura"], plano["mapa"]["valor_nf"]), (1, ordem.index(1)))
                    compras, coluna = etl.carregar_compras(arquivo)
                    self.assertEqual(compras[coluna].tolist(), [100, 50])

    def test_totais_iguais_no_arquivo_mas_diferentes_por_produto(self):
        for ordem in ((0, 1, 2, 3), (0, 1, 3, 2)):
            linhas = [["Produto", "Quantidade", "Valor total", "Faturamento"],
                      ["Caneca", 2, 100, 50], ["Pincel", 5, 50, 100]]
            with self.subTest(ordem=ordem):
                with self.assertRaises(etl.ETLValidationError) as erro:
                    etl.carregar_vendas(self.arquivo("VENDAS", ordenar(linhas, ordem)))
                for titulo in linhas[0][2:]:
                    self.assertIn(titulo, str(erro.exception))

    def test_validacao_indica_as_colunas_em_disputa_sem_registrar_celulas(self):
        for nomes in (("Valor total", "Faturamento"), ("Faturamento", "Valor total"),
                      ("Valor total", "Valor total")):
            with self.subTest(titulos=nomes):
                matriz = pd.DataFrame([["Produto", "Quantidade", *nomes],
                                       ["Item sintético", 2, 100, 50], ["Segundo item", 5, 50, 100]])
                relatorio, proposta = etl_decoder.identificar(matriz, {"tipo": "VENDAS"})
                recusa = validar(matriz, relatorio, proposta)
                self.assertEqual(recusa["validacao_comercial"], "RECUSADO")
                for posicao, titulo in enumerate(nomes, 3):
                    self.assertIn(f"{posicao} ('{titulo}')", recusa["mensagem"])
                    self.assertNotIn(titulo, recusa["motivo"])
                self.assertNotIn("Item sintético", recusa["mensagem"])
                self.assertNotIn("Segundo item", recusa["mensagem"])
        matriz = pd.DataFrame([["Produto", "Quantidade", "Valor total", "Faturamento"],
                               ["Caneca", 2, 100, 100], ["Pincel", 5, 50, 50]])
        relatorio, proposta = etl_decoder.identificar(matriz, {"tipo": "VENDAS"})
        self.assertEqual(validar(matriz, relatorio, proposta)["validacao_comercial"], "APROVADO")

    def test_quantidade_generica_nao_descaracteriza_relatorio_de_compras(self):
        linhas = [["Produto", "Qtde Compra", "Qtde", "Custo", "Valor Total"], ["Caneca", 10, 5, 80, 90]]
        for ordem in ((0, 1, 2, 3, 4), (0, 2, 1, 3, 4)):
            with self.subTest(ordem=ordem), self.assertRaises(etl.ETLRelatorioDeCompras):
                etl.carregar_vendas(self.arquivo("VENDAS", ordenar(linhas, ordem)))

    def test_percentual_aplicado_ao_custo_nao_e_coluna_de_frete(self):
        for ordem in ((0, 1, 2, 3, 4), (0, 1, 4, 3, 2)):
            with self.subTest(ordem=ordem):
                linhas = [["Produto", "Qtd", "Custo + 4% frete", "Valor total", "Valor total do frete 2025"],
                          ["Caneca", 2, 52, 100, 2], ["Pincel", 5, 26, 50, 1]]
                arquivo = self.arquivo("VENDAS", ordenar(linhas, ordem))
                bruto, plano = self.plano(arquivo, "VENDAS")
                self.assertEqual(plano["mapa"]["valor_custo"], ordem.index(2))
                self.assertEqual(plano["mapa"]["valor_venda"], ordem.index(3))
                itens = etl._vendas_do_bruto(bruto, "vendas", plano=plano, mensal=True)
                self.assertEqual(itens["valor_custo"].tolist(), [52, 26])
                self.assertEqual(itens["valor_venda"].tolist(), [100, 50])

    def test_total_de_ajuste_isolado_nao_serve_como_total_da_operacao(self):
        for titulo in ("Valor total dos fretes", "Valor total de impostos", "Faturamento anterior",
                       "Valor total de impostos 2025", "Valor total de comissão", "Valor total de 4 fretes"):
            with self.subTest(titulo=titulo, tipo="VENDAS"), self.assertRaises(etl.ETLValidationError):
                etl.carregar_vendas(self.arquivo("VENDAS", [["Produto", "Qtd", titulo], ["Caneca", 2, 90]]))
            with self.subTest(titulo=titulo, tipo="COMPRAS"), self.assertRaises(etl.ETLValidationError):
                etl.carregar_compras(self.arquivo("COMPRAS", [["Fornecedor", titulo], ["Alfa", 90]]))

    def test_duas_quantidades_parciais_se_resolvem_na_segunda_linha(self):
        for ordem in ((0, 1, 2, 3), (0, 2, 1, 3)):
            linhas = [["Produto", "Qtd", "Qtd", "Valor total"], ["", "pedida", "vendida", "R$"],
                      ["Caneca", 30, 2, 100], ["Pincel", 4, 5, 50]]
            v = self.arquivo("VENDAS", ordenar(linhas, ordem))
            _, plano = self.plano(v, "VENDAS")
            self.assertEqual((plano["altura"], plano["mapa"]["quantidade"]), (2, ordem.index(2)))
            self.conferir_kpis(v, self.arquivo("COMPRAS", COMPRAS))

    def test_qualificadores_de_periodo_e_estoque_na_segunda_linha(self):
        linhas = [["Produto", "Qtd", "Faturamento", "Faturamento", "Estoque", "Estoque"],
                  ["", "vendida", "anterior", "atual", "reservado", "atual"],
                  ["Caneca", 2, 240, 100, 10, 8], ["Pincel", 5, 50, 50, 2, 15]]
        for ordem in ((0, 1, 2, 3, 4, 5), (0, 1, 3, 2, 5, 4)):
            with self.subTest(ordem=ordem):
                v = self.arquivo("VENDAS", ordenar(linhas, ordem))
                bruto, plano = self.plano(v, "VENDAS")
                self.assertEqual(plano["altura"], 2)
                self.assertEqual(plano["mapa"]["valor_venda"], ordem.index(3))
                self.assertEqual(plano["mapa"]["estoque"], ordem.index(5))
                itens = etl._vendas_do_bruto(bruto, "vendas", plano=plano, mensal=True)
                self.assertEqual(itens["estoque"].tolist(), [8, 15])
                self.conferir_kpis(v, self.arquivo("COMPRAS", COMPRAS))

    def test_unidades_e_auxiliares_com_reimpressao_preservam_as_operacoes(self):
        compras = self.arquivo("COMPRAS", COMPRAS)
        for titulo, repetir in itertools.product(("Lucro", "Comissão", "Frete", "Imposto", "Despesas", "Estoque"),
                                                 (False, True)):
            with self.subTest(titulo=titulo, repetir=repetir):
                parte = ["", "un", "R$", "un"] if titulo == "Estoque" else ["", "vendida", "R$", "R$"]
                cab = [["Produto", "Qtd.", "Valor total", titulo], parte]
                linhas = [*cab, ["Caneca", 2, 100, 8], *(cab if repetir else []), ["Pincel", 5, 50, 15]]
                v = self.arquivo("VENDAS", linhas, "xlsx" if repetir else "csv")
                bruto, plano = self.plano(v, "VENDAS")
                self.assertEqual(plano["altura"], 2)
                self.assertEqual(etl._posicoes_cabecalho_repetido(bruto, 0, 2), {3, 4} if repetir else set())
                self.conferir_kpis(v, compras)

    def test_segunda_linha_sem_prova_independente_nao_some(self):
        for titulo, valor in (("Comissão", 9), ("Frete", "07/04/2025"), ("Impostos", "US$"),
                              ("Despesas", "kg"), ("Campo desconhecido", "R$"), ("Comissão", "Pago")):
            with self.subTest(titulo=titulo, valor=valor):
                v = self.arquivo("VENDAS", [["Produto", "Qtd", "Valor total", titulo],
                                          ["", "vendida", "R$", valor], ["Pincel", 5, 50, 2]])
                with self.assertRaisesRegex(etl.ETLValidationError, "linha 2") as erro:
                    etl._calcular_kpis_local(v, self.arquivo("COMPRAS", COMPRAS))
                self.assertEqual(erro.exception.code, "linha_incompleta")

    def test_disputas_sem_desempate_identificam_os_titulos(self):
        for tipo, cab, linha, conflito in (
                ("VENDAS", ["Produto", "Qtd vendida", "Qty sold", "Valor total"],
                 ["Item", 2, 3, 50], ("Qtd vendida", "Qty sold")),
                ("VENDAS", ["Produto", "Qtd vendida", "Valor total", "Sales amount"],
                 ["Item", 2, 30, 50], ("Valor total", "Sales amount")),
                ("VENDAS", ["Produto", "Qtd vendida", "Quantidade vendida", "Valor total"],
                 ["Item", 2, 3, 50], ("Qtd vendida", "Quantidade vendida")),
                ("VENDAS", ["Produto", "Quantidade", "Valor total", "Estoque atual", "Saldo atual"],
                 ["Item", 2, 50, 10, 20], ("Estoque atual", "Saldo atual")),
                ("COMPRAS", ["Fornecedor", "Valor dos produtos", "Total das mercadorias", "Valor NF"],
                 ["Loja", 90, 120, 130], ("Valor dos produtos", "Total das mercadorias"))):
            with self.subTest(cab=cab):
                p = self.arquivo(tipo, [cab, linha])
                with self.assertRaises(etl.ETLValidationError) as erro:
                    (etl.carregar_vendas if tipo == "VENDAS" else etl.carregar_compras)(p)
                for titulo in conflito:
                    self.assertIn(titulo, str(erro.exception))

    def test_plano_antigo_ou_incoerente_nao_restaura_a_coluna_pedida(self):
        linhas = [["Produto", "Quantidade pedida", "Quantidade vendida", "Valor total"],
                  ["Caneca", 30, 2, 100], ["Pincel", 4, 5, 50]]
        bruto = etl._ler_bruto(self.arquivo("VENDAS", linhas))
        assinatura = assinaturas_normalizadas([etl._norm_chave(t) for t in linhas[0]])[0]
        for edicao in ("decoder 1.1 / 2026.12.07-6/2026.12.05-4", versao()):
            plano = dict(tipo="VENDAS", versao=edicao, linha=0, altura=1, assinatura=assinatura,
                         mapa={"produto": 0, "quantidade": 1, "valor_venda": 3}, situacao=[], opcionais={}, adaptado=False)
            with self.subTest(edicao=edicao), self.assertRaises(etl.ETLValidationError):
                etl._vendas_do_bruto(bruto, "vendas", plano=plano, mensal=True)
            plano["mapa"]["quantidade"] = 2
            self.assertEqual(etl._vendas_do_bruto(bruto, "vendas", plano=plano, mensal=True)["quantidade"].tolist(),
                             [2, 5])

    def test_worker_revalida_plano_anterior_sem_trocar_a_coluna_do_upload(self):
        vendas = self.arquivo("VENDAS", VENDAS)
        linhas = [["Fornecedor", "Valor dos Produtos", "Valor NF"], *COMPRAS[1:]]
        compras = self.arquivo("COMPRAS", linhas)
        _, plano = self.plano(compras, "COMPRAS")
        plano["versao"] = "decoder 1.1 / 2026.12.07-6/2026.12.05-4"
        vinculo = {"COMPRAS": {"plano": plano, "sha256": sha256(Path(compras).read_bytes()).hexdigest()}}
        with planos_do_calculo(vinculo):
            self.assertEqual(run_calculation(vendas, compras).kpis["total_comprado"], 150)
        plano["mapa"] = {"fornecedor": 0, "produto": 1, "valor_nf": 2}
        with planos_do_calculo(vinculo), self.assertRaises(ETLInputError) as erro:
            run_calculation(vendas, compras)
        self.assertEqual(erro.exception.code, "plano_incompativel")
        self.assertNotIn("produtos_total", plano["mapa"])


class MemoriaPrioridadeTests(DeployTestCase):
    def test_layout_de_compras_reordenado_isolado_e_revalidado(self):
        from models import CompiladorLayout, CompiladorUso
        from nexo_compiler import memoria

        primeira, outra = self.fixtures()
        linhas = [["Fornecedor", "Valor dos Produtos", "Valor da nota"], *COMPRAS[1:]]

        def proposta(analise, ordem):
            matriz = pd.DataFrame(ordenar(linhas, ordem))
            envelope = memoria.preparar(analise.id_empresa, "COMPRAS", id_analise=analise.id_analise)
            relatorio, contexto = etl_decoder.identificar(matriz, envelope["pedido"])
            relatorio = validar(matriz, relatorio, contexto)
            self.assertEqual(relatorio["decisao"], "APROVADO", relatorio)
            plano = relatorio["plano"]
            self.assertEqual(plano["mapa"], {"fornecedor": ordem.index(0), "produtos_total": ordem.index(1),
                                            "valor_nf": ordem.index(2)})
            produtos, campo = etl._compras_do_bruto(matriz, "compras", plano=plano, mensal=True)
            self.assertEqual((campo, produtos[campo].tolist()), ("produtos_total", [100, 50]))
            sha = sha256(matriz.to_csv(index=False, header=False).encode()).hexdigest()
            envelope.update(relatorio=relatorio, sha256_original=sha)
            return envelope

        def gravar(envelope):
            sha = envelope["sha256_original"]
            aid = primeira.id_analise
            memoria.registrar(envelope, id_analise=aid, sha256_template=sha, tipo="COMPRAS")
            nome = memoria.nome_do_upload(aid, "COMPRAS", sha, "csv", envelope)
            self.db.session.commit()
            return SimpleNamespace(id_analise=aid, tipo_relatorio="COMPRAS", hash_arquivo=sha,
                                   extensao_arquivo="csv", caminho_arquivo="db:" + nome)

        origem = proposta(primeira, (0, 1, 2))
        self.assertEqual(origem["relatorio"]["origem"], "INVESTIGACAO")
        upload = gravar(origem)
        uso = self.db.session.scalar(select(CompiladorUso))
        historico = uso.mapeamento
        layout = self.db.session.scalar(select(CompiladorLayout))
        for ordem in ((0, 1, 2), (2, 0, 1)):
            reuso = proposta(primeira, ordem)["relatorio"]
            self.assertEqual((reuso["origem"], reuso["id_layout"]), ("MEMORIA", layout.id_layout))
        self.assertEqual(proposta(outra, (0, 2, 1))["relatorio"]["origem"], "INVESTIGACAO")

        # Um layout de edição anterior não pode fornecer a decisão de um novo envio.
        layout.versao_compilador = "decoder 1.1 / 2026.12.07-6/2026.12.05-4"
        self.db.session.commit()
        self.assertEqual(proposta(primeira, (0, 1, 2))["relatorio"]["origem"], "INVESTIGACAO")
        layout.versao_compilador = versao()
        troca = json.loads(layout.mapeamento)
        troca["valor dos produtos"], troca["valor da nota"] = "valor_nf", "produtos_total"
        layout.mapeamento = json.dumps(troca)
        self.db.session.commit()
        nova = proposta(primeira, (0, 2, 1))
        self.assertEqual(nova["relatorio"]["invalidar"][0]["id"], layout.id_layout)
        gravar(nova)
        self.assertEqual(layout.estado, "INVALIDADO")
        self.assertEqual(uso.mapeamento, historico)
        self.assertEqual(memoria.planos_dos_uploads(primeira, [upload])["COMPRAS"]["plano"],
                         origem["relatorio"]["plano"])

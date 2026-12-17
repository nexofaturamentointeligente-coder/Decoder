"""Contraprovas sintéticas do decoder no motor periódico, sem template nem banco."""

import csv
from pathlib import Path
import tempfile
import unittest

from pandas.testing import assert_frame_equal

from motor_etl import etl_decoder
from motor_etl import etl_processor as etl
from motor_etl.etl_inputs import read_raw
from motor_etl.etl_limits import ETLLimits, using_limits
from motor_etl.etl_validacao_comercial import validar as validar_comercialmente
from nexo_compiler import motor
from tests.deploy_support import AUDIT_TMP
from tests.etl_equivalence_support import write_xlsx


PERIODO = ("Período: 01/09/2026 a 30/09/2026",)
V_NATIVO = ("Código", "Produto", "Quantidade", "Valor total", "Estoque", "Situação")
V_NOVO = ("CDPR", "Designação do item", "Unidades comercializadas", "Montante das vendas", "Estoque", "Situação")
VENDAS = [
    ("001", "Chá preto 1kg", 4, "40,00", 7, "Normal"),
    ("002", "Caneca fosca", 1, "15,00", 3, "Devolução"),
    ("001", "Chá preto 1kg", 1, "10,00", 7, "Cancelada"),
    ("003", "Concha média", 3, "18,00", -2, "Normal"),
]
C_NATIVO = ("Fornecedor", "Produto", "Qtde comprada", "Total mercadorias", "Valor NF", "Situação")
C_NOVO = ("Supplier", "Item description", "Unidades adquiridas", "Total mercadorias", "Valor NF", "Situação")
COMPRAS = [
    ("Distribuidor A", "Chá preto 1kg", 7, "140,00", "151,00", "Compra"),
    ("Distribuidor B", "Caneca fosca", 2, "20,00", "23,00", "Devolução de compra"),
    ("Distribuidor C", "Concha média", 1, "15,00", "16,00", "Bonificação"),
    ("Distribuidor B", "Caneca fosca", 10, "90,00", "98,00", "Cancelada"),
    ("Distribuidor C", "Concha média", 3, "24,00", "25,00", "Compra"),
]


class DecoderEquivalenciaTests(unittest.TestCase):
    def setUp(self):
        AUDIT_TMP.mkdir(exist_ok=True)
        pasta = tempfile.TemporaryDirectory(prefix="teste-decoder-", dir=AUDIT_TMP)
        self.addCleanup(pasta.cleanup)
        self.pasta = Path(pasta.name)
        self.limites = ETLLimits()
        limites = using_limits(self.limites)
        limites.__enter__()
        self.addCleanup(limites.__exit__, None, None, None)

    def arquivo(self, nome, linhas):
        caminho = self.pasta / nome
        if caminho.suffix == ".xlsx":
            write_xlsx(caminho, [("Dados", linhas)])
        else:
            with caminho.open("w", encoding="utf-8", newline="") as saida:
                csv.writer(saida, delimiter=";").writerows(linhas)
        return str(caminho)

    def ler(self, caminho, tipo, biblioteca=None):
        bruto = read_raw(caminho, self.limites)
        rel, proposta = etl_decoder.identificar(bruto, {"tipo": tipo, "memoria": [], "biblioteca": biblioteca or {}})
        return bruto, validar_comercialmente(bruto, rel, proposta)

    def aprovado(self, caminho, tipo, decisao="APROVADO"):
        bruto, rel = self.ler(caminho, tipo)
        self.assertEqual(rel["decisao"], decisao, rel)
        return bruto, rel["plano"]

    def nativo(self, caminho, tipo):
        bruto, plano = self.aprovado(caminho, tipo, "NATIVO")
        if tipo == "VENDAS":
            aliases, valida = etl.ALIAS_VENDAS, etl._validar_vendas
            leitor = etl._vendas_do_bruto
            esperado = leitor(bruto, caminho)
            obtido = leitor(bruto, caminho, plano=plano)
        else:
            aliases, valida = etl.ALIAS_COMPRAS, etl._validar_compras
            leitor = etl._compras_do_bruto
            esperado, coluna_esperada = leitor(bruto, caminho)
            obtido, coluna_obtida = leitor(bruto, caminho, plano=plano)
            self.assertEqual(coluna_obtida, coluna_esperada)
        self.assertFalse(plano["adaptado"])
        self.assertEqual((plano["linha"], plano["mapa"], plano["altura"]),
                         etl._detectar_cabecalho(bruto, aliases, valida))
        assert_frame_equal(obtido, esperado, check_exact=True)
        self.assertEqual(obtido.attrs, esperado.attrs)
        return bruto, plano

    def test_equivalencia_csv_xlsx_inclui_abc_alertas_telemetria_e_periodo(self):
        for extensao in ("csv", "xlsx"):
            with self.subTest(extensao=extensao):
                v0 = self.arquivo("v0." + extensao, [PERIODO, V_NATIVO, *VENDAS])
                c0 = self.arquivo("c0." + extensao, [C_NATIVO, *COMPRAS])
                v1 = self.arquivo("v1." + extensao, [PERIODO, V_NOVO, *VENDAS])
                c1 = self.arquivo("c1." + extensao, [C_NOVO, *COMPRAS])
                referencia = etl._calcular_kpis_local(v0, c0)
                self.assertEqual(referencia.kpis["faturamento_total"], 43)
                self.assertEqual(referencia.kpis["total_comprado"], 144)
                self.assertEqual(referencia.kpis["periodo_base_inicio"].isoformat(), "2026-09-01")
                self.assertEqual(referencia.kpis["produto_mais_vendido_nome"], "Chá preto 1kg")
                _, pv = self.aprovado(v1, "VENDAS")
                _, pc = self.aprovado(c1, "COMPRAS")
                self.assertEqual(etl._calcular_kpis_local(v1, c1, planos={"VENDAS": pv, "COMPRAS": pc}), referencia)
                _, pv0 = self.aprovado(v0, "VENDAS", "NATIVO")
                _, pc0 = self.aprovado(c0, "COMPRAS", "NATIVO")
                self.assertEqual(etl._calcular_kpis_local(v0, c0, planos={"VENDAS": pv0, "COMPRAS": pc0}), referencia)

    def test_abreviacoes_reordenadas_e_segmentacao(self):
        dados = [(c, p, q, v) for c, p, q, v, _, _ in VENDAS]
        for titulos in (
            ("CDPR", "DSMC", "QNTVND", "MNTVD"),
            ("ProductCode", "Item description", "Qty sold", "Sales amount"),
        ):
            for ordem in ((0, 1, 2, 3), (3, 1, 0, 2)):
                with self.subTest(titulos=titulos, ordem=ordem):
                    linhas = [tuple(linha[i] for i in ordem) for linha in [titulos, *dados]]
                    caminho = self.arquivo("reordenado.csv", linhas)
                    bruto, plano = self.aprovado(caminho, "VENDAS")
                    df = etl._vendas_do_bruto(bruto, "reordenado", plano=plano)
                    self.assertEqual(list(df["codigo"]), [r[0] for r in dados])
                    self.assertEqual(list(df["produto"]), [r[1] for r in dados])
                    self.assertEqual(list(df["quantidade"]), [4, 1, 1, 3])
                    self.assertEqual(list(df["valor_venda"]), [40, 15, 10, 18])

    def test_leituras_fortes_distinguem_referencia_de_designacao_em_compras(self):
        cab = ("Referência da mercadoria", "Designação do item", "Unidades adquiridas", "Montante da aquisição")
        dados = [("001", "Café", 2, 60), ("002", "Chá", 4, 140)]
        bruto, plano = self.aprovado(self.arquivo("referencia.csv", [cab, *dados]), "COMPRAS")
        self.assertEqual(plano["mapa"], {"codigo": 0, "produto": 1, "qtde_comprada": 2, "valor_nf": 3})
        df, coluna = etl._compras_do_bruto(bruto, "compras", plano=plano)
        self.assertEqual(list(df["produto"]), ["Café", "Chá"])
        self.assertEqual(list(df[coluna]), [60, 140])

    def test_titulos_de_vendas_em_espanhol(self):
        cab = ("Código del artículo", "Descripción del producto", "Unidades comercializadas", "Importe de las ventas")
        dados = [("001", "Café", 2, 60), ("002", "Chá", 4, 140)]
        caminho = self.arquivo("es.csv", [cab, *dados])
        bruto, plano = self.aprovado(caminho, "VENDAS")
        df = etl._vendas_do_bruto(bruto, "vendas", plano=plano)
        self.assertEqual(list(df["codigo"]), ["001", "002"])
        self.assertEqual(list(df["quantidade"]), [2, 4])
        self.assertEqual(list(df["valor_venda"]), [60, 140])

    def test_ortografia_da_quantidade_pede_corroboração_por_item(self):
        cab = ("Identificador do artigo", "Designação do item", "Quantidae", "Montante das vendas")
        dados = [(c, p, q, v) for c, p, q, v, _, _ in VENDAS]
        dados.append(("004", "Tampa de vidro", 2, "14,00"))
        precos = [10, 15, 10, 6, 7]
        for ordem in ((0, 1, 2, 3), (3, 1, 0, 2)):
            with self.subTest(ordem=ordem):
                linhas = [tuple(linha[i] for i in ordem) for linha in [cab, *dados]]
                fraco = self.arquivo("grafia.csv", linhas)
                _, rel = self.ler(fraco, "VENDAS")
                self.assertEqual(rel["decisao"], "RECUSADO", rel)
                # O unitário explicitamente identificado permite verificar a quantidade em cada item.
                com_preco = [(*linha, preco) for linha, preco in zip(linhas, ["Preço unitário", *precos])]
                caminho = self.arquivo("grafia-check.csv", com_preco)
                bruto, plano = self.aprovado(caminho, "VENDAS")
                df = etl._vendas_do_bruto(bruto, "grafia", plano=plano)
                self.assertEqual(list(df["produto"]), [r[1] for r in dados])
                self.assertEqual(list(df["quantidade"]), [4, 1, 1, 3, 2])
                self.assertEqual(list(df["valor_venda"]), [40, 15, 10, 18, 14])

    def test_cabecalho_em_duas_linhas_e_reimpresso_entre_itens(self):
        cab = [("Product", "Item", "Unidades", "Montante"), ("Code", "description", "comercializadas", "das vendas")]
        dados = [(c, p, q, v) for c, p, q, v, _, _ in VENDAS]
        caminho = self.arquivo("paginado.csv", [PERIODO, *cab, *dados[:2], *cab, *dados[2:]])
        bruto, plano = self.aprovado(caminho, "VENDAS")
        df = etl._vendas_do_bruto(bruto, "paginado", plano=plano)
        self.assertEqual(list(df["produto"]), [r[1] for r in dados])
        self.assertEqual(list(df["valor_venda"]), [40, 15, 10, 18])

    def test_cabecalho_nativo_com_estoque_em_ingles_mantem_o_mapa_do_etl(self):
        cab = ("Produto", "Quantidade", "Valor total", "Qty on hand")
        dados = [(p, q, v, e) for _, p, q, v, e, _ in VENDAS]
        caminho = self.arquivo("parcial.csv", [cab, *dados])
        _, plano = self.nativo(caminho, "VENDAS")
        self.assertNotIn("estoque", plano["mapa"])

    def test_assinatura_aprendida_nao_valida_mapa_com_quantidade_e_valor_trocados(self):
        cab = ("Product Code", "Item description", "Qty sold", "Sales amount")
        linhas = [("P01", "Panela", 2, "12,00"), ("P02", "Chaleira", 3, "42,00")]
        caminho = self.arquivo("memoria.csv", [cab, *linhas])
        bruto, primeiro = self.ler(caminho, "VENDAS")
        self.assertEqual(primeiro["decisao"], "APROVADO", primeiro)
        trocas = {"quantidade": "valor_venda", "valor_venda": "quantidade"}
        corrompido = {chave: trocas.get(campo, campo) for chave, campo in primeiro["mapeamento"].items()}
        registro = {"id": 19, "versao": 1, "assinatura": primeiro["assinatura"],
                    "assinatura_conjunto": primeiro["assinatura_conjunto"], "mapeamento": corrompido}
        segundo = etl_decoder.decodificar(bruto, {"tipo": "VENDAS", "memoria": [registro], "biblioteca": {}})
        self.assertEqual(segundo["decisao"], "APROVADO", segundo)
        self.assertEqual(segundo["origem"], "INVESTIGACAO")
        self.assertEqual([item["id"] for item in segundo["invalidar"]], [19])
        df = etl._vendas_do_bruto(bruto, "memoria", plano=segundo["plano"])
        self.assertEqual(list(df["quantidade"]), [2, 3])
        self.assertEqual(list(df["valor_venda"]), [12, 42])

    def test_assinatura_da_origem_correta_prioriza_antes_de_leiaute_sem_origem(self):
        cab = ("Product Code", "Item description", "Qty sold", "Sales amount")
        linhas = [cab, ("P01", "Panela", 2, 12), ("P02", "Chaleira", 3, 42)]
        caminho = self.arquivo("origem.csv", [("Sistema A",), *linhas])
        bruto, primeiro = self.ler(caminho, "VENDAS")
        self.assertEqual(primeiro["decisao"], "APROVADO", primeiro)
        base = {campo: primeiro[campo] for campo in ("assinatura", "assinatura_conjunto", "mapeamento")}
        pdv_a = primeiro["identificacao_pdv"]
        _, outro = self.ler(self.arquivo("outra.csv", [("Sistema B",), *linhas]), "VENDAS")
        mem = [{**base, "id": 11}, {**base, "id": 12, "identificacao_pdv": pdv_a},
               {**base, "id": 13, "identificacao_pdv": outro["identificacao_pdv"]}]
        releitura = etl_decoder.decodificar(bruto, {"tipo": "VENDAS", "memoria": mem})
        self.assertEqual(releitura["origem"], "MEMORIA")
        self.assertEqual(releitura["id_layout"], 12)
        self.assertEqual(releitura["invalidar"], [])
        sem_origem, _ = self.ler(self.arquivo("sem-origem.csv", linhas), "VENDAS")
        releitura = etl_decoder.decodificar(sem_origem, {"tipo": "VENDAS", "memoria": mem[1:]})
        self.assertEqual(releitura["origem"], "INVESTIGACAO")
        self.assertEqual(releitura["invalidar"], [])

    def test_valor_generico_nao_ganha_significado_por_igualdade_ou_biblioteca(self):
        for titulo in ("VLPR", "XZKP", "Preço ou total"):
            cab = ("Designação do item", "Unidades comercializadas", titulo, titulo)
            caminho = self.arquivo("ambiguo.csv", [cab, ("Vaso azul", 1, 10, 10), ("Jarra", 1, 20, 20)])
            with self.subTest(titulo=titulo):
                for biblioteca in ({}, {titulo.lower(): "valor_venda"}):
                    _, rel = self.ler(caminho, "VENDAS", biblioteca)
                    self.assertEqual(rel["decisao"], "RECUSADO", rel)

    def test_total_embaralhado_que_fecha_no_agregado_e_recusado(self):
        cab = ("Product Code", "Item description", "Qty sold", "Unit Price", "Sales amount")
        # A soma por produto é trocada. Os dois totais agregados continuam sendo 54.
        linhas = [("P01", "Panela", 2, "6,00", "42,00"), ("P02", "Chaleira", 3, "14,00", "12,00")]
        caminho = self.arquivo("trocado.csv", [cab, *linhas])
        _, rel = self.ler(caminho, "VENDAS")
        self.assertEqual(rel["decisao"], "RECUSADO", rel)

    def test_desconto_explicito_e_total_liquido(self):
        cab = ("Product Code", "Item description", "Qty sold", "Unit Price", "Sales amount", "Desconto")
        linhas = [("P01", "Panela", 2, "6,00", "10,00", "2,00"), ("P02", "Chaleira", 3, "14,00", "40,00", "2,00")]
        caminho = self.arquivo("desconto.csv", [cab, *linhas])
        bruto, plano = self.aprovado(caminho, "VENDAS")
        df = etl._vendas_do_bruto(bruto, "vendas", plano=plano)
        self.assertEqual(list(df["valor_venda"]), [10, 40])

    def test_total_zerado_exige_explicacao_quando_venda_tem_preco_e_quantidade(self):
        cab = ("Product Code", "Item description", "Qty sold", "Unit Price", "Sales amount", "Situação")
        linhas = [("P01", "Panela", 2, 6, 0, "Normal"), ("P02", "Chaleira", 3, 14, 42, "Normal")]
        _, rel = self.ler(self.arquivo("zerado.csv", [cab, *linhas]), "VENDAS")
        self.assertEqual(rel["decisao"], "RECUSADO", rel)
        self.assertIn("não fecha", rel["mensagem"])
        linhas[0] = (*linhas[0][:-1], "Cancelada")
        bruto, plano = self.aprovado(self.arquivo("zero_cancelado.csv", [cab, *linhas]), "VENDAS")
        df = etl._vendas_do_bruto(bruto, "zero cancelado", plano=plano)
        self.assertEqual(list(df["valor_venda"]), [42])

    def test_coluna_desconhecida_ao_lado_do_cabecalho_nativo_fica_fora_do_mapa(self):
        cab = ("Produto", "Quantidade", "Faturamento", "XZQ")
        linhas = [("Mesa", 2, 22, 40), ("Cadeira", 3, 33, 45)]
        caminho = self.arquivo("coluna.csv", [cab, *linhas])
        bruto, plano = self.aprovado(caminho, "VENDAS", "NATIVO")
        self.assertEqual(plano["mapa"], {"produto": 0, "quantidade": 1, "valor_venda": 2})
        self.assertEqual(list(etl._vendas_do_bruto(bruto, "vendas", plano=plano)["valor_venda"]), [22, 33])

    def test_disputa_no_cabecalho_adaptado_deixa_o_campo_para_validacao_do_etl(self):
        cab = ("CDPR", "DSMC", "QNTVND", "MNTVD", "MNTVD")
        caminho = self.arquivo("disputa.csv", [cab, ("001", "Mesa", 2, 22, 44), ("002", "Cadeira", 3, 33, 66)])
        bruto = read_raw(caminho, self.limites)
        semantica, proposta = etl_decoder.identificar(bruto, {"tipo": "VENDAS"})
        self.assertEqual(semantica["plano"]["mapa"], {"codigo": 0, "produto": 1, "quantidade": 2})
        relatorio = validar_comercialmente(bruto, semantica, proposta)
        self.assertEqual(relatorio["validacao_comercial"], "RECUSADO", relatorio)

    def test_cabecalho_nativo_e_recusado_quando_o_titulo_e_de_compras(self):
        cab = ("Produto", "Quantidade", "Valor total")
        linhas = [("Mesa", 2, 22), ("Cadeira", 3, 33)]
        caminho = self.arquivo("tipo-nativo.csv", [("Relatório de compras por produto",), cab, *linhas])
        _, rel = self.ler(caminho, "VENDAS")
        self.assertEqual(rel["decisao"], "RECUSADO", rel)

    def test_compra_com_titulos_ingleses_no_slot_de_vendas_e_recusada(self):
        cab = ("Identificador do artigo", "Item description", "Unidades adquiridas", "Purchase amount")
        caminho = self.arquivo("tipo.csv", [cab, ("A1", "Toalha", 2, "23,00"), ("A2", "Rede", 3, "57,00")])
        _, rel = self.ler(caminho, "VENDAS")
        self.assertEqual(rel["decisao"], "RECUSADO", rel)

    def test_compras_com_produto_sem_fornecedor_e_soma_de_outras_notas(self):
        cab = ("Supplier", "Item description", "Unidades adquiridas", "Purchase amount")
        linhas = [
            ("Casa A", "Prato raso", 5, "80,00"), ("Casa B", "Tigela", 4, "60,00"),
            ("", "Total Flex kit", 9, "140,00"), ("Casa C", "Forma de bolo", 3, "230,00"),
        ]
        caminho = self.arquivo("compras.csv", [cab, *linhas])
        _, rel = self.ler(caminho, "COMPRAS")
        self.assertEqual(rel["decisao"], "RECUSADO", rel)
        self.assertIn("sem fornecedor", rel["mensagem"])
        linhas[2] = ("", "Subtotal", 9, "140,00")
        bruto, plano = self.aprovado(self.arquivo("subtotal-compra.csv", [cab, *linhas]), "COMPRAS")
        df, coluna = etl._compras_do_bruto(bruto, "compras", plano=plano)
        self.assertEqual(list(df[coluna]), [80, 60, 230])

    def test_total_de_mercadorias_inteiro_tem_prioridade_sobre_total_da_nota(self):
        cab = ("Identificador do artigo", "Designação", "Supplier", "Unidades adquiridas",
               "Total of goods", "Invoice value")
        linhas = [("A1", "Arroz", "Casa A", 6, 72, 80), ("A2", "Feijão", "Casa A", 4, 32, 35),
                  ("A3", "Óleo", "Casa B", 4, 28, 32)]
        com_centavos = [(*l[:4], f"{l[4]},00", f"{l[5]},00") for l in linhas]
        for dados in (linhas, com_centavos):
            with self.subTest(dados=dados):
                caminho = self.arquivo("mercadorias.csv", [cab, *dados])
                bruto, plano = self.aprovado(caminho, "COMPRAS")
                df, coluna = etl._compras_do_bruto(bruto, "compras", plano=plano)
                self.assertEqual(coluna, "produtos_total")
                self.assertEqual(list(df[coluna]), [72, 32, 28])

    def test_alias_parcial_e_codigo_do_fornecedor_nao_viram_identidade_do_produto(self):
        # "mercadorias" na quantidade e o "Código do fornecedor" não são o produto nem o código dele (ETAPA 09).
        cab = ("Identidade do fornecedor", "Código do fornecedor", "Códigos da mercadoria", "Designações dos produtos",
               "Unidades das mercadorias adquiridas", "Montante total da aquisição")
        dados = [("Distribuidor A", "110", "001", "Café", 2, "60,00"), ("Distribuidor B", "220", "002", "Chá", 4, "140,00")]
        bruto, plano = self.aprovado(self.arquivo("identidades.csv", [cab, *dados]), "COMPRAS")
        self.assertEqual(plano["mapa"], {"fornecedor": 0, "codigo": 2, "produto": 3, "qtde_comprada": 4, "valor_nf": 5})
        df, coluna = etl._compras_do_bruto(bruto, "compras", plano=plano)
        self.assertEqual((list(df["codigo"]), list(df["produto"]), list(df[coluna])),
                         (["001", "002"], ["Café", "Chá"], [60, 140]))

    def test_codigo_de_outro_sujeito_e_alias_do_produto_cedem_juntos(self):
        # O ETL lê "Código da loja" (ou "do fornecedor") como código e "Referência da mercadoria" (ou "CodProduto")
        # como produto; o decoder lê a referência como código e a designação como produto: os dois aliases cedem.
        casos = [("VENDAS", ("Unidades comercializadas", "Código da loja", "Referência da mercadoria", "Designação",
                             "Estoque", "Montante das vendas"),
                  [(2, "L01", "001", "Café", 10, "60,00"), (4, "L01", "002", "Chá", 5, "140,00")],
                  {"quantidade": 0, "codigo": 2, "produto": 3, "estoque": 4, "valor_venda": 5}),
                 ("COMPRAS", ("CodProduto", "NomeDoProduto", "UnidadesAdquiridas", "TotalCompra", "NomeFornecedor",
                              "Código do fornecedor"),
                  [("001", "Café", 2, "60,00", "Distribuidor A", "110"), ("002", "Chá", 4, "140,00", "Distribuidor B", "220")],
                  {"codigo": 0, "produto": 1, "qtde_comprada": 2, "valor_nf": 3, "fornecedor": 4})]
        for tipo, cab, dados, mapa in casos:
            with self.subTest(tipo=tipo):
                bruto, plano = self.aprovado(self.arquivo(tipo + ".csv", [cab, *dados]), tipo)
                self.assertEqual(plano["mapa"], mapa)
                if tipo == "VENDAS":
                    df, coluna = etl._vendas_do_bruto(bruto, "vendas", plano=plano), "valor_venda"
                else:
                    df, coluna = etl._compras_do_bruto(bruto, "compras", plano=plano)
                self.assertEqual((list(df["codigo"]), list(df["produto"]), list(df[coluna])),
                                 (["001", "002"], ["Café", "Chá"], [60, 140]))

    def test_nome_identificador_e_total_comprado_por_artigo(self):
        # O total já está no mapa nativo, mesmo com outras colunas que o Decoder poderia reconhecer.
        cab = ("Identificador comercial da mercadoria", "Nome dos fornecedores", "Quantidades dos artigos compradas",
               "Montante total comprado por artigo", "Nome identificador do artigo")
        dados = [("001", "Distribuidor A", 2, "60,00", "Café"), ("002", "Distribuidor B", 4, "140,00", "Chá")]
        bruto, plano = self.nativo(self.arquivo("artigos.csv", [cab, *dados]), "COMPRAS")
        df, coluna = etl._compras_do_bruto(bruto, "compras", plano=plano)
        self.assertEqual((coluna, list(df[coluna])), ("valor_nf", [60, 140]))

    def test_primeira_transacao_com_unidade_nao_vira_segunda_linha_de_titulo(self):
        # F01/F04: "3 UN" e "4,43 BRL" embaixo dos títulos são a primeira compra, não a segunda linha do título.
        import pandas as pd
        mapa = {"fornecedor": 0, "qtde_comprada": 1, "valor_nf": 2}
        operacao = pd.DataFrame([["Fornecedor", "Unidades", "Montante"], ["Distribuidor A", "3 UN", "4,43 BRL"],
                                 ["Distribuidor B", "2 UN", "3,55 BRL"]])
        self.assertFalse(etl._altura_do_plano_coerente(operacao, 0, 2, mapa))
        titulos = pd.DataFrame([["Fornecedor", "Quantidade", "Valor"], ["", "(UN)", "(R$)"], ["Distribuidor A", 3, "4,43"]])
        self.assertTrue(etl._altura_do_plano_coerente(titulos, 0, 2, mapa))
        # "3 un(s)" e a moeda antes do número são dado; "30 dias" e "12M" são títulos de período (unidades em lista fechada).
        medidas = {"quantidade": 1, "valor_venda": 2}
        dado = pd.DataFrame([["Produto", "Unidades", "Valor Vendido"], ["Arroz", "3 un(s)", "R$ 15,00 liquido"]])
        self.assertFalse(etl._altura_do_plano_coerente(dado, 0, 2, medidas))
        periodo = pd.DataFrame([["Item", "Qtde", "Valor Total"], ["Descrição do item", "30 dias", "12M"]])
        self.assertTrue(etl._altura_do_plano_coerente(periodo, 0, 2, medidas))
        # Qualquer unidade depois do número, o sinal antes da moeda e o zero contábil são dado; o período é título.
        for quantidade, valor, coerente in (("1 KIT", "-R$ 49,90", False), ("1 m", "", False), ("2 UNI", "R$ -", False),
                                            ("24h", "1º", True), ("2 Sem", "2026 Real", True)):
            with self.subTest(quantidade=quantidade, valor=valor):
                linha = pd.DataFrame([["Item", "Qtde", "Valor Total"], ["PRODUTO DIVERSO", quantidade, valor]])
                self.assertEqual(etl._altura_do_plano_coerente(linha, 0, 2, medidas), coerente)

    def test_periodo_unidade_e_continuacao_do_titulo_na_linha_abaixo(self):
        # Revisão da ETAPA 09: "30 dias" sob a medida é título de período; "3 un(s)" é a primeira venda; "Nome do artigo"
        # sob "Artigo" continua o título e não é um produto.
        vendas = [("Arroz", "3", "15,00"), ("Feijão", "2", "16,00"), ("Café", "1", "12,50"), ("Açúcar", "4", "18,00")]
        bruto, plano = self.aprovado(self.arquivo("periodo.csv", [("Item", "Qtde", "Valor Total"),
                                                                 ("Descrição do item", "30 dias", "30 dias"), *vendas]),
                                     "VENDAS", "NATIVO")
        self.assertEqual(plano["altura"], 2)
        df = etl._vendas_do_bruto(bruto, "vendas", plano=plano)
        self.assertEqual((list(df["produto"]), float(df["valor_venda"].sum())), ([v[0] for v in vendas], 61.5))
        casos = {"continuacao.csv": [("Artigo", "Qtde", "Valor Total"), ("Nome do artigo", "30 dias", "30 dias"), *vendas],
                 "unidade.csv": [("Produto", "Unidades", "Valor Vendido"), ("Arroz", "3 un(s)", "R$ 15,00 liquido"),
                                 *vendas[1:], ("Sal", "1", "3,00")]}
        for nome, linhas in casos.items():
            with self.subTest(nome=nome):
                _, rel = self.ler(self.arquivo(nome, linhas), "VENDAS")
                self.assertEqual(rel["decisao"], "RECUSADO", rel)
                self.assertIn("separar o título dos dados", rel["mensagem"])

    def test_produtor_e_fornecedor_abreviado_mantem_a_identidade_nativa(self):
        # O mapa do ETL prevalece também quando um alias por trecho encontra outra coluna de identificação.
        produtores = [("Sítio Boa Vista", "Alface crespa", "40", "120,00"), ("Sítio Boa Vista", "Cenoura kg", "18", "72,00"),
                      ("Fazenda Ouro", "Tomate italiano kg", "30", "210,00"), ("Chácara Sol", "Alface crespa", "35", "105,00")]
        self.nativo(self.arquivo("produtor.csv", [("Produtor", "Produto", "Qtd", "Valor total"),
                                                  *produtores]), "VENDAS")
        itens = [("F01", "Arroz 5kg", "10", "20,00", "200,00"), ("F01", "Feijão 1kg", "20", "8,50", "170,00"),
                 ("F02", "Óleo 900ml", "12", "7,25", "87,00"), ("F03", "Leite 1L", "30", "5,00", "150,00")]
        _, plano = self.aprovado(self.arquivo("codfor.csv", [("CodFor", "Produto", "Qtde", "Preço unitário", "Valor total"),
                                                            *itens]), "VENDAS", "NATIVO")
        self.assertNotIn("codigo", plano["mapa"])
        self.nativo(self.arquivo("codfor-preco.csv", [("CodFor", "Produto", "Qtde", "Preço unid. produto",
                                                      "Valor total"), *itens]), "VENDAS")

    def test_decoder_mapeia_titulos_e_recusa_total_sem_papel(self):
        proposta = motor.mapear_titulos(["MNTVD", "DSMC", "QNTVND"], "VENDAS")
        self.assertEqual(proposta.mapa, {"valor_venda": 0, "produto": 1, "quantidade": 2})
        with self.assertRaisesRegex(motor.Recusa, "sem papel definido"):
            motor.mapear_titulos(["Produto", "Quantidade", "Valor"], "VENDAS")

    def test_total_por_nota_preserva_itens_com_e_sem_plano(self):
        vendas = self.arquivo("vendas.csv", [("Produto", "Quantidade", "Faturamento"),
                                             ("Caderno", 2, 14), ("Caneta", 3, 12)])
        cab = ("Fornecedor", "Produto", "Quantidade comprada")
        chave = "35261212345678000190550010000001001000001001"
        casos = (
            ("nota-repetida", (*cab, "Valor NF", "Chave de acesso", "Série", "Nº NF"),
             [("Papelaria Teste", "Caderno", 2, 100, chave, "001", "000100"),
              ("Papelaria Teste", "Caneta", 7, 100, "", "1", "100"),
              ("Papelaria Teste", "Caderno", 1, 50, "", "1", "50")], 150),
            ("notas-distintas", (*cab, "Valor NF", "Série", "Nº NF"),
             [("Papelaria Teste", "Caderno", 2, 100, "1", "100"),
              ("Papelaria Teste", "Caneta", 7, 100, "2", "100")], 200),
            ("total-por-item", (*cab, "Total Custo", "Série", "Nº NF"),
             [("Papelaria Teste", "Caderno", 2, 100, "1", "100"),
              ("Papelaria Teste", "Caneta", 7, 100, "1", "100")], 200),
        )
        for nome, titulos, itens, esperado in casos:
            compras = self.arquivo(nome + ".csv", [titulos, *itens])
            _, relatorio = self.ler(compras, "COMPRAS")
            self.assertNotEqual(relatorio["decisao"], "RECUSADO", relatorio)
            for planos in (None, {"COMPRAS": relatorio["plano"]}):
                with self.subTest(nome=nome, com_plano=bool(planos)):
                    resultado = etl._calcular_kpis_local(vendas, compras, planos=planos)
                    self.assertEqual(resultado.kpis["total_comprado"], esperado)
                    self.assertEqual(resultado.telemetria["linhas_compras"], len(itens))
                    self.assertEqual(resultado.kpis["saldo_estimado_parado"], 4)

    def test_total_da_mesma_nota_repetido_em_itens_nao_passa_com_custo_unitario(self):
        cab = ("Supplier", "Item description", "Unidades adquiridas", "Cost per unit", "Invoice value", "Invoice number")
        linhas = [("Casa A", "Caneta", 2, 50, 100, "NF01"), ("Casa A", "Mesa", 2, 50, 100, "NF01")]
        _, rel = self.ler(self.arquivo("duplicada.csv", [cab, *linhas]), "COMPRAS")
        self.assertEqual(rel["decisao"], "RECUSADO", rel)
        self.assertIn("mesma nota", rel["mensagem"])
        linhas[1] = ("Casa B", *linhas[1][1:])
        bruto, plano = self.aprovado(self.arquivo("notas-distintas.csv", [cab, *linhas]), "COMPRAS")
        df, coluna = etl._compras_do_bruto(bruto, "compras", plano=plano)
        self.assertEqual(list(df[coluna]), [100, 100])

    def test_compras_em_duas_linhas_separam_total_dos_produtos_e_valor_da_nf(self):
        # "Vr Total" sozinho já satisfaz o mínimo, mas a linha de baixo distingue as duas bases.
        for nome, topo, base, produtos, nota in (
            ("produtos.xlsx", ("Data da", "Fornecedor", "Vr Total", "Despesas", "Valor"),
             ("Compra", "", "Produtos", "", "Nf"), 2, 4),
            ("nota.csv", ("Data da", "Fornecedor", "Valor NF", "Despesas", "Vr. Total"),
             ("Compra", "", "", "", "Mercadorias"), 4, 2),
        ):
            with self.subTest(nome=nome):
                linhas = [topo, base]
                for dia, itens, nf in ((1, 100, 115), (2, 80, 95)):
                    linha = [f"0{dia}/01/2025", "Loja A", "", 15, ""]
                    linha[produtos], linha[nota] = itens, nf
                    linhas.append(linha)
                bruto, plano = self.nativo(self.arquivo(nome, linhas), "COMPRAS")
                self.assertEqual(plano["altura"], 2)
                self.assertEqual(plano["mapa"], {"data": 0, "fornecedor": 1,
                                                "produtos_total": produtos, "valor_nf": nota})
                df, coluna = etl._compras_do_bruto(bruto, nome, plano=plano)
                self.assertEqual((coluna, list(df[coluna])), ("produtos_total", [100, 80]))
                self.assertEqual(list(map(float, df["valor_nf"])), [115, 95])

    def test_abreviacao_de_total_em_uma_linha_preserva_primeira_compra(self):
        for titulo in ("Vr. Total", "Vlr. Total", "Vl Total"):
            with self.subTest(titulo=titulo):
                caminho = self.arquivo("uma-linha.csv", [
                    ("Fornecedor", titulo, "Total"), ("Produtos Alfa", "100,00", "Produtos"),
                    ("Loja B", "80,00", "")])
                bruto, plano = self.nativo(caminho, "COMPRAS")
                self.assertEqual((plano["altura"], plano["mapa"]), (1, {"fornecedor": 0, "valor_nf": 1}))
                df, coluna = etl._compras_do_bruto(bruto, caminho, plano=plano)
                self.assertEqual(list(df[coluna]), [100, 80])

    def test_total_dos_produtos_nativo_preserva_a_leitura_por_item(self):
        cab = ("Fornecedor", "Produto", "Qtd. adquirida", "Total produtos", "Nº NF")
        linhas = [("Distribuidora Alfa", "Arroz 5kg", "10", "500,00", "NF01"),
                  ("Distribuidora Alfa", "Feijão carioca 1kg", "20", "500,00", "NF01"),
                  ("Distribuidora Beta", "Detergente 500ml", "5", "80,00", "NF02"),
                  ("Distribuidora Beta", "Sabão em pó 1kg", "6", "80,00", "NF02")]
        self.nativo(self.arquivo("produtos-repetidos.csv", [cab, *linhas]), "COMPRAS")
        linhas[1], linhas[3] = (*linhas[1][:3], "300,00", "NF01"), (*linhas[3][:3], "50,00", "NF02")
        bruto, plano = self.nativo(self.arquivo("produtos-por-item.csv", [cab, *linhas]), "COMPRAS")
        df, coluna = etl._compras_do_bruto(bruto, "compras", plano=plano)
        self.assertEqual((coluna, list(df[coluna])), ("produtos_total", [500, 300, 80, 50]))

    def test_primeira_venda_linha_fantasma_e_subtitulo_sem_produto(self):
        # Re-verificação da r4: "1 KIT" com "-R$ 49,90" é a primeira venda (a devolução fica nas linhas, não no
        # título); "Denominação" com "30 dias" sob "Artigo" continua o título (recusa); "| Qtd | R$" sem produto e a
        # primeira venda "1 uni | R$ -" não são recusadas.
        itens = [("Arroz Tio João 5kg", "2 UNI", "R$ 59,80"), ("Feijão Carioca 1kg", "3 UNI", "R$ 25,50"),
                 ("Café Pilão 500g", "1 UNI", "R$ 18,90"), ("Açúcar União 1kg", "4 UNI", "R$ 19,60")]
        bruto, plano = self.aprovado(self.arquivo("kit.csv", [("Item", "Qtde", "Valor Total"),
                                                             ("PRODUTO DIVERSO", "1 KIT", "-R$ 49,90"), *itens]), "VENDAS")
        df = etl._vendas_do_bruto(bruto, "vendas", plano=plano)
        self.assertEqual((plano["altura"], len(df), round(float(df["valor_venda"].sum()), 2)), (1, 5, 73.9))
        _, rel = self.ler(self.arquivo("unit.csv", [("Produto", "Unidades", "Valor Vendido"),
                                                   ("Item 1", "1 unit", "-R$ 9,80"), ("Arroz 5kg", "2 unit", "R$ 30,00"),
                                                   ("Feijão 1kg", "3 unit", "R$ 25,50")]), "VENDAS")
        self.assertEqual(rel["decisao"], "RECUSADO", rel)
        vendas = [("Arroz", "3", "15,00"), ("Feijão", "2", "16,00"), ("Café", "1", "12,50"), ("Açúcar", "4", "18,00")]
        _, rel = self.ler(self.arquivo("fantasma.csv", [("Artigo", "Qtde", "Valor Total"),
                                                       ("Denominação", "30 dias", "30 dias"), *vendas]), "VENDAS")
        self.assertEqual(rel["decisao"], "RECUSADO", rel)
        self.assertIn("separar o título dos dados", rel["mensagem"])
        for nome, segunda, linhas in (("sem-produto.csv", ("", "Qtd", "R$"), 4), ("zero.csv", ("Leite 1L", "1 uni", "R$ -"), 5)):
            with self.subTest(nome=nome):
                bruto, plano = self.aprovado(self.arquivo(nome, [("Produto", "Qtde", "Valor Total"), segunda, *vendas]),
                                             "VENDAS", "NATIVO")
                df = etl._vendas_do_bruto(bruto, "vendas", plano=plano)
                self.assertEqual((plano["altura"], len(df), float(df["valor_venda"].sum())), (1, linhas, 61.5))

    def test_codigo_de_outro_documento_ajuste_antes_do_total_e_valor_vendido(self):
        # Com os campos essenciais no mapa nativo, os títulos de documento e desconto seguem a leitura do ETL.
        # "Sold For" ainda precisa passar pela validação do plano adaptado.
        pedidos = [("PED-5501", "100103", "Arroz 5kg", "2", "49,80"), ("PED-5502", "200208", "Feijão 1kg", "3", "25,47"),
                   ("PED-5503", "100103", "Arroz 5kg", "1", "24,90")]
        self.nativo(self.arquivo("pedido.csv", [("Código do pedido", "Código", "Descrição do produto",
                                                "Qtd", "Valor total"), *pedidos]), "VENDAS")
        self.nativo(self.arquivo("so-pedido.csv", [("Código do pedido", "Descrição do produto", "Qtd", "Valor total"),
                                                   *[(p[0], *p[2:]) for p in pedidos]]), "VENDAS")
        for titulo in ("Código da nota", "Cód. transação", "Código da venda", "Cód. Lançamento"):
            for documentos in (pedidos, [(p[0][4:], *p[1:]) for p in pedidos]):  # "PED-5501" e "5501"
                with self.subTest(titulo=titulo, documento=documentos[0][0]):
                    self.nativo(self.arquivo("nota.csv", [
                        (titulo, "Código", "Descrição do produto", "Qtd", "Valor total"), *documentos]), "VENDAS")
                    self.nativo(self.arquivo("so-nota.csv", [(titulo, "Descrição do produto", "Qtd", "Valor total"),
                                                             *[(p[0], *p[2:]) for p in documentos]]), "VENDAS")
        bruto, plano = self.aprovado(self.arquivo("produto-na-nota.csv", [
            ("Código do produto na nota", "Descrição do produto", "Qtd", "Valor total"), *[p[1:] for p in pedidos]]),
            "VENDAS", "NATIVO")
        df = etl._vendas_do_bruto(bruto, "vendas", plano=plano)
        self.assertEqual(list(df["codigo"]), ["100103", "200208", "100103"])
        self.nativo(self.arquivo("operacao.csv", [("Código", "Descrição da operação", "Qtd", "Valor total"),
                                                  *[(p[1], "Venda balcão", *p[3:]) for p in pedidos]]), "VENDAS")
        for titulo, texto in (("Descrição da situação", "Normal"), ("Descrição Finalizadora", "Dinheiro"),
                              ("Tipo de Produto", "Mercearia")):
            with self.subTest(titulo=titulo):
                self.nativo(self.arquivo("situacao.csv", [
                    (titulo, "Código", "Produto", "Qtd", "Valor total"), *[(texto, *p[1:]) for p in pedidos]]), "VENDAS")
                self.nativo(self.arquivo("so-situacao.csv", [(titulo, "Código", "Qtd", "Valor total"),
                                                             *[(texto, p[1], *p[3:]) for p in pedidos]]), "VENDAS")
        for cab in (("EAN Venda", "Descrição", "Qtd", "Valor total"), ("Código", "Descrição NF", "Qtd", "Valor total"),
                    ("Código", "Descrição Cupom", "Qtd", "Valor total")):
            with self.subTest(cab=cab):
                bruto, plano = self.aprovado(self.arquivo("produto.csv", [cab, *[p[1:] for p in pedidos]]), "VENDAS",
                                             "NATIVO")
                df = etl._vendas_do_bruto(bruto, "vendas", plano=plano)
                self.assertEqual((list(df["codigo"]), list(df["produto"])),
                                 (["100103", "200208", "100103"], ["Arroz 5kg", "Feijão 1kg", "Arroz 5kg"]))
        itens = [("P001", "Arroz 5kg", "3", "24,90", "3,00", "71,70"), ("P002", "Feijão 1kg", "5", "8,49", "2,45", "40,00"),
                 ("P003", "Café 500g", "2", "17,90", "0,00", "35,80")]
        self.nativo(self.arquivo("desconto-antes.csv", [("Código", "Produto", "Qtde", "Preço unitário",
                                                        "Valor total desconto", "Valor total"), *itens]), "VENDAS")
        bruto, plano = self.nativo(self.arquivo("desconto-depois.csv", [
            ("Código", "Produto", "Qtde", "Preço unitário", "Valor total", "Valor total desconto"),
            *[(*i[:4], i[5], i[4]) for i in itens]]), "VENDAS")
        df = etl._vendas_do_bruto(bruto, "vendas", plano=plano)
        self.assertEqual(round(float(df["valor_venda"].sum()), 2), 147.5)
        _, rel = self.ler(self.arquivo("soldfor.csv", [("SKU", "Product", "Qty", "Unit price", "Sold For"),
                                                      ("WL-1001", "Wireless Mouse", "2", "49.90", "89.82"),
                                                      ("KB-2040", "USB Keyboard", "1", "79.90", "79.90"),
                                                      ("HD-0500", "Headset", "3", "199.00", "537.30")]), "VENDAS")
        self.assertEqual(rel["decisao"], "RECUSADO", rel)

    def test_compra_com_totais_de_linha_iguais_e_total_repetido_no_pedido(self):
        # Totais iguais em linhas distintas seguem o tratamento nativo quando o ETL reconhece o cabeçalho.
        cab = ("Nº NF", "Fornecedor", "Produto", "Quantidade recebida", "Custo unitário", "Total produtos")
        linhas = [("4521", "Distribuidora Rio", "Refrigerante Cola 2L", "12", "6,49", "77,88"),
                  ("4521", "Distribuidora Rio", "Refrigerante Guaraná 2L", "12", "6,49", "77,88"),
                  ("4521", "Distribuidora Rio", "Água mineral 500ml", "24", "0,95", "22,80"),
                  ("4522", "Laticínios Serra", "Iogurte morango 170g", "24", "1,79", "42,96"),
                  ("4522", "Laticínios Serra", "Iogurte coco 170g", "24", "1,79", "42,96")]
        bruto, plano = self.nativo(self.arquivo("linhas-iguais.csv", [cab, *linhas]), "COMPRAS")
        df, coluna = etl._compras_do_bruto(bruto, "compras", plano=plano)
        self.assertEqual((coluna, round(float(df[coluna].sum()), 2)), ("produtos_total", 264.48))
        # Também o valor da compra ("Valor total") que a quantidade × custo prova; as colunas de medida ("Valor IPI",
        # "Cant. Pedida") não agrupam a nota, também sem o custo unitário.
        bruto, plano = self.nativo(self.arquivo("valor-total-ipi.csv", [(*cab[:5], "Valor total", "Valor IPI"),
                                                                         *[(*linha, "3,89") for linha in linhas]]),
                                     "COMPRAS")
        df, coluna = etl._compras_do_bruto(bruto, "compras", plano=plano)
        self.assertEqual((coluna, round(float(df[coluna].sum()), 2)), ("valor_nf", 264.48))
        bruto, plano = self.nativo(self.arquivo("cant-pedida.csv", [
            ("Fornec.", "Produto", "Cant. Pedida", "Qtde", "Valor total"),
            *[(linha[1], linha[2], linha[3], linha[3], linha[5]) for linha in linhas]]), "COMPRAS")
        df, coluna = etl._compras_do_bruto(bruto, "compras", plano=plano)
        self.assertEqual((coluna, round(float(df[coluna].sum()), 2)), ("valor_nf", 264.48))
        pedido = [("1001", "Distribuidora Alfa", "Arroz 5kg", "10", "599,30"),
                  ("1001", "Distribuidora Alfa", "Feijão 1kg", "20", "599,30"),
                  ("2002", "Distribuidora Beta", "Detergente 500ml", "24", "86,90"),
                  ("2002", "Distribuidora Beta", "Sabão em pó 1kg", "2", "86,90")]
        # Também quando o título não diz o documento ("Controle", "Série/NF"): o mesmo valor em todos os itens do
        # grupo, com quantidades diferentes.
        for documento, prefixo in (("Pedido", ""), ("Romaneio", ""), ("Controle", "CT-"), ("Série/NF", "1/")):
            with self.subTest(documento=documento):
                self.nativo(self.arquivo("pedido.csv", [(documento, "Fornecedor", "Produto", "Qtd. adquirida",
                                                        "Total produtos"),
                                                       *[(prefixo + p[0], *p[1:]) for p in pedido]]), "COMPRAS")
        # "Total NF" já é reconhecido no mapa nativo. "Valor da compra" precisa do plano adaptado, que recusa
        # o total repetido quando os itens pertencem à mesma nota.
        nf = [("Distribuidora Alfa", "02/12/2026", "Arroz 5kg", "10", "532,20"),
              ("Distribuidora Alfa", "02/12/2026", "Feijão 1kg", "20", "532,20"),
              ("Distribuidora Alfa", "02/12/2026", "Açúcar 5kg", "8", "532,20"),
              ("Laticínios Beta", "03/12/2026", "Leite 1L", "48", "322,80"),
              ("Laticínios Beta", "03/12/2026", "Manteiga 200g", "12", "322,80")]
        com_data = ("Fornec.", "Data de entrada", "Produto", "Qtde", "Total NF")
        for nome, cab, dados in (("data.csv", com_data, nf),
                                 ("mesma-qtd.csv", com_data, [(*n[:3], "10", n[4]) for n in nf]),
                                 ("fornecedor.csv", ("Fornecedor", "Produto", "Qtde", "Valor da compra"),
                                  [(n[0], *n[2:]) for n in nf])):
            with self.subTest(nome=nome):
                caminho = self.arquivo(nome, [cab, *dados])
                if nome == "fornecedor.csv":
                    _, rel = self.ler(caminho, "COMPRAS")
                    self.assertEqual(rel["decisao"], "RECUSADO", rel)
                    self.assertIn("mesma nota", rel["mensagem"])
                else:
                    self.nativo(caminho, "COMPRAS")
        totais = ("246,00", "159,80", "126,40", "235,20", "87,60")
        bruto, plano = self.nativo(self.arquivo("data-linhas.csv", [
            ("Fornec.", "Data de entrada", "Produto", "Qtde", "Total produtos"),
            *[(*n[:4], t) for n, t in zip(nf, totais)]]), "COMPRAS")
        df, coluna = etl._compras_do_bruto(bruto, "compras", plano=plano)
        self.assertEqual((coluna, round(float(df[coluna].sum()), 2)), ("produtos_total", 855.0))
        # O total de cada linha, que varia dentro do grupo, passa mesmo com dois itens iguais e sem o custo unitário.
        bruto, plano = self.nativo(self.arquivo("controle.csv", [
            ("Controle", "Fornecedor", "Produto", "Qtd. adquirida", "Total produtos"),
            *[("CT-" + linha[0], *linha[1:4], linha[5]) for linha in linhas]]), "COMPRAS")
        df, coluna = etl._compras_do_bruto(bruto, "compras", plano=plano)
        self.assertEqual((coluna, round(float(df[coluna].sum()), 2)), ("produtos_total", 264.48))

    def test_total_da_nota_repetido_por_comprovante_ou_so_com_o_codigo_do_produto(self):
        # Revisão da r8: o título desconhecido ("Comprobante") agrupa a nota sem dizer o documento. O valor repetido
        # em todos os itens recusa com mais de dois itens ("Importe") e com só dois quando o título do total diz a nota
        # ("Total Factura"); o valor de cada item passa. Sem o nome do produto, o código identifica o item.
        itens = [("Distribuidora Alfa", "E-10231", "Arroz 5kg", "532,20"),
                 ("Distribuidora Alfa", "E-10231", "Feijão 1kg", "532,20"),
                 ("Distribuidora Alfa", "E-10231", "Açúcar 5kg", "532,20"),
                 ("Laticínios Beta", "E-10240", "Leite 1L", "322,80"),
                 ("Laticínios Beta", "E-10240", "Manteiga 200g", "322,80")]
        dois_itens = [*itens[:2], ("Laticínios Beta", "E-10240", "Leite 1L", "204,00"),
                      ("Laticínios Beta", "E-10241", "Manteiga 200g", "118,80")]
        codigo = [("Nota", "Fornecedor", "Cód. Produto", "Qtd. adquirida", "Total NF"),
                  ("NF-5501", "Distribuidora Alfa", "1001", "10", "320,00"),
                  ("NF-5501", "Distribuidora Alfa", "1002", "20", "320,00"),
                  ("NF-5502", "Atacado Beta", "2001", "12", "66,00")]
        for nome, linhas in (("importe.csv", [("Proveedor", "Comprobante", "Artículo", "Importe"), *itens]),
                             ("factura.csv", [("Proveedor", "Comprobante", "Artículo", "Total Factura"), *dois_itens]),
                             ("codigo.csv", codigo)):
            with self.subTest(nome=nome):
                caminho = self.arquivo(nome, linhas)
                if nome == "codigo.csv":
                    self.nativo(caminho, "COMPRAS")
                else:
                    _, rel = self.ler(caminho, "COMPRAS")
                    self.assertEqual(rel["decisao"], "RECUSADO", rel)
                    self.assertIn("mesma nota", rel["mensagem"])
        valores = ("225,00", "156,00", "151,20", "204,00", "118,80")
        bruto, plano = self.aprovado(self.arquivo("importe-por-item.csv", [
            ("Proveedor", "Comprobante", "Artículo", "Importe"), *[(*i[:3], v) for i, v in zip(itens, valores)]]),
            "COMPRAS")
        df, coluna = etl._compras_do_bruto(bruto, "compras", plano=plano)
        self.assertEqual((coluna, round(float(df[coluna].sum()), 2)), ("valor_nf", 855.0))

    def test_total_da_nota_repetido_em_duas_notas_do_mesmo_fornecedor_ou_dia(self):
        # O total da nota repetido continua recusado no plano adaptado com "Goods Receipt". Nos demais leiautes
        # com campos suficientes, a leitura é a mesma do ETL sem Decoder.
        itens = [("Distribuidora Alfa", "10231", "02/12/2026", "Arroz 5kg", "10", "532,20", "225,00"),
                 ("Distribuidora Alfa", "10231", "02/12/2026", "Feijão 1kg", "20", "532,20", "156,00"),
                 ("Distribuidora Alfa", "10231", "02/12/2026", "Açúcar 5kg", "8", "532,20", "151,20"),
                 ("Distribuidora Alfa", "10236", "02/12/2026", "Óleo 900ml", "24", "381,00", "180,00"),
                 ("Distribuidora Alfa", "10236", "02/12/2026", "Café 500g", "15", "381,00", "201,00"),
                 ("Laticínios Beta", "10240", "03/12/2026", "Leite 1L", "48", "322,80", "204,00"),
                 ("Laticínios Beta", "10240", "03/12/2026", "Manteiga 200g", "12", "322,80", "118,80")]
        caixas = [("Distribuidora Alfa", "02/12/2026", "Refrigerante Cola 2L", "12", "204,00", "90,00"),
                  ("Distribuidora Alfa", "02/12/2026", "Refrigerante Lima 2L", "12", "204,00", "84,00"),
                  ("Distribuidora Alfa", "02/12/2026", "Água Mineral 1,5L", "12", "204,00", "30,00"),
                  ("Laticínios Beta", "03/12/2026", "Iogurte 170g", "12", "217,20", "37,20"),
                  ("Laticínios Beta", "03/12/2026", "Queijo Minas 500g", "12", "217,20", "180,00")]
        casos = {"sem-data.csv": [("Fornec.", "Produto", "Qtde", "Total NF"), *[(i[0], *i[3:6]) for i in itens]],
                 "mesmo-dia.csv": [("Fornec.", "Data Entrada", "Produto", "Qtde", "Total NF"),
                                   *[(i[0], *i[2:6]) for i in itens]],
                 "transacao.csv": [("Fornec.", "Cód. Transação", "Produto", "Qtde", "Total NF"),
                                   *[(*i[:2], *i[3:6]) for i in itens]],
                 "recebimento.csv": [("Supplier", "Goods Receipt", "Item", "Qty", "Invoice Total"),
                                     *[(*i[:2], *i[3:6]) for i in itens]],
                 "total-produtos.csv": [("Fornec.", "Data Entrada", "Produto", "Qtde", "Total Produtos"),
                                        *[c[:5] for c in caixas]]}
        for nome, linhas in casos.items():
            with self.subTest(nome=nome):
                caminho = self.arquivo(nome, linhas)
                if nome == "recebimento.csv":
                    _, rel = self.ler(caminho, "COMPRAS")
                    self.assertEqual(rel["decisao"], "RECUSADO", rel)
                    self.assertIn("mesma nota", rel["mensagem"])
                else:
                    self.nativo(caminho, "COMPRAS")
        semanas = [("Bebidas Sul", "03/11/2026", "Refrigerante Cola 2L", "12", "90,00"),
                   ("Bebidas Sul", "10/11/2026", "Refrigerante Guaraná 2L", "12", "90,00"),
                   ("Bebidas Sul", "17/11/2026", "Refrigerante Laranja 2L", "12", "90,00"),
                   ("Laticínios Beta", "04/11/2026", "Leite 1L", "48", "204,00"),
                   ("Laticínios Beta", "11/11/2026", "Manteiga 200g", "12", "118,80")]
        for nome, linhas, soma in (
                ("por-item.csv", [("Fornec.", "Cód. Transação", "Produto", "Qtde", "Valor Total"),
                                  *[(*i[:2], i[3], i[4], i[6]) for i in itens]], 1236.0),
                ("total-do-item.csv", [("Fornec.", "Data Entrada", "Produto", "Qtde", "Total do Item"),
                                       *[(*c[:4], c[5]) for c in caixas]], 421.2),
                ("semanas.csv", [("Fornec.", "Data Entrada", "Histórico", "Produto", "Qtde", "Valor Total"),
                                 *[(*s[:2], "Compra para revenda", *s[2:]) for s in semanas]], 592.8)):
            with self.subTest(nome=nome):
                ler = self.aprovado if nome == "total-do-item.csv" else self.nativo
                bruto, plano = ler(self.arquivo(nome, linhas), "COMPRAS")
                df, coluna = etl._compras_do_bruto(bruto, "compras", plano=plano)
                self.assertEqual(round(float(df[coluna].sum()), 2), soma)

    def test_codigo_do_tipo_da_operacao_nao_escapa_do_veto_numerico(self):
        # Revisão da r9: o código do tipo, do movimento, da natureza ou do histórico (1 = venda, 2 = devolução) não é
        # número de documento e continua no veto da coluna numérica; o número do registro passa. Revisão da r10: também
        # o código da situação, o do tipo escrito junto ("CodTipoNF"), o fiscal, o de entrada e saída, e o do tipo ou
        # da situação ao lado do documento ("Cód. Tipo Doc."); o número da NF-e e o da transação escrito junto passam.
        # Revisão da r11: também o tipo abreviado na palavra grudada ("CODTIPTRANSACAO", "Mvto"), no plural, com a
        # operação do próprio relatório ("Nº Tipo Venda") ou com o qualificador neutro ("Nº Sit. Atual"); nas compras,
        # o número da nota de entrada ou da compra passa.
        vendas = [("100103", "Arroz 5kg", "2", "49,80"), ("200208", "Feijão 1kg", "3", "25,47"),
                  ("100103", "Arroz 5kg", "1", "24,90"), ("300301", "Café 500g", "2", "35,80")]
        cab = ("Código", "Artigo", "Unidades vendidas", "Total vendido")
        for titulo in ("Cód. Tipo", "Cód. Mov.", "Type Code", "Cód. Nat. Op.", "Cód. Histórico", "Código do Tipo",
                       "Cód. Sit. NF", "Invoice State Code", "CodTipoNF", "CODHISTORICO", "Cód. Fiscal NF",
                       "Cód. E/S NF", "Cód. Tipo Doc.", "Nº Tipo", "Cód. Sit. Doc.", "CODTIPTRANSACAO",
                       "Cód. Mvto NF", "NUMTIPNF", "CODTIPDOC", "Nº Tipo Venda", "Nº Sit. Atual", "Cód. Operações NF",
                       "Cód. Históricos"):
            with self.subTest(titulo=titulo):
                _, rel = self.ler(self.arquivo("tipo.csv", [(*cab, titulo), *[(*v, t) for v, t in zip(vendas, "1121")]]),
                                  "VENDAS")
                self.assertEqual(rel["decisao"], "RECUSADO", rel)
        for titulo in ("Cód. Registro", "Cód. NF-e", "CodTransacao"):
            with self.subTest(titulo=titulo):
                bruto, plano = self.aprovado(self.arquivo("registro.csv", [
                    (*cab, titulo), *[(*v, n) for v, n in zip(vendas, ("1501", "1501", "1502", "1503"))]]), "VENDAS")
                df = etl._vendas_do_bruto(bruto, "vendas", plano=plano)
                self.assertEqual(round(float(df["valor_venda"].sum()), 2), 135.97)
        compras = [("Atacadão Distribuidora", "45120", "Arroz 5kg", "10", "225,00"),
                   ("Atacadão Distribuidora", "45120", "Feijão 1kg", "20", "142,00"),
                   ("Café Pilão Ltda", "8811", "Café 500g", "12", "177,60"),
                   ("Atacadão Distribuidora", "45133", "Arroz 5kg", "5", "112,50"),
                   ("Atacadão Distribuidora", "45140", "Feijão 1kg", "2", "14,20")]
        self.nativo(self.arquivo("situacao.csv", [
            ("Fornec.", "Nº NF", "Produto", "Qtde", "Valor Total", "Cód. Sit. Doc. Compra"),
            *[(*c, s) for c, s in zip(compras, ("00", "00", "00", "00", "02"))]]), "COMPRAS")
        for titulo in ("Cód. NF Entrada", "Cód. NF Compra"):
            with self.subTest(titulo=titulo):
                bruto, plano = self.nativo(self.arquivo("entrada.csv", [
                    ("Fornec.", titulo, "Produto", "Qtde", "Valor Total"), *compras]), "COMPRAS")
                df, coluna = etl._compras_do_bruto(bruto, "compras", plano=plano)
                self.assertEqual(round(float(df[coluna].sum()), 2), 671.3)

    def test_descricao_do_documento_ao_lado_do_produto_e_o_documento(self):
        # A descrição do documento ao lado do produto segue o mapa do ETL, inclusive na presença de devolução.
        linhas = [("CF-1501", "Cupom Fiscal", "100103", "Arroz 5kg", "2", "49,80"),
                  ("CF-1501", "Cupom Fiscal", "200208", "Feijão 1kg", "3", "25,47"),
                  ("NF-0088", "NFC-e", "300301", "Café 500g", "2", "35,80")]
        devolucao = ("NF-0090", "Devolução de Venda", "100103", "Arroz 5kg", "1", "24,90")
        for titulo in ("Descrição do Documento", "Descrição Cupom", "Descrição da Nota"):
            with self.subTest(titulo=titulo):
                cab = ("Documento", titulo, "Código", "Produto", "Qtde", "Valor Total")
                self.nativo(self.arquivo("documento.csv", [cab, *linhas]), "VENDAS")
                self.nativo(self.arquivo("devolucao.csv", [cab, *linhas, devolucao]), "VENDAS")

    def test_finalizado_nao_e_finalizadora_e_tipo_do_produto_fica_no_nativo(self):
        # O ETL pode usar o preço unitário ou o total reconhecido, inclusive com uma linha promocional.
        itens = [("1001", "Arroz 5kg", "3", "24,90", "70,00"), ("1002", "Feijão 1kg", "4", "8,49", "33,96"),
                 ("1003", "Café 500g", "2", "17,90", "32,00")]
        self.nativo(self.arquivo("finalizado.csv", [
            ("Código", "Descrição", "Qtde", "Preço Unit.", "Total Finalizado"), *itens]), "VENDAS")
        promocao = [("1001", "Arroz 5kg", "Mercearia", "3", "24,90", "74,70"),
                    ("1002", "Feijão 1kg", "Mercearia", "4", "8,49", "33,96"),
                    ("1004", "Detergente 500ml", "Limpeza", "6", "2,39", "11,95")]
        for nome, linhas, soma in (
                ("valor-finalizado.csv", [("Código", "Descrição", "Qtde", "Preço Unit.", "Valor Total Finalizado"),
                                          *itens], 135.96),
                ("tipo.csv", [("Código", "Descrição", "Tipo de Produto", "Qtde", "Preço Unit.", "Valor Total"),
                              *promocao], 120.61)):
            with self.subTest(nome=nome):
                bruto, plano = self.aprovado(self.arquivo(nome, linhas), "VENDAS", "NATIVO")
                df = etl._vendas_do_bruto(bruto, "vendas", plano=plano)
                self.assertEqual(round(float(df["valor_venda"].sum()), 2), soma)

    def test_finalizador_e_fechamento_de_grupo_seguem_o_etl_nativo(self):
        # Com os campos essenciais no mapa, finalizadores e subtotais de grupo seguem a leitura nativa.
        vendas = [("Dinheiro", "1001", "Arroz 5kg", "2", "49,80"),
                  ("Cartão Crédito", "1002", "Feijão 1kg", "3", "25,47"),
                  ("Dinheiro", "1003", "Café 500g", "2", "35,80"), ("PIX", "1001", "Arroz 5kg", "1", "24,90")]
        casos = [((titulo, "Código", "Produto", "Qtde", "Valor Total"), vendas)
                 for titulo in ("Descrição Finalizador", "Descrição Finalizadores", "Descrição Finalisadora")]
        casos += [(("Código", titulo, "Descrição", "Qtde", "Valor Total"),
                   [(c, "Bebidas" if c == "1003" else "Mercearia", p, q, v) for _, c, p, q, v in vendas])
                  for titulo in ("Tipos de Produto", "Tp. Produto", "Linha de Produtos", "Tipo de Mercadoria")]
        for cab, linhas in casos:
            with self.subTest(cab=cab):
                self.nativo(self.arquivo("finalizador.csv", [cab, *linhas]), "VENDAS")
        self.nativo(self.arquivo("resumo.csv", [("Código", "Descrição Finalizador", "Qtde", "Valor Total"),
                                                      ("01", "Dinheiro", "12", "1.250,40"),
                                                      ("03", "Cartão Crédito", "8", "980,10"),
                                                      ("17", "PIX", "9", "702,35")]), "VENDAS")
        frios = [("3001", "Queijo Mussarela kg", "Frios", "0,345", "39,90", "13,77"),
                 ("3002", "Presunto Cozido kg", "Frios", "0,225", "29,90", "6,73"),
                 ("", "Total Frios", "Frios", "0,570", "", "20,49"),
                 ("4001", "Tomate kg", "Hortifruti", "1,155", "6,98", "8,06"),
                 ("4002", "Batata kg", "Hortifruti", "1,345", "3,49", "4,69"),
                 ("", "Total Hortifruti", "Hortifruti", "2,500", "", "12,76")]
        for titulo in ("Tipo de Produto", "Tipos de Produto", "Linha de Produtos"):
            with self.subTest(titulo=titulo):
                self.nativo(self.arquivo("fechamento.csv", [
                    ("Código", "Descrição", titulo, "Qtde", "Preço Unit.", "Valor Total"), *frios]), "VENDAS")

    def test_total_da_nota_repetido_com_hora_data_na_primeira_linha_ou_nota_de_um_item(self):
        # Hora, data na primeira linha e número do item não alteram o mapa nativo. No plano adaptado,
        # "Total do Item" continua identificando o valor de cada item.
        notas = [("Distribuidora Alfa", "C-10231", "02/12/2026 10:11", "Arroz 5kg", "10", "532,20"),
                 ("Distribuidora Alfa", "C-10231", "02/12/2026 10:12", "Feijão 1kg", "20", "532,20"),
                 ("Distribuidora Alfa", "C-10231", "02/12/2026 10:13", "Açúcar 5kg", "8", "532,20"),
                 ("Laticínios Beta", "C-10240", "03/12/2026 09:05", "Leite 1L", "48", "322,80"),
                 ("Laticínios Beta", "C-10240", "03/12/2026 09:06", "Manteiga 200g", "12", "322,80")]
        primeira = [("Distribuidora Alfa", "L-10236", "02/12/2026", "Óleo 900ml", "24", "381,00"),
                    ("Distribuidora Alfa", "L-10236", "", "Café 500g", "15", "381,00"),
                    *[(f, "L-10240", d[:10] if i == 3 else "", *r) for i, (f, _, d, *r) in enumerate(notas) if i > 2]]
        entregas = [(f, c, f"{dia}/12/2026", *r) for (f, c, _, *r), dia in zip(notas, ("02", "05", "09", "03", "06"))]
        um_item = [(f, d[:10], *r) for f, _, d, *r in notas] + [("Distribuidora Alfa", "02/12/2026", "Óleo 900ml",
                                                                 "24", "180,00")]
        casos = {"hora.csv": [("Fornec.", "Controle", "Data Entrada", "Produto", "Qtde", "Total NF"), *notas],
                 "primeira-linha.csv": [("Fornec.", "Lançamento", "Data Entrada", "Produto", "Qtde", "Total NF"),
                                        *primeira],
                 "entrega.csv": [("Fornec.", "Controle", "Data", "Produto", "Qtde", "Total NF"), *entregas],
                 "um-item.csv": [("Fornec.", "Data Entrada", "Produto", "Qtde", "Total Mercadorias"), *um_item]}
        for nome, linhas in casos.items():
            with self.subTest(nome=nome):
                self.nativo(self.arquivo(nome, linhas), "COMPRAS")
        pares = [("Distribuidora Alfa", "02/12/2026", "1", "Refrigerante Cola 2L", "12", "90,00"),
                 ("Distribuidora Alfa", "02/12/2026", "2", "Suco de Uva 1L", "12", "60,00"),
                 ("Distribuidora Alfa", "02/12/2026", "1", "Refrigerante Guaraná 2L", "12", "90,00"),
                 ("Distribuidora Alfa", "02/12/2026", "2", "Suco de Laranja 1L", "12", "60,00"),
                 ("Laticínios Beta", "03/12/2026", "1", "Leite 1L", "48", "204,00")]
        for nome, linhas in (
                ("n-item.csv", [("Fornec.", "Data Entrada", "Nº Item", "Produto", "Qtde", "Valor Total"), *pares]),
                ("total-do-item.csv", [("Fornec.", "Data Entrada", "Produto", "Qtde", "Total do Item"),
                                       *[(f, d, *r) for f, d, _, *r in [pares[i] for i in (0, 2, 1, 3, 4)]]])):
            with self.subTest(nome=nome):
                ler = self.aprovado if nome == "total-do-item.csv" else self.nativo
                bruto, plano = ler(self.arquivo(nome, linhas), "COMPRAS")
                df, coluna = etl._compras_do_bruto(bruto, "compras", plano=plano)
                self.assertEqual(round(float(df[coluna].sum()), 2), 504.0)

    def test_descricao_fiscal_e_cfop_mantem_o_mapa_nativo(self):
        # A descrição fiscal e a descrição da natureza da operação coexistem no leiaute lido pelo ETL.
        itens = [("100103", "Arroz 5kg", "2", "49,80", "5102", "Venda de mercadoria"),
                 ("200208", "Feijão 1kg", "3", "25,47", "5102", "Venda de mercadoria"),
                 ("300301", "Café 500g", "2", "35,80", "5102", "Venda de mercadoria"),
                 ("100103", "Arroz 5kg", "1", "24,90", "1202", "Devolução de venda")]
        documento = [("1501" if i < 2 else f"150{i}", "Devolução de Venda" if cfop == "1202" else "Cupom Fiscal",
                      c, p, q, v) for i, (c, p, q, v, cfop, _) in enumerate(itens)]
        for nome, linhas in (("cfop.csv", [("Código", "Descrição NF", "Qtde", "Valor Total", "CFOP", "Descrição"),
                                           *itens]),
                             ("servico.csv", [("Documento", "Descrição do Documento", "Código", "Produto/Serviço",
                                               "Qtde", "Valor Total"), *documento])):
            with self.subTest(nome=nome):
                self.nativo(self.arquivo(nome, linhas), "VENDAS")
        for titulo in ("Descrição Completa NF", "Descrição NF Venda"):
            with self.subTest(titulo=titulo):
                bruto, plano = self.aprovado(self.arquivo("completa.csv", [
                    ("Código", titulo, "Qtde", "Valor Total"), *[i[:4] for i in itens[:3]]]), "VENDAS", "NATIVO")
                self.assertEqual(list(etl._vendas_do_bruto(bruto, "vendas", plano=plano)["produto"]),
                                 ["Arroz 5kg", "Feijão 1kg", "Café 500g"])

    def test_data_em_branco_e_a_de_cima_e_o_dia_vale_em_qualquer_grafia(self):
        # Datas em branco, com hora ou com pontuação diferente seguem a leitura nativa do relatório de compras.
        alfa, beta = "Distribuidora Alfa", "Laticínios Beta"
        nota = [(p, "12", "900,00") for p in ("Óleo 900ml", "Café 500g", "Açúcar 5kg")]
        casos = {
            "primeira-do-dia.csv": [("Fornec.", "Data Entrada", "Produto", "Qtde", "Valor Total"),
                                    (alfa, "01/12/2026", "Arroz 5kg", "10", "450,00"),
                                    (beta, "02/12/2026", "Leite 1L", "48", "204,00"), *[(alfa, "", *i) for i in nota]],
            "controle.csv": [("Fornec.", "Controle", "Data Entrada", "Produto", "Qtde", "Valor Total"),
                             *[(alfa, "CT-1", "02/12/2026", *i) for i in nota],
                             (alfa, "CT-2", "02/12/2026", "Sal 1kg", "30", "45,00"),
                             (beta, "CT-3", "02/12/2026", "Leite 1L", "48", "204,00"),
                             (alfa, "CT-1", "03/12/2026", "Farinha 1kg", "40", "80,00"),
                             (beta, "CT-2", "03/12/2026", "Manteiga 200g", "12", "96,00")],
            "data-com-ponto.csv": [("Fornec.", "Data Entrada", "Produto", "Qtde", "Total NF"),
                                   (alfa, "02.12.2026 10:11:07", "Arroz 5kg", "10", "532,20"),
                                   (alfa, "02.12.2026 10:12:14", "Feijão 1kg", "20", "532,20"),
                                   (alfa, "02.12.2026 10:13:21", "Açúcar 5kg", "8", "532,20"),
                                   (beta, "03.12.2026 09:05:00", "Leite 1L", "48", "322,80"),
                                   (beta, "03.12.2026 09:06:00", "Manteiga 200g", "12", "322,80")],
            "avulsos.csv": [("Fornec.", "Data Entrada", "Produto", "Qtde", "Valor Total"),
                            *[(alfa, "02/12/2026", *i) for i in nota],
                            (beta, "03/12/2026", "Leite 1L", "48", "204,00"),
                            (beta, "03/12/2026", "Manteiga 200g", "12", "96,00")]}
        for nome, linhas in casos.items():
            with self.subTest(nome=nome):
                self.nativo(self.arquivo(nome, linhas), "COMPRAS")
        bruto, plano = self.nativo(self.arquivo("dias.csv", [
            ("Fornec.", "Data Entrada", "Produto", "Qtde", "Valor Total"),
            (alfa, "02/12/2026", "Arroz 5kg", "10", "120,00"), (beta, "03/12/2026", "Leite 1L", "48", "204,00"),
            (alfa, "", "Feijão 1kg", "20", "120,00"), (alfa, "", "Açúcar 5kg", "8", "120,00")]), "COMPRAS")
        df, coluna = etl._compras_do_bruto(bruto, "compras", plano=plano)
        self.assertEqual(round(float(df[coluna].sum()), 2), 564.0)

    def test_produto_com_o_qualificador_da_nota_e_descricao_solta_ao_lado_da_descricao_da_nf(self):
        # Descrições e qualificadores da nota seguem o mapa do ETL, inclusive em linhas de devolução.
        itens = [("100103", "ARROZ TIO JOAO T1 5KG", "2", "49,80"),
                 ("200208", "FEIJAO CARIOCA KICALDO 1KG", "3", "25,47"),
                 ("100104", "ARROZ CAMIL T1 1KG", "4", "23,96"), ("300301", "CAFE PILAO TRAD 500G", "2", "35,80"),
                 ("400401", "REFRIG COCA COLA 2L", "6", "59,40")]
        devolucao = ("100103", "ARROZ TIO JOAO T1 5KG", "1", "24,90")
        notas = [*[(n, "Venda de mercadoria", *i) for n, i in zip(("1501", "1501", "1502", "1503", "1504"), itens)],
                 ("1505", "Devolução de venda", *devolucao)]
        for nome, linhas in (
                ("vendido.csv", [("Nº NF", "Descrição NF Venda", "Código", "Produto Vendido", "Qtde", "Valor Total"),
                                 *notas]),
                ("produto-nf.csv", [("Nº NF", "Descrição NF", "Código", "Produto NF", "Qtde", "Valor Total"), *notas]),
                ("operacao.csv", [("Descrição", "Código", "Descrição NF", "Qtde", "Valor Total"),
                                  *[("Venda", *i) for i in itens], ("Devolução", *devolucao)])):
            with self.subTest(nome=nome):
                self.nativo(self.arquivo(nome, linhas), "VENDAS")
        bruto, plano = self.aprovado(self.arquivo("origem.csv", [
            ("Código", "Descrição NF", "Qtde", "Valor Total", "Origem Mercadoria"),
            *[(*i, "2 - Estrangeira" if i[0] == "400401" else "0 - Nacional") for i in itens]]), "VENDAS", "NATIVO")
        df = etl._vendas_do_bruto(bruto, "vendas", plano=plano)
        self.assertEqual(round(float(df["valor_venda"].sum()), 2), 194.43)

    def test_finalizado_com_erro_de_digitacao_nao_e_a_finalizadora(self):
        # O título extra "Finalisado" não muda um mapa nativo. No plano adaptado, "Status Finalisado" identifica
        # a coluna de situação e separa a venda cancelada.
        for nome, linhas in (
                ("total.csv", [("Código", "Descrição", "Qtde", "Preço Unit.", "Total Finalisado"),
                               ("1001", "Arroz 5kg", "3", "24,90", "70,00"),
                               ("1002", "Feijão 1kg", "4", "8,49", "33,96"),
                               ("1003", "Café 500g", "2", "17,90", "32,00")]),
                ("marca.csv", [("Produto", "Qtde", "Valor Total", "Finalisado"), ("Arroz 5kg", "2", "49,80", "1"),
                               ("Feijão 1kg", "3", "25,47", "1"), ("Café 500g", "2", "35,80", "0"),
                               ("Arroz 5kg", "1", "24,90", "1")])):
            with self.subTest(nome=nome):
                self.nativo(self.arquivo(nome, linhas), "VENDAS")
        bruto, plano = self.aprovado(self.arquivo("status.csv", [
            ("Artigo", "Qtde", "Valor Total", "Status Finalisado"), ("Arroz 5kg", "2", "49,80", "Finalizado"),
            ("Feijão 1kg", "3", "25,47", "Finalizado"), ("Café 500g", "2", "35,80", "Cancelado"),
            ("Arroz 5kg", "1", "24,90", "Finalizado")]), "VENDAS")
        df = etl._vendas_do_bruto(bruto, "vendas", plano=plano)
        self.assertEqual(round(float(df["valor_venda"].sum()), 2), 100.17)

    def test_fornecedor_com_sum_ou_total_nao_e_somatorio_pelo_nome(self):
        for nome in ("Comercial Norte - SUM", "Vale TOTAL", "Total Logística", "Ponte SUM Azul"):
            for largura in (2, 3):
                with self.subTest(nome=nome, largura=largura):
                    linhas = [("Supplier", "Total mercadorias", "Valor NF"),
                              ("Serra", 11, 13), (nome, 11, 13), ("Lago", 17, 19)]
                    caminho = self.arquivo("compras.csv", [l[:largura] for l in linhas])
                    bruto, plano = self.aprovado(caminho, "COMPRAS")
                    df, valor = etl._compras_do_bruto(bruto, caminho, plano=plano)
                    self.assertEqual(list(df["fornecedor"]), ["Serra", nome, "Lago"])
                    self.assertEqual(df[valor].sum(), 39)

    def test_compras_nativas_e_adaptadas_recusam_somatorios_ativos(self):
        for chave in ("Fornecedor", "Supplier"):
            for nome in ("SUM", "Grand total", "Região SUM", "Norte Total", "Total Serra"):
                for largura in (2, 3):
                    with self.subTest(chave=chave, nome=nome, largura=largura):
                        linhas = [(chave, "Total mercadorias", "Valor NF"), ("Serra", 11, 13)]
                        if nome == "Total Serra":
                            linhas.append((nome, 11, 13))
                        else:
                            linhas.extend([("Lago", 17, 19), (nome, 28, 32)])
                        arquivo = self.arquivo("rodape.csv", [l[:largura] for l in linhas])
                        _, rel = self.ler(arquivo, "COMPRAS")
                        self.assertEqual(rel["decisao"], "RECUSADO", rel)
                        with self.assertRaises(etl.ETLValidationError):
                            etl.carregar_compras(arquivo)

    def test_nome_comercial_nativo_com_nota_de_mesmo_valor_e_preservado(self):
        for nome in ("Comercial Norte - SUM", "Vale TOTAL", "Total Logística", "Ponte SUM Azul"):
            with self.subTest(nome=nome):
                arquivo = self.arquivo("compras.csv", [
                    ("Fornecedor", "Total mercadorias", "Valor NF"), ("Serra", 11, 13),
                    (nome, 11, 13), ("Lago", 17, 19)])
                bruto, plano = self.aprovado(arquivo, "COMPRAS", "NATIVO")
                df, valor = etl._compras_do_bruto(bruto, arquivo, plano=plano)
                self.assertEqual(list(df["fornecedor"]), ["Serra", nome, "Lago"])
                self.assertEqual(df[valor].sum(), 39)

    def test_rotulos_e_somas_comprovadas_continuam_bloqueados(self):
        for nome, valor in (("Grand total", 40), ("Supplier SUM", 54), ("Store total", 39),
                            ("Região SUM", 28), ("Norte Total", 28), ("Total Serra", 11)):
            with self.subTest(nome=nome):
                linhas = [("Supplier", "Total mercadorias"), ("Serra", 11)]
                if valor != 11:
                    linhas.append(("Lago", 17))
                linhas.append((nome, valor))
                _, rel = self.ler(self.arquivo("rodape.csv", linhas), "COMPRAS")
                self.assertEqual(rel["decisao"], "RECUSADO", rel)

    def test_total_de_categoria_loja_e_data_nao_cria_produto_na_curva(self):
        cab = ("Identificador do artigo", "Designação", "Unidades comercializadas", "Montante das vendas")
        base = [("A01", "Pote de vidro", 2, "12,00"), ("B02", "Garrafa", 3, "14,00")]
        for rotulo in ("Total da categoria", "Total da loja", "Total do dia 02/09/2026"):
            with self.subTest(rotulo=rotulo):
                caminho = self.arquivo("subtotal.csv", [cab, *base, ("", rotulo, 5, "26,00")])
                bruto, rel = self.ler(caminho, "VENDAS")
                if rel["decisao"] != "RECUSADO":
                    df = etl._vendas_do_bruto(bruto, "vendas", plano=rel["plano"])
                    self.assertEqual(list(df["produto"]), ["Pote de vidro", "Garrafa"])
                    self.assertEqual(df["valor_venda"].sum(), 26)

    def test_pagamento_cancelado_e_distinto_da_operacao_cancelada(self):
        cab = ("Identificador do artigo", "Designação", "Unidades comercializadas", "Montante das vendas",
               "Status do pagamento", "Situação")
        linhas = [("01", "Pote com tampa", 2, "12,00", "Cancelado", "Normal"),
                  ("02", "Copo alto", 3, "15,00", "Pago", "Cancelada")]
        caminho = self.arquivo("situacao.csv", [cab, *linhas])
        bruto, plano = self.aprovado(caminho, "VENDAS")
        df = etl._vendas_do_bruto(bruto, "situacao", plano=plano)
        self.assertEqual(list(df["produto"]), ["Pote com tampa"])
        self.assertEqual(df["valor_venda"].sum(), 12)

    def test_ultima_situacao_e_conferida_depois_da_amostra(self):
        cab = ("Product Code", "Item description", "Qty sold", "Unit Price", "Sales amount", "Situação")
        base = [("A01", "Mesa", 2, 11, 22, "Normal")] * motor._AMOSTRA
        linhas = [cab, *base, ("A02", "Cadeira", 3, 11, 33, "Anulada")]
        _, rel = self.ler(self.arquivo("situacao-tardia.csv", linhas), "VENDAS")
        self.assertEqual(rel["decisao"], "RECUSADO", rel)
        self.assertIn("não aplicaria esse efeito", rel["mensagem"])


if __name__ == "__main__":
    unittest.main()

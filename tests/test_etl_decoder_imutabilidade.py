"""Provas de leitura sem efeitos do decoder e da liberação de bytes pela Baia."""

from contextlib import ExitStack, closing
from copy import deepcopy
from datetime import date
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from openpyxl import load_workbook
from pandas.testing import assert_frame_equal

from motor_etl import etl_decoder
from motor_etl import etl_processor
from motor_etl.etl_decoder_contrato import plano_valido
from motor_etl.etl_erros import CODIGO_INFRAESTRUTURA, ETLInputError
from motor_etl.etl_inputs import read_raw, validate_input
from motor_etl.etl_limits import ETLLimits, using_limits
from motor_etl.etl_runtime import planos_do_calculo, run_calculation, run_validation
from motor_etl.etl_uploads import ler_upload_validado
from motor_etl.security_gatekeeper import NOME_LIBERADO
from tests.deploy_support import AUDIT_TMP
from tests.etl_equivalence_support import write_csv, write_xlsx


PERIODO = ("Período: 01/10/2026 a 31/10/2026",)
TITULOS_VENDA = ("CDPR", "DSMC", "QNTVND", "MNTVD", "Data da venda")
TITULOS_COMPRA = ("Product Code", "Supplier", "Item description", "Unidades adquiridas",
                  "Total mercadorias", "Data da compra")
VENDAS = [
    ("0007", "Café especial; 250 g", 2, "21,20", "05/10/2026"),
    ("0002", "Xícara azul", 3, "36,60", "03/10/2026"),
    ("0007", "Café especial; 250 g", 1, "10,60", "13/10/2026"),
]
COMPRAS = [
    ("0007", "Distribuidora L", "Café especial; 250 g", 2, 12.25, date(2026, 10, 5)),
    ("0002", "Fornecedora A", "Xícara azul", 3, 15.50, date(2026, 10, 3)),
    ("0007", "Distribuidora L", "Café especial; 250 g", 5, 32.50, date(2026, 10, 13)),
]
MAPAS = {
    "VENDAS": {"codigo": 0, "produto": 1, "quantidade": 2, "valor_venda": 3},
    "COMPRAS": {"codigo": 0, "fornecedor": 1, "produto": 2, "qtde_comprada": 3,
                "produtos_total": 4, "data": 5},
}


def _sha(conteudo):
    return hashlib.sha256(conteudo).hexdigest()


def _caso_adversarial(id_caso):
    evidencias = Path(__file__).parent / "fixtures" / "decoder_casos_adversariais.json"
    casos = json.loads(evidencias.read_text(encoding="utf-8"))["casos"]
    return next(caso for caso in casos if caso["id"] == id_caso)


class DecoderImutabilidadeTests(unittest.TestCase):
    def setUp(self):
        AUDIT_TMP.mkdir(exist_ok=True)
        pasta = self.enterContext(tempfile.TemporaryDirectory(prefix="decoder-imutavel-", dir=AUDIT_TMP))
        self.pasta = Path(pasta)
        self.limits = ETLLimits()
        self.enterContext(using_limits(self.limits))

    def _relatorios(self):
        csv = write_csv(self.pasta / "vendas.csv", [PERIODO, TITULOS_VENDA, *VENDAS])
        xlsx = write_xlsx(self.pasta / "compras.xlsx", [
            ("Capa", [("Exportação sintética",)]),
            ("Compras", [TITULOS_COMPRA, *COMPRAS]),
        ])
        with closing(load_workbook(xlsx)) as livro:
            livro.properties.title = "Relatório original com dados tipados"
            planilha = livro["Compras"]
            planilha.freeze_panes = "A2"
            planilha["E2"].number_format = '#,##0.00'
            planilha["F2"].number_format = "dd/mm/yyyy"
            livro.save(xlsx)
        return csv, xlsx

    @staticmethod
    def _pedido(tipo):
        return {"tipo": tipo, "memoria": [], "biblioteca": {}}

    def _snapshot(self, caminho):
        return (caminho.read_bytes(), read_raw(str(caminho), self.limits),
                validate_input(str(caminho), caminho.suffix, self.limits))

    def _assert_arquivo_intacto(self, caminho, antes):
        conteudo, matriz, metadados = self._snapshot(caminho)
        self.assertEqual(_sha(conteudo), _sha(antes[0]))
        self.assertEqual(conteudo, antes[0])
        assert_frame_equal(matriz, antes[1], check_exact=True)
        self.assertEqual(matriz.attrs, antes[1].attrs)
        self.assertEqual(metadados, antes[2])

    def test_decoder_so_entrega_o_plano_e_nao_chama_validacao_financeira(self):
        from motor_etl import etl_validacao_comercial

        operacoes = {
            etl_processor: (
                "_vendas_do_bruto", "_compras_do_bruto", "_calcular_kpis_local",
                "_filtrar_linhas_validas", "_linhas_filtradas_do_relatorio",
                "_situacao_das_linhas", "_aplicar_situacao_das_vendas", "_consolidar_compras",
            ),
            # Toda conferência de valores (q × u, somas, rodapés, situação) é da validação comercial do ETL.
            etl_validacao_comercial: tuple(
                nome for nome, objeto in vars(etl_validacao_comercial).items()
                if callable(objeto) and getattr(objeto, "__module__", None) == etl_validacao_comercial.__name__
            ),
        }
        self.assertIn("relacao_total", operacoes[etl_validacao_comercial])
        for tipo, caminho in zip(MAPAS, self._relatorios()):
            with self.subTest(tipo=tipo, extensao=caminho.suffix):
                antes = self._snapshot(caminho)
                matriz = read_raw(str(caminho), self.limits)
                atributos = deepcopy(matriz.attrs)
                with ExitStack() as bloqueios:
                    for modulo, funcoes in operacoes.items():
                        for funcao in funcoes:
                            if hasattr(modulo, funcao):
                                nome = f"{modulo.__name__}.{funcao}"
                                bloqueios.enter_context(patch.object(
                                    modulo, funcao, side_effect=AssertionError(f"Decoder chamou {nome}"),
                                ))
                    resultado = etl_decoder.decodificar(matriz, self._pedido(tipo))

                self.assertEqual(resultado["decisao"], "APROVADO", resultado)
                plano = resultado["plano"]
                self.assertTrue(plano_valido(plano, tipo, matriz.shape[1]))
                self.assertEqual(plano["mapa"], MAPAS[tipo])
                self.assertEqual(plano["linha"], 1 if tipo == "VENDAS" else 0)
                self.assertFalse({
                    "template", "matriz", "kpis", "coerencia", "linhas_selecionadas", "validacao_comercial",
                } & resultado.keys())
                assert_frame_equal(matriz, antes[1], check_exact=True)
                self.assertEqual(matriz.attrs, atributos)
                self._assert_arquivo_intacto(caminho, antes)
                self.assertFalse(caminho.with_name(NOME_LIBERADO + caminho.suffix).exists())

    def test_worker_reutiliza_planos_e_mantem_csv_e_xlsx_integrais(self):
        csv, xlsx = self._relatorios()
        arquivos = {"VENDAS": csv, "COMPRAS": xlsx}
        originais = {tipo: self._snapshot(caminho) for tipo, caminho in arquivos.items()}
        planos = {}
        for tipo, caminho in arquivos.items():
            with self.subTest(tipo=tipo):
                triagem = run_validation(str(caminho), caminho.suffix, self.limits,
                                         compilador=self._pedido(tipo))
                self.assertEqual(triagem["liberado"], "original", triagem)
                self.assertEqual(triagem["sha256_liberado"], _sha(originais[tipo][0]))
                self.assertEqual((triagem["linhas"], triagem["colunas"]), originais[tipo][1].shape)
                relatorio = triagem["compilador"]
                self.assertEqual(relatorio["validacao_comercial"], "APROVADO")
                plano = relatorio["plano"]
                self.assertEqual(plano["mapa"], MAPAS[tipo])
                self.assertFalse(caminho.with_name(NOME_LIBERADO + caminho.suffix).exists())
                planos[tipo] = {"sha256": triagem["sha256_liberado"], "plano": plano}

        vendas_nativas = write_csv(self.pasta / "vendas-nativas.csv", [
            PERIODO, ("Código", "Produto", "Quantidade", "Valor total", "Data da venda"), *VENDAS,
        ])
        compras_nativas = write_xlsx(self.pasta / "compras-nativas.xlsx", [
            ("Compras", [
                ("Código", "Fornecedor", "Produto", "Qtde comprada", "Total mercadorias", "Data da compra"),
                *COMPRAS,
            ]),
        ])
        referencia = run_calculation(str(vendas_nativas), str(compras_nativas), self.limits)
        with planos_do_calculo(planos):
            resultado = run_calculation(str(csv), str(xlsx), self.limits)
        self.assertEqual(resultado, referencia)
        self.assertEqual(resultado.kpis["periodo_base_inicio"], date(2026, 10, 1))

        for tipo, caminho in arquivos.items():
            self._assert_arquivo_intacto(caminho, originais[tipo])
        with closing(load_workbook(xlsx)) as livro:
            self.assertEqual(livro.sheetnames, ["Capa", "Compras"])
            self.assertEqual(livro.properties.title, "Relatório original com dados tipados")
            planilha = livro["Compras"]
            self.assertEqual(planilha.freeze_panes, "A2")
            self.assertEqual(planilha["A2"].value, "0007")
            self.assertEqual(planilha["E2"].number_format, '#,##0.00')
            self.assertEqual(planilha["F2"].number_format, "dd/mm/yyyy")
            self.assertEqual(planilha["F2"].value.date(), date(2026, 10, 5))

    def test_baia_sanitiza_sem_substituir_o_original_ou_renomear_titulos(self):
        csv = write_csv(self.pasta / "com-expressao.csv", [("=1+1",), TITULOS_VENDA, *VENDAS])
        xlsx = write_xlsx(self.pasta / "com-formula.xlsx", [
            ("Vendas", [TITULOS_VENDA, ("0007", "Café especial; 250 g", 2, "=2*10.6", "05/10/2026"), *VENDAS[1:]]),
        ], cached_values={"xl/worksheets/sheet1.xml": {"D2": 21.2}})
        recebido = xlsx.read_bytes()
        with self.assertRaises(ETLInputError) as erro:
            run_validation(str(xlsx), ".xlsx", self.limits, compilador=self._pedido("VENDAS"))
        self.assertEqual(erro.exception.code, "somente_valores")
        self.assertEqual(recebido, xlsx.read_bytes())
        self.assertFalse(xlsx.with_name(NOME_LIBERADO + ".xlsx").exists())
        # Em uma reexportação sem fórmulas, a proteção contra conteúdo
        # ativo e a conferência do mapa ainda precisam funcionar.
        from tests.test_security_gatekeeper import com_conteudo_ativo
        xlsx = write_xlsx(self.pasta / "valores.xlsx", [
            ("Vendas", [TITULOS_VENDA, ("0007", "Café especial; 250 g", 2, 21.2, "05/10/2026"), *VENDAS[1:]]),
        ])
        xlsx.write_bytes(com_conteudo_ativo(xlsx.read_bytes()))
        for caminho in (csv, xlsx):
            with self.subTest(extensao=caminho.suffix):
                antes = self._snapshot(caminho)
                triagem = run_validation(str(caminho), caminho.suffix, self.limits,
                                         compilador=self._pedido("VENDAS"))
                self.assertEqual(triagem["liberado"], "copia_neutralizada", triagem)
                liberado = caminho.with_name(NOME_LIBERADO + caminho.suffix)
                self.assertEqual(triagem["sha256_liberado"], _sha(liberado.read_bytes()))
                self.assertNotEqual(triagem["sha256_liberado"], _sha(antes[0]))
                releitura = read_raw(str(liberado), self.limits)
                assert_frame_equal(releitura, antes[1], check_exact=True)
                plano = triagem["compilador"]["plano"]
                self.assertEqual(plano["mapa"], MAPAS["VENDAS"])
                self.assertEqual(tuple(releitura.iloc[plano["linha"]]), TITULOS_VENDA)
                self._assert_arquivo_intacto(caminho, antes)
                if caminho == csv:
                    self.assertGreater(triagem["celulas_neutralizadas"], 0)
                    self.assertEqual(releitura.iloc[0, 0], "'=1+1")
                else:
                    self.assertTrue(triagem["achados"])
                    with closing(load_workbook(caminho)) as original, closing(load_workbook(liberado)) as copia:
                        self.assertEqual(original.active["D2"].data_type, "n")
                        self.assertNotEqual(copia.active["D2"].data_type, "f")
                        self.assertEqual(str(copia.active["D2"].value), "21.2")

    def test_emissao_identifica_data_das_compras_sem_preencher_celulas_vazias(self):
        caso = _caso_adversarial("26")
        cabecalho, separador, corpo = caso["csv"].partition("\n")
        pedido = self._pedido("COMPRAS")
        for titulo in ("Emissão", "Issued"):
            with self.subTest(titulo=titulo):
                caminho = self.pasta / "emissao.csv"
                caminho.write_text(cabecalho.replace("Emissão", titulo) + separador + corpo,
                                   encoding="utf-8", newline="")
                antes = self._snapshot(caminho)
                matriz = antes[1].copy(deep=True)
                resultado = etl_decoder.decodificar(matriz, pedido)
                self.assertEqual(resultado["decisao"], "APROVADO", resultado)
                self.assertEqual(resultado["plano"]["mapa"]["data"], 2)
                assert_frame_equal(matriz, antes[1], check_exact=True)
                self.assertEqual(matriz.attrs, antes[1].attrs)
                self._assert_arquivo_intacto(caminho, antes)

                matriz.iloc[1:, 2] = [str(i) for i in range(1, len(matriz))]
                numeros = matriz.copy(deep=True)
                apos = etl_decoder.decodificar(matriz, pedido)
                self.assertEqual(apos["plano"], resultado["plano"])
                assert_frame_equal(matriz, numeros, check_exact=True)
                self.assertEqual(matriz.attrs, numeros.attrs)

    def test_upload_exige_aprovacao_comercial_mesmo_com_plano_e_hash_corretos(self):
        caminho = write_csv(self.pasta / "vendas.csv", [TITULOS_VENDA, *VENDAS])
        original, matriz, _ = self._snapshot(caminho)
        pedido = self._pedido("VENDAS")
        semantica = etl_decoder.decodificar(matriz, pedido)
        self.assertEqual(semantica["decisao"], "APROVADO")
        self.assertTrue(plano_valido(semantica["plano"], "VENDAS", matriz.shape[1]))
        triagem = {
            "compilador": semantica,
            "liberado": "original",
            "sha256_liberado": _sha(original),
        }

        for relatorio in (semantica, {**semantica, "validacao_comercial": "RECUSADO"}):
            with patch("motor_etl.etl_uploads.run_validation", return_value={**triagem, "compilador": relatorio}):
                with self.assertRaises(ETLInputError) as capturado:
                    ler_upload_validado(io.BytesIO(original), "csv", self.limits, compilacao={"pedido": pedido})
                self.assertEqual(capturado.exception.code, CODIGO_INFRAESTRUTURA)

        aprovacao = {**semantica, "validacao_comercial": "APROVADO"}
        with patch("motor_etl.etl_uploads.run_validation", return_value={**triagem, "compilador": aprovacao}):
            self.assertEqual(
                ler_upload_validado(io.BytesIO(original), "csv", self.limits, compilacao={"pedido": pedido}),
                (original, triagem["sha256_liberado"]),
            )

    def test_mapa_semanticamente_correto_nao_libera_caso_57_na_baia(self):
        caso = _caso_adversarial("57")
        caminho = self.pasta / "subtotal-como-custo.csv"
        caminho.write_text(caso["csv"], encoding="utf-8", newline="")
        antes = self._snapshot(caminho)
        pedido = self._pedido("COMPRAS")

        semantica = etl_decoder.decodificar(antes[1], pedido)
        self.assertEqual(semantica["decisao"], "APROVADO", semantica)
        self.assertEqual(semantica["plano"]["mapa"],
                         {"fornecedor": 0, "produto": 1, "qtde_comprada": 2, "custo_unitario": 3})

        triagem = run_validation(str(caminho), caminho.suffix, self.limits, compilador=pedido)
        self.assertEqual(triagem["liberado"], "recusado", triagem)
        self.assertEqual(triagem["compilador"]["decisao"], "RECUSADO")
        self.assertEqual(triagem["compilador"]["validacao_comercial"], "RECUSADO")
        self.assertEqual(triagem["compilador"]["plano"], semantica["plano"])
        self.assertFalse(caminho.with_name(NOME_LIBERADO + caminho.suffix).exists())
        self._assert_arquivo_intacto(caminho, antes)

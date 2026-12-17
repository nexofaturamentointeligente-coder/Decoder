"""Onda 2: ETL resiliente e proteção de dados.

  1. Motor: cada arquivo do cálculo mensal é lido uma vez (o período sai da mesma matriz) e as
     normalizações textuais puras têm cache limitado (8.192 entradas, textos de até 128 caracteres).
  2. Processo isolado: result.json gravado de uma vez (parcial nunca vale) e falha do servidor (o processo não
     entregou resultado: morto antes de gravar, encerrado com erro, disco, motor que não carrega) separada do erro do
     arquivo e da saída inválida (resultado ilegível ou fora do protocolo continua recusa "worker"); no
     reprocessamento do admin ela não marca ERRO nem troca o último resultado.
  3. Entrada: planilha só com cabeçalho ou com cabeçalho e total é recusada na triagem (no processo
     isolado), e disco cheio ao receber o envio responde 503 com Retry-After.
  4. Sala de espera da vaga única: por ordem de chegada, capacidade definida (1 por empresa), com prazo;
     quem espera não segura conexão do banco; a recusa não desconta a cota de envios.
"""
from dataclasses import asdict
from datetime import date
import errno
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from flask import request

from tests.deploy_support import DeployTestCase, ROOT
from tests.test_trava_pdv import TravaPdvCase
from . import test_auth_tokens_security as token_cases
from . import test_session_revocation_security as session_cases

VENDAS_COM_PERIODO = ("Relatorio de Vendas\nPeriodo: 01/10/2025 a 31/10/2025\nCodigo;Produto;Qtde;Valor Total\n"
                      "1;CAFE 500G;10;100,00\n2;ACUCAR 1KG;5;25,50\n3;CAFE 500G;2;20,00\n")
VENDAS_SEM_PERIODO = "Codigo;Produto;Qtde;Valor Total\n1;CAFE 500G;10;100,00\n2;ACUCAR 1KG;5;25,50\n"
COMPRAS_COM_PERIODO = ("Relatorio de Compras\nPeriodo: 01/09/2025 a 30/09/2025\n"
                       "Fornecedor;Nota Fiscal;Data Entrada;Valor Total\nALFA;123;05/09/2025;500,00\n")
# A massa de cabeçalho é reutilizada em competências diferentes. Uma data fixa
# de setembro na linha contradiz a origem de todas as outras competências.
COMPRAS_SEM_PERIODO = "Fornecedor;Nota Fiscal;Data Entrada;Valor Total\nALFA;123;;500,00\n"


def _pasta(caso):
    trabalho = tempfile.TemporaryDirectory(prefix="nexo-onda2-")
    caso.addCleanup(trabalho.cleanup)
    return Path(trabalho.name)


# =============================================================================
# 1. Motor
# =============================================================================
class CacheTextualTests(unittest.TestCase):
    AMOSTRAS = ["Café Pilão 500g", "AÇÚCAR  REFINADO 1KG", "  produto—especial  ", "x" * 128, "y" * 129, "",
                "0001234", "ÇÃO", "﻿BOM\xa0NBSP\tTAB", "Ñandú", "nan"]
    NAO_TEXTO = [None, 12.0, 7, float("nan")]

    def funcoes(self):
        from motor_etl import etl_processor as motor
        return (motor._strip_acentos, motor._norm_chave, motor._normalizar_produto,
                motor.normalizar_codigo_do_produto)

    def test_mesma_saida_do_calculo_sem_cache_e_so_textos_curtos_entram(self):
        for funcao in self.funcoes():
            with self.subTest(funcao=funcao.__name__):
                self.assertEqual(funcao.cache_info().maxsize, 8192)
                funcao.cache_clear()
                for valor in self.AMOSTRAS + self.NAO_TEXTO:
                    esperado = funcao.sem_cache(valor)
                    self.assertEqual(funcao(valor), esperado)
                    self.assertEqual(funcao(valor), esperado)  # a segunda vem do cache, se couber nele
                curtos = {valor for valor in self.AMOSTRAS if len(valor) <= 128}
                self.assertEqual(funcao.cache_info().currsize, len(curtos))

    def test_subclasse_de_str_nao_entra_no_cache(self):
        class Texto(str):
            pass
        from motor_etl import etl_processor as motor
        motor._normalizar_produto.cache_clear()
        self.assertEqual(motor._normalizar_produto(Texto("Café")), "CAFE")
        self.assertEqual(motor._normalizar_produto.cache_info().currsize, 0)

    def test_memoria_limitada_mesmo_com_um_texto_diferente_em_cada_celula(self):
        from motor_etl import etl_processor as motor
        motor._normalizar_produto.cache_clear()
        for indice in range(9000):
            motor._normalizar_produto(f"produto {indice}")
        self.assertEqual(motor._normalizar_produto.cache_info().currsize, 8192)
        motor._normalizar_produto.cache_clear()


class LeituraUnicaTests(unittest.TestCase):
    def _csv(self, pasta, nome, texto):
        caminho = pasta / nome
        caminho.write_text(texto, encoding="utf-8")
        return str(caminho)

    def _calcular(self, vendas, compras):
        from motor_etl import etl_processor as motor
        pasta = _pasta(self)
        caminhos = (self._csv(pasta, "vendas.csv", vendas), self._csv(pasta, "compras.csv", compras))
        with patch.object(motor, "_ler_bruto", side_effect=motor._ler_bruto) as leitura:
            resultado = motor._calcular_kpis_local(*caminhos)
        return resultado.kpis, [chamada.args[0] for chamada in leitura.call_args_list], caminhos

    def test_cada_arquivo_e_lido_uma_vez_e_o_periodo_sai_da_mesma_matriz(self):
        compras = COMPRAS_COM_PERIODO.replace("30/09", "31/10").replace("/09/", "/10/")
        kpis, lidos, caminhos = self._calcular(VENDAS_COM_PERIODO, compras)
        self.assertEqual(lidos, list(caminhos))
        self.assertEqual((kpis["periodo_base_inicio"], kpis["periodo_base_fim"]), (date(2025, 10, 1), date(2025, 10, 31)))

    def test_bloqueia_outro_mes_ano_ou_intervalo_parcial(self):
        from motor_etl.etl_erros import ETLValidationError
        for periodo in ("01/09/2025 a 30/09/2025", "01/10/2026 a 31/10/2026",
                        "01/10/2025 a 30/10/2025", "02/10/2025 a 31/10/2025"):
            compras = COMPRAS_COM_PERIODO.replace("01/09/2025 a 30/09/2025", periodo)
            with self.subTest(periodo=periodo), self.assertRaises(ETLValidationError) as recusa:
                self._calcular(VENDAS_COM_PERIODO, compras)
            self.assertEqual(recusa.exception.code, "periodos_incompativeis")

    def test_periodo_em_celulas_separadas_iso_e_competencia(self):
        for anuncio in ("Período;01/10/25;a;31/10/25", "Period: 2025-10-01 to 2025-10-31",
                        "Período: 10/2025"):
            with self.subTest(anuncio=anuncio):
                compras = anuncio + "\n" + COMPRAS_SEM_PERIODO
                kpis, lidos, caminhos = self._calcular(VENDAS_COM_PERIODO, compras)
                self.assertEqual(lidos, list(caminhos))
                self.assertEqual(kpis["periodo_base_fim"], date(2025, 10, 31))

    def test_periodo_separado_incompativel_ou_com_data_invalida(self):
        from motor_etl.etl_erros import ETLValidationError
        for anuncio, codigo in (("Período;01/09/25;a;30/09/25", "periodos_incompativeis"),
                                ("Período: 01/10/25 a 32/10/25", "periodo_invalido"),
                                ("Período: 09/2025 a 10/2025", "periodos_incompativeis")):
            with self.subTest(anuncio=anuncio), self.assertRaises(ETLValidationError) as recusa:
                self._calcular(VENDAS_COM_PERIODO, anuncio + "\n" + COMPRAS_SEM_PERIODO)
            self.assertEqual(recusa.exception.code, codigo)

    def test_competencia_e_intervalos_do_cabecalho_nao_se_confundem_com_emissao(self):
        from motor_etl.etl_erros import ETLValidationError
        for aviso in ("Competência: 09/2025", "Mês de referência: 09/2025", "Período: 01-09-2025 a 30-09-2025",
                      "Data inicial: 01/09/2025;Data final: 30/09/2025", "Período: 09/2025 | Emitido em 31/10/2025"):
            with self.subTest(aviso=aviso):
                with self.assertRaises(ETLValidationError) as recusa:
                    self._calcular(VENDAS_COM_PERIODO, aviso + "\n" + COMPRAS_SEM_PERIODO)
                self.assertEqual(recusa.exception.code, "periodos_incompativeis")
        for aviso in ("Período: 10/2025 | Emitido em 01/11/2025", "Competência: 10/2025",
                      "Data inicial;01/10/2025;Data final;31/10/2025"):
            with self.subTest(aviso=aviso):
                kpis, lidos, caminhos = self._calcular(VENDAS_SEM_PERIODO, aviso + "\n" + COMPRAS_SEM_PERIODO)
                self.assertEqual(lidos, list(caminhos))
                self.assertEqual((kpis["periodo_base_inicio"], kpis["periodo_base_fim"]),
                                 (date(2025, 10, 1), date(2025, 10, 31)))

    def test_competencia_por_extenso_iso_e_intervalo_de_emissao(self):
        from motor_etl.etl_erros import ETLValidationError
        for aviso in ("Competência: setembro de 2025", "Período: Set/25", "Competência;2025-09",
                      "Data inicial: 01/09/2025\nData final: 30/09/2025",
                      "Período de emissão: 01/09/2025 a 30/09/2025 | Impresso em 03/10/2025"):
            with self.subTest(aviso=aviso):
                with self.assertRaises(ETLValidationError) as recusa:
                    self._calcular(VENDAS_COM_PERIODO, aviso + "\n" + COMPRAS_SEM_PERIODO)
                self.assertEqual(recusa.exception.code, "periodos_incompativeis")
        for aviso, inicio, fim in (
            ("Competência;fevereiro de 2024", date(2024, 2, 1), date(2024, 2, 29)),
            ("Período: jan/26 a março/2026", date(2026, 1, 1), date(2026, 3, 31)),
            ("Período: 2025-09 a 2025-10", date(2025, 9, 1), date(2025, 10, 31)),
            ("Data Inicial;10/11/25\nData Final;12/11/25", date(2025, 11, 10), date(2025, 11, 12)),
        ):
            with self.subTest(aviso=aviso):
                kpis, lidos, caminhos = self._calcular(VENDAS_SEM_PERIODO, aviso + "\n" + COMPRAS_SEM_PERIODO)
                self.assertEqual(lidos, list(caminhos))
                self.assertEqual((kpis["periodo_base_inicio"], kpis["periodo_base_fim"]), (inicio, fim))

    def test_jan_a_mar_nao_vira_marco_e_o_periodo_anual_nao_e_ignorado(self):
        from motor_etl.etl_erros import ETLValidationError
        vendas = "Período: 01/03/25 a 31/03/25\n" + VENDAS_SEM_PERIODO
        for aviso in ("Período: jan a mar de 2025", "Período;Janeiro;até;março/2025",
                      "Período: 1º trimestre de 2025", "Período: 2025", "Competência: 03/26",
                      "Período de 01.01.2025 a 31.03.2025"):
            with self.subTest(aviso=aviso):
                with self.assertRaises(ETLValidationError) as recusa:
                    self._calcular(vendas, aviso + "\n" + COMPRAS_SEM_PERIODO)
                self.assertEqual(recusa.exception.code, "periodos_incompativeis")

    def test_intervalo_com_um_ano_declarado_competencia_curta_e_ano_completo(self):
        for aviso, inicio, fim in (
            ("Período: jan a mar de 2025", date(2025, 1, 1), date(2025, 3, 31)),
            ("Período;Janeiro;até;março/2025", date(2025, 1, 1), date(2025, 3, 31)),
            ("Período: 1º trimestre de 2025", date(2025, 1, 1), date(2025, 3, 31)),
            ("Período: 4º trimestre/2026", date(2026, 10, 1), date(2026, 12, 31)),
            ("Período: 2025 | Emitido em 03/03/26", date(2025, 1, 1), date(2025, 12, 31)),
            ("Período;2024", date(2024, 1, 1), date(2024, 12, 31)),
            ("Competência: 02/24", date(2024, 2, 1), date(2024, 2, 29)),
            ("Período de 01.01.25 a 31.03.25", date(2025, 1, 1), date(2025, 3, 31)),
        ):
            with self.subTest(aviso=aviso):
                kpis, lidos, caminhos = self._calcular(VENDAS_SEM_PERIODO, aviso + "\n" + COMPRAS_SEM_PERIODO)
                self.assertEqual(lidos, list(caminhos))
                self.assertEqual((kpis["periodo_base_inicio"], kpis["periodo_base_fim"]), (inicio, fim))

    def test_intervalos_no_titulo_do_relatorio_ou_na_linha_seguinte_tambem_bloqueiam(self):
        from motor_etl.etl_erros import ETLValidationError
        for anuncio in ("Relatório de compras de 01/09/2025 a 30/09/2025",
                        "Compras: 01/09/2025 a 30/09/2025", "Período\n01/09/2025 a 30/09/2025",
                        "De: 01/09/2025 até: 30/09/2025", "De;01/09/2025;Até;30/09/2025",
                        "01/09/2025 - 30/09/2025", "Período: 2025/09/01 a 2025/09/30",
                        "Mês/Ano: 09/2025", "Compras de Setembro de 2025", "Compras referentes a 09/2025",
                        "Setembro 2025", "Data de início: 01/09/2025\nData de fim: 30/09/2025",
                        "Período do relatório;de 01/09/2025 a 30/09/2025"):
            with self.subTest(anuncio=anuncio):
                with self.assertRaises(ETLValidationError) as recusa:
                    self._calcular(VENDAS_COM_PERIODO, anuncio + "\n" + COMPRAS_SEM_PERIODO)
                self.assertEqual(recusa.exception.code, "periodos_incompativeis")

    def test_dias_e_meses_incompletos_nao_viram_o_mes_inteiro_ou_o_ultimo_dia(self):
        casos = (
            ("Relatório de Vendas por Produto - 03/09/2025 até 16/10/2025", (9, 3), (10, 16)),
            ("Período:\n03/09/2025;16/10/2025", (9, 3), (10, 16)),
            ("Período: 03/09 a 16/10/2025", (9, 3), (10, 16)),
            ("Período: 3 de setembro a 16 de outubro de 2025", (9, 3), (10, 16)),
            ("Período: 3 de setembro de 2025 a 16 de outubro de 2025", (9, 3), (10, 16)),
            ("Período: 2 até 14 de outubro de 2025", (10, 2), (10, 14)),
            ("Período: 01/09/2025 a 30/09/2025 | Emissão: 01/10/2025", (9, 1), (9, 30)),
        )
        for anuncio, de, ate in casos:
            with self.subTest(anuncio=anuncio):
                kpis, lidos, caminhos = self._calcular(anuncio + "\n" + VENDAS_SEM_PERIODO, COMPRAS_SEM_PERIODO)
                self.assertEqual(lidos, list(caminhos))
                self.assertEqual((kpis["periodo_base_inicio"], kpis["periodo_base_fim"]),
                                 (date(2025, *de), date(2025, *ate)))

    def test_data_isolada_validades_e_datas_de_impressao_nao_definem_relatorio(self):
        for anuncio in ("15/09/2025", "Contrato de 01/09/2025 a 30/09/2025",
                        "Validade: 01/09/2025 a 30/09/2025", "Emissão: 16/09/2025 - 17/09/2025",
                        "Compras impressas em 11/09/2025", "Relatório de compras\nEmissão: 15/09/2025",
                        "Relatório de Compras\nPeríodo: todos\nEmitido em setembro de 2025"):
            with self.subTest(anuncio=anuncio):
                kpis, _, _ = self._calcular(VENDAS_SEM_PERIODO, anuncio + "\n" + COMPRAS_SEM_PERIODO)
                self.assertEqual((kpis["periodo_base_inicio"], kpis["periodo_base_fim"]), (None, None))

    def test_valor_de_data_abaixo_do_rotulo_conserva_o_intervalo_completo(self):
        for anuncio, inicio, fim in (
                ("Data inicial:\n01/09/2025\nData final:\n30/09/2025", (9, 1), (9, 30)),
                ("Período:\n01/09/2025\naté\n30/09/2025", (9, 1), (9, 30)),
                ("Período: 01/09/2025 a\n30/09/2025", (9, 1), (9, 30)),
                ("Período:;2025;Loja 01", (1, 1), (12, 31)),
                ("Compras: 01/2025 a 03/2025", (1, 1), (3, 31)),
                ("Período anterior: 01/09/2025 a 30/09/2025\nPeríodo: 01/10/2025 a 31/10/2025", (10, 1), (10, 31))):
            with self.subTest(anuncio=anuncio):
                kpis, lidos, caminhos = self._calcular(VENDAS_SEM_PERIODO, anuncio + "\n" + COMPRAS_SEM_PERIODO)
                self.assertEqual(lidos, list(caminhos))
                self.assertEqual((kpis["periodo_base_inicio"], kpis["periodo_base_fim"]),
                                 (date(2025, *inicio), date(2025, *fim)))
        for aviso in ("Emissão:\nSetembro de 2025", "Data de impressão:\n01/10/2025 a 02/10/2025",
                      "Emissão:\nAgosto de 2025", "Emissão:\nDezembro de 2025"):
            with self.subTest(aviso=aviso):
                kpis, _, _ = self._calcular(VENDAS_SEM_PERIODO, aviso + "\n" + COMPRAS_SEM_PERIODO)
                self.assertEqual((kpis["periodo_base_inicio"], kpis["periodo_base_fim"]), (None, None))

    def test_dois_periodos_explicitos_conflitantes_no_mesmo_cabecalho_bloqueiam(self):
        from motor_etl.etl_erros import ETLValidationError
        titulo = "Período: 01/09/2025 a 30/09/2025\n"
        with self.assertRaises(ETLValidationError) as recusa:
            self._calcular(titulo + VENDAS_COM_PERIODO, COMPRAS_SEM_PERIODO)
        self.assertEqual(recusa.exception.code, "periodo_invalido")
        kpis, _, _ = self._calcular(VENDAS_SEM_PERIODO, titulo + COMPRAS_COM_PERIODO)
        self.assertEqual(kpis["periodo_base_fim"], date(2025, 9, 30))

    def test_data_de_emissao_ou_de_operacao_isolada_nao_declara_a_base(self):
        for aviso in ("Emissão: 14/10/2025", "Data da compra: 01/11/2025", "Período: todos | Emissão: 01/11/2025"):
            with self.subTest(aviso=aviso):
                kpis, _, _ = self._calcular(VENDAS_SEM_PERIODO, aviso + "\n" + COMPRAS_SEM_PERIODO)
                self.assertEqual((kpis["periodo_base_inicio"], kpis["periodo_base_fim"]), (None, None))

    def test_periodo_no_nome_de_um_produto_ou_fornecedor_nao_define_a_base(self):
        vendas = VENDAS_SEM_PERIODO.replace("CAFE 500G", "Caderno Período 09/2025")
        compras = COMPRAS_SEM_PERIODO.replace("ALFA", "Competência 11/2026")
        kpis, lidos, caminhos = self._calcular(vendas, compras)
        self.assertEqual(lidos, list(caminhos))
        self.assertEqual((kpis["periodo_base_inicio"], kpis["periodo_base_fim"]), (None, None))

    def test_data_de_entrada_fora_do_periodo_das_vendas_impede_o_fechamento(self):
        from motor_etl.etl_erros import ETLValidationError

        setembro = COMPRAS_SEM_PERIODO.replace("123;;", "123;05/09/2025;")
        with self.assertRaises(ETLValidationError) as recusa:
            self._calcular(VENDAS_COM_PERIODO, setembro)
        self.assertEqual(recusa.exception.code, "movimento_fora_do_periodo")
        outubro = setembro.replace("05/09", "05/10")
        kpis, _, _ = self._calcular(VENDAS_COM_PERIODO, outubro)
        self.assertEqual(kpis["total_comprado"], 500.0)

    def test_sem_periodo_nas_compras_vale_o_das_vendas(self):
        kpis, lidos, caminhos = self._calcular(VENDAS_COM_PERIODO, COMPRAS_SEM_PERIODO)
        self.assertEqual(lidos, list(caminhos))
        self.assertEqual((kpis["periodo_base_inicio"], kpis["periodo_base_fim"]), (date(2025, 10, 1), date(2025, 10, 31)))

    def test_sem_periodo_nas_vendas_vale_o_das_compras(self):
        kpis, lidos, caminhos = self._calcular(VENDAS_SEM_PERIODO, COMPRAS_COM_PERIODO)
        self.assertEqual(lidos, list(caminhos))
        self.assertEqual((kpis["periodo_base_inicio"], kpis["periodo_base_fim"]), (date(2025, 9, 1), date(2025, 9, 30)))

    def test_sem_periodo_em_nenhum_dos_dois(self):
        kpis, _, _ = self._calcular(VENDAS_SEM_PERIODO, COMPRAS_SEM_PERIODO)
        self.assertEqual((kpis["periodo_base_inicio"], kpis["periodo_base_fim"]), (None, None))


# =============================================================================
# 2. Processo isolado: gravação atômica e falha do servidor
# =============================================================================
class GravacaoAtomicaTests(unittest.TestCase):
    def test_resultado_gravado_de_uma_vez_sem_sobra_do_parcial(self):
        from motor_etl import etl_worker
        saida = _pasta(self) / "result.json"
        etl_worker._gravar_resultado(saida, b'{"ok": true, "result": {}}')
        self.assertEqual(saida.read_bytes(), b'{"ok": true, "result": {}}')
        self.assertFalse(saida.with_name("result.json.parcial").exists())

    def test_gravacao_interrompida_nunca_deixa_um_result_json(self):
        from motor_etl import etl_worker
        saida = _pasta(self) / "result.json"
        real = Path.write_bytes

        def disco_cheio_no_meio(caminho, dados):
            real(caminho, dados[: len(dados) // 2])  # metade gravada, como num disco que encheu
            raise OSError(errno.ENOSPC, "No space left on device")

        with patch.object(Path, "write_bytes", disco_cheio_no_meio), self.assertRaises(OSError):
            etl_worker._gravar_resultado(saida, b'{"ok": true, "result": {"campo": 1}}')
        self.assertFalse(saida.exists())  # só o parcial existe; o processo pai não o lê


class ResultadoDoProcessoIsoladoTests(unittest.TestCase):
    """O processo pai (etl_runtime._run_job) com um processo isolado de teste no lugar do worker."""

    def setUp(self):
        from motor_etl import etl_runtime
        self.runtime = etl_runtime
        varredura = patch.object(etl_runtime, "varrer_temporarios_orfaos", return_value=0)
        varredura.start()
        self.addCleanup(varredura.stop)
        self.pasta = _pasta(self)
        self.entrada = self.pasta / "sintetico.csv"
        self.entrada.write_text("produto;quantidade;faturamento\nSintético;1;10,00\n")

    def _rodar(self, corpo):
        from motor_etl.etl_limits import ETLLimits
        script = self.pasta / "worker_de_teste.py"
        script.write_text("import json, os, sys\nfrom pathlib import Path\noutput = Path(sys.argv[2])\n" + corpo + "\n")
        with patch.object(self.runtime, "_WORKER_PATH", script):
            return self.runtime.run_validation(str(self.entrada), ".csv", ETLLimits(timeout_seconds=30))

    def _assert_falha_do_servidor(self, corpo):
        from motor_etl.etl_erros import ETLInputError, MENSAGEM_INFRAESTRUTURA, eh_falha_de_infraestrutura
        with self.assertRaises(ETLInputError) as falha:
            self._rodar(corpo)
        self.assertEqual(falha.exception.code, "infra")
        self.assertEqual(falha.exception.safe_message, MENSAGEM_INFRAESTRUTURA)
        self.assertTrue(eh_falha_de_infraestrutura(falha.exception))

    def test_processo_morto_sem_resultado(self):
        self._assert_falha_do_servidor("os._exit(9)")

    def test_so_o_parcial_existe_quando_o_processo_morre_antes_da_troca_de_nome(self):
        self._assert_falha_do_servidor(
            "output.with_name(output.name + '.parcial').write_text(json.dumps({'ok': True, 'result': {}}))\n"
            "os._exit(9)")

    def _assert_saida_invalida(self, corpo):
        from motor_etl.etl_erros import ETLInputError, eh_falha_de_infraestrutura
        with self.assertRaises(ETLInputError) as falha:
            self._rodar(corpo)
        self.assertEqual(falha.exception.code, "worker")
        self.assertFalse(eh_falha_de_infraestrutura(falha.exception))

    def test_resultado_ilegivel_ou_fora_do_protocolo_continua_recusa_do_processamento(self):
        # Com a gravação atômica, o result.json só existe inteiro: ilegível não é interrupção.
        for corpo in ("output.write_text('{\"ok\": tr')", "output.write_text(json.dumps({'resultado': {}}))",
                      "output.write_text(json.dumps({'ok': True, 'result': []}))"):
            with self.subTest(corpo=corpo):
                self._assert_saida_invalida(corpo)

    def test_saida_com_erro_mesmo_tendo_gravado_ok(self):
        self._assert_falha_do_servidor("output.write_text(json.dumps({'ok': True, 'result': {}}))\nsys.exit(3)")

    def test_recusa_do_arquivo_continua_erro_do_arquivo(self):
        from motor_etl.etl_erros import ETLInputError, eh_falha_de_infraestrutura
        with self.assertRaises(ETLInputError) as falha:
            self._rodar("output.write_text(json.dumps({'ok': False, 'code': 'data', 'message': 'Sem colunas.'}))")
        self.assertEqual((falha.exception.code, falha.exception.safe_message), ("data", "Sem colunas."))
        self.assertFalse(eh_falha_de_infraestrutura(falha.exception))


class WorkerFalhaDoServidorTests(unittest.TestCase):
    """O etl_worker.py de verdade, num processo à parte, com a triagem trocada por uma falha."""

    def _rodar(self, efeito):
        from motor_etl.etl_limits import ETLLimits
        pasta = _pasta(self)
        entrada = pasta / "entrada.csv"
        entrada.write_text("Produto;Qtde;Valor Total\nCAFE;1;10,00\n", encoding="utf-8")
        pedido, saida = pasta / "request.json", pasta / "result.json"
        pedido.write_text(json.dumps({"operation": "validate", "paths": [str(entrada)], "extension": ".csv",
                                      "limits": asdict(ETLLimits())}))
        envoltorio = pasta / "envoltorio.py"
        envoltorio.write_text(
            "import errno, sys\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "from motor_etl import security_gatekeeper\n"
            "def falhar(*argumentos, **nomeados):\n"
            f"    {efeito}\n"
            "security_gatekeeper.triar = falhar\n"
            "from motor_etl import etl_worker\n"
            f"sys.argv = ['etl_worker.py', {str(pedido)!r}, {str(saida)!r}]\n"
            "raise SystemExit(etl_worker.main())\n")
        subprocess.run([sys.executable, "-I", "-B", str(envoltorio)], capture_output=True, timeout=180, check=False)
        self.assertFalse(saida.with_name("result.json.parcial").exists())
        return json.loads(saida.read_text())

    def test_disco_cheio_e_motor_que_nao_carrega_sao_falha_do_servidor(self):
        from motor_etl.etl_erros import MENSAGEM_INFRAESTRUTURA
        for efeito in ("raise OSError(errno.ENOSPC, 'No space left on device')",
                       "raise ImportError('motor indisponível')"):
            with self.subTest(efeito=efeito):
                envelope = self._rodar(efeito)
                self.assertEqual((envelope["ok"], envelope["code"], envelope["message"]),
                                 (False, "infra", MENSAGEM_INFRAESTRUTURA))

    def test_outro_oserror_continua_como_antes(self):
        envelope = self._rodar("raise OSError(errno.EACCES, 'acesso negado')")
        self.assertEqual((envelope["ok"], envelope["code"]), (False, "worker"))


class ReprocessamentoComFalhaDoServidorTests(TravaPdvCase):
    """No reprocessamento do admin, a falha do servidor não marca ERRO nem troca o último resultado."""

    def _estado(self):
        from models import IndicadorAnalise, UploadRelatorio
        from sqlalchemy import select
        self.db.session.expire_all()
        uploads = {u.tipo_relatorio: (u.status_processamento, u.hash_arquivo, u.mensagem_erro)
                   for u in self.db.session.scalars(select(UploadRelatorio).where(
                       UploadRelatorio.id_analise == self.analise_id))}
        indicador = self.db.session.scalar(select(IndicadorAnalise).where(
            IndicadorAnalise.id_analise == self.analise_id))
        valores = None if indicador is None else (indicador.faturamento_total, indicador.total_comprado)
        return self._analise().status_analise, uploads, valores

    def test_reabrir_sessao_apos_falha_preserva_versao_curva_e_novo_anexo(self):
        from sqlalchemy import event
        from sqlalchemy.exc import SQLAlchemyError

        from models import ConferenciaLote

        def estado():
            self.db.session.remove()
            analise = self._analise()
            return (self._estado(), analise.indicador.versao_processamento,
                    [(r.produto_nome, r.faturamento) for r in analise.curva_abc],
                    self.db.session.query(ConferenciaLote).count())

        self._enviar_e_processar("1.500,00")
        novo = "produto;quantidade;faturamento\nOutro;4;1.450,00\n".encode()
        self.assertEqual(self._enviar_admin(conteudo=novo, total="1.450,00").status_code, 302)
        antes = estado()
        self.assertEqual(antes[1], 1)
        self.assertEqual(antes[0][1]["VENDAS"][0], "PENDENTE")
        self.assertEqual(antes[0][2][0], 1500)
        for evento in ("after_flush", "release_savepoint", "before_commit"):
            with self.subTest(evento=evento):
                tentativas = []

                def falha(alvo, *args):
                    if evento == "before_commit" and alvo.in_nested_transaction():
                        return
                    if evento == "after_flush" and not alvo.in_nested_transaction():
                        return
                    tentativas.append(evento)
                    raise SQLAlchemyError("falha de gravação simulada")

                alvo = self.db.engine if evento == "release_savepoint" else self.db.session.session_factory
                event.listen(alvo, evento, falha)
                try:
                    self.assertEqual(self._processar().status_code, 302)
                finally:
                    event.remove(alvo, evento, falha)
                self.assertTrue(tentativas)
                self.assertEqual(estado(), antes)
        self.assertEqual(self._processar().status_code, 200)
        depois = estado()
        self.assertEqual((depois[0][2][0], depois[1], depois[2], depois[3]), (1450, 2, [("Outro", 1450)], 2))

    def test_falha_do_servidor_preserva_arquivos_e_ultimo_resultado(self):
        from motor_etl.etl_erros import ETLInputError, MENSAGEM_INFRAESTRUTURA
        self._enviar_e_processar("1.500,00")
        antes = self._estado()
        self.assertTrue(all(status == "PROCESSADO" for status, _, _ in antes[1].values()))
        self.assertIsNotNone(antes[2])
        for codigo in ("infra", "timeout"):
            with self.subTest(codigo=codigo):
                with patch("motor_etl.etl_regras.calcular_kpis_em_memoria",
                           side_effect=ETLInputError(codigo, MENSAGEM_INFRAESTRUTURA)):
                    resposta = self._processar()
                self.assertEqual(resposta.status_code, 302)
                self.assertEqual(self._estado(), antes)
                self.assertTrue(any("Falha temporária no processamento" in m for m in self._flashes(self.adm)))

    def test_erro_do_arquivo_continua_marcando_erro(self):
        from motor_etl.etl_erros import ETLInputError
        self._enviar_e_processar("1.500,00")
        antes = self._estado()
        with patch("motor_etl.etl_regras.calcular_kpis_em_memoria",
                   side_effect=ETLInputError("data", "Não foi possível identificar os dados essenciais.")):
            self._processar()
        status, uploads, valores = self._estado()
        self.assertEqual(status, "RELATORIO_RECEBIDO")
        self.assertTrue(all(estado == "ERRO" for estado, _, _ in uploads.values()))
        self.assertEqual(valores, antes[2])  # os indicadores anteriores continuam (SAVEPOINT)

    def test_disco_cheio_ao_preparar_o_arquivo_armazenado_e_falha_do_servidor(self):
        from infraestrutura import storage
        self._enviar_e_processar("1.500,00")
        antes = self._estado()
        with patch.object(storage.tempfile, "TemporaryDirectory",
                          side_effect=OSError(errno.ENOSPC, "No space left on device")):
            self.assertEqual(self._processar().status_code, 302)
        self.assertEqual(self._estado(), antes)

    def test_planilha_so_com_cabecalho_e_recusada_no_envio_e_o_arquivo_anterior_fica(self):
        from motor_etl import etl_runtime
        from motor_etl import etl_uploads
        with patch.object(etl_uploads, "run_validation", etl_runtime.run_validation), \
                patch.object(etl_runtime, "varrer_temporarios_orfaos", return_value=0):
            self.assertEqual(self._enviar_cliente().status_code, 302)
            antes = self._estado()[1]
            self.assertIn("VENDAS", antes)
            resposta = self._enviar_cliente(conteudo=b"Codigo;Produto;Qtde;Valor Total\n;TOTAL GERAL;0;0,00\n")
        self.assertEqual(resposta.status_code, 302)
        self.assertTrue(any("nenhuma linha de dados" in m for m in self._flashes(self.cli)))
        self.assertEqual(self._estado()[1], antes)


# =============================================================================
# 3. Entrada: planilha sem linhas de dados e disco cheio
# =============================================================================
class TriagemSemLinhasTests(unittest.TestCase):
    RECUSADOS = {
        "só o cabeçalho": "Codigo;Produto;Qtde;Valor Total\n",
        "cabeçalho e linhas vazias": "Codigo;Produto;Qtde;Valor Total\n;;;\n;;;\n",
        "cabeçalho e total": ("Relatorio de Vendas\nPeriodo: 01/10/2025 a 31/10/2025\nCodigo;Produto;Qtde;Valor Total\n"
                              ";TOTAL GERAL;0;0,00\n"),
        "cabeçalho, total e subtotal": "Produto;Qtde;Valor Total\nSubtotal;0;0,00\nTotal Geral;0;0,00\n",
    }
    ACEITOS = {
        "uma linha de dado": "Codigo;Produto;Qtde;Valor Total\n1;CAFE 500G;1;10,00\n",
        "dado e total": "Codigo;Produto;Qtde;Valor Total\n1;CAFE 500G;1;10,00\n;TOTAL GERAL;1;10,00\n",
        "só números": "Codigo;Produto;Qtde;Valor Total\n123;456;1;10,00\n",
        "data na primeira coluna": "Data;Produto;Qtde;Valor Total\n01/10/2025;CAFE 500G;1;10,00\n",
        "compras por fornecedor": "Fornecedor;Nota Fiscal;Valor Total\nALFA;1;10,00\n",
    }

    def _triar(self, conteudo, extensao="csv"):
        from motor_etl.etl_limits import ETLLimits
        from motor_etl import security_gatekeeper
        caminho = _pasta(self) / f"relatorio.{extensao}"
        if isinstance(conteudo, bytes):
            caminho.write_bytes(conteudo)
        else:
            caminho.write_text(conteudo, encoding="utf-8")
        return security_gatekeeper.triar(caminho, extensao, ETLLimits())

    def test_sem_linhas_de_dados_e_recusado_na_entrada(self):
        from motor_etl import security_gatekeeper
        for nome, conteudo in self.RECUSADOS.items():
            with self.subTest(nome=nome):
                with self.assertRaises(security_gatekeeper.SecurityGatekeeperError) as recusa:
                    self._triar(conteudo)
                self.assertEqual(recusa.exception.motivo, "sem_linhas_de_dados")
                self.assertIn(security_gatekeeper.ORIENTACAO_SEM_LINHAS, recusa.exception.safe_message)

    def test_qualquer_linha_que_possa_ser_dado_passa(self):
        for nome, conteudo in self.ACEITOS.items():
            with self.subTest(nome=nome):
                self.assertEqual(self._triar(conteudo)["liberado"], "original")

    def test_xlsx_so_com_cabecalho_e_recusado(self):
        from openpyxl import Workbook
        from motor_etl import security_gatekeeper
        pasta = Workbook()
        aba = pasta.active
        aba.append(["Codigo", "Produto", "Qtde", "Valor Total"])
        dados = io.BytesIO()
        pasta.save(dados)
        with self.assertRaises(security_gatekeeper.SecurityGatekeeperError) as recusa:
            self._triar(dados.getvalue(), "xlsx")
        self.assertEqual(recusa.exception.motivo, "sem_linhas_de_dados")


class DiscoCheioTests(DeployTestCase):
    def setUp(self):
        super().setUp()
        self.fixtures()

        def sem_espaco():
            raise OSError(errno.ENOSPC, "No space left on device")

        def acesso_negado():
            raise OSError(errno.EACCES, "Permission denied")

        self.app.add_url_rule("/__teste/disco", "teste_disco", sem_espaco)
        self.app.add_url_rule("/__teste/negado", "teste_negado", acesso_negado)
        self.app.config.update(TESTING=False, PROPAGATE_EXCEPTIONS=False)

    def test_disco_cheio_responde_503_com_retry_after(self):
        with patch.object(self.app.logger, "disabled", False), self.assertLogs(self.app.logger, "WARNING") as logs:
            resposta = self.client.get("/__teste/disco")
        self.assertEqual(resposta.status_code, 503)
        self.assertEqual(resposta.headers["Retry-After"], "30")
        corpo = resposta.get_data(as_text=True)
        self.assertIn("falta espaço temporário no servidor", corpo)
        self.assertNotIn("No space left", corpo)
        self.assertIn(f"errno={errno.ENOSPC}", "\n".join(logs.output))

    def test_outro_oserror_continua_500(self):
        self.assertEqual(self.client.get("/__teste/negado").status_code, 500)

    def test_disco_cheio_ao_receber_o_corpo_do_envio(self):
        import flask
        self.login()
        token = self.csrf_token("/cliente/upload")
        with patch.object(flask.Request, "_get_file_stream", side_effect=OSError(errno.ENOSPC, "No space left")):
            resposta = self.client.post("/cliente/upload", data={
                "csrf_token": token, "tipo_relatorio": "VENDAS", "id_analise": "1",
                "arquivo": (io.BytesIO(b"Produto;Qtde\nCAFE;1\n"), "vendas.csv")}, content_type="multipart/form-data")
        self.assertEqual(resposta.status_code, 503)
        self.assertEqual(resposta.headers["Retry-After"], "30")
        from motor_etl import etl_uploads
        self.assertTrue(etl_uploads._UPLOAD_ADMISSION.acquire(blocking=False))  # a vaga não ficou presa
        etl_uploads._UPLOAD_ADMISSION.release()

    def test_disco_cheio_na_gravacao_do_upload_nao_vira_erro_do_arquivo(self):
        from werkzeug.datastructures import FileStorage
        from motor_etl import etl_uploads
        arquivo = FileStorage(io.BytesIO(b"Produto;Qtde\nCAFE;1\n"), filename="vendas.csv")
        with self.app.app_context(), patch.object(etl_uploads.tempfile, "TemporaryDirectory",
                                                  side_effect=OSError(errno.ENOSPC, "No space left")):
            with self.assertRaises(OSError):
                etl_uploads.ler_upload_validado(arquivo, "csv")


# =============================================================================
# 4. Sala de espera
# =============================================================================
class SalaDeEsperaTests(unittest.TestCase):
    def setUp(self):
        from motor_etl import etl_uploads
        self.sala = etl_uploads._SalaDeEspera(vagas=1, max_espera=4)
        self.threads = []

    def tearDown(self):
        for thread in self.threads:
            thread.join(10)

    def _ocupar_em_outra_thread(self):
        segurando, soltar = threading.Event(), threading.Event()

        def dono():
            self.sala.acquire(blocking=False)
            segurando.set()
            soltar.wait(10)
            self.sala.release()

        self._iniciar(dono)
        self.assertTrue(segurando.wait(5))
        self.addCleanup(soltar.set)
        return soltar

    def _iniciar(self, alvo, *argumentos):
        thread = threading.Thread(target=alvo, args=argumentos, daemon=True)
        thread.start()
        self.threads.append(thread)
        return thread

    def _esperar_fila(self, tamanho):
        limite = time.monotonic() + 5
        while self.sala.na_espera() != tamanho:
            self.assertLess(time.monotonic(), limite, f"fila não chegou a {tamanho}")
            time.sleep(0.01)

    def test_padrao_admite_cinquenta_titulares_e_ainda_tem_limite(self):
        from motor_etl import etl_uploads

        sala = etl_uploads._SalaDeEspera()
        self.assertTrue(sala.acquire())
        atendidos = []

        def atender(i):
            if sala.entrar(str(i), 12):
                try:
                    atendidos.append(i)
                finally:
                    sala.release()

        threads = [threading.Thread(target=atender, args=(i,)) for i in range(49)]
        try:
            for t in threads:
                t.start()
            fim = time.monotonic() + 6
            while sala.na_espera() != 49 and time.monotonic() < fim:
                time.sleep(0.005)
            self.assertEqual(sala.na_espera(), 49)
            extra = threading.Thread(target=atender, args=(50,))
            extra.start()
            extra.join(2)
            self.assertFalse(extra.is_alive())
        finally:
            sala.release()
            for t in threads:
                t.join(12)
        self.assertEqual(sorted(atendidos), list(range(49)))
        self.assertEqual(sala.na_espera(), 0)

    def test_excecao_e_prazo_incluindo_preparo_liberam_a_fila(self):
        self.assertTrue(self.sala.acquire())
        resultados = []
        preparando = threading.Event()

        def interromper():
            raise RuntimeError("interrompido")

        def preparar():
            preparando.set()
            time.sleep(0.04)

        def atender():
            try:
                self.sala.entrar("a", 1, interromper)
            except RuntimeError:
                resultados.append("cancelado")
            resultados.append(self.sala.entrar("a", 0.01, preparar))

        t = threading.Thread(target=atender)
        t.start()
        self.assertTrue(preparando.wait(3))
        self.sala.release()
        t.join(2)
        self.assertEqual(resultados, ["cancelado", False])
        self.assertEqual(self.sala.na_espera(), 0)
        self.assertTrue(self.sala.acquire())
        self.sala.release()

    def test_vaga_livre_entra_na_hora_sem_chamar_o_preparo_da_espera(self):
        chamadas = []
        self.assertTrue(self.sala.entrar("empresa:1", 5, antes_de_esperar=lambda: chamadas.append(1)))
        self.sala.release()
        self.assertEqual(chamadas, [])

    def test_espera_a_vez_por_ordem_de_chegada_liberando_o_banco_antes(self):
        soltar = self._ocupar_em_outra_thread()
        ordem, preparos = [], []

        def esperar(chave):
            if self.sala.entrar(chave, 5, antes_de_esperar=lambda: preparos.append(chave)):
                ordem.append(chave)
                time.sleep(0.02)
                self.sala.release()

        for indice, chave in enumerate(("a", "b", "c", "d"), 1):
            self._iniciar(esperar, chave)
            self._esperar_fila(indice)
        soltar.set()
        for thread in self.threads:
            thread.join(10)
        self.assertEqual(ordem, ["a", "b", "c", "d"])
        self.assertEqual(sorted(preparos), ["a", "b", "c", "d"])

    def test_fila_cheia_mesma_empresa_e_a_propria_thread_recusam_na_hora(self):
        soltar = self._ocupar_em_outra_thread()
        for indice, chave in enumerate(("a", "b", "c", "d"), 1):
            self._iniciar(lambda c=chave: self.sala.entrar(c, 5) and self.sala.release())
            self._esperar_fila(indice)
        for chave, motivo in (("e", "fila cheia"), ("a", "mesma empresa já na fila")):
            with self.subTest(motivo=motivo):
                inicio = time.monotonic()
                self.assertTrue(self.sala.recusaria_agora(chave))
                self.assertFalse(self.sala.entrar(chave, 5))
                self.assertLess(time.monotonic() - inicio, 0.5)
        soltar.set()
        for thread in self.threads:
            thread.join(10)
        self.assertTrue(self.sala.acquire(blocking=False))
        inicio = time.monotonic()
        self.assertFalse(self.sala.entrar("z", 5))  # esperar por si mesma só terminaria no prazo
        self.assertLess(time.monotonic() - inicio, 0.5)
        self.sala.release()

    def test_prazo_esgotado_recusa_e_libera_o_lugar_na_fila(self):
        self._ocupar_em_outra_thread()
        self.assertFalse(self.sala.recusaria_agora("a"))
        inicio = time.monotonic()
        self.assertFalse(self.sala.entrar("a", 0.2))
        self.assertGreaterEqual(time.monotonic() - inicio, 0.2)
        self.assertEqual(self.sala.na_espera(), 0)
        self.assertFalse(self.sala.recusaria_agora("a"))  # o lugar dela saiu da fila


class SeisEnviosSimultaneosTests(DeployTestCase):
    """Seis envios ao mesmo tempo, de seis empresas: um processa, quatro esperam a vez (sem segurar conexão
    do banco) e são atendidos em ordem; o sexto é recusado na hora, com a cota intacta."""

    def setUp(self):
        super().setUp()
        self.fixtures()
        from motor_etl import etl_uploads
        from infraestrutura import falhas_banco
        from extensions import csrf
        self.sala = etl_uploads._SalaDeEspera(max_espera=4)
        self.liberacoes = []
        real = falhas_banco.rollback_seguro
        for alvo in (patch.object(etl_uploads, "_UPLOAD_ADMISSION", self.sala),
                     patch.object(etl_uploads, "ESPERA_MAXIMA_S", 15),
                     patch.object(etl_uploads, "_chave_de_espera", lambda: request.headers["X-Empresa"]),
                     patch.object(falhas_banco, "rollback_seguro",
                                  lambda: (self.liberacoes.append(request.headers["X-Empresa"]), real()))):
            alvo.start()
            self.addCleanup(alvo.stop)
        self.trava, self.ativos, self.pico, self.atendidos, self.cotas = threading.Lock(), 0, 0, [], {}
        self.liberar_primeiro = threading.Event()

        @etl_uploads.limitar_upload
        def envio():
            with self.trava:
                self.ativos += 1
                self.pico = max(self.pico, self.ativos)
                self.atendidos.append(request.headers["X-Empresa"])
            if request.headers["X-Empresa"] == "empresa:1":
                self.liberar_primeiro.wait(15)
            else:
                time.sleep(0.05)
            with self.trava:
                self.ativos -= 1
            return "processado"

        def registrar_cota(resposta):
            self.cotas[request.headers.get("X-Empresa")] = etl_uploads.deduzir_cota(resposta)
            return resposta

        self.app.add_url_rule("/__teste/envio", "teste_envio", csrf.exempt(envio), methods=["POST"])
        self.app.after_request(registrar_cota)

    def test_seis_envios(self):
        respostas, duracoes = {}, {}

        def enviar(empresa):
            inicio = time.monotonic()
            respostas[empresa] = self.app.test_client().post("/__teste/envio", headers={"X-Empresa": empresa})
            duracoes[empresa] = time.monotonic() - inicio

        threads = [threading.Thread(target=enviar, args=("empresa:1",), daemon=True)]
        threads[0].start()
        limite = time.monotonic() + 5
        while not self.atendidos:
            self.assertLess(time.monotonic(), limite)
            time.sleep(0.01)
        for indice in range(2, 6):
            thread = threading.Thread(target=enviar, args=(f"empresa:{indice}",), daemon=True)
            thread.start()
            threads.append(thread)
            while self.sala.na_espera() != indice - 1:
                self.assertLess(time.monotonic(), limite)
                time.sleep(0.01)
        enviar("empresa:6")  # fila cheia: recusa na hora
        self.liberar_primeiro.set()
        for thread in threads:
            thread.join(20)
        self.assertEqual(self.atendidos, [f"empresa:{indice}" for indice in range(1, 6)])
        self.assertEqual(self.pico, 1)  # um processamento por vez, como sempre
        for indice in range(1, 6):
            self.assertEqual(respostas[f"empresa:{indice}"].get_data(as_text=True), "processado")
            self.assertTrue(self.cotas[f"empresa:{indice}"])
        recusa = respostas["empresa:6"]
        self.assertEqual(recusa.status_code, 302)
        self.assertLess(duracoes["empresa:6"], 1)
        self.assertFalse(self.cotas["empresa:6"])  # a recusa não desconta a cota
        # Os quatro que esperaram encerraram a transação antes (conexão devolvida ao pool).
        self.assertEqual(sorted(self.liberacoes), [f"empresa:{indice}" for indice in range(2, 6)])


class CotaNaoDescontadaNaRecusaTests(token_cases._TokenCase):
    ENABLE_LIMITS = True  # o Flask-Limiter só instala os limites se nasce ligado
    _login_client = session_cases.SessionRevocationCases._login_client

    def test_prazo_da_fila_nao_e_o_da_cota_por_usuario(self):
        from motor_etl import etl_uploads
        client = self._login_client()
        dados = {"csrf_token": self._csrf(client, "/cliente/dashboard")}

        # O formulário incompleto chega à rota e inicia a janela de uma hora.
        primeira = client.post("/cliente/upload", data=dados)
        self.assertEqual(primeira.headers["X-RateLimit-Remaining"], "29")
        self.assertTrue(etl_uploads._UPLOAD_ADMISSION.acquire(blocking=False))
        try:
            ocupada = client.post("/cliente/upload", data=dados)
            self.assertEqual(ocupada.status_code, 302)
            self.assertEqual(ocupada.headers["Retry-After"], str(etl_uploads.TENTAR_DE_NOVO_S))
            self.assertEqual(ocupada.headers["X-RateLimit-Remaining"], "29")
        finally:
            etl_uploads._UPLOAD_ADMISSION.release()

        for _ in range(29):
            self.assertEqual(client.post("/cliente/upload", data=dados).status_code, 302)
        esgotada = client.post("/cliente/upload", data=dados)
        self.assertEqual(esgotada.status_code, 429)
        self.assertGreater(int(esgotada.headers["Retry-After"]), etl_uploads.TENTAR_DE_NOVO_S)

    def test_recusas_por_vaga_ocupada_nao_gastam_a_cota_do_envio(self):
        from motor_etl import etl_uploads
        client = self._login_client()
        token = self._csrf(client, "/cliente/dashboard")
        self.assertTrue(etl_uploads._UPLOAD_ADMISSION.acquire(blocking=False))
        try:
            # O envio tem 30 por hora: se a recusa contasse, a 31ª já seria 429.
            for _ in range(31):
                self.assertEqual(client.post("/cliente/upload", data={"csrf_token": token}).status_code, 302)
        finally:
            etl_uploads._UPLOAD_ADMISSION.release()
        self.assertNotEqual(client.post("/cliente/upload", data={"csrf_token": token}).status_code, 429)


if __name__ == "__main__":
    unittest.main()

"""SEC-005: equivalência com resultados capturados ANTES da correção.

Expected gerado do blob do ETL em ff148796 com 22 pares inteiramente sintéticos.
Não contém cópia do motor antigo, planilhas reais ou dados de clientes. Todos os
campos de KPIs, Curva ABC, período, telemetria e alertas são comparados.

Primeira revisão do expected: em sales_derived_mixed_money, a Curva ABC e os alertas seguem
as regras financeiras de 11/2026 (ver test_etl_regras_financeiras): itens zerados ou
negativos entram na curva. A referência original é preservada em disco.
Na revisão de 12/2026 o líder segue a primeira posição da curva histórica
e os dois códigos de café deixam de ser a mesma mercadoria.
"""

import json
import math
from pathlib import Path
import tempfile
import unittest

from tests.etl_equivalence_support import (
    conferir_referencia_mensal, fixture_pairs, plain, raw_snapshot, reader_fixtures,
)
from motor_etl import etl_processor


EXPECTED = Path(__file__).parent / "fixtures" / "sec005_financial_expected.json"


class FinancialEquivalenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.TemporaryDirectory(prefix="nexo-sec005-equivalence-")
        cls.addClassCleanup(cls.work.cleanup)
        cls.pairs = fixture_pairs(Path(cls.work.name))
        cls.conferidos = fixture_pairs(Path(cls.work.name) / "conferidos", conferidos=True)
        cls.readers = reader_fixtures(Path(cls.work.name) / "raw")
        cls.expected = json.loads(EXPECTED.read_text())
        if cls.expected["source_commit"] != "ff148796d9b579418b3782d472eb44fb0025fe6f":
            raise AssertionError("Referência financeira original incorreta.")
        for caso, dados in cls.expected["financial"].items():
            conferir_referencia_mensal(caso, dados)

    def _assert_equivalent(self, actual, expected, path="result"):
        if isinstance(expected, dict):
            self.assertIsInstance(actual, dict, path)
            self.assertEqual(set(actual), set(expected), path)
            for key in expected:
                self._assert_equivalent(actual[key], expected[key], path + "." + key)
        elif isinstance(expected, list):
            self.assertIsInstance(actual, list, path)
            self.assertEqual(len(actual), len(expected), path)
            for index, value in enumerate(expected):
                self._assert_equivalent(actual[index], value, path + f"[{index}]")
        elif isinstance(expected, float):
            self.assertIsInstance(actual, (int, float), path)
            # O motor usa float64 e soma vetorizada; 1e-9 absoluto/1e-12 relativo
            # admite somente ruído IEEE-754, sem arredondar valores financeiros.
            self.assertTrue(math.isclose(actual, expected, rel_tol=1e-12, abs_tol=1e-9),
                            f"{path}: {actual!r} != {expected!r}")
        else:
            self.assertEqual(actual, expected, path)

    def _financial(self, case):
        sales, purchases = self.pairs[case]
        if case in ("c1_hemorragia_nf", "header_shifted_footer"):
            # Os originais têm rodapés fictícios de R$ 999.999,99. Exigir a recusa
            # e comparar todos os campos com o mesmo par de itens reconciliado.
            with self.assertRaises(etl_processor.ETLValidationError) as erro:
                etl_processor.calcular_kpis_em_memoria(str(sales), str(purchases))
            self.assertEqual(erro.exception.code, "total_vendas")
            sales, purchases = self.conferidos[case]
        actual = etl_processor.calcular_kpis_em_memoria(str(sales), str(purchases))
        self.assertTrue(actual.sucesso)
        self._assert_equivalent(plain(actual._asdict()), self.expected["financial"][case], case)

    def test_c1_hemorragia_nf_level_and_alerts(self):
        self._financial("c1_hemorragia_nf")

    def test_c2_refem_derived_purchases_and_cover_sheet(self):
        self._financial("c2_refem_unitario")

    def test_c3_ruptura_verbose_headers_and_zero_purchase(self):
        self._financial("c3_ruptura_verboso")

    def test_c4_abc_exact_thresholds_and_equilibrium(self):
        self._financial("c4_equilibrio_abc")

    def test_all_supported_csv_separators_and_encoding_precedence(self):
        for case in ("csv_semicolon_utf8sig", "csv_comma_latin1", "csv_tab_cp1252",
                     "csv_pipe_utf8", "csv_latin1_fallback"):
            with self.subTest(case=case):
                self._financial(case)

    def test_csv_quotes_multiline_nul_and_late_header(self):
        for case in ("csv_quoted_multiline", "csv_nul_removal", "csv_late_delimiter_header"):
            with self.subTest(case=case):
                self._financial(case)

    def test_compound_and_shifted_headers_with_footer(self):
        for case in ("header_compound", "header_shifted_footer"):
            with self.subTest(case=case):
                self._financial(case)

    def test_explicit_totals_normalized_products_and_raw_cost_alerts(self):
        self._financial("explicit_total_normalization_alerts")

    def test_derived_sales_brazilian_and_international_money(self):
        self._financial("sales_derived_mixed_money")

    def test_purchase_products_total_takes_priority(self):
        self._financial("purchase_products_total_priority")

    def test_xlsx_sheet_tie_requires_selection(self):
        with self.assertRaises(etl_processor.ETLValidationError) as erro:
            self._financial("xlsx_sheet_tie")
        self.assertEqual(erro.exception.code, "abas_ambiguas")

    def test_xlsx_cached_formulas_and_na_strings(self):
        with self.assertRaises(etl_processor.ETLValidationError) as erro:
            self._financial("xlsx_formula_cached_na")
        self.assertEqual(erro.exception.code, "somente_valores")

    def test_period_priority_and_reversed_dates(self):
        for case in ("reversed_period_dates", "purchase_period_fallback"):
            with self.subTest(case=case):
                self._financial(case)

    def test_single_product_keeps_existing_ranking_policy(self):
        self._financial("one_product_rankings")

    def test_raw_input_matrices_preserve_values_and_missing_cells(self):
        for case, pair in self.pairs.items():
            for kind, path in zip(("sales", "purchases"), pair):
                with self.subTest(case=case, kind=kind):
                    if (case, kind) == ("xlsx_formula_cached_na", "sales"):
                        with self.assertRaisesRegex(etl_processor.ETLValidationError, "só com valores"):
                            etl_processor._ler_bruto(str(path))
                        continue
                    if (case, kind) == ("xlsx_sheet_tie", "sales"):
                        with self.assertRaisesRegex(etl_processor.ETLValidationError, "Mais de uma tabela"):
                            etl_processor._ler_bruto(str(path))
                        continue
                    actual = raw_snapshot(etl_processor._ler_bruto(str(path)))
                    self._assert_equivalent(actual, self.expected["raw"][case + "_" + kind])
        for case, path in self.readers.items():
            with self.subTest(case=case):
                if case == "xlsx_cell_conversion":
                    from openpyxl import load_workbook

                    with self.assertRaisesRegex(etl_processor.ETLValidationError, "só com valores"):
                        etl_processor._ler_bruto(str(path))
                    # Repetir a comparação de todas as células do controle histórico
                    # depois de o emissor resolver erros e a fórmula sem resultado.
                    livro = load_workbook(path)
                    for pos in ("E2", "E3", "F2"):
                        livro.active[pos] = None
                    path = path.with_name("celulas_conferidas.xlsx")
                    livro.save(path)
                    livro.close()
                self._assert_equivalent(raw_snapshot(etl_processor._ler_bruto(str(path))),
                                        self.expected["raw"][case])


if __name__ == "__main__":
    unittest.main()

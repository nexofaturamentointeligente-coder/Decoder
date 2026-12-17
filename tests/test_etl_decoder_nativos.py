"""Equivalência histórica do processamento mensal usando o plano posicional do upload."""

import json
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from motor_etl.etl_decoder import decodificar, identificar
from motor_etl.etl_decoder_contrato import plano_valido
from motor_etl.etl_processor import _calcular_kpis_local, _deteccao_do_plano, _ler_bruto
from motor_etl.etl_erros import ETLValidationError
from motor_etl.etl_validacao_comercial import validar
from tests.etl_equivalence_support import conferir_referencia_mensal, fixture_pairs, plain


class PlanosHistoricosTests(unittest.TestCase):
    def test_planos_preservam_os_22_resultados_historicos(self):
        referencia = Path(__file__).with_name("fixtures") / "sec005_financial_expected.json"
        esperados = json.loads(referencia.read_text(encoding="utf-8"))["financial"]
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1] / ".audit_tmp") as pasta:
            originais = fixture_pairs(Path(pasta))
            conferidos = fixture_pairs(Path(pasta) / "conferidos", conferidos=True)
            self.assertEqual(set(originais), set(esperados))
            self.assertEqual(set(conferidos), set(esperados))
            for nome, codigo in (("c1_hemorragia_nf", "total_vendas"),
                                 ("header_shifted_footer", "total_vendas"),
                                 ("xlsx_sheet_tie", "abas_ambiguas"),
                                 ("xlsx_formula_cached_na", "somente_valores")):
                with self.subTest(original=nome):
                    with self.assertRaises(ETLValidationError) as erro:
                        _calcular_kpis_local(*map(str, originais[nome]))
                    self.assertEqual(erro.exception.code, codigo)
            for nome, caminhos in conferidos.items():
                with self.subTest(nome=nome):
                    conferir_referencia_mensal(nome, esperados[nome])
                    planos = {}
                    for tipo, caminho in zip(("VENDAS", "COMPRAS"), caminhos):
                        bruto = _ler_bruto(str(caminho))
                        semantica, proposta = identificar(bruto, {"tipo": tipo})
                        plano_identificado = deepcopy(semantica.get("plano"))
                        relatorio = validar(bruto, semantica, proposta)
                        self.assertIn(relatorio["decisao"], {"NATIVO", "APROVADO"}, (tipo, relatorio.get("mensagem")))
                        self.assertEqual(relatorio["validacao_comercial"], "APROVADO")
                        self.assertEqual(relatorio["plano"], plano_identificado)
                        planos[tipo] = relatorio["plano"]
                    resultado = _calcular_kpis_local(*map(str, caminhos), planos=planos)
                    # O envelope público usa ISO para as datas e arredondamento já definido no snapshot.
                    self.assertEqual(plain(resultado._asdict()), esperados[nome])

    def test_mapa_recusa_assinatura_alterada_tipo_versao_e_posicoes_invalidas(self):
        import pandas as pd
        matriz = pd.DataFrame([["Produto", "Quantidade", "Valor total"], ["Chá", 4, 18]])
        plano = decodificar(matriz, {"tipo": "VENDAS"})["plano"]
        for mudanca in ({"tipo": "COMPRAS"}, {"versao": "desconhecida"}, {"altura": True},
                        {"mapa": {"quantidade": 2, "valor_venda": 2}},
                        {"opcionais": {"inventada": 0}}, {"situacao": [-1]}):
            self.assertFalse(plano_valido(dict(plano, **mudanca), "VENDAS"))
        matriz.iat[0, 2] = "Valor do desconto"
        with self.assertRaises(ETLValidationError):
            _deteccao_do_plano(matriz, "VENDAS", plano)


"""Upload e processamento periódicos reais com SQLite local e o subprocesso do ETL."""

import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from sqlalchemy import select

from tests.deploy_support import AUDIT_TMP, DeployTestCase, ensure_test_environment
from tests.etl_equivalence_support import write_xlsx

ensure_test_environment()

from motor_etl import etl_uploads
from motor_etl import security_gatekeeper as baia
from infraestrutura import storage
from motor_etl.etl_limits import get_limits
from motor_etl.etl_runtime import run_validation
from models import CompiladorUso, IndicadorAnalise, ProdutoCurvaABC, UploadRelatorio


VENDA = ("CDPR;DSMC;QNTVND;MNTVD\n"
         "001;Arroz;2;21,00\n002;Feijão;3;24,00\n003;Óleo;5;36,00\n004;Açúcar;4;16,40\n").encode()
COMPRA = [
    ["Supplier", "Item description", "Unidades adquiridas", "Total mercadorias", "Valor NF"],
    ["Distribuidora A", "Arroz", "4", "30,00", "32,00"],
    ["Distribuidora B", "Feijão", "2", "12,00", "15,00"],
    ["Distribuidora C", "Óleo", "3", "15,00", "17,00"],
    ["Distribuidora A", "Açúcar", "1", "3,00", "5,00"],
]


class RotasPeriodicasTests(DeployTestCase):
    def setUp(self):
        super().setUp()
        self.fixtures()

    def enviar(self, caminho, conteudo, nome, tipo, id_analise=None):
        resposta = self.client.post(caminho, content_type="multipart/form-data", data={
            "id_analise": str(id_analise or self.analise_id), "csrf_token": self.csrf_token(caminho),
            "valor_pdv_informado": "97,40", "tipo_relatorio": tipo, "arquivo": (io.BytesIO(conteudo), nome),
        })
        self.assertEqual(resposta.status_code, 302)
        self.db.session.expire_all()

    def upload(self, tipo):
        return self.db.session.scalars(select(UploadRelatorio).where(
            UploadRelatorio.id_analise == self.analise_id, UploadRelatorio.tipo_relatorio == tipo,
        )).one()

    def usos(self):
        return self.db.session.scalars(select(CompiladorUso).order_by(CompiladorUso.id_uso)).all()

    def processar(self, status_esperado):
        resposta = self.client.post(f"/admin/analise/{self.analise_id}/processar",
                                    data={"csrf_token": self.csrf_token("/admin/dashboard")})
        self.assertEqual(resposta.status_code, status_esperado)
        self.db.session.expire_all()
        return resposta

    def test_cliente_csv_admin_xlsx_recusa_substituicao_e_rollback_das_chaves(self):
        self.login()
        self.enviar("/cliente/upload", VENDA, "vendas.csv", "VENDAS")
        vendas = self.upload("VENDAS")
        chave = vendas.caminho_arquivo
        self.assertEqual(storage.obter(chave[3:]).conteudo, VENDA)
        self.assertIsNone(vendas.id_usuario_admin)
        self.assertEqual(len(self.usos()), 1)
        uso = self.usos()[0]
        self.assertEqual(uso.decisao, "APROVADO")
        self.assertEqual(json.loads(uso.mapeamento)["plano"]["mapa"],
                         {"codigo": 0, "produto": 1, "quantidade": 2, "valor_venda": 3})
        self.assertEqual((uso.sha256_original, uso.sha256_template), (hashlib.sha256(VENDA).hexdigest(),) * 2)

        self.enviar("/cliente/upload", b"AA;BB;CC\nX;1;2\nY;2;4\n", "ambiguo.csv", "VENDAS")
        self.assertEqual(self.upload("VENDAS").caminho_arquivo, chave)
        self.assertEqual(storage.obter(chave[3:]).conteudo, VENDA)
        self.assertEqual([u.decisao for u in self.usos()], ["APROVADO", "RECUSADO"])
        self.logout()
        self.login("admin-test@example.invalid")
        caminho = write_xlsx(self.work_dir / "compras.xlsx", [("Compras", COMPRA)])
        self.enviar(f"/admin/analise/{self.analise_id}/upload", caminho.read_bytes(), caminho.name, "COMPRAS")
        compras = self.upload("COMPRAS")
        self.assertEqual(compras.id_usuario_admin, self.admin_id)
        self.assertEqual(storage.obter(compras.caminho_arquivo[3:]).conteudo, caminho.read_bytes())
        self.assertEqual(self.usos()[-1].decisao, "APROVADO")

        self.processar(200)
        self.assertEqual([self.upload(t).status_processamento for t in ("COMPRAS", "VENDAS")], ["PROCESSADO"] * 2)
        kpis = self.db.session.scalars(select(IndicadorAnalise)).one()
        self.assertEqual((round(kpis.faturamento_total * 100), kpis.total_comprado,
                          kpis.produto_mais_vendido_nome), (9740, 60, "Óleo"))
        abc = self.db.session.scalars(select(ProdutoCurvaABC).order_by(ProdutoCurvaABC.posicao_ranking)).all()
        self.assertEqual([(p.produto_nome, round(p.faturamento * 100)) for p in abc],
                         [("Óleo", 3600), ("Feijão", 2400), ("Arroz", 2100), ("Açúcar", 1640)])

        # Mesmas dimensões e mesmo cabeçalho, mas outro conteúdo sob a referência do upload.
        arquivo = storage.obter(chave[3:])
        arquivo.conteudo = VENDA.replace(b"21,00", b"23,00")
        self.db.session.commit()
        self.processar(302)
        self.assertEqual(self.upload("VENDAS").status_processamento, "PROCESSADO")
        self.assertEqual(self.db.session.scalars(select(IndicadorAnalise)).one().versao_processamento,
                         1)
        self.assertEqual(round(self.db.session.scalars(select(IndicadorAnalise)).one().faturamento_total * 100),
                         9740)

    def test_cliente_nao_grava_na_analise_de_outra_empresa(self):
        self.login()
        resposta = self.client.post("/cliente/upload", content_type="multipart/form-data", data={
            "id_analise": str(self.outra_analise_id), "csrf_token": self.csrf_token("/cliente/upload"),
            "valor_pdv_informado": "97,40", "tipo_relatorio": "VENDAS", "arquivo": (io.BytesIO(VENDA), "a.csv"),
        })
        self.assertIn(resposta.status_code, (302, 404))
        self.assertEqual(self.usos(), [])
        self.assertIsNone(self.db.session.scalar(select(UploadRelatorio)))

    def test_admin_nao_registra_aprendizagem_em_recusa_apos_publicacao(self):
        self.login("admin-test@example.invalid")
        caminho = f"/admin/analise/{self.analise_id}/upload"
        with patch("blueprints.admin._publicado_no_banco", return_value=True) as conferir_publicacao:
            self.enviar(caminho, b"AA;BB;CC\nX;1;2\nY;2;4\n", "ambiguo.csv", "VENDAS")
        conferir_publicacao.assert_called_once_with(self.analise_id)
        self.assertFalse(self.usos())
        self.assertIsNone(self.db.session.scalar(select(UploadRelatorio)))

    def test_csv_neutralizado_e_recodificado_processa_pelo_plano(self):
        self.login("admin-test@example.invalid")
        original = (b"=1+1;;;\nCDPR;DSMC;QNTVND;MNTVD\n"
                    + "001;Café;2;40,00\n".encode("utf-8")
                    + b"002;Feij\xe3o;1;9,00\n"
                    + "003;Pão;1;8,00\n".encode("utf-8"))
        pagina = f"/admin/analise/{self.analise_id}/upload"
        self.enviar(pagina, original, "misto.csv", "VENDAS")
        self.enviar(pagina, b"fornecedor;total_compra\nMercado;39,00\n", "compras.csv", "COMPRAS")
        vendas = self.upload("VENDAS")
        salvo = storage.obter(vendas.caminho_arquivo[3:]).conteudo
        self.assertNotEqual(salvo, original)
        self.assertIn(b"'=1+1", salvo)
        self.assertEqual(self.usos()[0].celulas_recodificadas, 2)

        # Como no fluxo original, a cópia neutralizada guardada já traz o texto corrigido: o cálculo lê os
        # mesmos valores e não refaz a contagem de células recodificadas (ela fica no registro do upload).
        self.processar(200)
        kpis = self.db.session.scalars(select(IndicadorAnalise)).one()
        self.assertEqual((round(kpis.faturamento_total * 100), kpis.total_comprado), (5700, 39))
        abc = self.db.session.scalars(select(ProdutoCurvaABC).order_by(ProdutoCurvaABC.posicao_ranking)).all()
        self.assertEqual([p.produto_nome for p in abc], ["Café", "Feijão", "Pão"])


class BaiaComDecoderTests(unittest.TestCase):
    def test_csv_neutralizado_conserva_titulos_e_vincula_os_bytes_sanitizados(self):
        original = b"=1+1;;;\n" + VENDA
        envelope = {"pedido": {"tipo": "VENDAS", "memoria": []}}
        conteudo, sha = etl_uploads.ler_upload_validado(io.BytesIO(original), "csv", compilacao=envelope)
        self.assertEqual(conteudo.splitlines()[1:], original.splitlines()[1:])
        self.assertIn(b"'=1+1", conteudo)
        self.assertEqual(envelope["sha256_original"], hashlib.sha256(original).hexdigest())
        self.assertEqual(sha, hashlib.sha256(conteudo).hexdigest())
        self.assertNotEqual(sha, envelope["sha256_original"])
        self.assertEqual(envelope["relatorio"]["decisao"], "APROVADO")

    def test_recusa_de_arquivo_neutralizado_nao_libera_copia(self):
        with tempfile.TemporaryDirectory(dir=AUDIT_TMP) as pasta:
            caminho = Path(pasta) / "entrada.csv"
            caminho.write_bytes(b"AA;BB;CC\n=1+1;1;2\nY;2;4\n")
            triagem = run_validation(str(caminho), ".csv", compilador={"tipo": "VENDAS"})
            self.assertEqual(triagem["liberado"], "recusado")
            self.assertGreater(triagem["celulas_neutralizadas"], 0)
            self.assertIsNone(baia.ler_liberado(caminho, "csv", baia.teto_bytes(get_limits())))

    def test_xlsx_exige_valores_e_preserva_o_mapa_na_copia_passiva(self):
        from openpyxl import load_workbook

        with tempfile.TemporaryDirectory(dir=AUDIT_TMP) as pasta:
            caminho = write_xlsx(Path(pasta) / "entrada.xlsx", [
                ("Vendas", [
                    ["CDPR", "DSMC", "QNTVND", "MNTVD"],
                    ["001", "Arroz", 2, "=2*10.5"],
                    ["002", "Feijão", 3, 24],
                ]),
            ], cached_values={"xl/worksheets/sheet1.xml": {"D2": 21}})
            original = caminho.read_bytes()
        envelope = {"pedido": {"tipo": "VENDAS", "memoria": []}}
        from motor_etl.etl_erros import ETLInputError
        from tests.test_security_gatekeeper import com_conteudo_ativo

        with self.assertRaises(ETLInputError) as erro:
            etl_uploads.ler_upload_validado(io.BytesIO(original), "xlsx", compilacao=envelope)
        self.assertEqual(erro.exception.code, "somente_valores")
        self.assertNotIn("relatorio", envelope)
        livro = load_workbook(io.BytesIO(original))
        livro.active["D2"] = 21
        dados = io.BytesIO()
        livro.save(dados)
        livro.close()
        original = com_conteudo_ativo(dados.getvalue())
        conteudo, sha = etl_uploads.ler_upload_validado(io.BytesIO(original), "xlsx", compilacao=envelope)
        self.assertEqual(envelope["relatorio"]["plano"]["mapa"],
                         {"codigo": 0, "produto": 1, "quantidade": 2, "valor_venda": 3})
        self.assertEqual(sha, hashlib.sha256(conteudo).hexdigest())
        self.assertNotEqual(sha, envelope["sha256_original"])
        planilha = load_workbook(io.BytesIO(conteudo), read_only=True, data_only=False)
        try:
            self.assertEqual([str(v) for v in next(planilha.active.values)], ["CDPR", "DSMC", "QNTVND", "MNTVD"])
            self.assertEqual(str(planilha.active["D2"].value), "21")
            self.assertNotEqual(planilha.active["D2"].data_type, "f")
        finally:
            planilha.close()

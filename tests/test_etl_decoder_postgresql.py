"""Corrida entre troca de upload adaptativo e cálculo em um PostgreSQL descartável."""

import hashlib
import os
from decimal import Decimal
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from tests.deploy_support import DeployTestCase
from tests.test_contratos_postgresql import TOOLS, _tool
from tests.test_trava_pdv_postgresql import _ClusterDaTrava


class _ClusterDecoder(_ClusterDaTrava):
    def _etapas(self):
        from flask_migrate import upgrade
        from sqlalchemy import select
        from models import Analise, CompiladorUso, ProdutoCurvaABC, UploadRelatorio
        from nexo_compiler.memoria import planos_dos_uploads
        from motor_etl import etl_uploads
        from infraestrutura import storage

        self._migrar(upgrade, "d3f5b7a9c1e2")
        self._papeis_da_api_do_supabase()
        self._migrar(upgrade, "head")
        self._conferir_protecao_da_memoria()
        with self.app.app_context():
            DeployTestCase.fixtures(self)
        id_analise = self.analise_id

        def entrar():
            web = self.app.test_client()
            resposta = web.post("/auth/login", data={
                "email": "admin-test@example.invalid", "senha": self.password,
                "csrf_token": self._csrf(web, "/auth/login"),
            })
            assert resposta.status_code == 302
            return web

        self.admin_a, self.admin_b = entrar(), entrar()
        vendas = ("Product Code;Item description;Qty sold;Sales amount\n"
                  "A01;Caderno;2;14,00\nB02;Caneta;3;12,00\n").encode()
        novo = ("Sales amount;Qty sold;Item description;Product Code\n"
                "25,00;5;Caderno;A01\n30,00;10;Caneta;B02\n").encode()
        compras = b"fornecedor;total_compra\nPapelaria;17,00\n"
        self._enviar_admin(id_analise, "VENDAS", vendas, "26,00")
        self._enviar_admin(id_analise, "COMPRAS", compras, None)
        primeiro_status = self._processar(id_analise).status_code
        primeiro_estado = self._estado(id_analise)
        self.check("primeiro_calculo", primeiro_status == 200 and primeiro_estado["calculado"] == Decimal("26.00"),
                   f"status={primeiro_status} {primeiro_estado} {self._flashes(self.admin_a)}")

        envio = self._dados_envio_admin(self.admin_a, id_analise, "VENDAS", novo, "55,00")
        pedido = self._dados_processar(self.admin_b, id_analise)
        # As threads representam dois processos web, cada qual com a sua vaga de admissão.
        with patch.object(etl_uploads, "_UPLOAD_ADMISSION", threading.BoundedSemaphore(2)):
            esperou, status_upload, status_calculo = self._corrida(
                storage, "salvar", lambda: self._post_envio_admin(self.admin_a, id_analise, envio),
                lambda: self.admin_b.post(f"/admin/analise/{id_analise}/processar", data=pedido),
            )
        self.check("serializacao", esperou and (status_upload, status_calculo) == (302, 200),
                   f"lock={esperou} upload={status_upload} calculo={status_calculo}")
        estado = self._estado(id_analise)
        self.check("novo_total", estado["calculado"] == Decimal("55.00"),
                   f"{estado} avisos={self._flashes(self.admin_a)}")

        self.check("reprocessamento_sem_descoberta", self._processar(id_analise).status_code == 200)
        with self.app.app_context():
            sessao = self.db.session
            analise = sessao.get(Analise, id_analise)
            uploads = sessao.scalars(select(UploadRelatorio).filter_by(id_analise=id_analise)).all()
            planos = planos_dos_uploads(analise, uploads)
            uso = sessao.scalars(select(CompiladorUso).filter_by(
                id_analise=id_analise, tipo_relatorio="VENDAS").order_by(CompiladorUso.id_uso.desc())).first()
            sha = hashlib.sha256(novo).hexdigest()
            self.check("plano_dos_bytes_vigentes", planos["VENDAS"]["sha256"] == sha == uso.sha256_template
                       and uso.id_empresa == analise.id_empresa and uso.decisao == "APROVADO"
                       and planos["VENDAS"]["plano"]["mapa"]["valor_venda"] == 0)
            self.check("indicadores_do_ultimo_envio", analise.indicador.faturamento_total == Decimal("55.00")
                       and analise.indicador.total_comprado == Decimal("17.00")
                       and analise.indicador.produto_mais_vendido_nome == "Caneta"
                       and analise.indicador.produto_maior_faturamento_nome == "Caneta"
                       and analise.indicador.produto_maior_faturamento_valor == Decimal("30.00"))
            abc = sessao.execute(select(ProdutoCurvaABC.produto_nome, ProdutoCurvaABC.faturamento).where(
                ProdutoCurvaABC.id_analise == id_analise).order_by(ProdutoCurvaABC.posicao_ranking)).all()
            self.check("abc_do_ultimo_envio", abc == [("Caneta", Decimal("30.00")), ("Caderno", Decimal("25.00"))])

    def _papeis_da_api_do_supabase(self):
        """Como o Supabase: tabela e sequência novas nascem acessíveis a anon e authenticated."""
        from sqlalchemy import text
        with self._sessao() as sessao:
            for comando in ('CREATE ROLE "anon" NOLOGIN', 'CREATE ROLE "authenticated" NOLOGIN',
                            'CREATE ROLE "service_role" NOLOGIN BYPASSRLS', 'CREATE ROLE "postgres" NOLOGIN',
                            "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO anon, authenticated",
                            "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON SEQUENCES TO anon, authenticated",
                            "GRANT USAGE ON SCHEMA public TO anon, authenticated"):
                sessao.execute(text(comando))
            sessao.commit()

    def _conferir_protecao_da_memoria(self):
        from sqlalchemy import text
        tabelas = ["compilador_layout", "compilador_uso", "compilador_conhecimento", "compilador_conhecimento_empresa"]
        with self._sessao() as sessao:
            rls = set(sessao.execute(text(
                "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class "
                "WHERE relname = ANY(CAST(:t AS text[])) AND relkind = 'r'"), {"t": tabelas}).all())
            politicas = set(sessao.execute(text(
                "SELECT tablename, policyname, permissive, array_to_string(roles, ',') FROM pg_policies "
                "WHERE tablename = ANY(CAST(:t AS text[]))"), {"t": tabelas}).all())
            expostas = sessao.execute(text(
                "SELECT papel, tabela FROM unnest(ARRAY['anon', 'authenticated']) papel, unnest(CAST(:t AS text[])) tabela "
                "WHERE has_table_privilege(papel, tabela, 'SELECT') OR has_table_privilege(papel, tabela, 'INSERT') "
                "OR has_table_privilege(papel, tabela, 'UPDATE') OR has_table_privilege(papel, tabela, 'DELETE') "
                "OR has_table_privilege(papel, tabela, 'TRUNCATE')"), {"t": tabelas}).all()
            sequencias = sessao.execute(text(
                "SELECT papel, s FROM unnest(ARRAY['anon', 'authenticated']) papel, unnest(ARRAY["
                "pg_get_serial_sequence('compilador_layout', 'id_layout'), pg_get_serial_sequence('compilador_uso', "
                "'id_uso'), pg_get_serial_sequence('compilador_conhecimento', 'id_conhecimento')]) s "
                "WHERE s IS NULL OR has_sequence_privilege(papel, s, 'USAGE')")).all()
        esperadas = {(t, nome, tipo, papeis) for t in tabelas for nome, tipo, papeis in (
            ("deny_api_access", "RESTRICTIVE", "anon,authenticated"),
            ("acesso_servidor", "PERMISSIVE", "postgres,service_role"))}
        self.check("rls_e_politicas_da_memoria",
                   rls == {(t, True, False) for t in tabelas} and politicas == esperadas
                   and not expostas and not sequencias,
                   f"rls={sorted(rls)} politicas={sorted(politicas)} expostas={expostas} sequencias={sequencias}")


class DecoderPostgreSQLTests(unittest.TestCase):
    def test_troca_concorrente_reprocessa_com_o_plano_dos_bytes_confirmados(self):
        caminho = os.environ.get("NEXO_TEST_POSTGRES_BIN")
        if not caminho:
            self.skipTest("Requer binários locais para criar um PostgreSQL privado.")
        binarios = Path(caminho)
        self.assertTrue(binarios.is_absolute() and all(_tool(binarios, t).is_file() for t in TOOLS))
        # initdb exige 0700 ou 0750. Um checkout do Windows montado pelo WSL pode
        # apresentar 0777 mesmo após chmod. Use o temporário privado do sistema.
        with tempfile.TemporaryDirectory(prefix="decoder-pg-") as diretorio:
            resultado = _ClusterDecoder(binarios, Path(diretorio)).run()
        self.assertEqual(resultado["checks"], [
            "private_engine", "rls_e_politicas_da_memoria", "primeiro_calculo", "serializacao", "novo_total",
            "reprocessamento_sem_descoberta", "plano_dos_bytes_vigentes", "indicadores_do_ultimo_envio",
            "abc_do_ultimo_envio",
        ])

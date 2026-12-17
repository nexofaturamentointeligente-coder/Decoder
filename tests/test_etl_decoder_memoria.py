"""Memória do decoder em SQLite migrado. Somente dados sintéticos e conexões locais."""

import contextlib
import copy
import csv
from datetime import date
import hashlib
import io
import json
from types import SimpleNamespace
from unittest.mock import patch

from flask import Flask
import pandas as pd
from sqlalchemy import select

from motor_etl.etl_decoder import identificar
from motor_etl.etl_decoder_contrato import VERSAO_PREVIA
from motor_etl.etl_erros import ETLInputError
from motor_etl.etl_validacao_comercial import validar
from infraestrutura.horario import agora_utc
from models import Analise, CompiladorConhecimento, CompiladorConhecimentoEmpresa, CompiladorLayout, CompiladorUso
from nexo_compiler import memoria
from tests.deploy_support import ROOT, DeployTestCase


CAB = ("Identificador do artigo", "Designação do item", "Unidades comercializadas", "Montante das vendas")
DADOS = (("A1", "Panela de vidro", "3", "12,00"), ("B2", "Chaleira", "7", "35,00"),
         ("C3", "Colher", "5", "14,00"))


class MemoriaDoDecoderTests(DeployTestCase):
    def setUp(self):
        super().setUp()
        self.analises = self.fixtures()

    def proposta(self, analise, dados=DADOS, ordem=(0, 1, 2, 3), *, pdv=None):
        envelope = memoria.preparar(analise.id_empresa, "VENDAS", id_analise=analise.id_analise)
        linhas = [[linha[i] for i in ordem] for linha in [CAB, *dados]]
        if pdv is not None:
            linhas.insert(0, [pdv, "", "", ""])
        matriz = pd.DataFrame(linhas)
        sha = hashlib.sha256(matriz.to_csv(index=False, header=False).encode()).hexdigest()
        relatorio, proposta = identificar(matriz, envelope["pedido"])
        envelope.update(relatorio=validar(matriz, relatorio, proposta), sha256_original=sha)
        self.assertEqual(envelope["relatorio"]["decisao"], "APROVADO", envelope["relatorio"])
        return envelope

    def gravar(self, analise, envelope):
        sha = envelope["sha256_original"]
        memoria.registrar(envelope, id_analise=analise.id_analise, sha256_template=sha, tipo="VENDAS")
        nome = memoria.nome_do_upload(analise.id_analise, "VENDAS", sha, "csv", envelope)
        self.db.session.commit()
        return SimpleNamespace(id_analise=analise.id_analise, tipo_relatorio="VENDAS", hash_arquivo=sha,
                               extensao_arquivo="csv", caminho_arquivo="db:" + nome)

    def proxima_analise(self, primeira):
        analise = Analise(id_empresa=primeira.id_empresa, id_plano_referencia=primeira.id_plano_referencia,
                          id_usuario_admin_responsavel=self.admin_id, periodo_inicio=date(2026, 2, 1),
                          periodo_fim=date(2026, 2, 28), mes_referencia=2, ano_referencia=2026, tipo_analise="MENSAL")
        self.db.session.add(analise)
        self.db.session.commit()
        return analise

    def test_reinicio_reordena_colunas_e_recupera_o_plano_validado(self):
        analise, outra = self.analises
        empresa, segunda = analise.id_empresa, outra.id_empresa
        upload = self.gravar(analise, self.proposta(analise))
        # Nova aplicação Flask e novo engine no mesmo SQLite, com o cache de esquema vazio.
        nova_app = Flask("reinicio", instance_path=str(self.work_dir))
        nova_app.config.update(SQLALCHEMY_DATABASE_URI=str(self.db.engine.url))
        self.db.init_app(nova_app)
        with nova_app.app_context():
            id_analise = upload.id_analise
            proposta = self.proposta(self.db.session.get(Analise, id_analise), ordem=(2, 0, 3, 1))
            self.assertEqual(proposta["relatorio"]["origem"], "MEMORIA")
            self.assertEqual(proposta["relatorio"]["plano"]["mapa"],
                             {"codigo": 1, "produto": 3, "quantidade": 0, "valor_venda": 2})
            self.assertEqual(memoria.preparar(segunda, "VENDAS")["pedido"]["memoria"], [])
            self.assertEqual(len(memoria.preparar(empresa, "VENDAS")["pedido"]["memoria"]), 1)
            leitura = memoria.planos_dos_uploads(self.db.session.get(Analise, id_analise), [upload])
            self.assertEqual(leitura["VENDAS"]["sha256"], upload.hash_arquivo)
            self.assertEqual(leitura["VENDAS"]["plano"]["mapa"]["codigo"], 0)
            self.db.session.remove()
            self.db.engine.dispose()

    def test_raio_x_revalida_memoria_do_cliente_mesmo_com_colunas_reordenadas(self):
        from raio_x.raio_x import diagnosticar

        analise, outra = self.analises
        self.gravar(analise, self.proposta(analise))
        caminho = self.work_dir / "historico.csv"
        ordem = (2, 0, 3, 1)
        with caminho.open("w", newline="", encoding="utf-8") as arq:
            csv.writer(arq, delimiter=";").writerows([linha[i] for i in ordem] for linha in [CAB, *DADOS])
        origens = []

        def identificar_e_observar(matriz, pedido):
            relatorio, proposta = identificar(matriz, pedido)
            if pedido["tipo"] == "VENDAS":
                origens.append((relatorio.get("origem"), relatorio["plano"]["mapa"]))
            return relatorio, proposta

        for empresa, origem in ((analise.id_empresa, "MEMORIA"), (outra.id_empresa, "INVESTIGACAO")):
            with self.subTest(empresa=empresa), patch("motor_etl.etl_decoder.identificar", identificar_e_observar):
                origens.clear()
                pedido = memoria.preparar(empresa, "VENDAS")["pedido"]
                resultado = diagnosticar([str(caminho)], pedido=pedido)
                self.assertEqual(resultado["saude"]["faturamento_total"], 61)
                self.assertEqual(origens, [(origem, {"codigo": 1, "produto": 3, "quantidade": 0, "valor_venda": 2})])

    def test_consolidacao_exige_campos_conferidos_em_duas_analises_e_duas_empresas_para_compartilhar(self):
        for analise in self.analises:
            for dados in (DADOS, DADOS[::-1]):
                upload = self.gravar(analise, self.proposta(analise, dados))
                memoria.confirmar_processamento(analise.id_analise, [upload])
                self.db.session.commit()
            layout = self.db.session.scalar(select(CompiladorLayout).where(
                CompiladorLayout.id_empresa == analise.id_empresa))
            self.assertEqual(layout.estado, "APROVADO")
            self.assertEqual(memoria.preparar(999, "VENDAS")["pedido"]["biblioteca"], {})
            seguinte = self.proxima_analise(analise)
            upload = self.gravar(seguinte, self.proposta(seguinte, DADOS[1:] + DADOS[:1]))
            memoria.confirmar_processamento(seguinte.id_analise, [upload], conferencia_pdv={"status": "DIVERGENTE_PDV"})
            self.assertEqual(layout.estado, "APROVADO")
            memoria.confirmar_processamento(seguinte.id_analise, [upload], conferencia_pdv={"status": "CONCLUIDO"})
            self.db.session.commit()
            self.assertEqual(layout.estado, "CONFIRMADO")
        pedido = memoria.preparar(999, "VENDAS")["pedido"]
        self.assertEqual(pedido["memoria"], [])
        self.assertEqual(pedido["biblioteca"]["unidades comercializadas"], "quantidade")
        self.assertEqual(set(pedido["biblioteca"]), {"unidades comercializadas", "identificador do artigo",
                                                    "designacao do item", "montante das vendas"})
        itens = self.db.session.scalars(select(CompiladorConhecimento)).all()
        self.assertEqual({c.titulo for c in itens}, set(pedido["biblioteca"]))
        agora = agora_utc()
        concorrente = CompiladorConhecimento(
            tipo_relatorio="VENDAS", titulo="unidades comercializadas", campo="estoque", versao=1,
            versao_compilador="1.1", criado_em=agora, atualizado_em=agora,
        )
        self.db.session.add(concorrente)
        self.db.session.flush()
        voto = CompiladorConhecimentoEmpresa(id_conhecimento=concorrente.id_conhecimento,
                                             id_empresa=self.analises[0].id_empresa, papel="CONFIRMA",
                                             atualizado_em=agora)
        self.db.session.add(voto)
        self.assertNotIn("unidades comercializadas", memoria.preparar(999, "VENDAS")["pedido"]["biblioteca"])
        voto.papel = "CONTRADIZ"
        self.assertEqual(memoria.preparar(999, "VENDAS")["pedido"]["biblioteca"]["unidades comercializadas"],
                         "quantidade")

    def test_invalida_mapa_privado_divergente_sem_trocar_o_plano_do_upload(self):
        analise = self.analises[0]
        upload = self.gravar(analise, self.proposta(analise))
        leiaute = self.db.session.scalar(select(CompiladorLayout))
        troca = json.loads(leiaute.mapeamento)
        troca["unidades comercializadas"], troca["montante das vendas"] = "valor_venda", "quantidade"
        leiaute.mapeamento = json.dumps(troca)
        self.db.session.commit()
        nova = self.proposta(analise)
        self.assertEqual(nova["relatorio"]["invalidar"][0]["id"], leiaute.id_layout)
        self.gravar(analise, nova)
        self.assertEqual(leiaute.estado, "INVALIDADO")
        [atual] = memoria.preparar(analise.id_empresa, "VENDAS")["pedido"]["memoria"]
        self.assertEqual(atual["versao"], 2)
        self.assertEqual(atual["mapeamento"]["montante das vendas"], "valor_venda")
        self.assertEqual(memoria.planos_dos_uploads(analise, [upload])["VENDAS"]["plano"]["mapa"]["valor_venda"], 3)

    def test_vinculo_confere_empresa_assinaturas_e_posicoes_antes_e_depois_da_gravacao(self):
        analise, outra = self.analises
        proposta = self.proposta(analise)
        for alteracao in ("assinatura_conjunto", "posicoes", "invalidacao", "empresa"):
            corrompida = copy.deepcopy(proposta)
            rel = corrompida["relatorio"]
            if alteracao == "assinatura_conjunto":
                rel["assinatura_conjunto"] = "f" * 64
            elif alteracao == "posicoes":
                rel["plano"]["mapa"].update(quantidade=3, valor_venda=2)
            elif alteracao == "invalidacao":
                rel["invalidar"] = [{"id": 1213, "motivo": "divergência"}]
            else:
                corrompida["id_empresa"] = outra.id_empresa
            with self.subTest(alteracao=alteracao), self.assertRaises(ETLInputError):
                self.gravar(analise, corrompida)
        upload = self.gravar(analise, proposta)
        with self.assertRaises(ETLInputError):
            memoria.planos_dos_uploads(outra, [upload])
        uso = self.db.session.scalar(select(CompiladorUso))
        original = uso.mapeamento
        for alteracao in ("posicoes", "vinculo", "contagem", "confirmacao"):
            registro = json.loads(original)
            if alteracao == "posicoes":
                registro["plano"]["mapa"].update(quantidade=3, valor_venda=2)
            elif alteracao == "vinculo":
                del registro["assinatura_vinculo"]
            elif alteracao == "contagem":
                uso.celulas_recodificadas += 1
            else:
                registro["campos_conferidos"] = not registro["campos_conferidos"]
                uso.celulas_recodificadas = 0
            uso.mapeamento = json.dumps(registro)
            self.db.session.commit()
            with self.subTest(alteracao=alteracao), self.assertRaises(ETLInputError):
                memoria.planos_dos_uploads(analise, [upload])

    def test_periodo_vinculado_ao_arquivo_nao_muda_nem_e_aprendido_com_o_leiaute(self):
        analise = self.analises[0]
        proposta = self.proposta(analise)
        for intervalo in (["2026-01-01"], ["2026-01-31", "2026-01-01"], ["2026-02-30", "2026-03-01"], "jan"):
            proposta["relatorio"]["periodo"] = intervalo
            with self.subTest(intervalo=intervalo), self.assertRaises(ETLInputError):
                self.gravar(analise, proposta)
        proposta["relatorio"]["periodo"] = ["2026-01-01", "2026-01-31"]
        upload = self.gravar(analise, proposta)
        self.assertEqual(memoria.periodos_dos_uploads(analise, [upload]),
                         {"VENDAS": (date(2026, 1, 1), date(2026, 1, 31))})
        self.assertNotIn("2026-01-01", json.dumps(memoria.preparar(analise.id_empresa, "VENDAS")["pedido"]))
        uso = self.db.session.scalar(select(CompiladorUso))
        original = uso.mapeamento
        for intervalo in (None, [], ["2025-01-01", "2025-01-31"]):
            registro = json.loads(original)
            if intervalo is None:
                del registro["periodo"]
            else:
                registro["periodo"] = intervalo
            uso.mapeamento = json.dumps(registro)
            self.db.session.commit()
            with self.subTest(intervalo=intervalo), self.assertRaises(ETLInputError):
                memoria.periodos_dos_uploads(analise, [upload])

    def test_downgrade_recusa_apagar_dados_e_aceita_vazio(self):
        from flask_migrate import downgrade, upgrade
        analise = self.analises[0]
        self.gravar(analise, self.proposta(analise))
        self.db.session.remove()
        silencio = (contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()),
                    patch("logging.config.fileConfig"))
        with silencio[0], silencio[1], silencio[2]:
            with self.assertRaises(SystemExit):
                downgrade(directory=str(ROOT / "migrations"), revision="d3f5b7a9c1e2")
        self.assertEqual(len(self.db.session.scalars(select(CompiladorLayout)).all()), 1)
        self.db.session.execute(CompiladorUso.__table__.delete())
        self.db.session.execute(CompiladorLayout.__table__.delete())
        self.db.session.commit()
        self.db.session.remove()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), \
                patch("logging.config.fileConfig"):
            downgrade(directory=str(ROOT / "migrations"), revision="d3f5b7a9c1e2")
            memoria._esquema_por_engine.clear()
            self.assertFalse(memoria.esquema_disponivel())
            # Sem as tabelas, o decoder não aceita o envio (não haveria onde gravar o plano).
            with self.assertRaises(ETLInputError):
                memoria.preparar(analise.id_empresa, "VENDAS")
            self.db.session.remove()
            upgrade(directory=str(ROOT / "migrations"), revision="head")
        memoria._esquema_por_engine.clear()
        self.assertTrue(memoria.esquema_disponivel())

    def test_sem_configuracao_a_memoria_so_expoe_layout_da_empresa_e_tipo(self):
        analise = self.analises[0]
        self.gravar(analise, self.proposta(analise))
        self.assertEqual(len(memoria.preparar(analise.id_empresa, "VENDAS")["pedido"]["memoria"]), 1)
        self.assertEqual(memoria.preparar(analise.id_empresa, "COMPRAS")["pedido"]["memoria"], [])
        self.assertEqual(memoria.preparar(self.analises[1].id_empresa, "VENDAS")["pedido"]["memoria"], [])
        with self.assertRaises(ETLInputError):
            memoria.registrar(None, id_analise=analise.id_analise, sha256_template="0" * 64, tipo="VENDAS")

    def test_origens_distintas_aprendem_layouts_separados_sem_reter_texto_do_preambulo(self):
        analise = self.analises[0]
        origem_a = "Relatório sistema Varejo Acácia"
        origem_b = "Relatório sistema Balcão Horizonte"
        primeira = self.proposta(analise, pdv=origem_a)
        self.gravar(analise, primeira)
        segunda = self.proposta(analise, pdv=origem_b)
        self.assertEqual(segunda["relatorio"]["origem"], "INVESTIGACAO")
        self.assertEqual(segunda["relatorio"]["invalidar"], [])
        self.gravar(analise, segunda)
        reaproveitada = self.proposta(analise, pdv=origem_a, ordem=(2, 0, 3, 1))
        primeira_id = primeira["relatorio"]["identificacao_pdv"]
        segunda_id = segunda["relatorio"]["identificacao_pdv"]
        self.assertNotEqual(primeira_id, segunda_id)
        self.assertEqual(reaproveitada["relatorio"]["origem"], "MEMORIA")
        layouts = self.db.session.scalars(select(CompiladorLayout)).all()
        self.assertEqual({layout.identificacao_pdv for layout in layouts}, {primeira_id, segunda_id})
        self.assertEqual({layout.estado for layout in layouts}, {"APROVADO"})
        for layout in layouts:
            privado = " ".join((layout.titulos, layout.evidencias, layout.mapeamento, layout.identificacao_pdv))
            self.assertNotIn("acacia", privado.lower())
            self.assertNotIn("horizonte", privado.lower())
        adulterada = copy.deepcopy(segunda)
        outra_origem = next(leiaute for leiaute in layouts if leiaute.identificacao_pdv == primeira_id)
        adulterada["relatorio"]["invalidar"] = [{"id": outra_origem.id_layout, "motivo": "divergência"}]
        with self.assertRaises(ETLInputError):
            self.gravar(analise, adulterada)

    def test_edicao_do_lexico_nao_corrompe_upload_e_leiaute_anterior_nao_entra_em_novo_pedido(self):
        analise = self.analises[0]
        original = self.proposta(analise)
        original["relatorio"]["celulas_recodificadas"] = 4
        upload = self.gravar(analise, original)
        novas_bases = SimpleNamespace(versao="2027.01.01-1/2026.12.05-4")
        with patch("motor_etl.etl_decoder_contrato.conhecimento", return_value=novas_bases):
            self.assertEqual(memoria.preparar(analise.id_empresa, "VENDAS")["pedido"]["memoria"], [])
            vinculo = memoria.planos_dos_uploads(analise, [upload])["VENDAS"]
            self.assertEqual(vinculo["plano"], original["relatorio"]["plano"])
        uso = self.db.session.scalar(select(CompiladorUso))
        self.assertEqual(uso.celulas_recodificadas, 4)
        registro = json.loads(uso.mapeamento)
        registro["plano"]["versao"] = VERSAO_PREVIA
        del registro["assinatura_vinculo"]
        uso.versao_compilador = VERSAO_PREVIA
        uso.mapeamento = json.dumps(registro)
        self.db.session.commit()
        self.assertEqual(memoria.planos_dos_uploads(analise, [upload])["VENDAS"]["plano"], registro["plano"])

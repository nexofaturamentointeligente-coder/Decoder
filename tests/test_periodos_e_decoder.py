"""Regressões da análise por período e da leitura compartilhada dos relatórios."""

from datetime import date
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from avaliacao_de_cenario.avaliacao_motor import avaliar_cenario
from motor_etl import etl_processor, etl_runtime, security_gatekeeper
from motor_etl.etl_erros import ETLInputError
from motor_etl.etl_limits import ETLLimits
from raio_x.raio_x import diagnosticar
from tests.test_trava_pdv import COMPRAS, VENDAS, TravaPdvCase


class PeriodoDoProcessamentoTests(TravaPdvCase):
    def _enviar_periodo(self, tipo, intervalo):
        conteudo = VENDAS if tipo == "VENDAS" else COMPRAS
        cabecalho = f"Período: {intervalo}\n".encode() if intervalo else b""
        envio = self._enviar_cliente(tipo, cabecalho + conteudo, "1.500,00" if tipo == "VENDAS" else None)
        self.assertEqual(envio.status_code, 302)
        self.assertTrue(any(u.tipo_relatorio == tipo for u in self._analise().uploads))

    def _indicadores_e_curva(self):
        analise = self._analise()
        ind = analise.indicador
        return (ind.versao_processamento, ind.faturamento_total, ind.total_comprado,
                ind.periodo_base_inicio, ind.periodo_base_fim,
                [(p.posicao_ranking, p.produto_nome, p.faturamento, p.percentual_acumulado, p.classe_abc)
                 for p in analise.curva_abc])

    def test_reprocessamento_recusado_conserva_versao_e_curva_mas_nao_publica(self):
        janeiro = "01/01/2026 a 31/01/2026"
        for tipo in ("VENDAS", "COMPRAS"):
            self._enviar_periodo(tipo, janeiro)
        self.assertEqual(self._processar().status_code, 200)
        anterior = self._indicadores_e_curva()
        self.assertEqual(anterior[:5], (1, Decimal("1500"), Decimal("800"), date(2026, 1, 1), date(2026, 1, 31)))
        self.assertEqual(len(anterior[-1]), 2)
        envio = self._enviar_admin("COMPRAS", b"Periodo: 01/02/2026 a 28/02/2026\n" + COMPRAS, None)
        self.assertEqual(envio.status_code, 302)
        self.assertEqual(self._processar().status_code, 302)
        self.assertTrue(all("períodos incompatíveis" in u.mensagem_erro for u in self._analise().uploads))
        self.assertEqual(self._indicadores_e_curva(), anterior)
        self._publicar()
        self.assertFalse(self._publicada())
        self.assertEqual(self.cli.get(f"/cliente/analise/{self.analise_id}/pdf").status_code, 404)
        self._enviar_periodo("COMPRAS", janeiro)
        self.assertEqual(self._processar().status_code, 200)
        self.assertEqual(self._indicadores_e_curva()[0], 2)
        self._publicar()
        self.assertTrue(self._publicada())

    def test_base_trimestral_nao_cabe_no_cadastro_mensal_mesmo_com_um_relatorio_sem_periodo(self):
        analise = self._analise()
        analise.periodo_inicio, analise.periodo_fim = date(2026, 3, 1), date(2026, 3, 31)
        analise.mes_referencia = 3
        self.db.session.commit()
        self._enviar_periodo("VENDAS", "01/01/2026 a 31/03/2026")
        self._enviar_periodo("COMPRAS", None)
        self.assertEqual(self._processar().status_code, 302)
        self.assertIsNone(self._analise().indicador)
        self.assertEqual(self._analise().curva_abc, [])
        self.assertTrue(all("período cadastrado" in u.mensagem_erro for u in self._analise().uploads))
        self._publicar()
        self.assertFalse(self._publicada())

    def test_acumulado_aparece_no_envio_no_painel_e_no_aviso_sem_perder_a_competencia(self):
        from comunicacao import emails

        analise = self._analise()
        analise.periodo_inicio, analise.periodo_fim = date(2026, 1, 1), date(2026, 3, 31)
        analise.mes_referencia = 3
        self.db.session.commit()
        for cliente, url in ((self.cli, "/cliente/upload"), (self.adm, self.pagina_admin)):
            with self.subTest(url=url):
                resposta = cliente.get(url)
                self.assertEqual(resposta.status_code, 200)
                texto = self._texto(resposta)
                self.assertIn("01/2026 a 03/2026", texto)
                self.assertIn("acumulada", texto.lower())
        self.assertIn("Acumulada", self._texto(self.cli.get("/cliente/dashboard")))
        with patch.object(emails, "enviar_email") as enviar:
            emails.email_analise_publicada(self._analise(), "https://example.invalid/analise")
            self.assertIn("01/2026 a 03/2026", enviar.call_args.args[1])
        self.assertEqual(self._analise().mes_referencia, 3)

    def test_publicacao_de_indicador_antigo_reconfere_tambem_o_arquivo_de_compras(self):
        self._enviar_periodo("VENDAS", "01/01/2026 a 31/01/2026")
        self._enviar_periodo("COMPRAS", "01/02/2026 a 28/02/2026")
        # Simula o acervo anterior à correção. O indicador antigo guardava só o
        # período de vendas, compatível com o cadastro mesmo nesse par inválido.
        with patch.object(etl_processor, "conciliar_periodos", side_effect=lambda vendas, compras: vendas or compras):
            self.assertEqual(self._processar().status_code, 200)
        anterior = self._indicadores_e_curva()
        self.assertEqual(anterior[3:5], (date(2026, 1, 1), date(2026, 1, 31)))
        self.assertIsNone(self._analise().divergencia_periodo)
        with patch("blueprints.admin.run_calculation") as reler:
            self._publicar()
        reler.assert_not_called()
        self.assertFalse(self._publicada())
        self.assertIn("períodos incompatíveis", " ".join(self._flashes(self.adm)))
        self.assertEqual(self._indicadores_e_curva(), anterior)
        self.assertEqual(self.cli.get(f"/cliente/analise/{self.analise_id}/pdf").status_code, 404)

    def _enviar_sem_registro_de_datas(self, compras):
        triar = security_gatekeeper._triar_com_decoder

        def triagem_antiga(*args, **kwargs):
            resultado = triar(*args, **kwargs)
            del resultado["compilador"]["periodo"]
            return resultado

        with patch.object(security_gatekeeper, "_triar_com_decoder", side_effect=triagem_antiga):
            self._enviar_periodo("VENDAS", "01/01/2026 a 31/01/2026")
            self._enviar_periodo("COMPRAS", compras)
        with patch.object(etl_processor, "conciliar_periodos", side_effect=lambda vendas, compras: vendas or compras):
            self.assertEqual(self._processar().status_code, 200)

    def test_indicador_legado_sem_datas_dos_uploads_e_par_incompativel_nao_publica(self):
        self._enviar_sem_registro_de_datas("01/02/2026 a 28/02/2026")
        anterior = self._indicadores_e_curva()
        with patch("blueprints.admin.run_calculation", wraps=etl_runtime.run_calculation) as rever:
            self._publicar()
        rever.assert_called_once()
        self.assertFalse(self._publicada())
        self.assertIn("períodos incompatíveis", " ".join(self._flashes(self.adm)))
        self.assertEqual(self._indicadores_e_curva(), anterior)

    def test_conferencia_de_legado_so_para_leitura_e_falha_temporaria_nao_publica(self):
        self._enviar_sem_registro_de_datas(None)
        anterior = self._indicadores_e_curva()
        with patch("blueprints.admin.run_calculation", side_effect=ETLInputError("busy", "Ocupado")):
            self._publicar()
        self.assertFalse(self._publicada())
        self.assertEqual(self._indicadores_e_curva(), anterior)
        self._publicar()
        self.assertTrue(self._publicada())
        self.assertEqual(self._indicadores_e_curva(), anterior)

    def test_publicacao_e_republicacao_reconferem_datas_e_legado_mostra_base_real(self):
        # A conferência deve pertencer ao trimestre que será restabelecido.
        inicial = self._analise()
        inicial.periodo_fim, inicial.mes_referencia = date(2026, 3, 31), 3
        self.db.session.commit()
        self._enviar_e_processar("1.500,00")
        analise = self._analise()
        analise.periodo_inicio, analise.periodo_fim = date(2026, 3, 1), date(2026, 3, 31)
        analise.mes_referencia = 3
        ind = analise.indicador
        ind.periodo_base_inicio, ind.periodo_base_fim = date(2026, 1, 1), date(2026, 3, 31)
        self.db.session.commit()
        self._publicar()
        self.assertFalse(self._publicada())
        self.assertIn("período cadastrado", self._texto(self.adm.get(self.editor)))
        with patch("inteligencia_artificial.ai_devolutiva.gerar_devolutiva_ia") as gerar:
            self._publicar("gerar_ia")
            gerar.assert_not_called()
        analise = self._analise()
        analise.periodo_inicio = date(2026, 1, 1)
        self.db.session.commit()
        self._publicar()
        self.assertTrue(self._publicada())
        # Divergência em publicação antiga. O conteúdo congelado permanece acessível
        # somente sob as regras de cobertura. O editor veta uma nova publicação.
        analise = self._analise()
        versao = analise.relatorio.versao_rascunho
        analise.periodo_inicio = date(2026, 3, 1)
        self.db.session.commit()
        self._publicar()
        self.assertIn("período cadastrado", " ".join(self._flashes(self.adm)))
        self.assertEqual(self._analise().relatorio.versao_rascunho, versao)
        self.assertEqual(self._analise().referencia_periodo, "01/2026 a 03/2026")
        for caminho in ("/cliente/dashboard", "/cliente/historico", f"/cliente/analise/{self.analise_id}"):
            resposta = self.cli.get(caminho)
            self.assertEqual(resposta.status_code, 200)
            texto = self._texto(resposta)
            self.assertIn("01/01/2026", texto)
            self.assertIn("31/03/2026", texto)
            self.assertNotIn("01/03/2026", texto)
        pdf = self.cli.get(f"/cliente/analise/{self.analise_id}/pdf")
        self.assertEqual(pdf.status_code, 200)
        self.assertIn("202601-202603", pdf.headers["Content-Disposition"])


class DecoderEntreModulosTests(unittest.TestCase):
    def setUp(self):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.pasta = Path(pasta.name)

    def _csv(self, nome, dados, ano=2025):
        caminho = self.pasta / nome
        caminho.write_text(f"Período: 01/01/{ano} a 31/03/{ano}\n" + dados, encoding="utf-8")
        return str(caminho)

    VENDAS = "CDPR;DSMC;QNTVND;MNTVD\n001;Café;3;90\n002;Leite;4;24\n003;Pão;10;20\n"
    OUTRA_ORDEM = "MNTVD;QNTVND;DSMC;CDPR\n90;3;Café;001\n24;4;Leite;002\n20;10;Pão;003\n"
    COMPRAS = "Supplier;Total mercadorias;Valor NF\nSerra;19;21\nDelta SUM;12;14\nLago;23;26\n"

    def test_mesma_leitura_direta_e_pelos_dois_diagnosticos(self):
        compras = self._csv("compras.csv", self.COMPRAS)
        for texto in (self.VENDAS, self.OUTRA_ORDEM):
            with self.subTest(cabecalho=texto.splitlines()[0]):
                vendas = self._csv("vendas.csv", texto)
                for arquivo in (vendas, compras):
                    triagem = security_gatekeeper.triar(arquivo, "csv", ETLLimits())
                    self.assertEqual(triagem["liberado"], "original")
                kpis = etl_processor._calcular_kpis_local(vendas, compras).kpis
                self.assertEqual((kpis["faturamento_total"], kpis["total_comprado"]), (134, 54))
                for resultado in (diagnosticar([vendas]), avaliar_cenario([vendas])["raio_x"]):
                    self.assertEqual(resultado["saude"]["faturamento_total"], kpis["faturamento_total"])
                    self.assertEqual(resultado["saude"]["itens_vendidos"], 3)
                    self.assertEqual(resultado["periodo"]["meses"], 3)

    def test_historico_distinto_soma_mas_copia_reordenada_nao_duplica(self):
        vendas = self._csv("vendas.csv", self.VENDAS)
        copia = self._csv("copia.csv", self.OUTRA_ORDEM)
        outro = self._csv("outro.csv", self.OUTRA_ORDEM, 2026)
        for calcular in (diagnosticar, avaliar_cenario):
            with self.subTest(modulo=calcular.__name__):
                resultado = calcular([vendas, outro])
                self.assertEqual(resultado.get("raio_x", resultado)["saude"]["faturamento_total"], 268)
                for repetido in (vendas, copia):
                    with self.assertRaises(ETLInputError) as erro:
                        calcular([vendas, repetido])
                    self.assertIn(erro.exception.code, ("raio_x_repetido", "avaliacao_sobreposicao"))

    def test_copia_com_linhas_em_outra_ordem_e_copia_sem_datas(self):
        titulos, *linhas = self.OUTRA_ORDEM.splitlines()
        inverso = "\n".join([titulos, *reversed(linhas)]) + "\n"
        for declarar in (True, False):
            with self.subTest(declarar=declarar):
                caminhos = []
                for nome, texto in (("vendas.csv", self.VENDAS), ("segunda.csv", inverso)):
                    if declarar:
                        caminhos.append(self._csv(nome, texto))
                    else:
                        caminho = self.pasta / nome
                        caminho.write_text(texto, encoding="utf-8")
                        caminhos.append(str(caminho))
                self.assertEqual(diagnosticar(caminhos[:1])["saude"]["faturamento_total"], 134)
                if declarar:
                    with self.assertRaises(ETLInputError) as recusa:
                        diagnosticar(caminhos)
                    self.assertEqual(recusa.exception.code, "raio_x_repetido")
                else:
                    resultado = diagnosticar(caminhos)
                    self.assertEqual(resultado["saude"]["faturamento_total"], 134)
                    self.assertEqual(resultado["saude"]["itens_vendidos"], 3)
                    self.assertIn("repete as vendas do arquivo 1", " ".join(resultado["avisos"]))

    def test_copia_sem_colunas_de_custo_estoque_e_filial_nao_duplica_a_receita(self):
        detalhado = self._csv("original.csv", "Filial: 001 - Loja 1\n"
                              "Codigo;Produto;Qtde;Valor Total;Estoque;Total Custo\n"
                              "001;Café;3;90;8;60\n002;Leite;4;24;3;19\n003;Pão;10;20;31;10\n")
        copia = self._csv("reduzido.csv", self.OUTRA_ORDEM)
        for fontes in ([detalhado, copia], [copia, detalhado]):
            with self.subTest(fontes=fontes):
                for caminho in fontes:
                    self.assertEqual(diagnosticar([caminho])["saude"]["faturamento_total"], 134)
                with self.assertRaises(ETLInputError) as recusa:
                    diagnosticar(fontes)
                self.assertEqual(recusa.exception.code, "raio_x_repetido")
                with self.assertRaises(ETLInputError) as recusa:
                    avaliar_cenario(fontes)
                self.assertEqual(recusa.exception.code, "avaliacao_sobreposicao")

    def test_copia_reduzida_nao_pode_ocultar_o_codigo_ou_a_competencia(self):
        original = self._csv("primeiro.csv", self.VENDAS)
        sem_codigo = "MNTVD;QNTVND;DSMC\n20;10;Pão\n24;4;Leite\n90;3;Café\n"
        for dados, datada in ((sem_codigo, True), (self.OUTRA_ORDEM, False), (sem_codigo, False)):
            arquivo = self.pasta / "segunda.csv"
            if datada:
                self._csv(arquivo.name, dados)
            else:
                arquivo.write_text(dados, encoding="utf-8")
            self.assertEqual(diagnosticar([str(arquivo)])["saude"]["faturamento_total"], 134)
            for arquivos in ([original, str(arquivo)], [str(arquivo), original]):
                with self.subTest(datada=datada, codigo="CDPR" in dados, primeiro=arquivos[0]):
                    with self.assertRaises(ETLInputError) as recusa:
                        diagnosticar(arquivos)
                    self.assertEqual(recusa.exception.code, "raio_x_repetido")
        # Códigos diferentes informados nos dois arquivos e períodos distintos são evidências.
        outra_grade = self._csv("grade.csv", self.VENDAS.replace("001;", "201;").replace("002;", "202;"))
        seguinte = self._csv("seguinte.csv", sem_codigo, 2026)
        for segundo in (outra_grade, seguinte):
            self.assertEqual(diagnosticar([original, segundo])["saude"]["faturamento_total"], 268)

    def test_uma_venda_isolada_sem_competencia_nao_comprova_copia_do_mes(self):
        item = "Codigo;Produto;Qtde;Valor Total\n1;Café;1;20\n"
        datado = self._csv("periodo.csv", item)
        avulso = self.pasta / "avulso.csv"
        avulso.write_text(item, encoding="utf-8")
        for arquivos in ([datado, str(avulso)], [str(avulso), datado]):
            resultado = diagnosticar(arquivos)
            self.assertEqual(resultado["saude"]["faturamento_total"], 40)
            self.assertIn("Confira se são vendas diferentes", " ".join(resultado["avisos"]))
        outro = self._csv("outra_data.csv", item, 2026)
        for arquivos in ([str(avulso), datado, datado], [outro, str(avulso), datado, datado]):
            with self.assertRaises(ETLInputError) as recusa:
                diagnosticar(arquivos)
            self.assertEqual(recusa.exception.code, "raio_x_repetido")
        sem_data = diagnosticar([datado, str(avulso), str(avulso)])
        self.assertEqual(sem_data["saude"]["faturamento_total"], 40)

    def test_mesmo_total_em_documentos_distintos_ou_em_outros_itens_nao_e_copia(self):
        for titulo, valores in (("Nr. Doc.", ("101", "102")), ("Loja", ("A", "B")),
                                 ("Data", ("01/02/2025", "02/02/2025"))):
            with self.subTest(titulo=titulo):
                caminhos = [self._csv(f"{n}.csv", f"Codigo;Produto;Qtde;Valor Total;{titulo}\n"
                                      f"001;Café;3;90;{valor}\n002;Leite;4;24;{valor}\n")
                            for n, valor in enumerate(valores)]
                self.assertEqual(diagnosticar(caminhos)["saude"]["faturamento_total"], 228)
        primeiro = self._csv("primeiro.csv", self.VENDAS)
        segundo = self._csv("segundo.csv", self.VENDAS.replace("Pão", "Couve"))
        self.assertEqual(diagnosticar([primeiro, segundo])["saude"]["faturamento_total"], 268)

    def test_vendas_iguais_em_duas_filiais_identificadas_continuam_distintas(self):
        caminhos = [self._csv(f"filial{n}.csv", f"Filial: 00{n} - Loja {n}\n" + self.VENDAS) for n in (1, 2)]
        self.assertEqual(diagnosticar(caminhos)["saude"]["faturamento_total"], 268)

    def test_titulos_desconhecidos_e_compras_nao_viram_vendas(self):
        ilegivel = self._csv("ilegivel.csv", self.VENDAS.replace("CDPR;DSMC;QNTVND;MNTVD", "AA;BB;CC;DD"))
        compras = self._csv("compras.csv", self.COMPRAS)
        for calcular in (diagnosticar, avaliar_cenario):
            for arquivo in (ilegivel, compras):
                with self.subTest(modulo=calcular.__name__, arquivo=arquivo), self.assertRaises(ETLInputError):
                    calcular([arquivo])

    def test_memoria_de_vendas_e_restrita_ao_pedido_autenticado(self):
        pedido = {"tipo": "VENDAS", "memoria": [], "biblioteca": {}}
        with patch.object(etl_runtime, "_run_job", side_effect=ETLInputError("infra", "falha")) as trabalho:
            with self.assertRaises(ETLInputError), etl_runtime.memoria_do_raio_x(pedido):
                etl_runtime.run_raio_x(["arquivo.csv"])
            self.assertIs(trabalho.call_args.kwargs["compilador"], pedido)
            for funcao in (etl_runtime.run_raio_x, etl_runtime.run_avaliacao_cenario):
                with self.assertRaises(ETLInputError):
                    funcao(["arquivo.csv"])
                self.assertNotIn("compilador", trabalho.call_args.kwargs)

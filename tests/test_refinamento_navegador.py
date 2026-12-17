"""Regressão da segunda rodada de interface com Flask e navegador reais.

Execute com NEXO_TEST_BROWSER=1 e as mesmas dependências de NavegadorCase.
"""

import unittest

from tests.apoio_aparencia import escolher_modo
from tests.test_csp_navegador import _COLETOR
from tests.test_overflow_navegador import NavegadorCase, _BROWSER
from tests.test_tema_navegador import _RELOGIO_DO_TEMA


@unittest.skipUnless(_BROWSER, "Defina NEXO_TEST_BROWSER=1 e instale o Playwright para os testes de navegador.")
class RefinamentoNavegadorTests(NavegadorCase):
    def _configuracoes(self, perfil, largura=1440, altura=900):
        pagina = self.abrir(largura, altura)
        pagina.add_init_script(_COLETOR)
        self.entrar(pagina, perfil + "-test@example.invalid")
        self.ir(pagina, f"/{perfil}/configuracoes")
        return pagina

    def _aba(self, pagina, caminho):
        aba = pagina.context.new_page()
        aba.route("**/*", self._rota)
        aba.on("pageerror", lambda erro: self.erros_js.append(str(erro)))
        aba.add_init_script(_COLETOR)
        self.ir(aba, caminho)
        aba.evaluate("window.__paginaOriginal = true")
        return aba

    def _conferir(self, pagina, modo, tema):
        pagina.locator(f'html[data-theme="{tema}"][data-bs-theme="{tema}"][data-color-mode="{modo}"]').wait_for()
        self.assertEqual(pagina.evaluate("NEXO.tema"), tema)
        self.assertEqual(pagina.evaluate("window.__cspViolations || []"), [])
        self.assertEqual(pagina.locator("#themeToggle").count(), 0)
        if pagina.locator("#modo-cor").count():
            self.assertEqual(pagina.locator("#modo-cor input:checked").count(), 1)
            self.assertTrue(pagina.locator("#modo-cor-" + modo).is_checked())

    def test_sistema_e_escolhas_manuais_nos_dois_portais(self):
        for perfil in ("admin", "cliente"):
            with self.subTest(perfil=perfil):
                p = self._configuracoes(perfil)
                p.emulate_media(color_scheme="light")
                self._conferir(p, "dark", "dark")
                self.assertIsNone(p.evaluate("localStorage.getItem('theme')"))
                self.assertEqual(p.get_by_role("group", name="Modo de cor").count(), 1)
                for rotulo in ("Claro", "Escuro", "Sistema"):
                    self.assertEqual(p.get_by_role("radio", name=rotulo, exact=True).count(), 1)
                self.assertEqual(p.locator("form [name=modo-cor]").count(), 0)
                escolher_modo(self, p, "system")
                for tema in ("light", "dark", "light"):
                    p.emulate_media(color_scheme=tema)
                    self._conferir(p, "system", tema)
                    self.assertEqual(p.evaluate("localStorage.getItem('theme')"), "system")
                p.reload(wait_until="load")
                self._conferir(p, "system", "light")
                for modo in ("light", "dark"):
                    escolher_modo(self, p, modo)
                    for tema in ("dark", "light"):
                        p.emulate_media(color_scheme=tema)
                        p.wait_for_timeout(100)
                        self._conferir(p, modo, modo)
                        self.assertEqual(p.evaluate("localStorage.getItem('theme')"), modo)
                p.context.close()

    def test_sistema_antes_da_pintura_e_apos_nova_entrada(self):
        p = self._configuracoes("cliente", 390, 844)
        p.emulate_media(color_scheme="light")
        escolher_modo(self, p, "system")
        p.add_init_script(_RELOGIO_DO_TEMA)
        p.reload(wait_until="load")
        self._conferir(p, "system", "light")
        self.assertEqual(p.evaluate("window.__temaAoNascerBody"), "light")
        inicio = p.evaluate("window.__temaAplicadoEm")
        self.assertIsNotNone(inicio)
        for pintura in p.evaluate("performance.getEntriesByType('paint').map(p => p.startTime)"):
            self.assertLessEqual(inicio, pintura)
        p.evaluate("document.querySelector('.nav-logout-form').submit()")
        p.wait_for_url("**/auth/login*")
        self.assertEqual(p.locator("html").get_attribute("data-theme"), "dark")
        self.assertEqual(p.locator("#modo-cor").count(), 0)
        self.assertEqual(p.evaluate("localStorage.getItem('theme')"), "system")
        self.entrar(p, "cliente-test@example.invalid")
        self._conferir(p, "system", "light")
        p.emulate_media(color_scheme="dark")
        self._conferir(p, "system", "dark")

    def test_outra_aba_mantem_formularios_foco_e_preferencia(self):
        for perfil, campo in (("cliente", "#nome"), ("admin", "textarea[name=conteudo]")):
            with self.subTest(perfil=perfil):
                origem = self._configuracoes(perfil)
                aba = self._aba(origem, f"/{perfil}/configuracoes")
                aba.emulate_media(color_scheme="light")
                entrada = aba.locator(campo).first
                entrada.fill("Um rascunho local, sem envio")
                token = aba.locator('input[name="csrf_token"]').first.input_value()
                self.assertTrue(token)
                escolher_modo(self, origem, "system")
                self._conferir(aba, "system", "light")
                aba.emulate_media(color_scheme="dark")
                self._conferir(aba, "system", "dark")
                escolher_modo(self, origem, "light")
                self._conferir(aba, "light", "light")
                origem.evaluate("localStorage.clear()")
                self._conferir(aba, "dark", "dark")
                self.assertEqual(entrada.input_value(), "Um rascunho local, sem envio")
                self.assertTrue(entrada.evaluate("e=>e===document.activeElement"))
                self.assertEqual(aba.locator('input[name="csrf_token"]').first.input_value(), token)
                self.assertTrue(aba.evaluate("window.__paginaOriginal === true"))
                origem.context.close()

    def test_graficos_da_administracao_do_cliente_e_da_analise(self):
        for perfil, telas in (
            ("admin", [("/admin/dashboard", ["chartStatus", "chartPlano", "chartAnalisesStatus"])]),
            ("cliente", [("/cliente/dashboard", ["chartCliente", "chartPressaoCliente", "chartAbcCliente", "chartHistoricoCliente"]),
                         (f"/cliente/analise/{self.analise_id}", ["chartAnaliseCli", "chartAbcAnalise"])]),
        ):
            p = self._configuracoes(perfil)
            escolher_modo(self, p, "system")
            for url, ids in telas:
                with self.subTest(url=url):
                    aba = self._aba(p, url)
                    for nome in ids:
                        aba.wait_for_selector(f"#{nome}.js-plotly-plot .main-svg", state="attached", timeout=6000)
                    aba.wait_for_timeout(350)
                    dados = """ids => ids.map(id => document.getElementById(id).data.map(
                        t=>[t.type, t.x, t.y, t.values, t.value, t.customdata]))"""
                    antes = aba.evaluate(dados, ids)
                    for tema in ("dark", "light", "dark"):
                        aba.emulate_media(color_scheme=tema)
                        self._conferir(aba, "system", tema)
                        aba.wait_for_timeout(180)
                        cores = aba.evaluate("""ids => ids.map(id=>{
                            const e=document.getElementById(id), c=NEXO.colors;
                            const especiais = {
                                chartAbcAnalise: () => e.data[0].marker.line.color===c.abcEdge,
                                chartAbcCliente: () => e.data[0].marker.line.color===c.abcEdge,
                                chartHistoricoCliente: () => e.data[0].line.color===c.info,
                                chartPressaoCliente: () => e.data[0].title.font.color===c.text,
                                chartCliente: () => e.data[0].marker.color[1]===c.info,
                                chartAnaliseCli: () => e.data[0].marker.color[1]===c.barInfo,
                                chartStatus: () => e.data[0].marker.colors[0]===c.green,
                                chartPlano: () => e.data[0].marker.color[0]===c.planBronze,
                                chartAnalisesStatus: () => e.data[0].marker.color[0]===c.barAmber
                            };
                            return e.layout.font.color===c.text && e.layout.hoverlabel.bgcolor===c.tooltip
                                && especiais[id]() && e.querySelectorAll('.plot-container').length===1;
                        })""", ids)
                        self.assertEqual(cores, [True]*len(ids), (tema, ids))
                        self.assertEqual(aba.evaluate(dados, ids), antes)
                        self.assertTrue(aba.evaluate("window.__paginaOriginal === true"))
                    aba.close()
            p.context.close()

    def test_troca_rapida_na_animacao_e_legenda_selecionada(self):
        p = self._configuracoes("cliente")
        p.emulate_media(color_scheme="dark", reduced_motion="no-preference")
        escolher_modo(self, p, "system")
        p.goto(self.base + "/cliente/dashboard", wait_until="domcontentloaded")
        p.locator("#chartPressaoCliente text.number").first.wait_for(state="attached")
        p.evaluate("window.__paginaOriginal = true")
        p.wait_for_timeout(225)
        for cor in ("light", "dark", "light"):
            p.emulate_media(color_scheme=cor)
            self._conferir(p, "system", cor)
            p.wait_for_timeout(75)
        # O fim da animação anterior não pode restaurar o preenchimento escuro no SVG.
        p.wait_for_timeout(1300)
        estado = p.evaluate("""() => {
            const numero = document.getElementById('chartPressaoCliente');
            const comp = document.getElementById('chartCliente');
            const amostra = document.createElement('span');
            amostra.style.color = dashboardData.pressao_estoque > 0 ? NEXO.colors.amberSoft : NEXO.colors.neutral;
            document.body.append(amostra);
            const esperado = getComputedStyle(amostra).color;
            amostra.remove();
            return [getComputedStyle(numero.querySelector('text.number')).fill === esperado,
                    numero.data[0].value === Number(dashboardData.pressao_estoque),
                    comp.data[0].y.every((v,i)=>v===dashboardData.comparativo.values[i])];
        }""")
        self.assertEqual(estado, [True, True, True])
        legenda = p.locator("#chartHistoricoCliente .legendtoggle").first
        legenda.evaluate("e => e.scrollIntoView({block:'center', behavior:'instant'})")
        p.wait_for_timeout(200)
        antes = p.evaluate("scrollY")
        legenda.click()
        p.wait_for_timeout(650)
        serie = 'document.getElementById("chartHistoricoCliente").data[0].visible'
        self.assertEqual(p.evaluate(serie), "legendonly")
        p.emulate_media(color_scheme="dark")
        self._conferir(p, "system", "dark")
        self.assertEqual(p.evaluate(serie), "legendonly")
        self.assertLessEqual(abs(p.evaluate("scrollY") - antes), 1)
        self.assertTrue(p.evaluate("window.__paginaOriginal === true"))

    def test_nexobot_orienta_pelo_seletor_atual_sem_alterar_pergunta(self):
        p = self._configuracoes("cliente")
        p.click("#nexobotLauncher")
        p.wait_for_selector("#nexobotPanel:not([hidden])")
        p.fill("#nexobotInput", "Mude o tema.")
        p.keyboard.press("Enter")
        resposta = p.locator(".nb-msg.nb-bot .nb-bubble").filter(has_text="Modo de cor").last
        resposta.wait_for()
        self.assertIn("Aparência", resposta.inner_text())
        self.assertIn("Claro, Escuro ou Sistema", resposta.inner_text())
        self.assertNotIn("botão de sol ou lua", resposta.inner_text())
        self.assertIn("Mude o tema.", p.locator("#nexobotMsgs").inner_text())
        self._conferir(p, "dark", "dark")

    def _ancora(self, pagina, nome):
        pagina.wait_for_url("**/#" + nome)
        pagina.evaluate("() => document.fonts.ready")
        pagina.wait_for_timeout(240)
        medida = pagina.evaluate("""id=>{
            const secao = document.getElementById(id);
            const alvo = document.getElementById(secao.getAttribute('aria-labelledby'));
            const cabeca = document.querySelector('.nexo-header').getBoundingClientRect();
            const titulo = alvo.getBoundingClientRect();
            const anterior = secao.previousElementSibling;
            return [Math.abs(secao.getBoundingClientRect().top - cabeca.bottom),
                titulo.top >= cabeca.bottom && titulo.bottom<=innerHeight,
                !anterior || anterior.getBoundingClientRect().bottom <= cabeca.bottom+1,
                alvo.contains(document.elementFromPoint(innerWidth/2, (titulo.top+titulo.bottom)/2)),
                document.documentElement.scrollWidth<=innerWidth,
                document.querySelector('#landing-menu-toggle').getAttribute('aria-expanded')==='false'];
        }""", nome)
        self.assertLessEqual(medida[0], 1, (nome, medida))
        self.assertTrue(all(medida[1:]), (nome, medida))

    def test_cinco_destinos_por_menu_rodape_e_chamadas(self):
        for largura, altura in ((320, 568), (844, 390), (1440, 900)):
            p = self.abrir(largura, altura)
            self.ir(p, "/")
            for local in ("#landing-navigation", "footer nav", ".hero-cta"):
                destinos = ["planos", "demonstracao"]
                if local != ".hero-cta":
                    destinos += ["como-funciona", "inicio", "indicadores"]
                for nome in destinos:
                    with self.subTest(largura=largura, local=local, secao=nome):
                        if local == "#landing-navigation" and largura <= 992:
                            p.click("#landing-menu-toggle")
                        p.click(f'{local} a[href="#{nome}"]')
                        self._ancora(p, nome)
            p.context.close()

    def test_fragmentos_historico_teclado_e_mudanca_de_altura(self):
        p = self.abrir(390, 844)
        self.ir(p, "/#planos")
        self._ancora(p, "planos")
        p.focus("#landing-menu-toggle")
        p.keyboard.press("Enter")
        self.assertEqual(p.evaluate("document.activeElement.hash"), "#inicio")
        p.keyboard.press("Tab")
        p.keyboard.press("Enter")
        self._ancora(p, "como-funciona")
        p.go_back()
        self._ancora(p, "planos")
        p.go_forward()
        self._ancora(p, "como-funciona")
        p.set_viewport_size({"width": 844, "height": 390})
        self._ancora(p, "como-funciona")
        p.locator("#problema").evaluate("e=>e.style.paddingBottom='210px'")
        self._ancora(p, "como-funciona")
        p.mouse.wheel(0, 220)
        p.wait_for_timeout(300)
        lido = p.evaluate("scrollY")
        p.locator("#como-funciona").evaluate("e=>e.style.paddingBottom='210px'")
        p.wait_for_timeout(300)
        self.assertLessEqual(abs(p.evaluate("scrollY") - lido), 1)

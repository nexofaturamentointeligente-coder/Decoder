"""Regressão visual do Iceberg e dos portais, sobre o Flask com dados sintéticos."""
from sqlalchemy import select

from tests.test_iceberg import OFERTAS
from tests.apoio_aparencia import escolher_modo
from tests.test_overflow_navegador import NavegadorCase


TELAS = ((360, 800), (390, 844), (430, 932), (844, 390), (768, 1024), (1366, 768),
         (1920, 1080), (2560, 1440), (3840, 2160))


class FrontendNavegadorTests(NavegadorCase):
    def vigiar_recursos(self, pagina):
        def conferir(r):
            if r.url.startswith(self.base + "/static/") and r.status >= 400:
                self.erros_js.append(f"{r.status} {r.url}")
        pagina.on("response", conferir)

    def test_modulos_camadas_pacotes_teclado_sem_compra_ou_envio(self):
        p = self.abrir(1366, 768)
        self.vigiar_recursos(p)
        self.ir(p, "/")
        envios = []
        p.on("request", lambda r: envios.append(r.url) if r.method != "GET" else None)
        botoes = p.locator("[data-ice-select]")
        self.assertEqual(botoes.count(), 8)
        for i, (key, (_, _, camadas)) in enumerate(OFERTAS.items()):
            with self.subTest(oferta=key):
                botao = botoes.nth(i)
                botao.press("Enter" if i % 2 else "Space")
                self.assertEqual(botao.get_attribute("aria-pressed"), "true")
                self.assertEqual(p.locator('[data-ice-select][aria-pressed=true]').count(), 1)
                self.assertEqual(p.locator(".ice-card:visible").get_attribute("data-ice-card"), key)
                self.assertEqual(p.locator('[data-ice-layer].is-lit').evaluate_all(
                    "lista => lista.map(e => e.dataset.iceLayer)"), camadas.split())
                self.assertIn("R$", p.locator("[data-ice-status]").text_content())
        botoes.last.press("Home")
        self.assertEqual(botoes.first.get_attribute("aria-pressed"), "true")
        p.keyboard.press("ArrowDown")
        self.assertTrue(botoes.nth(1).evaluate("e=>e===document.activeElement"))
        self.assertEqual(botoes.nth(1).get_attribute("aria-pressed"), "true")
        self.assertNotEqual(botoes.nth(1).evaluate("e=>getComputedStyle(e).outlineStyle"), "none")
        self.assertEqual(p.locator("dialog[open]").count(), 0)
        self.assertEqual(envios, [])

    def test_arte_selecionavel_pelo_toque_e_animacao_opcional(self):
        c = self.navegador.new_context(viewport={"width": 390, "height": 844}, has_touch=True,
                                       reduced_motion="no-preference")
        self.addCleanup(c.close)
        p = c.new_page()
        p.on("pageerror", lambda e: self.erros_js.append(str(e)))
        self.vigiar_recursos(p)
        p.route("**/*", self._rota)
        self.ir(p, "/")
        self.assertFalse(p.locator(".iceberg").evaluate("e=>e.classList.contains('is-moving')"))
        p.locator(".ice-art").evaluate("e=>e.scrollIntoView({behavior:'instant',block:'center'})")
        p.wait_for_selector(".iceberg.is-moving")
        p.locator("[data-ice-motion]").tap()
        self.assertFalse(p.locator(".iceberg").evaluate("e=>e.classList.contains('is-moving')"))
        p.locator("[data-ice-motion]").tap()
        p.wait_for_selector(".iceberg.is-moving")
        p.emulate_media(reduced_motion="reduce")
        p.wait_for_selector("[data-ice-motion]", state="hidden")
        self.assertEqual(p.locator(".ice-mass").evaluate("e=>getComputedStyle(e).animationName"), "none")
        for key, x, y in (("f1", 180, 175), ("f2", 176, 259), ("f3", 171, 333),
                          ("a1", 180, 409), ("a2", 194, 477), ("domo", 179, 86)):
            arte = p.locator(".ice-art")
            arte.evaluate("e=>e.scrollIntoView({behavior:'instant',block:'center'})")
            caixa = arte.bounding_box()
            p.touchscreen.tap(caixa["x"] + caixa["width"]*x/400, caixa["y"] + caixa["height"]*y/540)
            self.assertEqual(p.locator(".ice-card:visible").get_attribute("data-ice-card"), key)
        p.locator('[data-ice-select="total"]').tap()
        self.assertEqual(p.locator(".ice-card:visible").get_attribute("data-ice-card"), "total")

    def test_sem_javascript_as_oito_fichas_continuam_disponiveis(self):
        contexto = self.navegador.new_context(viewport={"width": 360, "height": 800}, java_script_enabled=False)
        self.addCleanup(contexto.close)
        p = contexto.new_page()
        p.route("**/*", self._rota)
        self.vigiar_recursos(p)
        self.ir(p, "/")
        self.assertEqual(p.locator(".ice-card:visible").count(), 8)
        self.assertEqual(p.locator(".ice-choice:visible").count(), 0)
        self.assertEqual(p.locator(".ice-prices:visible").count(), 8)
        self.assertEqual(p.locator(".motion-demo a[href$='.mp4']").count(), 1)
        p.locator(".ice-compare summary").click()
        self.assertEqual(p.locator(".ice-compare tbody tr:visible").count(), 8)

    def test_filme_e_todas_as_fichas_cabem_nas_nove_telas(self):
        p = self.abrir(1366, 768)
        self.vigiar_recursos(p)
        self.ir(p, "/")
        p.locator(".ice-compare summary").press("Enter")
        for x, y in TELAS:
            with self.subTest(tela=(x, y)):
                p.set_viewport_size({"width": x, "height": y})
                p.wait_for_timeout(250)
                video = p.locator("video")
                video.evaluate("v=>v.scrollIntoView({block:'center',behavior:'instant'})")
                p.wait_for_function("()=>document.querySelector('#nexo-demo-frame').dataset.visibility==='full'")
                v = video.bounding_box()
                self.assertAlmostEqual(v["width"] / v["height"], 16 / 9, delta=.002)
                self.assertGreaterEqual(v["y"], p.locator(".nexo-header").bounding_box()["height"]-.5)
                self.assertLessEqual(v["y"] + v["height"], y+.5)
                self.assertTrue(video.evaluate("v=>v.muted && v.paused && !v.controls && !v.loop"))
                self.assertEqual(video.evaluate("v=>getComputedStyle(v).objectFit"), "contain")
                self.assertLessEqual(p.evaluate("document.documentElement.scrollWidth"), x+1)
                for botao in p.locator("[data-ice-select]").all():
                    botao.press("Enter")
                    excesso = p.evaluate("""() => [...document.querySelectorAll(
                        '#planos .ice-scene,#planos button,#planos .ice-card:not([hidden]),.ice-prices dd,.ice-compare td')]
                        .filter(e=>e.offsetWidth && (e.getBoundingClientRect().left<-.5 ||
                          e.getBoundingClientRect().right>innerWidth+.5 || e.scrollWidth>e.clientWidth+1))
                        .map(e=>e.className+' '+e.innerText.slice(0,25))""")
                    self.assertEqual(excesso, [])

    def test_formularios_de_upload_e_nivelamento_nos_dois_portais_e_temas(self):
        from models import Analise
        a = self.db.session.scalar(select(Analise).filter_by(id_empresa=self.empresa_id, mes_referencia=2))
        rotas = [("admin", f"/admin/analise/{a.id_analise}/upload"), ("cliente", "/cliente/upload")]
        self.db.session.remove()
        for perfil, url in rotas:
            p = self.abrir(1366, 768)
            self.vigiar_recursos(p)
            self.entrar(p, perfil+"-test@example.invalid")
            self.ir(p, url)
            par = p.locator(".upload-pair").first
            self.assertEqual(par.locator("form").count(), 2)
            self.assertEqual(par.locator('input[name="valor_pdv_informado"][required]').count(), 1)
            for i, tipo in enumerate(("VENDAS", "COMPRAS")):
                f = par.locator("form").nth(i)
                self.assertEqual(f.get_attribute("method").upper(), "POST")
                self.assertEqual(f.get_attribute("action"), url)
                self.assertEqual(f.get_attribute("enctype"), "multipart/form-data")
                self.assertEqual(f.locator('[name="tipo_relatorio"]').input_value(), tipo)
                self.assertTrue(f.locator('[name="csrf_token"]').input_value())
                self.assertEqual(f.locator('input[type=file]').get_attribute("accept"), ".csv,.xlsx")
            par.locator('input[type=file]').first.set_input_files({
                "name": "vendas-"+"segunda-loja-"*9+".csv", "mimeType": "text/csv", "buffer": b"teste\n"})
            for tema in ("dark", "light"):
                if tema == "light":
                    escolher_modo(self, p, tema, teclado=True)
                    self.assertEqual(par.locator("input[type=file]").first.evaluate("e => e.files.length"), 1)
                self.assertEqual(p.locator("html").get_attribute("data-theme"), tema)
                self.assertEqual(p.locator("html").get_attribute("data-bs-theme"), tema)
                for x, y in ((320, 568), (359, 740), (992, 720), *TELAS):
                    with self.subTest(perfil=perfil, tema=tema, tela=(x, y)):
                        p.set_viewport_size({"width": x, "height": y})
                        p.wait_for_timeout(160)
                        self.assertLessEqual(p.evaluate("document.documentElement.scrollWidth"), x+1)
                        if perfil == "admin":
                            resumo = p.locator(".upload-summary")
                            self.assertIn("Aguardando relatório", resumo.inner_text())
                            self.assertIn("Divergente do PDV", resumo.inner_text())
                            itens = resumo.locator(".nexo-badge, .fw-num")
                            self.assertGreaterEqual(itens.count(), 4)
                            self.assertTrue(itens.evaluate_all("""lista => lista.every(el => {
                                const r = el.getBoundingClientRect();
                                const caixa = el.parentElement.getBoundingClientRect();
                                return r.width > 0 && r.left >= caixa.left - 1 &&
                                    r.right <= caixa.right + 1 && el.scrollWidth <= el.clientWidth + 1 &&
                                    el.scrollHeight <= el.clientHeight + 1;
                            })"""))
                        for seletor in (".upload-slot", ".upload-slot-head .title", ".dropzone", "button[type=submit]"):
                            a, b = [el.bounding_box() for el in par.locator(seletor).all()]
                            self.assertLessEqual(b["x"]+b["width"], x+1)
                            if perfil == "cliente" and seletor in (".dropzone", "button[type=submit]"):
                                robo = p.locator("#nexobotLauncher").bounding_box()
                                self.assertGreaterEqual(robo["width"], 44)
                                self.assertGreaterEqual(robo["height"], 44)
                                self.assertLessEqual(robo["y"] + robo["height"], min(a["y"], b["y"]) + .5)
                                self.assertEqual(p.locator(".topbar-right #nexobotLauncher:visible").count(), 1)
                            if x >= 768:
                                self.assertAlmostEqual(a["y"], b["y"], delta=1, msg=seletor)
                                if seletor != ".upload-slot-head .title":
                                    self.assertAlmostEqual(a["height"], b["height"], delta=1, msg=seletor)
                            else:
                                self.assertGreater(b["y"], a["y"]+a["height"])
            p.reload(wait_until="load")
            self.assertEqual(p.locator("html").get_attribute("data-theme"), "light")
            p.context.close()

    def test_altura_e_largura_reais_dos_graficos_pareados_apos_giro(self):
        p = self.abrir(1366, 768)
        self.entrar(p, "cliente-test@example.invalid")
        for rota in ("/cliente/dashboard", f"/cliente/analise/{self.analise_id}"):
            self.ir(p, rota)
            for x, y in ((1366, 768), (390, 844), (1920, 1080)):
                p.set_viewport_size({"width": x, "height": y})
                p.wait_for_timeout(750)
                self.assertEqual(p.locator("[data-par-abc] .chart-box").count(), 2)
                for row in p.locator(".plot-row:has(.chart-box)").all():
                    caixas = row.locator(".chart-box").all()
                    medidas = [e.bounding_box() for e in caixas]
                    for e, area in zip(caixas, medidas):
                        svg = e.locator("svg.main-svg").first.bounding_box()
                        for chave in ("width", "height"):
                            self.assertAlmostEqual(area[chave], svg[chave], delta=1, msg=e.get_attribute("id"))
                    if x >= 1200 and len(medidas) == 2:
                        self.assertAlmostEqual(medidas[0]["y"], medidas[1]["y"], delta=1)
                        self.assertAlmostEqual(medidas[0]["height"], medidas[1]["height"], delta=1)

    def test_ajuda_tem_espaco_proprio_sem_cobrir_acoes_do_cliente(self):
        p = self.abrir(1366, 768)
        self.entrar(p, "cliente-test@example.invalid")
        for caminho in ("/cliente/historico", "/cliente/tickets", "/cliente/configuracoes", "/cliente/avaliacao"):
            self.ir(p, caminho)
            for x, y in ((320, 568), *TELAS[:7]):
                with self.subTest(tela=(x, y), caminho=caminho):
                    p.set_viewport_size({"width": x, "height": y})
                    p.evaluate("window.scrollTo({top: 0, behavior: 'instant'})")
                    p.wait_for_timeout(140)
                    medidas = p.evaluate("""() => {
                        const ajuda = document.querySelector('#nexobotLauncher');
                        const titulo = document.querySelector('.topbar-title');
                        const barra = document.querySelector('.topbar').getBoundingClientRect();
                        const r = ajuda.getBoundingClientRect();
                        const alvo = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
                        return [
                            r.width >= 44 && r.height >= 44 && ajuda.contains(alvo),
                            r.left >= titulo.getBoundingClientRect().right && r.right <= barra.right,
                            r.top >= barra.top && r.bottom <= barra.bottom,
                            r.bottom <= document.querySelector('#conteudo').getBoundingClientRect().top,
                            titulo.scrollWidth <= titulo.clientWidth + 1 && titulo.scrollHeight <= titulo.clientHeight + 1
                        ];
                    }""")
                    self.assertEqual(medidas, [True] * 5)
            p.locator("#nexobotLauncher").press("Enter")
            self.assertTrue(p.locator("#nexobotPanel").is_visible())
            p.keyboard.press("Escape")
            self.assertTrue(p.evaluate("document.activeElement.id === 'nexobotLauncher'"))
        p.context.close()

    def test_acesso_restrito_e_contador_de_notificacoes_cabem_na_barra(self):
        """O 403 real mantém o nome do recurso e os comandos, inclusive com 99+ avisos."""
        from models import Notificacao

        self.db.session.add_all(
            Notificacao(id_usuario=self.cliente_id, texto=f"Aviso fictício {i}", link_destino="/cliente/tickets")
            for i in range(101)
        )
        self.db.session.commit()
        self.db.session.remove()
        contexto = self.navegador.new_context(viewport={"width": 390, "height": 844},
                                               locale="pt-BR", reduced_motion="reduce")
        self.addCleanup(contexto.close)
        p = contexto.new_page()
        p.route("**/*", self._rota)
        p.on("pageerror", lambda erro: self.erros_js.append(str(erro)))
        self.vigiar_recursos(p)
        p.add_init_script("""window.violacoes = [];
            document.addEventListener("securitypolicyviolation", e => violacoes.push(e.effectiveDirective));""")
        self.entrar(p, "cliente-test@example.invalid")
        for tema in ("dark", "light"):
            p.evaluate("t => localStorage.setItem('theme', t)", tema)
            resposta = self.ir(p, "/onboarding/diagnostico/auditoria", status=403)
            self.assertIn("no-store", resposta.headers["cache-control"])
            titulo = p.locator("h1").inner_text()
            self.assertEqual(titulo, "Auditoria de vendas abaixo do custo")
            self.assertIn(titulo, p.title())
            self.assertEqual(p.locator("#bellBadge").inner_text(), "99+")
            self.assertIn("101", p.locator("#bellBtn").get_attribute("aria-label"))
            for x, y in ((320, 640), (360, 800), (390, 844), (430, 932), (844, 390), (1366, 768)):
                with self.subTest(tema=tema, largura=x):
                    p.set_viewport_size({"width": x, "height": y})
                    p.wait_for_timeout(100)
                    medidas = p.evaluate("""() => {
                        const rect = s => document.querySelector(s).getBoundingClientRect();
                        const titulo = document.querySelector('.topbar-title');
                        const sino = document.getElementById('bellBtn');
                        const conta = rect('#bellBadge'), barra = rect('.topbar');
                        return [
                            titulo.scrollHeight <= titulo.clientHeight + 1,
                            titulo.scrollWidth <= titulo.clientWidth + 1,
                            titulo.getBoundingClientRect().right <= rect('#nexobotLauncher').left,
                            sino.scrollWidth <= sino.clientWidth + 1,
                            conta.top >= barra.top && conta.right <= rect('#bellBtn').right,
                            conta.width > 0 && conta.height > 0,
                            document.documentElement.scrollWidth <= innerWidth + 1
                        ];
                    }""")
                    self.assertEqual(medidas, [True] * 7)
            self.assertEqual(p.evaluate("window.violacoes"), [])

"""Configurações em navegador real (Chromium via Playwright), com a CSP real do servidor.

Envio único dos formulários e, nos dois temas, sem rolagem horizontal e com contraste AA nas
amostras do módulo. Habilitado por NEXO_TEST_BROWSER=1, como em tests/test_overflow_navegador.py.
"""

from datetime import date, datetime, timezone
import unittest

from tests.test_overflow_navegador import NavegadorCase, _BROWSER
from tests.test_tema_navegador import _CONTRASTE

ADMIN = "admin-test@example.invalid"
CLIENTE = "cliente-test@example.invalid"
PAGINA_CLIENTE = "/cliente/configuracoes"
PERFIL = "form[action$='/configuracoes/perfil']"
EXCLUSAO = "form[action$='/configuracoes/solicitar-exclusao']"


@unittest.skipUnless(_BROWSER, "Defina NEXO_TEST_BROWSER=1 e instale o Playwright para os testes de navegador.")
class ConfiguracoesNavegadorTests(NavegadorCase):
    def _sessao(self, email, tema=None, largura=1366, altura=768):
        pagina = self.abrir(largura, altura)
        pagina.goto(self.base + "/auth/login", wait_until="load")
        if tema:
            pagina.evaluate("(t) => localStorage.setItem('theme', t)", tema)
        pagina.fill("#email", email)
        pagina.fill("#senha", self.password)
        with pagina.expect_navigation(wait_until="load"):
            pagina.click("button[type=submit]")
        return pagina

    def _posts(self, pagina):
        posts = []
        pagina.on("request", lambda pedido: posts.append(pedido.url) if pedido.method == "POST" else None)
        return posts

    def test_segundo_envio_e_cancelado_e_a_pagina_recebe_o_resultado_do_primeiro(self):
        pagina = self._sessao(CLIENTE)
        self.ir(pagina, PAGINA_CLIENTE)
        posts = self._posts(pagina)
        with pagina.expect_navigation(wait_until="load"):
            cancelados = pagina.evaluate("""(seletor) => {
                const formulario = document.querySelector(seletor), vistos = [];
                window.addEventListener('submit', (evento) => vistos.push(evento.defaultPrevented));
                formulario.requestSubmit();
                formulario.requestSubmit();
                return vistos; }""", PERFIL)
        self.assertEqual(cancelados, [False, True])
        self.assertEqual(len(posts), 1)
        self.assertIn("Dados atualizados.", pagina.content())

    def test_prazo_e_volta_pelo_navegador_liberam_o_formulario(self):
        pagina = self._sessao(CLIENTE)
        self.ir(pagina, PAGINA_CLIENTE)
        estados = pagina.evaluate("""(seletor) => {
            const formulario = document.querySelector(seletor), original = window.setTimeout;
            let liberar = null;
            formulario.addEventListener('submit', (evento) => evento.preventDefault());  // o teste não navega
            window.setTimeout = (funcao, ms) => {
                if (ms >= 1000) { liberar = funcao; return 0; }
                return original(funcao, ms); };
            formulario.requestSubmit();
            window.setTimeout = original;
            const enviado = formulario.dataset.enviado;
            liberar();
            const depoisDoPrazo = formulario.dataset.enviado || null;
            formulario.requestSubmit();
            const reenviado = formulario.dataset.enviado;
            window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}));
            return [enviado, depoisDoPrazo, reenviado, formulario.dataset.enviado || null]; }""", PERFIL)
        self.assertEqual(estados, ["1", None, "1", None])

    def test_confirmacao_recusada_nao_trava_o_envio(self):
        pagina = self._sessao(CLIENTE)
        self.ir(pagina, PAGINA_CLIENTE)
        posts = self._posts(pagina)
        pagina.once("dialog", lambda dialogo: dialogo.dismiss())
        pagina.click(EXCLUSAO + " button[type=submit]")
        self.assertEqual(posts, [])
        self.assertIsNone(pagina.get_attribute(EXCLUSAO, "data-enviado"))
        pagina.once("dialog", lambda dialogo: dialogo.accept())
        with pagina.expect_navigation(wait_until="load"):
            pagina.click(EXCLUSAO + " button[type=submit]")
        self.assertEqual(len(posts), 1)
        self.assertIn("Solicitação registrada", pagina.content())

    def test_sem_rolagem_horizontal_nos_dois_temas(self):
        telas = {
            CLIENTE: (PAGINA_CLIENTE,),
            ADMIN: ("/admin/configuracoes", f"/admin/empresas/{self.empresa_id}/detalhes", "/admin/contratos"),
        }
        for tema in ("dark", "light"):
            for email, caminhos in telas.items():
                pagina = self._sessao(email, tema=tema, largura=320, altura=700)
                for largura in (320, 390):
                    pagina.set_viewport_size({"width": largura, "height": 700})
                    for caminho in caminhos:
                        self.ir(pagina, caminho)
                        sobra = pagina.evaluate("""() => {
                            document.querySelectorAll('details').forEach((d) => { d.open = true; });
                            return document.documentElement.scrollWidth - window.innerWidth; }""")
                        with self.subTest(tema=tema, largura=largura, caminho=caminho):
                            self.assertLessEqual(sobra, 0)
                pagina.context.close()

    def test_nome_longo_sem_espacos_nao_cria_rolagem(self):
        from models import ChamadoSuporte, MensagemSuporte, Usuario
        instante = datetime(2026, 2, 1, 13, tzinfo=timezone.utc)
        self.db.session.get(Usuario, self.cliente_id).nome = "W" * 120
        chamado = ChamadoSuporte(id_empresa=self.empresa_id, id_usuario_cliente=self.cliente_id, assunto="Dúvida fictícia",
                                 categoria="FINANCEIRO", status_chamado="ABERTO", data_abertura=instante)
        self.db.session.add(chamado)
        self.db.session.flush()
        self.db.session.add(MensagemSuporte(id_chamado=chamado.id_chamado, id_usuario_remetente=self.cliente_id,
                                            data_envio=instante, mensagem="Texto fictício"))
        self.db.session.commit()
        telas = {
            CLIENTE: ("/cliente/dashboard", PAGINA_CLIENTE, f"/cliente/tickets/{chamado.id_chamado}"),
            ADMIN: (f"/admin/tickets/{chamado.id_chamado}",),
        }
        for email, caminhos in telas.items():
            pagina = self._sessao(email)
            for largura in (1366, 1024, 992, 390, 320):
                pagina.set_viewport_size({"width": largura, "height": 700})
                for caminho in caminhos:
                    self.ir(pagina, caminho)
                    sobra = pagina.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
                    with self.subTest(largura=largura, caminho=caminho):
                        self.assertLessEqual(sobra, 0)
            pagina.context.close()

    def test_foco_e_titulo_nao_ficam_atras_da_topbar(self):
        encoberto = """() => {
            const alvo = document.activeElement;
            if (!alvo || alvo === document.body || alvo.closest('.topbar, .sidebar, .skip-link')) return null;
            const caixa = alvo.getBoundingClientRect();
            const por_cima = document.elementFromPoint(caixa.left + caixa.width / 2, caixa.top + caixa.height / 2);
            return por_cima && por_cima.closest('.topbar') ? (alvo.id || alvo.innerText) : null; }"""
        for largura, altura in ((1366, 768), (390, 844), (320, 700)):
            pagina = self._sessao(CLIENTE, largura=largura, altura=altura)
            self.ir(pagina, PAGINA_CLIENTE)
            pagina.focus("#alerta_chamado")
            for _ in range(19):
                pagina.keyboard.press("Shift+Tab")
                with self.subTest(largura=largura):
                    self.assertIsNone(pagina.evaluate(encoberto))
            self.ir(pagina, PAGINA_CLIENTE)
            pagina.focus(".skip-link")
            pagina.keyboard.press("Enter")
            titulo, topbar = pagina.evaluate("""() => [document.querySelector('.page-head h1').getBoundingClientRect().top,
                                                       document.querySelector('.topbar').getBoundingClientRect().bottom]""")
            with self.subTest(largura=largura):
                self.assertGreaterEqual(titulo, topbar)
            pagina.context.close()

    def test_foco_em_botao_da_topbar_nao_rola_a_pagina(self):
        posicao = "() => window.scrollY"
        for largura, altura in ((1366, 768), (390, 844), (320, 700)):
            pagina = self._sessao(CLIENTE, largura=largura, altura=altura)
            self.ir(pagina, PAGINA_CLIENTE)
            pagina.evaluate("() => window.scrollTo(0, 500)")
            antes = pagina.evaluate(posicao)
            pagina.evaluate("() => document.getElementById('bellBtn').focus()")
            with self.subTest(largura=largura, foco="sino"):
                self.assertLessEqual(abs(pagina.evaluate(posicao) - antes), 2)
            if largura < 992:  # fechar a gaveta devolve o foco ao botão de menu, na topbar
                pagina.evaluate("() => document.getElementById('navToggle').click()")
                pagina.wait_for_selector("#navClose", state="visible")
                pagina.keyboard.press("Escape")
                with self.subTest(largura=largura, foco="menu"):
                    self.assertLessEqual(abs(pagina.evaluate(posicao) - antes), 2)
            pagina.context.close()

    def test_icone_do_autor_fica_na_linha_do_nome(self):
        from models import ChamadoSuporte, MensagemSuporte, Usuario
        instante = datetime(2026, 2, 1, 13, tzinfo=timezone.utc)
        self.db.session.get(Usuario, self.cliente_id).nome = "Ana Lima"
        chamado = ChamadoSuporte(id_empresa=self.empresa_id, id_usuario_cliente=self.cliente_id, assunto="Dúvida fictícia",
                                 categoria="FINANCEIRO", status_chamado="ABERTO", data_abertura=instante)
        self.db.session.add(chamado)
        self.db.session.flush()
        self.db.session.add(MensagemSuporte(id_chamado=chamado.id_chamado, id_usuario_remetente=self.cliente_id,
                                            data_envio=instante, mensagem="Texto fictício"))
        self.db.session.commit()
        pagina = self._sessao(CLIENTE)
        for largura in (1366, 390, 320):
            pagina.set_viewport_size({"width": largura, "height": 700})
            self.ir(pagina, f"/cliente/tickets/{chamado.id_chamado}")
            acima = pagina.evaluate("""() => [...document.querySelectorAll('.chat-author')].filter((autor) => {
                const icone = autor.querySelector('i').getBoundingClientRect(), trecho = document.createRange();
                trecho.selectNodeContents(autor.lastChild);
                return icone.bottom <= trecho.getBoundingClientRect().top; }).length""")
            with self.subTest(largura=largura):
                self.assertEqual(acima, 0)

    def test_interruptor_desligado_tem_contraste_nos_dois_temas(self):
        for tema, cor in (("dark", "a49cc4"), ("light", "5f5a78")):
            pagina = self._sessao(CLIENTE, tema=tema)
            self.ir(pagina, PAGINA_CLIENTE)
            fundo = pagina.evaluate("""() => {
                const interruptor = document.querySelector('#alerta_chamado');
                interruptor.checked = false;
                return getComputedStyle(interruptor).backgroundImage; }""")
            with self.subTest(tema=tema):
                self.assertIn(cor, fundo)
            pagina.context.close()

    def test_resposta_longa_do_nexobot_abre_mostrando_o_comeco(self):
        pagina = self._sessao(CLIENTE)
        self.ir(pagina, "/cliente/dashboard")
        pagina.click("#nexobotLauncher")
        pagina.wait_for_selector("#nexobotPanel:not([hidden])")
        pagina.fill("#nexobotInput", "Como exporto meus dados?")
        pagina.keyboard.press("Enter")
        pagina.wait_for_function("() => document.querySelectorAll('.nb-msg.nb-bot:not(.nb-typing)').length >= 2")
        pagina.wait_for_timeout(800)  # a rolagem da conversa é suave
        distancia = pagina.evaluate("""() => {
            const caixa = document.getElementById('nexobotMsgs');
            const bolhas = caixa.querySelectorAll('.nb-msg.nb-bot:not(.nb-typing) .nb-bubble');
            return bolhas[bolhas.length - 1].getBoundingClientRect().top - caixa.getBoundingClientRect().top; }""")
        self.assertGreaterEqual(distancia, 0)

    def test_menu_segue_marcado_depois_de_erro_ao_publicar(self):
        pagina = self._sessao(ADMIN)
        self.ir(pagina, "/admin/configuracoes")
        with pagina.expect_navigation(wait_until="load"):
            pagina.click("form[action$='/configuracoes/documentos'] button[type=submit]")
        self.assertIn("Escreva o texto do documento", pagina.content())
        self.assertEqual(pagina.inner_text(".sidebar .nav-item.active").strip(), "Configurações")
        self.erros_js = [e for e in self.erros_js if "400" not in e]  # a recusa responde 400 de propósito

    def test_emails_cabem_em_tela_estreita(self):
        from flask import render_template
        from types import SimpleNamespace
        with self.app.test_request_context("/"):
            documento = render_template("emails/email_alterado.html", usuario=SimpleNamespace(nome="W" * 120),
                                        email_novo_mascarado="no***@example.invalid", pela_equipe=False)
        pagina = self.abrir(320, 700)
        for largura in (320, 390):
            pagina.set_viewport_size({"width": largura, "height": 700})
            pagina.set_content(documento, wait_until="load")
            sobra = pagina.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
            with self.subTest(largura=largura):
                self.assertLessEqual(sobra, 0)

    def _publicar_documentos(self, *, aceitos_por=None):
        from models import AceiteDocumento, DocumentoLegal
        documentos = [DocumentoLegal(tipo=tipo, versao=1, conteudo=texto, id_usuario_admin=self.admin_id,
                                     publicado_em=datetime(2026, 2, 1, 13, tzinfo=timezone.utc))
                      for tipo, texto in (("TERMOS_USO", "Texto fictício dos Termos de Uso.\n\n" + "Cláusula longa. " * 400),
                                          ("POLITICA_PRIVACIDADE", "Texto fictício da Política de Privacidade."))]
        self.db.session.add_all(documentos)
        self.db.session.flush()
        if aceitos_por is not None:
            self.db.session.add_all(AceiteDocumento(id_usuario=aceitos_por, id_documento=documento.id_documento,
                                                    aceito_em=datetime(2026, 2, 2, 13, tzinfo=timezone.utc),
                                                    ip_usuario="203.0.113.7") for documento in documentos)
        self.db.session.commit()

    def _rolar_textos_ate_o_fim(self, pagina):
        """Regra da rolagem (static/js/aceite-rolagem.js): cada texto do aceite até o fim, como a pessoa faria,
        e a espera pela caixa liberada."""
        pagina.evaluate("""() => document.querySelectorAll('[data-aceite-texto]').forEach((texto) => {
            texto.scrollTop = texto.scrollHeight; })""")
        pagina.wait_for_function("() => !document.getElementById('termosConfirmo').disabled")

    def test_modal_de_termos_so_fecha_pelo_aceite(self):
        self._publicar_documentos()
        for largura, altura in ((390, 844), (1366, 768)):
            pagina = self._sessao(CLIENTE, largura=largura, altura=altura)
            self.ir(pagina, "/cliente/dashboard")
            self.assertTrue(pagina.is_visible("#modalTermos"))
            self.assertTrue(pagina.evaluate("() => document.getElementById('appShell').inert"))
            self.assertEqual(pagina.evaluate("() => document.activeElement.id"), "modalTermos")
            self.assert_layout(pagina, largura, f"modal de termos @ {largura}px")
            posts = self._posts(pagina)
            pagina.keyboard.press("Escape")
            pagina.mouse.click(5, altura - 5)  # fora do diálogo, sobre o fundo
            # A caixa e o botão nascem travados e só liberam no fim de cada texto.
            self.assertTrue(pagina.is_disabled("#termosConfirmo"))
            self.assertTrue(pagina.is_disabled("#modalTermos button[type=submit].btn-nexo"))
            self._rolar_textos_ate_o_fim(pagina)
            pagina.click("#modalTermos button[type=submit].btn-nexo")  # sem a caixa: o navegador barra
            self.assertTrue(pagina.is_visible("#modalTermos"))
            self.assertEqual(posts, [])
            pagina.check("#termosConfirmo")
            with pagina.expect_navigation(wait_until="load"):
                pagina.click("#modalTermos button[type=submit].btn-nexo")
            self.assertEqual(pagina.locator("#modalTermos").count(), 0)
            self.assertIn("Aceite registrado.", pagina.content())
            self.assertFalse(pagina.evaluate("() => document.getElementById('appShell').inert"))
            pagina.context.close()
            from models import AceiteDocumento
            self.db.session.query(AceiteDocumento).delete()
            self.db.session.commit()

    def test_modal_de_termos_com_pouca_altura_mostra_o_texto_e_as_saidas(self):
        """Celular deitado: o texto não vira uma fresta e o Sair continua alcançável."""
        self._publicar_documentos()
        pagina = self._sessao(CLIENTE, largura=844, altura=390)
        self.ir(pagina, "/cliente/dashboard")
        self.assert_layout(pagina, 844, "modal de termos @ 844x390")
        self.assertGreaterEqual(pagina.evaluate(
            "() => document.querySelector('.termos-documento-texto').getBoundingClientRect().height"), 120)
        sair = pagina.locator("#modalTermos form[action$='/auth/logout'] button")
        sair.scroll_into_view_if_needed()
        self.assertTrue(sair.is_visible())
        self.assertTrue(pagina.evaluate("""() => { const r = document.querySelector("#modalTermos form[action$='/auth/logout'] button").getBoundingClientRect();
            return r.top >= 0 && r.bottom <= innerHeight; }"""))

    def test_caixa_do_aceite_tem_borda_visivel_nos_dois_temas(self):
        """A caixa fica fora do .app-shell: precisa das mesmas regras do painel (borda de 3:1)."""
        from PIL import Image
        import io
        from tests.test_tema_navegador import _razao_pixels
        self._publicar_documentos()
        for tema in ("dark", "light"):
            pagina = self._sessao(CLIENTE, tema=tema)
            self.ir(pagina, "/cliente/dashboard")
            self._rolar_textos_ate_o_fim(pagina)  # a caixa liberada, como a pessoa a marca
            caixa = pagina.evaluate("""() => { const e = document.getElementById('termosConfirmo'); e.scrollIntoView({block: 'center'});
                const r = e.getBoundingClientRect(); return {x: Math.round(r.left), y: Math.round(r.top + r.height / 2)}; }""")
            recorte = Image.open(io.BytesIO(pagina.screenshot(clip={"x": caixa["x"] - 4, "y": caixa["y"] - 2, "width": 8, "height": 4},
                                                              animations="disabled"))).convert("RGB")
            fora = recorte.getpixel((0, 2))
            borda = max((_razao_pixels(recorte.getpixel((x, 2)), fora) for x in range(3, 6)))
            with self.subTest(tema=tema):
                self.assertGreaterEqual(borda, 3, (tema, fora))
            pagina.context.close()

    def test_contraste_do_modal_de_termos_nos_dois_temas(self):
        self._publicar_documentos()
        seletores = [".termos-modal .modal-title", ".termos-modal p", ".termos-documento h3", ".termos-documento .field-hint",
                     ".termos-documento-texto", ".termos-modal .form-check-label", ".termos-saidas .field-hint",
                     ".termos-saidas .btn-ghost", ".termos-modal .aceite-aviso"]
        for tema in ("dark", "light"):
            pagina = self._sessao(CLIENTE, tema=tema)
            self.ir(pagina, "/cliente/dashboard")
            for medida in pagina.evaluate(_CONTRASTE, seletores):
                with self.subTest(tema=tema, seletor=medida["seletor"]):
                    self.assertNotIn("ausente", medida, "amostra não encontrada na página")
                    self.assertGreaterEqual(medida["razao"], medida["minimo"], medida)
            pagina.context.close()

    def test_contraste_das_amostras_do_modulo_nos_dois_temas(self):
        self.contratar(data_inicio=date(2026, 1, 1), data_fim=date(2026, 3, 10))
        self.ativar_regras()
        # Aceitos pelo cliente: sem o aceite, a trava mostraria o modal no lugar das páginas medidas.
        self._publicar_documentos(aceitos_por=self.cliente_id)
        amostras = {
            (CLIENTE, PAGINA_CLIENTE): (".config-secao-titulo", ".nexo-label", ".nexo-label .req", ".field-hint", ".form-control",
                                        ".dados-contrato dt", ".dados-contrato dd", ".btn-ghost", ".config-documento-topo h4",
                                        ".config-documento summary", ".config-documento-texto"),
            (CLIENTE, "/cliente/dashboard"): (".aviso-contrato strong", ".aviso-contrato p", ".aviso-contrato a"),
            (ADMIN, "/admin/configuracoes"): (".config-documento-topo h4", ".nexo-card-head .sub", ".nexo-label", ".form-control",
                                              ".field-hint", ".dados-contrato dt", ".dados-contrato dd",
                                              ".config-editor > summary", ".config-documento-links a",
                                              "#documentos-legais .config-documento-texto"),
            (ADMIN, f"/admin/empresas/{self.empresa_id}/detalhes"): (".usuario-corrigir-email summary", ".usuario-corrigir-email .field-hint",
                                                                     ".usuario-corrigir-email .nexo-label"),
            (ADMIN, "/admin/contratos"): (".nexo-card-head .sub", ".field-hint"),
        }
        for tema in ("dark", "light"):
            sessoes = {}
            for (email, caminho), seletores in amostras.items():
                if email not in sessoes:
                    sessoes[email] = self._sessao(email, tema=tema)
                pagina = sessoes[email]
                self.ir(pagina, caminho)
                pagina.evaluate("() => document.querySelectorAll('details').forEach((d) => { d.open = true; })")
                for medida in pagina.evaluate(_CONTRASTE, list(seletores)):
                    with self.subTest(tema=tema, caminho=caminho, seletor=medida["seletor"]):
                        self.assertNotIn("ausente", medida, "amostra não encontrada na página")
                        self.assertGreaterEqual(medida["razao"], medida["minimo"], medida)
            for pagina in sessoes.values():
                pagina.context.close()


if __name__ == "__main__":
    unittest.main()

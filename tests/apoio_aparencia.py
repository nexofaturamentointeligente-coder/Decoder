"""Muda o modo pelos controles reais sem abandonar uma página em teste."""


def escolher_modo(caso, pagina, modo, *, teclado=False):
    """Em outras telas, abre as configurações no mesmo contexto e espera a sincronização."""
    direta = pagina.url.split("?", 1)[0].split("#", 1)[0].endswith("/configuracoes")
    ajustes = pagina if direta else pagina.context.new_page()
    try:
        if not direta:
            ajustes.on("pageerror", lambda erro: caso.erros_js.append(f"Configurações: {erro}"))
            ajustes.route("**/*", caso._rota)
            perfil = "admin" if "/admin/" in pagina.url else "cliente"
            caso.ir(ajustes, f"/{perfil}/configuracoes")
        alvo = ajustes.locator("#modo-cor-" + modo)
        if teclado:
            alvo.press("Space")
        else:
            ajustes.locator(f'label[for="modo-cor-{modo}"]').click()
        caso.assertTrue(alvo.is_checked())
        pagina.locator(f'html[data-color-mode="{modo}"]').wait_for(state="attached")
        caso.assertEqual(pagina.locator("#themeToggle").count(), 0)
    finally:
        if not direta:
            ajustes.close()

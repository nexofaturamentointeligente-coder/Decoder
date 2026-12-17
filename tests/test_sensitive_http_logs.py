"""Logs Flask/Werkzeug/Gunicorn e respostas de bearer sem serviços reais."""

import io
import logging
import os
import unittest

try:
    from gunicorn.glogging import SafeAtoms
except ImportError:
    if os.name == "posix":
        raise
    SafeAtoms = None  # o gunicorn importa fcntl (só POSIX): no Windows só o teste dele é pulado, não o módulo
from itsdangerous import URLSafeTimedSerializer

from seguranca.log_security import install_token_log_redaction
from tests.test_auth_tokens_security import _TokenCase


class SensitiveLogFactoryTests(unittest.TestCase):
    def setUp(self):
        self.previous_factory = logging.getLogRecordFactory()
        self.addCleanup(logging.setLogRecordFactory, self.previous_factory)
        install_token_log_redaction()
        self.token = URLSafeTimedSerializer("isolated-log-test-key").dumps({
            "uid": 42, "purpose": "recovery", "synthetic": "repeated" * 40,
        })

    def _logger(self, name):
        logger = logging.getLogger(name)
        old = logger.handlers[:], logger.level, logger.propagate, logger.disabled
        def restore():
            logger.handlers[:], logger.level, logger.propagate, logger.disabled = old
        self.addCleanup(restore)
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(logging.Formatter("%(name)s %(levelname)s %(message)s"))
        logger.handlers[:] = [handler]
        logger.setLevel(logging.DEBUG)
        logger.propagate = False
        logger.disabled = False
        return logger, stream

    def test_so_o_id_numerico_do_transporte_preserva_a_correlacao(self):
        logger, stream = self._logger("comunicacao.emails")
        identificador = "<202606181156.12345678@relay.example.invalid>"
        contato = "contato@example.invalid"
        formato = "E-mail transacional %s id_mensagem=%s instante=%s"
        logger.info(formato, contato, identificador, "agora")
        logger.info(formato, "teste", f"<{contato}>", "agora")
        logger.info("texto livre %s", identificador)
        saida = stream.getvalue()
        self.assertIn(f"id_mensagem={identificador} instante=agora", saida)
        self.assertEqual(saida.count(identificador), 1)
        self.assertNotIn(contato, saida)
        outro, outros = self._logger("nexo.tests.privacidade")
        outro.info(formato, contato, identificador, "agora")
        self.assertNotIn(identificador, outros.getvalue())
        self.assertNotIn(contato, outros.getvalue())

    def test_credenciais_contatos_e_documentos_nao_chegam_aos_handlers(self):
        logger, stream = self._logger("nexo.tests.privacidade")
        logger.warning("rota=suporte Authorization: Bearer %s api_key=%s", "chave-de-ensaio", "outra-sintetica")
        logger.info("retorno contato=%s documento=%s telefone=%s", "titular@example.invalid",
                    "000.000.000-00", "(11) 90000-0000")
        logger.info("POST /consulta?token=%s&etapa=3 HTTP/1.1", "teste-de-consulta")
        try:
            raise ValueError("senha=senha-ficticia codigo_admin=654321")
        except ValueError:
            logger.exception("correlacao=teste-interno")
        saida = stream.getvalue()
        for dado in ("chave-de-ensaio", "outra-sintetica", "titular@example.invalid",
                     "000.000.000-00", "90000-0000", "teste-de-consulta", "senha-ficticia", "654321"):
            self.assertNotIn(dado, saida)
        for util in ("rota=suporte", "etapa=3", "Traceback", "correlacao=teste-interno", "ValueError"):
            self.assertIn(util, saida)

    def test_install_is_idempotent_and_preserves_existing_factory(self):
        installed = logging.getLogRecordFactory()
        install_token_log_redaction()
        self.assertIs(logging.getLogRecordFactory(), installed)
        calls = []
        def upstream(*args, **kwargs):
            record = self.previous_factory(*args, **kwargs)
            calls.append(record)
            record.upstream_marker = True
            return record
        logging.setLogRecordFactory(upstream)
        install_token_log_redaction()
        logger, stream = self._logger("nexo.tests.factory")
        logger.info("ordinary %s %d", "message", 7)
        self.assertEqual(stream.getvalue().strip(), "nexo.tests.factory INFO ordinary message 7")
        self.assertEqual(calls[-1].args, ("message", 7))
        self.assertTrue(calls[-1].upstream_marker)

    def test_werkzeug_and_gunicorn_request_and_referer_paths_are_redacted(self):
        for name in ("werkzeug", "gunicorn.access", "gunicorn.error"):
            with self.subTest(logger=name):
                logger, stream = self._logger(name)
                logger.info('"GET %s HTTP/1.1" referer="%s" status=%d',
                            "/auth/resetar-senha/" + self.token,
                            "https://app.example.invalid/auth/primeiro-acesso/" + self.token, 200)
                text = stream.getvalue()
                self.assertNotIn(self.token, text)
                self.assertIn("/auth/resetar-senha/[REDACTED]", text)
                self.assertIn("/auth/primeiro-acesso/[REDACTED]", text)
                self.assertIn("status=200", text)

    @unittest.skipUnless(os.name == "posix", "Gunicorn exige POSIX")
    def test_gunicorn_safe_atoms_mapping_keeps_custom_header_default(self):
        logger, stream = self._logger("gunicorn.access")
        atoms = SafeAtoms({
            "r": "GET /auth/resetar-senha/" + self.token + " HTTP/1.1",
            "f": "https://app.example.invalid/auth/primeiro-acesso/" + self.token,
        })
        logger.info('%(r)s "%(f)s" %({x-missing}i)s', atoms)
        self.assertNotIn(self.token, stream.getvalue())
        self.assertIn("HTTP/1.1", stream.getvalue())
        self.assertTrue(stream.getvalue().rstrip().endswith('" -'))

    def test_signed_bearer_alone_in_exception_is_redacted_and_stack_is_preserved(self):
        logger, stream = self._logger("nexo.tests.exception")
        try:
            raise ValueError(self.token)
        except ValueError:
            logger.exception("Falha de teste")
        text = stream.getvalue()
        self.assertNotIn(self.token, text)
        self.assertIn("Traceback", text)
        self.assertIn("ValueError: [REDACTED]", text)
        self.assertIn("test_sensitive_http_logs.py", text)

    def test_short_or_percent_encoded_path_token_is_redacted(self):
        logger, stream = self._logger("werkzeug")
        logger.info("%s %s", "/auth/resetar-senha/x%2Ey%2Ez?query=synthetic",
                    "/auth/primeiro-acesso/short-token")
        self.assertNotIn("x%2Ey%2Ez", stream.getvalue())
        self.assertNotIn("short-token", stream.getvalue())

    def test_encoded_route_prefix_and_bare_signed_token_are_redacted(self):
        logger, stream = self._logger("gunicorn.access")
        logger.info("%s", "/%61uth/%72esetar-senha/" + self.token.replace(".", "%2E"))
        logger.info("%s", self.token)
        self.assertNotIn(self.token, stream.getvalue())
        self.assertNotIn(self.token.replace(".", "%2E"), stream.getvalue())
        self.assertEqual(stream.getvalue().count("[REDACTED]"), 2)

    def test_invalid_format_does_not_raise_or_print_sensitive_arguments(self):
        logger, stream = self._logger("gunicorn.error")
        logger.info("Código %d", self.token)
        self.assertNotIn(self.token, stream.getvalue())
        self.assertIn("formatação inválida", stream.getvalue())


class EventosSegurancaTests(_TokenCase):
    ENABLE_LIMITS = True

    def test_eventos_identificam_resultado_e_rota_sem_copiar_o_pedido(self):
        from tests.test_auth_tokens_security import OLD_PASSWORD
        self.app.config["LIMITE_LOGIN_CONTA"] = "1 per minute"
        with self.assertLogs("nexo.seguranca", level="INFO") as registros:
            self.assertEqual(self.client.post("/auth/login", data={}).status_code, 400)
            dados = {"email": "active@example.invalid", "senha": OLD_PASSWORD, "csrf_token": self._csrf()}
            self.assertEqual(self.client.post("/auth/login", data=dados).status_code, 302)
            self.assertEqual(self.client.get("/admin/dashboard?consulta=dado-ficticio").status_code, 403)
            outro = self.app.test_client()
            dados["csrf_token"] = self._csrf(outro)
            self.assertEqual(outro.post("/auth/login", data=dados).status_code, 429)
            dados.update(email="outro@example.invalid", senha="apenas-ensaio")
            self.assertEqual(outro.post("/auth/login", data=dados).status_code, 200)
        mensagem = "\n".join(registros.output)
        for evento in ("csrf_recusado", "login_aceito", "acesso_negado", "limite_atingido", "login_recusado"):
            self.assertIn("evento=" + evento, mensagem)
        self.assertIn("rota=admin.dashboard", mensagem)
        for proibido in ("@", "dado-ficticio", "apenas-ensaio", OLD_PASSWORD, dados["csrf_token"], "127.0.0.1"):
            self.assertNotIn(proibido, mensagem)


class SensitiveHttpResponseTests(_TokenCase):
    def test_token_pages_and_rejections_prevent_referrers_and_caching(self):
        for purpose, user in (("recovery", "active"), ("activation", "pending")):
            token = self._token(user, purpose)
            for value in (token, "invalid-token"):
                with self.subTest(purpose=purpose, valid=value == token):
                    response = self.client.get(self._path(value, purpose))
                    self.assertIn(response.status_code, (200, 302))
                    self.assertEqual(response.headers["Referrer-Policy"], "strict-origin")
                    self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_token_post_success_and_csrf_error_keep_security_headers(self):
        token = self._token()
        missing_csrf = self.client.post(self._path(token), data={})
        success = self._post(token)
        for response, status in ((missing_csrf, 400), (success, 302)):
            self.assertEqual(response.status_code, status)
            self.assertEqual(response.headers["Referrer-Policy"], "strict-origin")
            self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_real_flask_exception_log_redacts_request_path_and_exception(self):
        self.app.config.update(TESTING=False, PROPAGATE_EXCEPTIONS=False)
        token = self._token()
        @self.app.route("/auth/resetar-senha/<token>/synthetic-error")
        def synthetic_error(token):
            raise ValueError(token)

        logger = self.app.logger
        previous = logger.handlers[:], logger.level, logger.propagate, logger.disabled
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        logger.handlers[:] = [handler]
        logger.setLevel(logging.ERROR)
        logger.propagate = False
        logger.disabled = False
        try:
            response = self.client.get(self._path(token) + "/synthetic-error")
        finally:
            logger.handlers[:], logger.level, logger.propagate, logger.disabled = previous
        self.assertEqual(response.status_code, 500)
        self.assertNotIn(token, stream.getvalue())
        self.assertIn("Traceback", stream.getvalue())
        self.assertIn("ValueError: [REDACTED]", stream.getvalue())
        self.assertIn("/auth/resetar-senha/[REDACTED]/synthetic-error", stream.getvalue())
        self.assertEqual(response.headers["Referrer-Policy"], "strict-origin")
        self.assertEqual(response.headers["Cache-Control"], "no-store")

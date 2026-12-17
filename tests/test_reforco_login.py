"""Autenticação local, sem credenciais reais. Vetor público do RFC 6238, apêndice B."""
import base64
from datetime import datetime, timezone
import json
import os
from unittest.mock import patch

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.security import check_password_hash, generate_password_hash

from extensions import db
from models import SessaoAutenticada, Usuario
from tests import test_auth_tokens_security as contas


# Instante, semente SHA-256 e seis últimos dígitos do vetor de oito dígitos do RFC.
INSTANTE = datetime.fromtimestamp(2_000_000_000, timezone.utc)
SEMENTE_RFC = base64.b32encode(b"1234567890" * 3 + b"12").decode().rstrip("=")
CODIGO = "698825"


class CredenciaisTests(contas._TokenCase):
    def _entrar(self, cliente, email, **extra):
        return cliente.post("/auth/login", data={
            "email": email, "senha": contas.OLD_PASSWORD, "csrf_token": self._csrf(cliente), **extra,
        })

    def test_migracao_de_credencial_anterior_so_apos_login_valido(self):
        anterior = generate_password_hash(contas.OLD_PASSWORD, method="pbkdf2:sha256:260000")
        self._change(senha_hash=anterior)
        self._change("pending", senha_hash=anterior)
        self._entrar(self.client, "active@example.invalid", senha="incorreta")
        self.assertEqual(self._account()[0], anterior)
        self.assertEqual(self._entrar(self.client, "active@example.invalid").status_code, 302)
        novo = self._account()[0]
        self.assertTrue(novo.startswith("scrypt:"))
        self.assertTrue(check_password_hash(novo, contas.OLD_PASSWORD))
        self.assertEqual(self.client.get("/cliente/dashboard").status_code, 200)
        self.assertEqual(self._account("pending"), (anterior, True, True))
        # O login subsequente com o método atual não muda a impressão das outras sessões.
        self.assertEqual(self._entrar(self.app.test_client(), "active@example.invalid").status_code, 302)
        self.assertEqual(self._account()[0], novo)
        self.assertEqual(self.client.get("/cliente/dashboard").status_code, 200)

    def test_falha_transacional_nao_efetiva_migracao_ou_login(self):
        anterior = generate_password_hash(contas.OLD_PASSWORD, method="pbkdf2:sha256:260000")
        self._change(senha_hash=anterior)
        with patch.object(db.session, "commit", side_effect=SQLAlchemyError("falha sintética")):
            self.assertEqual(self._entrar(self.client, "active@example.invalid").status_code, 503)
        self.assertEqual(self._account()[0], anterior)
        with self.client.session_transaction() as sessao:
            self.assertNotIn("_user_id", sessao)

    def test_novas_senhas_iguais_tem_salts_individuais(self):
        a, b = Usuario(), Usuario()
        for user in (a, b):
            user.set_senha(contas.OLD_PASSWORD)
            self.assertTrue(user.check_senha(contas.OLD_PASSWORD))
        self.assertNotEqual(a.senha_hash.split("$")[1], b.senha_hash.split("$")[1])


class LimiteDoLinkTests(contas._TokenCase):
    ENABLE_LIMITS = True

    def test_limite_de_confirmacao_compartilhado_nao_gasta_o_token(self):
        self.app.config["LIMITE_CONFIRMACAO_LINK"] = "1 per minute"
        url1 = self._path(self._token())
        url2 = self._path(self._token("pending", "activation"), "activation")
        dados = {"csrf_token": self._csrf(), "nova_senha": "", "confirma_senha": ""}
        self.assertEqual(self.client.post(url1, data=dados).status_code, 200)
        self.assertEqual(self.client.post(url2, data=dados).status_code, 429)
        self.assertEqual(self.client.get(url2).status_code, 200)
        self.assertEqual(self.client.get(url1).status_code, 200)
        self.assertEqual(self._account("pending"), (contas.FIXTURE_HASH, True, True))


class AdministradorTests(contas._TokenCase):
    ENABLE_LIMITS = True

    def setUp(self):
        # O cluster sintético cria o único admin por último. A senha e o código não são reais.
        with patch.dict(os.environ, {"NEXO_ADMIN_TOTP_CHAVES": json.dumps({"5": SEMENTE_RFC}),
                                     "NEXO_ADMIN_TOTP_OBRIGATORIO": "1"}):
            super().setUp()
        self.assertEqual(self.ids["admin"], 5)

    def _acesso(self, codigo="", *, email="admin@example.invalid", cliente=None, senha=contas.OLD_PASSWORD):
        cliente = cliente or self.client
        return cliente.post("/auth/login", data={
            "email": email, "senha": senha, "codigo_admin": codigo, "csrf_token": self._csrf(cliente),
        })

    def test_admin_exige_segundo_fator_sem_afetar_cliente(self):
        self.assertEqual(self._acesso().status_code, 200)
        with self.client.session_transaction() as sessao:
            self.assertNotIn("_user_id", sessao)
        with self.app.app_context():
            self.assertEqual(db.session.scalar(select(func.count()).select_from(SessaoAutenticada)), 0)
        resposta = self.client.get("/auth/login").get_data(as_text=True)
        self.assertIn('autocomplete="one-time-code"', resposta)
        self.assertNotIn(SEMENTE_RFC, resposta)
        self.assertEqual(self._acesso(email="active@example.invalid").status_code, 302)

    def test_codigo_tem_janela_unica_e_nao_aparece_no_formulario(self):
        from datetime import timedelta
        with patch("seguranca.segundo_fator.agora_utc", return_value=INSTANTE + timedelta(seconds=30)):
            rejeitada = self._acesso(CODIGO)
            self.assertEqual(rejeitada.status_code, 200)
            self.assertNotIn(CODIGO, rejeitada.get_data(as_text=True))
        with patch("seguranca.segundo_fator.agora_utc", return_value=INSTANTE):
            self.assertEqual(self._acesso(CODIGO).status_code, 302)
            self.assertEqual(self.client.get("/admin/dashboard").status_code, 200)
            outro = self.app.test_client()
            self.assertEqual(self._acesso(CODIGO, cliente=outro).status_code, 200)
            with outro.session_transaction() as sessao:
                self.assertNotIn("_user_id", sessao)
        with self.app.app_context():
            self.assertEqual(db.session.scalar(select(func.count()).select_from(SessaoAutenticada)), 1)

    def test_credencial_tem_de_estar_vinculada_ao_administrador(self):
        from seguranca import segundo_fator
        with patch.dict(os.environ, {"NEXO_ADMIN_TOTP_CHAVES": json.dumps({"7": SEMENTE_RFC}),
                                     "NEXO_ADMIN_TOTP_OBRIGATORIO": "1"}):
            segundo_fator.instalar(self.app)
        with patch.object(segundo_fator, "agora_utc", return_value=INSTANTE):
            self.assertEqual(self._acesso(CODIGO).status_code, 200)
        with self.app.app_context():
            self.assertEqual(db.session.scalar(select(func.count()).select_from(SessaoAutenticada)), 0)

    def test_preflight_cobre_todos_sem_revelar_segredos(self):
        runner = self.app.test_cli_runner()
        def conferir():
            resultado = runner.invoke(args=["conferir-2fa-admin"])
            self.assertNotIn(SEMENTE_RFC, resultado.output)
            self.assertNotIn("@", resultado.output)
            return resultado
        self.assertEqual(conferir().exit_code, 0)
        with self.app.app_context():
            substituto = Usuario(nome="Outro", email="outro@example.invalid", role="ADMIN",
                                ativo=True, senha_hash="sem-uso")
            db.session.add(substituto)
            db.session.commit()
        recusa = conferir()
        self.assertNotEqual(recusa.exit_code, 0)
        self.assertIn("Contas sem chave", recusa.output)
        self._change("admin", ativo=False)
        self.assertIn("Chaves sem administrador ativo", conferir().output)

    def test_producao_sem_chave_bloqueia_admin_e_preserva_cliente(self):
        from seguranca import segundo_fator
        self.app.config["PRODUCAO_HTTP"] = True
        with patch.dict(os.environ, {"NEXO_ADMIN_TOTP_OBRIGATORIO": "0", "NEXO_ADMIN_TOTP_CHAVES": ""}):
            segundo_fator.instalar(self.app)
        self.assertNotEqual(self.app.test_cli_runner().invoke(args=["conferir-2fa-admin"]).exit_code, 0)
        self.assertEqual(self._acesso(CODIGO).status_code, 200)
        with self.client.session_transaction() as sessao:
            self.assertNotIn("_user_id", sessao)
        self.assertEqual(self._acesso(email="active@example.invalid").status_code, 302)

    def test_troca_de_dispositivo_exige_o_novo_fator(self):
        import hashlib
        import hmac
        from seguranca import segundo_fator
        chave = bytes(range(32))  # sintética
        outro = base64.b32encode(chave).decode()
        with patch.dict(os.environ, {"NEXO_ADMIN_TOTP_CHAVES": json.dumps({"5": outro}),
                                     "NEXO_ADMIN_TOTP_OBRIGATORIO": "1"}):
            segundo_fator.instalar(self.app)
        intervalo = int(INSTANTE.timestamp()) // 30
        digest = hmac.new(chave, intervalo.to_bytes(8, "big"), hashlib.sha256).digest()
        deslocamento = digest[-1] % 16
        esperado = (int.from_bytes(digest[deslocamento:deslocamento + 4], "big") % (1 << 31)) % 1000000
        with patch.object(segundo_fator, "agora_utc", return_value=INSTANTE):
            self.assertEqual(self._acesso(CODIGO).status_code, 200)
            self.assertEqual(self._acesso(f"{esperado:06d}").status_code, 302)
            self.assertEqual(self.client.get("/admin/dashboard").status_code, 200)

    def test_limite_de_tentativas_e_por_conta(self):
        self.app.config["LIMITE_SEGUNDO_FATOR"] = "1 per minute"
        with patch("seguranca.segundo_fator.agora_utc", return_value=INSTANTE):
            self.assertEqual(self._acesso("------").status_code, 200)
            self.assertEqual(self._acesso(CODIGO).status_code, 429)
            self.assertEqual(self._acesso(email="active@example.invalid").status_code, 302)

    def test_rollback_preserva_codigo_e_recuperacao_nao_desliga_fator(self):
        self._assert_success(self._post(self._token("admin")))
        nova = contas.NEW_PASSWORD
        self.assertEqual(self._acesso(senha=nova).status_code, 200)
        with patch("seguranca.segundo_fator.agora_utc", return_value=INSTANTE):
            with patch.object(db.session, "commit", side_effect=SQLAlchemyError("falha simulada")):
                self.assertEqual(self._acesso(CODIGO, senha=nova).status_code, 503)
            self.assertEqual(self._acesso(CODIGO, senha=nova).status_code, 302)

    def test_configuracao_invalida_recusada_sem_registrar_o_valor(self):
        from seguranca import segundo_fator
        from flask import Flask
        for chaves in ("", "{}", "valor-invalido", json.dumps({"5": SEMENTE_RFC, "6": SEMENTE_RFC}),
                       '{"1":"valor","1":"repetido"}', '{"01":"valor"}'):
            with self.subTest(tamanho=len(chaves)), patch.dict(os.environ, {
                    "NEXO_ADMIN_TOTP_CHAVES": chaves, "NEXO_ADMIN_TOTP_OBRIGATORIO": "1"}):
                with self.assertRaisesRegex(RuntimeError, "segundo fator") as erro:
                    segundo_fator.instalar(Flask(__name__))
                self.assertNotIn(SEMENTE_RFC, str(erro.exception))
                self.assertNotIn("valor-invalido", str(erro.exception))

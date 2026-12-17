"""A correlação da leitura do diagnóstico exige o UUID. Contatos continuam protegidos."""
import logging
import unittest
from uuid import UUID

from seguranca.log_security import install_token_log_redaction


_LEITURA = "Diagnóstico do lead %s lido pelo consultor %s."
_PREFIXO = UUID("55123456-7890-4567-8123-abcdefabcdef")
_SUFIXO = UUID("abcdefab-cdef-4abc-9012-551234567890")


class IdentificadorDeAuditoriaTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(logging.setLogRecordFactory, logging.getLogRecordFactory())
        install_token_log_redaction()

    def mensagem(self, formato, *argumentos, origem="app"):
        registro = logging.getLogger(origem).makeRecord(
            origem, logging.INFO, __file__, 0, formato, argumentos, None)
        return registro.getMessage()

    def test_leitura_preserva_uuid_do_lead_com_prefixo_ou_sufixo_numerico(self):
        for identificador in (_PREFIXO, _SUFIXO, UUID("abcdefab-cdef-4abc-9012-abcdefabcdef")):
            with self.subTest(identificador=identificador):
                self.assertEqual(self.mensagem(_LEITURA, identificador, 1), _LEITURA % (identificador, 1))

    def test_uuid_em_texto_livre_outro_logger_ou_string_nao_abre_excecao(self):
        for linha in (
            self.mensagem("Texto livre %s", _PREFIXO),
            self.mensagem(_LEITURA, _PREFIXO, 1, origem="outro"),
            self.mensagem(_LEITURA, str(_PREFIXO), 1),
            self.mensagem(_LEITURA % (_PREFIXO, 1)),
            self.mensagem(_LEITURA + " Outra informação.", _PREFIXO, 1),
        ):
            self.assertNotIn(str(_PREFIXO), linha)
            self.assertIn("[telefone]", linha)

    def test_contato_no_lugar_do_identificador_permanece_oculto(self):
        for dado in ("(11) 90000-0000", "pessoa@example.invalid", "00000000000"):
            with self.subTest(dado=dado):
                self.assertNotIn(dado, self.mensagem(_LEITURA, dado, 1))

    def test_excecao_nao_libera_contato_ou_segredo_no_outro_campo(self):
        for dado in ("(11) 90000-0000", "pessoa@example.invalid", "00000000000", "token=valor_ficticio"):
            with self.subTest(dado=dado):
                linha = self.mensagem(_LEITURA, _PREFIXO, dado)
                self.assertNotIn(dado, linha)
                self.assertNotIn("valor_ficticio", linha)
                self.assertNotIn(str(_PREFIXO), linha)

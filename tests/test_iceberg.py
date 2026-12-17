"""Fronteira entre apresentação pública, interesse comercial e catálogo interno."""
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
import re

from tests.deploy_support import DeployTestCase
from tests.test_landing_captacao import _Dom


OFERTAS = {
    "domo": ("199,90", "150,00", "domo"),
    "f1": ("99,90", "79,90", "f1"),
    "f2": ("79,90", "59,90", "f2"),
    "f3": ("119,90", "99,90", "f3"),
    "a1": ("199,90", "149,90", "a1"),
    "a2": ("249,90", "189,90", "a2"),
    "combo": ("429,90", "349,90", "domo f1 f2 f3"),
    "total": ("749,90", "599,90", "domo f1 f2 f3 a1 a2"),
}


class IcebergHTTPTests(DeployTestCase):
    def pagina(self):
        self.app.config["WHATSAPP_EMPRESA_NUMERO"] = "5511999999999"
        resposta = self.client.get("/")
        self.assertEqual(resposta.status_code, 200)
        return resposta.get_data(as_text=True)

    def test_tabela_fundador_e_acrescimos_exatos_no_html_e_na_comparacao(self):
        html = self.pagina()
        secao = html.split('id="planos"', 1)[1].split("</section>", 1)[0]
        self.assertEqual(secao.count('data-ice-layer="'), 6)
        self.assertEqual(secao.count('data-ice-select="'), 8)
        self.assertEqual(secao.count('data-ice-card="'), 8)
        self.assertIn("10 primeiros clientes", secao)
        self.assertEqual(secao.count("vitalício enquanto ativo"), 1)
        linhas = re.findall(r"<tr>(.*?)</tr>", secao.split("<tbody>")[1], re.DOTALL)
        self.assertEqual(len(linhas), len(OFERTAS))
        for linha, (chave, (tabela, fundador, camadas)) in zip(linhas, OFERTAS.items()):
            with self.subTest(oferta=chave):
                ficha = secao.split(f'data-ice-card="{chave}"', 1)[1].split("</article>", 1)[0]
                self.assertIn(f'data-layers="{camadas}"', ficha)
                prefixo = "+ " if chave in ("f1", "f2", "f3", "a1", "a2") else ""
                esperado = [prefixo + "R$ " + preco for preco in (tabela, fundador)]
                self.assertEqual(re.findall(r"<dd>(.*?)</dd>", ficha), esperado)
                self.assertEqual(re.findall(r"<td>(.*?)</td>", linha), esperado)
                if chave == "domo":
                    self.assertIn("R$ 150,00 por mês é vitalício enquanto ativo", ficha)
                if chave in ("a1", "a2"):
                    avulsa = "R$ 490,00" if chave == "a1" else "R$ 590,00"
                    self.assertIn(avulsa, ficha)
                    self.assertIn(avulsa, linha)
                    self.assertIn("Serviço consultivo", ficha)
                else:
                    self.assertNotIn("Auditoria avulsa", ficha)

    def test_soma_individual_e_economia_dos_pacotes_sem_contagem_nao_comprovada(self):
        html = self.pagina()
        valores = {k: Decimal(v[0].replace(",", ".")) for k, v in OFERTAS.items()}
        avulsa = sum(valores[k] for k in OFERTAS["combo"][2].split())
        self.assertEqual(avulsa, Decimal("499.60"))
        self.assertEqual(avulsa - valores["combo"], Decimal("69.70"))
        combo = html.split('data-ice-card="combo"', 1)[1].split("</article>", 1)[0]
        total = html.split('data-ice-card="total"', 1)[1].split("</article>", 1)[0]
        self.assertIn("Acesso a todos os módulos operativos do DOMO e das Fendas.", combo)
        self.assertIn("R$ 499,60", combo)
        self.assertIn("R$ 69,70", combo)
        self.assertIn("Acesso completo aos módulos e auditorias do Iceberg NEXO.", total)
        self.assertEqual(combo.count("<li>"), 4)
        self.assertEqual(total.count("<li>"), 6)
        self.assertNotRegex(_Dom(html).texto.casefold(), r"\b(?:105|123|127)\s+(?:itens|indicadores)\b")

    def test_interesse_na_landing_sem_legado_nem_alteracao_de_contratos(self):
        html = self.pagina()
        self.assertNotRegex(html.casefold(), r"\b(?:bronze|prata|ouro|enterprise)\b")
        campo = html.split('<select id="lead-plano" name="plano" required>', 1)[1].split("</select>", 1)[0]
        opcoes = re.findall('<option value="([^"]+)">', campo)
        self.assertEqual(len(set(opcoes)), 8)
        self.assertTrue(all(len(_Dom(o).texto) <= 40 for o in opcoes))
        secao = html.split('id="planos"', 1)[1].split("</section>", 1)[0]
        self.assertNotRegex(secao.casefold(), r"<(?:form|a|input|select)\b|checkout|pagamento")
        self.assertNotIn("fetch(", self._arquivo("js/landing-iceberg.js").read_text(encoding="utf-8"))

    def test_precos_e_frequencia_do_catalogo_interno_permanecem_iguais(self):
        from comercial.plan_catalog import CATALOGO_PLANOS, precos_padrao
        antes = precos_padrao()
        self.pagina()
        self.assertEqual(precos_padrao(), antes)
        self.assertEqual(antes, {"BRONZE": Decimal("150"), "PRATA": Decimal("300"), "OURO": Decimal("650")})
        self.assertEqual([(item["nome_plano"], item["qtd_analises_mes"]) for item in CATALOGO_PLANOS],
                         [("BRONZE", 1), ("PRATA", 1), ("OURO", 2)])

    @staticmethod
    def _arquivo(nome):
        return Path(__file__).resolve().parents[1] / "static" / nome

    def test_midia_institucional_preservada_e_recursos_locais_resolvidos(self):
        filme = self._arquivo("video/nexo_institucional_v2.mp4")
        self.assertEqual(sha256(filme.read_bytes()).hexdigest(),
                         "bd75a12864b73b2f83615b83fb7a7486f9a473b394653a09d9f85cfcdbd8210e")
        html = self.pagina()
        destinos = {attrs[k] for _, attrs in _Dom(html).elementos for k in ("href", "src", "poster", "data-audio-probe")
                    if attrs.get(k, "").startswith("/static/")}
        for arquivo in ("video/nexo_institucional_v2.mp4", "video/nexo_institucional_v2.jpg",
                        "video/silencio-50ms.wav", "js/landing-iceberg.js", "js/landing-video.js"):
            self.assertIn("/static/" + arquivo, destinos)
        for url in destinos:
            with self.subTest(url=url), self.client.head(url) as resposta:
                self.assertEqual(resposta.status_code, 200)

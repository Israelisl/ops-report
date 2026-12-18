import base64
import tempfile
import unittest
from pathlib import Path

from ops_report.config import ConfigAPI
from ops_report.web.app import create_app
from ops_report.web.painel import USUARIO
from tests.test_config import SENHA_PAINEL, TOKEN
from tests.test_web_app import ClienteLocal


def basic(usuario: str, senha: str) -> dict:
    par = base64.b64encode(f"{usuario}:{senha}".encode()).decode()
    return {"Authorization": f"Basic {par}"}


CERTA = basic(USUARIO, SENHA_PAINEL)


class BasePainel(unittest.TestCase):
    # Folga para os testes de credencial; TestLimiteDoPainel usa o padrão.
    limites = {"limite_401_painel": "1000 per minute"}

    def setUp(self):
        pasta = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.banco = pasta / "data" / "ops.db"
        self.config = ConfigAPI(
            token=TOKEN,
            banco=self.banco,
            senha_painel=SENHA_PAINEL,
            limite_geral="1000 per minute",
            limite_401="1000 per minute",
            **self.limites,
        )
        self.app = create_app(self.config)
        self.app.test_client_class = ClienteLocal
        self.cliente = self.app.test_client()

    def get(self, caminho: str = "/painel/", headers=CERTA):
        return self.cliente.get(caminho, headers=headers)

    def assertPaginaGenerica(self, resposta, codigo: int) -> None:
        self.assertEqual(resposta.status_code, codigo)
        self.assertEqual(resposta.mimetype, "text/html")
        for vazamento in (b"Traceback", b"ops_report", b"Werkzeug", b"/home/"):
            self.assertNotIn(vazamento, resposta.data)


class TestHttpBasic(BasePainel):
    def test_credencial_correta_da_200(self):
        resposta = self.get()
        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(resposta.mimetype, "text/html")

    def test_sem_credencial_ou_errada_da_401_com_www_authenticate(self):
        for headers in (
            {},
            basic(USUARIO, SENHA_PAINEL + "x"),
            basic("admin", SENHA_PAINEL),
            basic(USUARIO, ""),
            {"Authorization": f"Bearer {TOKEN}"},
            {"Authorization": "Basic !!!não-é-base64"},
            {"Authorization": "Basic " + "A" * 2000},
            {"Authorization": "Basic"},
            {"Authorization": "Basic \u0661\u0662"},
            {"Authorization": "Basic " + base64.b64encode(b"sem-dois-pontos").decode()},
        ):
            with self.subTest(headers=headers):
                resposta = self.get(headers=headers)
                self.assertPaginaGenerica(resposta, 401)
                self.assertTrue(
                    resposta.headers["WWW-Authenticate"].startswith("Basic realm=")
                )

    def test_senha_com_acento_ou_bytes_invalidos_da_401_nunca_500(self):
        latin1 = base64.b64encode(f"{USUARIO}:sen\u00e7a".encode("latin-1")).decode()
        for headers in (
            basic(USUARIO, "sen\u00e7a-errada-\u00e9"),
            basic("opera\u00e7\u00e3o", SENHA_PAINEL),
            {"Authorization": f"Basic {latin1}"},
        ):
            with self.subTest(headers=headers):
                self.assertPaginaGenerica(self.get(headers=headers), 401)

    def test_senha_nao_aparece_no_log(self):
        with self.assertLogs("ops_report.web", "WARNING") as logs:
            self.get(headers=basic(USUARIO, "senha-tentada-errada"))
        texto = "\n".join(logs.output)
        self.assertNotIn("senha-tentada-errada", texto)
        self.assertNotIn(USUARIO, texto)
        self.assertNotIn(SENHA_PAINEL, texto)

    def test_token_da_api_nao_abre_o_painel_nem_a_senha_abre_a_api(self):
        self.assertEqual(self.get(headers=basic(USUARIO, TOKEN)).status_code, 401)
        resposta = self.cliente.get("/v1/reports", headers=CERTA)
        self.assertEqual(resposta.status_code, 401)


class TestPainelDesligado(unittest.TestCase):
    def test_sem_senha_o_painel_nao_existe(self):
        with tempfile.TemporaryDirectory() as pasta:
            app = create_app(ConfigAPI(token=TOKEN, banco=Path(pasta) / "ops.db"))
            app.test_client_class = ClienteLocal
            resposta = app.test_client().get("/painel/", headers=CERTA)
        self.assertEqual(resposta.status_code, 404)
        self.assertNotIn("painel.lista", app.view_functions)


class TestLimiteDoPainel(BasePainel):
    limites = {}

    def test_muitas_senhas_erradas_chegam_a_429(self):
        errada = basic(USUARIO, "errada-errada-errada")
        codigos = [self.get(headers=errada).status_code for _ in range(8)]
        self.assertEqual(codigos[:5], [401] * 5)
        self.assertEqual(codigos[-1], 429)
        self.assertEqual(self.get().status_code, 429)

    def test_acessos_certos_nao_gastam_o_limite_de_401(self):
        for _ in range(10):
            self.assertEqual(self.get().status_code, 200)


if __name__ == "__main__":
    unittest.main()

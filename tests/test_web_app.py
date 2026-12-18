import tempfile
import unittest
from pathlib import Path

from flask import abort

from ops_report.config import ConfigAPI
from ops_report.web.app import MENSAGENS, create_app
from tests.test_config import TOKEN

CABECALHOS = {
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'none'",
}


class BaseApp(unittest.TestCase):
    limites = {}

    def setUp(self):
        pasta = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.banco = pasta / "data" / "ops.db"
        self.config = ConfigAPI(token=TOKEN, banco=self.banco, **self.limites)
        self.app = create_app(self.config)
        self.cliente = self.app.test_client()

    def assertErroGenerico(self, resposta, codigo: int) -> None:
        self.assertEqual(resposta.status_code, codigo)
        self.assertEqual(resposta.get_json(), {"erro": MENSAGENS[codigo]})
        self.assertNotIn(b"Traceback", resposta.data)
        self.assertNotIn(b"ops_report", resposta.data)
        self.assertNotIn(b"Werkzeug", resposta.data)


class TestPartida(unittest.TestCase):
    def test_cria_o_banco_na_partida(self):
        with tempfile.TemporaryDirectory() as pasta:
            banco = Path(pasta) / "data" / "ops.db"
            create_app(ConfigAPI(token=TOKEN, banco=banco))
            self.assertTrue(banco.is_file())

    def test_debug_desligado_e_sem_rota_estatica(self):
        with tempfile.TemporaryDirectory() as pasta:
            app = create_app(ConfigAPI(token=TOKEN, banco=Path(pasta) / "ops.db"))
        self.assertFalse(app.debug)
        self.assertNotIn("static", app.view_functions)
        self.assertEqual(app.config["MAX_CONTENT_LENGTH"], 1024 * 1024)


class TestHealth(BaseApp):
    def test_health_responde_so_status_sem_token(self):
        resposta = self.cliente.get("/health")
        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(resposta.get_json(), {"status": "ok"})

    def test_cors_desligado(self):
        resposta = self.cliente.get("/health", headers={"Origin": "http://mal.test"})
        self.assertNotIn("Access-Control-Allow-Origin", resposta.headers)


class TestErrosGenericos(BaseApp):
    def setUp(self):
        super().setUp()

        def falhar(codigo):
            if codigo == 500:
                raise RuntimeError("segredo interno /home/usuario/ops_report")
            abort(codigo)

        self.app.add_url_rule("/teste/<int:codigo>", view_func=falhar)

    def test_cada_codigo_devolve_so_a_mensagem_generica(self):
        for codigo in (400, 401, 404, 405, 409, 413, 415, 429, 500):
            with self.subTest(codigo=codigo):
                resposta = self.cliente.get(f"/teste/{codigo}")
                self.assertErroGenerico(resposta, codigo)

    def test_rota_inexistente_e_metodo_errado(self):
        self.assertErroGenerico(self.cliente.get("/nao/existe"), 404)
        self.assertErroGenerico(self.cliente.post("/health"), 405)

    def test_erro_interno_nao_vaza_mensagem_e_log_so_leva_o_tipo(self):
        with self.assertLogs("ops_report.web.app", "WARNING") as logs:
            resposta = self.cliente.get("/teste/500")
        self.assertErroGenerico(resposta, 500)
        self.assertNotIn(b"segredo", resposta.data)
        texto = "\n".join(logs.output)
        self.assertIn("RuntimeError", texto)
        self.assertNotIn("segredo", texto)

    def test_401_pede_bearer(self):
        resposta = self.cliente.get("/teste/401")
        self.assertEqual(resposta.headers["WWW-Authenticate"], "Bearer")


class TestCabecalhosDeSeguranca(BaseApp):
    def test_cabecalhos_em_200_401_404_e_500(self):
        self.app.add_url_rule(
            "/teste/<int:codigo>",
            view_func=lambda codigo: abort(codigo) if codigo != 500 else 1 / 0,
        )
        for caminho in ("/health", "/teste/401", "/nao/existe", "/teste/500"):
            resposta = self.cliente.get(caminho)
            for nome, valor in CABECALHOS.items():
                with self.subTest(caminho=caminho, cabecalho=nome):
                    self.assertEqual(resposta.headers.get(nome), valor)


if __name__ == "__main__":
    unittest.main()

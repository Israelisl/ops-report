import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from flask import Flask

from ops_report.config import ConfigAPI
from ops_report.web import __main__ as principal
from tests.test_config import TOKEN


def requisicao(caminho: str) -> principal.Requisicoes:
    """Handler sem socket: só os atributos que os métodos de log usam."""
    handler = object.__new__(principal.Requisicoes)
    handler.command = "GET"
    handler.path = caminho
    handler.requestline = f"GET {caminho} HTTP/1.1"
    handler.request_version = "HTTP/1.1"
    handler.client_address = ("127.0.0.1", 50000)
    return handler


class TestMain(unittest.TestCase):
    def setUp(self):
        self.pasta = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.run = self.enterContext(mock.patch.object(Flask, "run"))

    def main_com(self, config: ConfigAPI) -> int:
        with mock.patch.object(principal, "carregar_api", return_value=config):
            return principal.main()

    def test_sobe_em_127_0_0_1_com_debug_desligado(self):
        config = ConfigAPI(token=TOKEN, banco=self.pasta / "data" / "ops.db")
        self.assertEqual(self.main_com(config), 0)
        self.run.assert_called_once_with(
            host="127.0.0.1",
            port=principal.PORTA,
            debug=False,
            load_dotenv=False,
            request_handler=principal.Requisicoes,
        )

    def test_token_curto_impede_a_partida(self):
        env = self.pasta / ".env"
        env.write_text("API_TOKEN=curto\n")
        os.chmod(env, 0o600)
        erro = io.StringIO()
        with contextlib.redirect_stderr(erro):
            self.assertEqual(principal.main(env), 1)
        self.assertIn("API_TOKEN inválido", erro.getvalue())
        self.assertNotIn("curto", erro.getvalue().replace("inválido", ""))
        self.run.assert_not_called()

    def test_pasta_do_banco_aberta_impede_a_partida(self):
        pasta = self.pasta / "data"
        pasta.mkdir(mode=0o755)
        pasta.chmod(0o755)
        erro = io.StringIO()
        with contextlib.redirect_stderr(erro):
            codigo = self.main_com(ConfigAPI(token=TOKEN, banco=pasta / "ops.db"))
        self.assertEqual(codigo, 1)
        self.assertIn("banco recusado", erro.getvalue())
        self.run.assert_not_called()


class TestRequisicoes(unittest.TestCase):
    def test_cabecalho_server_sem_versao(self):
        versao = requisicao("/health").version_string()
        self.assertEqual(versao, "ops-report")

    def test_log_do_pedido_nao_leva_a_query_string(self):
        handler = requisicao(f"/v1/reports?token={TOKEN}")
        with self.assertLogs("ops_report.web", "INFO") as logs:
            handler.log_request(401)
        texto = "\n".join(logs.output)
        self.assertIn("/v1/reports", texto)
        self.assertIn("401", texto)
        self.assertNotIn(TOKEN, texto)

    def test_log_de_erro_do_servidor_nao_repete_a_linha_do_pedido(self):
        handler = requisicao(f"/?token={TOKEN}")
        with self.assertLogs("ops_report.web", "WARNING") as logs:
            handler.log_error("code %d, message %s", 400, f"Bad request ({TOKEN!r})")
        self.assertNotIn(TOKEN, "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()

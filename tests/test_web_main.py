import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ops_report.config import ConfigAPI
from ops_report.web import __main__ as principal
from ops_report.web.app import MAX_CORPO, create_app
from tests.test_config import TOKEN
from tests.test_web_app import ClienteLocal


class TestMain(unittest.TestCase):
    def setUp(self):
        self.pasta = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.run = self.enterContext(mock.patch.object(principal.waitress, "serve"))

    def main_com(self, config: ConfigAPI) -> int:
        with mock.patch.object(principal, "carregar_api", return_value=config):
            return principal.main()

    def test_sobe_pelo_waitress_em_127_0_0_1_com_debug_desligado(self):
        config = ConfigAPI(token=TOKEN, banco=self.pasta / "data" / "ops.db")
        self.assertEqual(self.main_com(config), 0)
        self.run.assert_called_once()
        app = self.run.call_args.args[0]
        self.assertFalse(app.debug)
        self.assertEqual(
            self.run.call_args.kwargs,
            {"host": "127.0.0.1", "port": config.porta, **principal.AJUSTES},
        )

    def test_ajustes_fecham_conexao_parada_e_limitam_tamanhos(self):
        ajustes = principal.AJUSTES
        self.assertLessEqual(ajustes["channel_timeout"], 30)
        self.assertLessEqual(ajustes["connection_limit"], 20)
        self.assertLessEqual(ajustes["max_request_header_size"], 16 * 1024)
        self.assertEqual(ajustes["max_request_body_size"], MAX_CORPO)
        self.assertEqual(ajustes["ident"], "ops-report")
        self.assertIs(ajustes["expose_tracebacks"], False)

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


class TestRegistroDePedidos(unittest.TestCase):
    def test_log_do_pedido_nao_leva_a_query_string(self):
        with tempfile.TemporaryDirectory() as pasta:
            app = create_app(ConfigAPI(token=TOKEN, banco=Path(pasta) / "ops.db"))
            app = principal.registrar_pedidos(app)
            app.test_client_class = ClienteLocal
            with self.assertLogs("ops_report.web.servidor", "INFO") as logs:
                app.test_client().get(f"/v1/reports?token={TOKEN}")
        texto = "\n".join(logs.output)
        self.assertIn("/v1/reports", texto)
        self.assertIn("401", texto)
        self.assertNotIn(TOKEN, texto)


if __name__ == "__main__":
    unittest.main()

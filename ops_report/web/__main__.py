"""python -m ops_report.web: sobe a API em 127.0.0.1, com debug desligado."""

import logging
import sys
from pathlib import Path

from werkzeug.serving import WSGIRequestHandler

from ops_report.arquivos import ArquivoRecusado
from ops_report.config import CAMINHO_ENV, ConfigInvalida, carregar_api
from ops_report.web.app import create_app
from ops_report.web.db import BancoInvalido

logger = logging.getLogger("ops_report.web.servidor")

PORTA = 5000


class Requisicoes(WSGIRequestHandler):
    """Servidor sem versão no cabeçalho Server e log sem query string.

    A query pode carregar um token colado na URL por engano; o log leva só
    método, caminho e código.
    """

    server_version = "ops-report"
    sys_version = ""

    def version_string(self) -> str:
        return self.server_version

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        caminho = self.path.partition("?")[0]
        logger.info("%r %r %s", self.command, caminho, getattr(code, "value", code))

    def log_error(self, format: str, *args: object) -> None:
        logger.warning("pedido HTTP recusado pelo servidor")


def main(env: Path = CAMINHO_ENV) -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    try:
        config = carregar_api(env)
    except ConfigInvalida as erro:
        print(f"configuração inválida: {erro}", file=sys.stderr)
        return 1
    try:
        app = create_app(config)
    except ArquivoRecusado as erro:
        print(f"banco recusado: {erro.motivo}", file=sys.stderr)
        return 1
    except BancoInvalido:
        print("banco recusado: schema mais novo que o código", file=sys.stderr)
        return 1
    app.run(
        host="127.0.0.1",
        port=PORTA,
        debug=False,
        load_dotenv=False,
        request_handler=Requisicoes,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
